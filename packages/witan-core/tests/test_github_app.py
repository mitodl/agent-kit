"""Tests for witan_core.github_app: App JWT minting and the token exchange.

The token exchange runs against an ``httpx2.MockTransport`` (same approach as
``test_remote_oidc.py``); the JWT is signed with a throwaway RSA key generated
per session and verified by decoding it back, so these cover the real crypto
path without needing a real App.
"""

import socket
import ssl
import time

import httpx2
import pytest
from joserfc import jwt
from joserfc.jwk import RSAKey
from testsupport.github_app import app_env

from witan_core.github_app import (
    AppCredentials,
    GitHubAppError,
    app_jwt,
    from_env,
    installation_token,
    safe_url,
)

_JWT_MAX_LIFETIME = 600  # GitHub's hard limit on an App JWT.

PREFIX = "EXAMPLE_APP"
APP_ID_ENV_VAR = "EXAMPLE_APP_ID"
INSTALLATION_ID_ENV_VAR = "EXAMPLE_APP_INSTALLATION_ID"
KEY_FILE_ENV_VAR = "EXAMPLE_APP_KEY_FILE"


@pytest.fixture(scope="session")
def pem() -> str:
    return RSAKey.generate_key(2048).as_pem(private=True).decode()


@pytest.fixture
def credentials(pem: str) -> AppCredentials:
    return AppCredentials(app_id="123456", installation_id="789", private_key=pem)


def _client(handler) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handler))


# ── app_jwt ───────────────────────────────────────────────────────────────────


def test_app_jwt_claims_are_what_github_requires(credentials, pem):
    now = 1_700_000_000
    decoded = jwt.decode(app_jwt(credentials, now=now), RSAKey.import_key(pem))

    assert decoded.header["alg"] == "RS256"
    assert decoded.claims["iss"] == "123456"
    # Backdated against clock skew: GitHub rejects a JWT issued in the future.
    assert decoded.claims["iat"] < now
    # And inside GitHub's 10-minute ceiling, measured from the backdated iat
    # rather than from now — that is the span GitHub actually validates.
    assert decoded.claims["exp"] - decoded.claims["iat"] <= _JWT_MAX_LIFETIME


def test_app_jwt_defaults_to_the_current_time(credentials, pem):
    before = int(time.time())
    decoded = jwt.decode(app_jwt(credentials), RSAKey.import_key(pem))
    assert decoded.claims["exp"] > before


def test_app_jwt_rejects_a_key_that_is_not_a_pem(credentials):
    broken = AppCredentials(
        app_id="1", installation_id="2", private_key="-----BEGIN NOPE-----"
    )
    with pytest.raises(GitHubAppError, match="must be a usable RSA PEM"):
        app_jwt(broken)


def test_a_signing_failure_names_its_cause_without_chaining_it(
    credentials, monkeypatch
):
    def mismatch(*args, **kwargs):
        raise TypeError("unexpected keyword")

    monkeypatch.setattr(jwt, "encode", mismatch)
    with pytest.raises(GitHubAppError, match="TypeError: unexpected keyword") as caught:
        app_jwt(credentials)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


# ── installation_token ────────────────────────────────────────────────────────


def test_installation_token_posts_to_the_installation_and_returns_the_token(
    credentials, pem
):
    seen = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["accept"] = request.headers["Accept"]
        seen["method"] = request.method
        return httpx2.Response(201, json={"token": "ghs_secret", "expires_at": "x"})

    token = installation_token(credentials, client=_client(handler))

    assert token == "ghs_secret"
    assert seen["method"] == "POST"
    assert seen["url"] == ("https://api.github.com/app/installations/789/access_tokens")
    assert seen["accept"] == "application/vnd.github+json"
    # The bearer is the App JWT, and it must verify against the App's own key.
    presented = seen["auth"].removeprefix("Bearer ")
    assert jwt.decode(presented, RSAKey.import_key(pem)).claims["iss"] == "123456"


def test_installation_token_raises_on_a_refusal(credentials):
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(404, json={"message": "Not Found"})

    with pytest.raises(GitHubAppError, match="HTTP 404"):
        installation_token(credentials, client=_client(handler))


def test_installation_token_raises_when_the_body_has_no_token(credentials):
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(201, json={"expires_at": "x"})

    with pytest.raises(GitHubAppError, match="no token"):
        installation_token(credentials, client=_client(handler))


