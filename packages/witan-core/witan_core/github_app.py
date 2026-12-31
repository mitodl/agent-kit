"""GitHub App installation tokens: the App JWT and its exchange for a token.

An App authenticates with a short-lived RS256 JWT and trades it for an
installation token that expires in an hour. Each caller has its own App, so the
environment variables naming it take a caller-supplied prefix.

No error raised here quotes a key, JWT or token, and an API URL is shown as its
scheme and host only. Tracebacks through this module
still hold them in frame locals, so a caller must not render locals.

Needs the ``github-app`` extra. joserfc and httpx2 are imported inside the
functions that use them, so a caller that only reads configuration does not pay
for either.
"""

from __future__ import annotations

import os
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from witan_core.bearer import bearer_token

if TYPE_CHECKING:
    import httpx2

__all__ = [
    "GITHUB_API_URL",
    "AppCredentials",
    "GitHubAppError",
    "api_headers",
    "app_jwt",
    "check_api_url",
    "from_env",
    "installation_token",
    "quoted_body",
    "safe_url",
    "transport_error",
]

GITHUB_API_URL = "https://api.github.com"

# GitHub rejects an App JWT whose lifetime exceeds 10 minutes. Nine leaves room
# for the clock skew backdate below without crossing that line.
_JWT_LIFETIME_SECONDS = 9 * 60
# GitHub's own recommendation: backdate `iat` to tolerate a fast local clock,
# which it would otherwise reject as issued in the future.
_JWT_BACKDATE_SECONDS = 60

_HTTP_TIMEOUT_SECONDS = 15
_HTTP_CREATED = 201
# Enough of an error body to identify the failure, bounded so a stray HTML
# error page does not land in the job log in full.
_ERROR_BODY_LIMIT = 500


class GitHubAppError(RuntimeError):
    """Minting an installation token, or asking GitHub about a repo, failed."""


@dataclass(frozen=True)
class AppCredentials:
    """What identifies this App and proves it. ``private_key`` is PEM text."""

    app_id: str
    installation_id: str
    private_key: str

    def __post_init__(self) -> None:
        # It goes into the request URL and into error messages, so a secret put
        # here by mistake is refused without being quoted. `isdigit` alone also
        # accepts other scripts' digits.
        if not (self.installation_id.isascii() and self.installation_id.isdigit()):
            msg = "The installation id is not a numeric installation id"
            raise GitHubAppError(msg)

    def __repr__(self) -> str:
        # The default dataclass repr would put the PEM in any traceback that
        # happens to carry these — including ones this module raises itself.
        return (
            f"AppCredentials(app_id={self.app_id!r}, "
            f"installation_id={self.installation_id!r}, private_key=<redacted>)"
        )