def test_installation_token_raises_on_an_empty_token(credentials):
    """An empty string would otherwise be exported as a credential and 401."""

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(201, json={"token": ""})

    with pytest.raises(GitHubAppError, match="empty token"):
        installation_token(credentials, client=_client(handler))


def test_installation_token_raises_when_github_is_unreachable(credentials):
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route")

    with pytest.raises(GitHubAppError, match="Could not reach"):
        installation_token(credentials, client=_client(handler))


def test_installation_token_leaves_a_caller_supplied_client_open(credentials):
    """A client the caller owns is theirs to close, even on the error path."""

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(201, json={"token": "ghs_secret"})

    client = _client(handler)
    installation_token(credentials, client=client)
    assert not client.is_closed


def test_installation_token_closes_a_client_it_created(credentials, monkeypatch):
    """Otherwise a long-lived caller accumulates connections per call."""
    created: list[httpx2.Client] = []
    real_client = httpx2.Client

    def spy(*args, **kwargs):
        client = real_client(
            *args,
            **kwargs,
            transport=httpx2.MockTransport(
                lambda _: httpx2.Response(201, json={"token": "ghs_secret"})
            ),
        )
        created.append(client)
        return client

    monkeypatch.setattr(httpx2, "Client", spy)
    installation_token(credentials)

    assert len(created) == 1
    assert created[0].is_closed


# ── from_env ──────────────────────────────────────────────────────────────────


def test_from_env_none_when_nothing_is_configured():
    assert from_env(PREFIX, {}) is None


def test_from_env_reads_the_key_off_disk(tmp_path, pem):
    creds = from_env(PREFIX, app_env(PREFIX, tmp_path, pem))
    assert creds is not None
    assert creds.app_id == "123456"
    assert creds.installation_id == "789"
    assert creds.private_key == pem


@pytest.mark.parametrize(
    "missing", [APP_ID_ENV_VAR, INSTALLATION_ID_ENV_VAR, KEY_FILE_ENV_VAR]
)
def test_from_env_rejects_a_partial_configuration(tmp_path, pem, missing):
    """Half-configured must not read as unconfigured — see the module docstring."""
    with pytest.raises(GitHubAppError, match="Incomplete GitHub App configuration"):
        from_env(PREFIX, app_env(PREFIX, tmp_path, pem, **{missing: None}))


def test_from_env_rejects_an_empty_key_file(tmp_path, pem):
    """What an unfulfilled Vault-synced Secret looks like."""
    env = app_env(PREFIX, tmp_path, pem)
    (tmp_path / "app.pem").write_text("")
    with pytest.raises(GitHubAppError, match="is empty"):
        from_env(PREFIX, env)


def test_from_env_rejects_a_missing_key_file(tmp_path, pem):
    with pytest.raises(GitHubAppError, match="Cannot read"):
        from_env(
            PREFIX,
            app_env(
                PREFIX, tmp_path, pem, **{KEY_FILE_ENV_VAR: str(tmp_path / "nope.pem")}
            ),
        )


def test_from_env_rejects_a_non_utf8_key_file(tmp_path, pem):
    """A truncated or binary mount, which a PEM never is — same clear error."""
    env = app_env(PREFIX, tmp_path, pem)
    (tmp_path / "app.pem").write_bytes(b"\xff\xfe not a pem \x00")
    with pytest.raises(GitHubAppError, match="Cannot read"):
        from_env(PREFIX, env)


def test_credentials_repr_does_not_leak_the_key(credentials):
    """These land in tracebacks; the PEM must not ride along."""
    assert "BEGIN" not in repr(credentials)
    assert "<redacted>" in repr(credentials)


# ── what the errors say ───────────────────────────────────────────────────────

_TOKEN = "ghs_MadeUpTokenForTests0123456789"


def _assert_no_secret(exc: BaseException, pem: str, *secrets: str) -> None:
    """Neither the error nor anything chained to it spells out a credential."""
    chain: list[BaseException] = [exc]
    for link in chain:
        chain.extend(c for c in (link.__cause__, link.__context__) if c is not None)
    text = "".join(str(link) + repr(link) for link in chain)
    for secret in (_TOKEN, *pem.strip().splitlines()[1:-1], *secrets):
        assert secret[:20] not in text