def from_env(prefix: str, env: dict[str, str] | None = None) -> AppCredentials | None:
    """Read credentials from the environment. ``None`` when none are set.

    Reads ``<prefix>_ID``, ``<prefix>_INSTALLATION_ID`` and
    ``<prefix>_KEY_FILE`` (the path to the PEM private key).

    ``None`` means "no App configured". A *partial* set raises instead: falling
    back to no credential would fail later in a way that reads like a
    permissions problem on GitHub's side rather than a missing setting here.

    :param prefix: what the three variable names start with.
    :param env: the environment to read; ``os.environ`` when ``None``.
    :returns: the credentials, or ``None`` when no variable is set.
    :rtype: AppCredentials | None
    """
    env = os.environ if env is None else env
    id_var = f"{prefix}_ID"
    installation_var = f"{prefix}_INSTALLATION_ID"
    key_file_var = f"{prefix}_KEY_FILE"
    env_vars = (id_var, installation_var, key_file_var)
    present = {name: env.get(name) for name in env_vars}
    set_names = [name for name, value in present.items() if value]

    if not set_names:
        return None
    if len(set_names) != len(env_vars):
        missing = ", ".join(name for name in env_vars if not present[name])
        raise GitHubAppError(
            f"Incomplete GitHub App configuration: {', '.join(set_names)} set "
            f"but {missing} missing. Set all of {', '.join(env_vars)} or none "
            "of them — a partial set would silently run unauthenticated, and "
            "private repos would fail in a way that looks like a GitHub-side "
            "permissions problem."
        )

    key_file = Path(present[key_file_var])  # type: ignore[arg-type]
    failure = None
    try:
        # UnicodeError alongside OSError: a PEM is ASCII, so non-UTF-8 bytes
        # mean the mount is not the file this expects — a truncated or binary
        # Secret. That deserves the same explicit message as an unreadable
        # path rather than an unhandled traceback out of a CronJob.
        private_key = key_file.read_text(encoding="utf-8")
    except OSError as exc:
        failure = exc.strerror or type(exc).__name__
    except UnicodeError as exc:
        failure = exc.reason
    if failure is not None:
        # Raised outside the handler: a UnicodeDecodeError holds the file's
        # bytes. A value that is not an absolute path may be the key itself.
        where = key_file if key_file.is_absolute() else f"the path in {key_file_var}"
        raise GitHubAppError(
            f"Cannot read the GitHub App private key at {where}: {failure}"
        )
    if not private_key.strip():
        raise GitHubAppError(
            f"The GitHub App private key at {key_file} is empty. A Vault-synced "
            "Secret that has not been fulfilled yet looks exactly like this."
        )

    try:
        return AppCredentials(
            app_id=present[id_var],  # type: ignore[arg-type]
            installation_id=present[installation_var],  # type: ignore[arg-type]
            private_key=private_key,
        )
    except GitHubAppError as exc:
        raise GitHubAppError(f"{installation_var}: {exc}") from None