@pytest.mark.parametrize("kind", ["truncated", "public", "no header"])
def test_an_unusable_key_is_not_in_the_error(pem, kind):
    broken = {
        "truncated": pem[: len(pem) // 2],
        "public": RSAKey.import_key(pem).as_pem(private=False).decode(),
        "no header": pem.split("\n", 1)[1],
    }[kind]
    with pytest.raises(GitHubAppError) as caught:
        app_jwt(AppCredentials(app_id="1", installation_id="2", private_key=broken))
    _assert_no_secret(caught.value, broken if kind == "public" else pem)


def test_a_non_utf8_key_file_is_not_in_the_error(tmp_path, pem):
    env = app_env(PREFIX, tmp_path, pem)
    (tmp_path / "app.pem").write_bytes(pem.encode() + b"\xff")
    with pytest.raises(GitHubAppError) as caught:
        from_env(PREFIX, env)
    _assert_no_secret(caught.value, pem)


@pytest.mark.parametrize("flatten", [False, True])
def test_key_text_given_as_the_path_is_not_in_the_error(tmp_path, pem, flatten):
    value = pem.replace("\n", "") if flatten else pem
    with pytest.raises(GitHubAppError, match=KEY_FILE_ENV_VAR) as caught:
        from_env(PREFIX, app_env(PREFIX, tmp_path, pem, **{KEY_FILE_ENV_VAR: value}))
    _assert_no_secret(caught.value, pem, value)


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, f'{{"token": "{_TOKEN}"}}'),
        (202, _TOKEN),
        (201, f'{{"token": "{_TOKEN}"'),
        (201, f'["{_TOKEN}"]'),
    ],
)
def test_a_successful_response_body_is_not_in_the_error(credentials, pem, status, body):
    client = _client(lambda _: httpx2.Response(status, text=body))
    with pytest.raises(GitHubAppError) as caught:
        installation_token(credentials, client=client)
    _assert_no_secret(caught.value, pem)


def test_an_echoed_jwt_is_redacted_from_a_refusal(credentials, pem):
    presented = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        presented.append(request.headers["Authorization"].removeprefix("Bearer "))
        return httpx2.Response(
            502, text=f"Bad gateway. Authorization: Bearer {presented[0]}"
        )

    with pytest.raises(GitHubAppError, match="Bad gateway.*<redacted>") as caught:
        installation_token(credentials, client=_client(handler))
    _assert_no_secret(caught.value, pem, presented[0])


@pytest.mark.parametrize("value", ["multiline", "flat"])
def test_a_key_given_as_the_installation_id_is_not_in_the_error(tmp_path, pem, value):
    pasted = pem if value == "multiline" else pem.replace("\n", "")
    env = app_env(PREFIX, tmp_path, pem, **{INSTALLATION_ID_ENV_VAR: pasted})
    with pytest.raises(GitHubAppError, match=INSTALLATION_ID_ENV_VAR) as caught:
        from_env(PREFIX, env)
    _assert_no_secret(caught.value, pem, pasted)


@pytest.mark.parametrize(
    "installation_id",
    ["", "../../x", "12 ", "\u0661\u0662\u0663", "\u00b2", "PASTEDSECRET"],
)
def test_credentials_refuse_an_installation_id_that_is_not_ascii_digits(
    pem, installation_id
):
    with pytest.raises(GitHubAppError, match="not a numeric") as caught:
        AppCredentials(app_id="1", installation_id=installation_id, private_key=pem)
    if installation_id.strip():
        assert installation_id not in str(caught.value)


_URL_SECRETS = ("s3cretpath", "s3cretquery")
_SECRET_URL = "https://ghe.example:8443/s3cretpath?k=s3cretquery"


def _assert_no_url_secret(exc: BaseException) -> None:
    text = str(exc) + repr(exc)
    for secret in _URL_SECRETS:
        assert secret not in text


@pytest.mark.parametrize(
    "failure",
    [
        lambda request: httpx2.ConnectError(f"cannot connect to {request.url}"),
        lambda request: httpx2.ConnectTimeout("timed out"),
    ],
)
def test_a_transport_error_names_only_the_scheme_and_host(credentials, failure):
    def handler(request: httpx2.Request) -> httpx2.Response:
        raise failure(request)

    with pytest.raises(GitHubAppError, match="https://ghe.example:8443: Connect") as c:
        installation_token(credentials, client=_client(handler), api_url=_SECRET_URL)
    _assert_no_url_secret(c.value)