def api_headers(token: str) -> dict[str, str]:
    """Request headers for the GitHub REST API, authenticated with ``token``.

    :raises GitHubAppError: when the token cannot go in a header, without
        quoting it.
    """
    try:
        usable = bearer_token(token)
    except ValueError as exc:
        raise GitHubAppError(f"The GitHub token {exc}") from None
    return {
        "Authorization": f"Bearer {usable}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def check_api_url(api_url: str) -> None:
    """Refuse an API URL with userinfo, before anything is sent to it.

    The HTTP client would send the userinfo as Basic auth in place of the bearer
    token, so such a URL cannot authenticate an App. A GitHub API URL has no
    other use for ``@``, so any one is refused, wherever it parses. NFKC folds
    the full-width form.

    :param api_url: the API base URL.
    :raises GitHubAppError: without quoting the URL.
    """
    if "@" in unicodedata.normalize("NFKC", api_url):
        raise GitHubAppError(
            "The GitHub API URL carries userinfo (an `@`), which cannot "
            "authenticate an App. Remove it."
        )


def safe_url(url: str) -> str:
    """A URL fit to put in an error message: its scheme and host.

    Path and query can each hold a secret. A string with an ``@``, or that does
    not parse into an ``http(s)`` scheme and host, is not shown at all.

    :param url: the URL to describe.
    :returns: ``scheme://host[:port]``, or a placeholder.
    :rtype: str
    """
    try:
        split = urlsplit(url.strip())
        host, port = split.hostname, split.port
    except ValueError:
        return "<unparsable URL>"
    if split.scheme not in ("http", "https") or not host or "@" in url:
        return "<URL not shown>"
    if ":" in host:
        host = f"[{host}]"
    return f"{split.scheme}://{host}" + (f":{port}" if port else "")


def transport_error(url: str, exc: Exception) -> GitHubAppError:
    """The error for a request that got no response.

    Raise it outside the ``except`` block, so that ``exc`` is not chained.

    :param url: what was requested.
    :param exc: what the HTTP client raised.
    :returns: the exception's class and, where there is one, the operating
        system's reason (DNS, TLS, refused) or a proxy's status code. The
        exception's own text is left out: it can quote the URL or the request
        headers.
    :rtype: GitHubAppError
    """
    import httpx2

    if isinstance(exc, httpx2.InvalidURL):
        return GitHubAppError(
            "The request URL is not valid. Check the API URL (InvalidURL)."
        )
    detail = type(exc).__name__
    # A refused CONNECT carries its status only as "407 <reason>" in the text.
    if isinstance(exc, httpx2.ProxyError) and (
        status := re.match(r"([1-5][0-9]{2}) ", str(exc))
    ):
        detail = f"{detail} (HTTP {status[1]})"
    link: BaseException | None = exc
    while link is not None:
        if isinstance(link, OSError) and link.strerror:
            detail = f"{detail} ({link.strerror})"
            break
        link = link.__cause__ or link.__context__
    return GitHubAppError(f"Could not reach {safe_url(url)}: {detail}")


def quoted_body(body: str, credential: str) -> str:
    """A response body fit to put in an error message.

    A proxy's error page can echo the request headers, so the credential sent
    with the request is redacted, before truncating so none of it survives.

    :param body: the response text.
    :param credential: the JWT or token the request carried.
    :returns: the start of the body, without the credential.
    :rtype: str
    """
    sent = credential.strip()
    if sent:
        body = body.replace(sent, "<redacted>")
    return body[:_ERROR_BODY_LIMIT]


def app_jwt(credentials: AppCredentials, *, now: int | None = None) -> str:
    """A short-lived RS256 JWT authenticating as the App itself.

    This authenticates as the *App*, which can do almost nothing on its own —
    its only use is exchanging itself for an installation token below.
    """
    from joserfc import jwt
    from joserfc.jwk import RSAKey

    issued = (int(time.time()) if now is None else now) - _JWT_BACKDATE_SECONDS
    try:
        return jwt.encode(
            {"alg": "RS256"},
            {
                "iat": issued,
                "exp": issued + _JWT_LIFETIME_SECONDS,
                "iss": credentials.app_id,
            },
            RSAKey.import_key(credentials.private_key),
        )
    except Exception as exc:  # noqa: BLE001 - raised again below
        reason = f"{type(exc).__name__}: {exc}"
    # Raised outside the handler: an encoding error holds the key text, and any
    # chained traceback carries frames that do.
    raise GitHubAppError(
        f"Could not sign with the GitHub App private key ({reason}). It must be a "
        "usable RSA PEM."
    )


def installation_token(
    credentials: AppCredentials,
    *,
    client: httpx2.Client | None = None,
    api_url: str = GITHUB_API_URL,
    now: int | None = None,
) -> str:
    """Exchange the App JWT for an installation token (valid one hour).

    ``client`` takes an ``httpx2.Client`` when a caller has one to reuse or a
    test has one to fake; otherwise one is built per call, which is what the
    once-per-repo caller wants anyway.

    A client this function created is closed before returning, and one passed
    in is left alone — the ``owns`` convention ``witan_core.remote.oidc``
    uses. The entrypoint mints one token per process, so nothing leaks there
    either way, but a long-lived caller would accumulate open connections.
    """
    import httpx2

    check_api_url(api_url)
    owns = client is None
    http = client or httpx2.Client(timeout=_HTTP_TIMEOUT_SECONDS)
    url = (
        f"{api_url.rstrip('/')}/app/installations/"
        f"{credentials.installation_id}/access_tokens"
    )
    failure = None
    try:
        app_token = app_jwt(credentials, now=now)
        response = http.post(url, headers=api_headers(app_token))
    except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
        failure = transport_error(url, exc)
    finally:
        if owns:
            http.close()

    if failure:
        raise failure
    if response.status_code != _HTTP_CREATED:
        # A 2xx body may carry a token.
        body = (
            "" if response.is_success else f": {quoted_body(response.text, app_token)}"
        )
        raise GitHubAppError(
            f"GitHub refused an installation token for installation "
            f"{credentials.installation_id} (HTTP {response.status_code}){body}"
        )

    try:
        token = response.json()["token"]
    except (ValueError, KeyError, TypeError):
        # Not chained: a decoding error holds the body.
        token = None
    if token is None:
        raise GitHubAppError(
            f"GitHub returned no token in its response to {safe_url(url)}"
        )
    if not isinstance(token, str) or not token:
        raise GitHubAppError(
            f"GitHub returned an empty token in response to {safe_url(url)}"
        )
    return token