@pytest.mark.parametrize(
    "cause",
    [
        socket.gaierror(-2, "Name or service not known"),
        ssl.SSLError(1, "certificate verify failed"),
    ],
)
def test_a_transport_error_keeps_the_operating_system_reason(credentials, cause):
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("wrapped") from cause

    with pytest.raises(GitHubAppError, match=cause.strerror):
        installation_token(credentials, client=_client(handler))


@pytest.mark.parametrize("body", [{}, {"token": ""}])
def test_a_token_error_does_not_quote_the_api_url(credentials, body):
    client = _client(lambda _: httpx2.Response(201, json=body))
    with pytest.raises(GitHubAppError, match="https://ghe.example:8443") as caught:
        installation_token(credentials, client=client, api_url=_SECRET_URL)
    _assert_no_url_secret(caught.value)


@pytest.mark.parametrize(
    "api_url",
    [
        "http://[",
        "https://s3cretuser:s3cretpass@ghe.example:port",
        "s3cretuser:s3cretpass@ghe.example",
        "https://s3cretuser:s3cre/tpass@ghe.example",
    ],
)
def test_a_malformed_api_url_is_not_quoted(credentials, api_url):
    with pytest.raises(GitHubAppError) as caught:
        installation_token(credentials, api_url=api_url)
    assert "s3cre" not in str(caught.value) + repr(caught.value)


def test_a_key_that_cannot_be_encoded_is_not_chained():
    key = "secretbody\udcff"
    with pytest.raises(GitHubAppError, match="must be a usable") as caught:
        app_jwt(AppCredentials(app_id="1", installation_id="2", private_key=key))
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_an_os_error_without_a_message_still_raises(tmp_path, pem, monkeypatch):
    env = app_env(PREFIX, tmp_path, pem)

    def fail(*args, **kwargs):
        raise OSError

    monkeypatch.setattr("pathlib.Path.read_text", fail)
    with pytest.raises(GitHubAppError, match="Cannot read.*OSError"):
        from_env(PREFIX, env)


def test_an_illegal_header_error_does_not_quote_the_header(credentials, pem):
    presented = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        presented.append(request.headers["Authorization"])
        raise httpx2.LocalProtocolError(f"Illegal header value {presented[0]!r}")

    with pytest.raises(GitHubAppError, match="LocalProtocolError") as caught:
        installation_token(credentials, client=_client(handler))
    _assert_no_secret(caught.value, pem, presented[0].removeprefix("Bearer "))


# ── userinfo in the API URL ───────────────────────────────────────────────────


@pytest.mark.parametrize(
    "api_url",
    [
        "http://bob:s3cretpass@ghe.example",
        "https://s3cretuser@ghe.example/api/v3",
        "https://bob:s3cre/tpass@ghe.example",
        "https://bob:s3cretpass\uff20ghe.example",
    ],
)
def test_an_api_url_with_userinfo_is_refused_before_any_request(credentials, api_url):
    requests = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(502, text=str(request.headers))

    with pytest.raises(GitHubAppError, match="userinfo") as caught:
        installation_token(credentials, client=_client(handler), api_url=api_url)
    assert requests == []
    assert "s3cre" not in str(caught.value) + repr(caught.value)


@pytest.mark.parametrize(
    ("message", "detail"),
    [
        ("407 Proxy Authentication Required s3cret", r"ProxyError \(HTTP 407\)$"),
        ("502 s3cret", r"ProxyError \(HTTP 502\)$"),
        ("s3cret 407 refused", "ProxyError$"),
    ],
)
def test_a_refused_proxy_reports_only_its_status(credentials, message, detail):
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ProxyError(message)

    with pytest.raises(GitHubAppError, match=detail) as caught:
        installation_token(credentials, client=_client(handler))
    assert "s3cret" not in str(caught.value)


@pytest.mark.parametrize(
    "url",
    [
        "https://s3cret%40ghe.example/api/v3",
        "https://bob:s3cret%40ghe.example",
        "https://bob:s3cret@ghe.example",
    ],
)
def test_safe_url_does_not_show_userinfo(url):
    assert "s3cret" not in safe_url(url)


def test_safe_url_shows_a_plain_host():
    assert safe_url("https://ghe.example:8443/api/v3?x=1") == "https://ghe.example:8443"
