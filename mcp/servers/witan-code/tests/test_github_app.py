"""Tests for witan_code.github_app: the indexer's entry point and visibility guard.

Token signing and exchange are tested with ``witan_core.github_app``.
"""

import httpx2
import pytest
from testsupport.github_app import app_env

from witan_code.github_app import (
    API_URL_ENV_VAR,
    APP_ID_ENV_VAR,
    ENV_PREFIX,
    EXIT_ERROR,
    EXIT_NOT_CONFIGURED,
    EXIT_OK,
    GH_TOKEN_ENV_VAR,
    INSTALLATION_ID_ENV_VAR,
    KEY_FILE_ENV_VAR,
    api_repo_host,
    main,
    repo_is_private,
    repo_owner_name,
)
from witan_core.github_app import GITHUB_API_URL, GitHubAppError


@pytest.fixture
def pem() -> str:
    # Never parsed here: every test that would sign with it fakes the exchange.
    return "not a real key"


def _client(handler) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(handler))


# ── main / exit codes ─────────────────────────────────────────────────────────


def test_main_check_reports_not_configured(monkeypatch):
    for name in (APP_ID_ENV_VAR, INSTALLATION_ID_ENV_VAR, KEY_FILE_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    assert main(["--check"]) == EXIT_NOT_CONFIGURED


def test_main_check_succeeds_without_minting(tmp_path, pem, monkeypatch):
    for name, value in app_env(ENV_PREFIX, tmp_path, pem).items():
        monkeypatch.setenv(name, value)
    # No transport is patched, so a token exchange here would fail outright —
    # which is the assertion: --check must not make one.
    assert main(["--check"]) == EXIT_OK


def test_main_check_errors_on_a_partial_configuration(tmp_path, pem, monkeypatch):
    monkeypatch.delenv(INSTALLATION_ID_ENV_VAR, raising=False)
    monkeypatch.setenv(APP_ID_ENV_VAR, "123456")
    monkeypatch.setenv(KEY_FILE_ENV_VAR, str(tmp_path / "app.pem"))
    (tmp_path / "app.pem").write_text(pem)
    assert main(["--check"]) == EXIT_ERROR


def test_main_prints_the_token(tmp_path, pem, monkeypatch, capsys):
    for name, value in app_env(ENV_PREFIX, tmp_path, pem).items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(API_URL_ENV_VAR, raising=False)
    seen = {}

    def fake(credentials, *, api_url):
        seen["api_url"] = api_url
        return "ghs_printed"

    monkeypatch.setattr("witan_code.github_app.installation_token", fake)
    assert main([]) == EXIT_OK
    assert capsys.readouterr().out.strip() == "ghs_printed"
    assert seen["api_url"] == GITHUB_API_URL


def test_main_honours_an_api_url_override(tmp_path, pem, monkeypatch, capsys):
    """What lets the entrypoint's App path be exercised against a stub API."""
    for name, value in app_env(ENV_PREFIX, tmp_path, pem).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(API_URL_ENV_VAR, "http://127.0.0.1:9999")
    monkeypatch.setattr(
        "witan_code.github_app.installation_token",
        lambda _creds, *, api_url: f"ghs_{api_url}",
    )
    assert main([]) == EXIT_OK
    assert capsys.readouterr().out.strip() == "ghs_http://127.0.0.1:9999"


def test_main_reports_a_mint_failure(tmp_path, pem, monkeypatch, capsys):
    for name, value in app_env(ENV_PREFIX, tmp_path, pem).items():
        monkeypatch.setenv(name, value)

    def boom(_creds, *, api_url):
        raise GitHubAppError("GitHub said no")

    monkeypatch.setattr("witan_code.github_app.installation_token", boom)
    assert main([]) == EXIT_ERROR
    assert "GitHub said no" in capsys.readouterr().err


def test_main_rejects_an_unknown_argument():
    assert main(["--nope"]) == EXIT_ERROR


# ── repo_owner_name / repo_is_private ─────────────────────────────────────────


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        ("https://github.com/mitodl/agent-kit", ("mitodl", "agent-kit")),
        ("https://github.com/mitodl/agent-kit/", ("mitodl", "agent-kit")),
        ("https://github.com/mitodl/agent-kit.git", ("mitodl", "agent-kit")),
    ],
)
def test_repo_owner_name_splits_a_canonical_uri(uri, expected):
    assert repo_owner_name(uri) == expected


@pytest.mark.parametrize(
    "uri",
    [
        "agent-kit",
        "",
        "https://github.com/",
        "https://github.com/mitodl",
        # Scheme-relative: `urlsplit` gives it a netloc and no scheme, so a
        # scheme check that only looked for "not empty" would let it through.
        "//github.com/mitodl/agent-kit",
        "http://github.com/mitodl/agent-kit",
        "git@github.com:mitodl/agent-kit.git",
    ],
)
def test_repo_owner_name_rejects_something_that_is_not_a_repo_uri(uri):
    with pytest.raises(GitHubAppError, match="owner and repository name"):
        repo_owner_name(uri)


def test_repo_owner_name_rejects_extra_path_components():
    """`.../a/b/c/d` must not be cleared by `c/d`'s visibility."""
    with pytest.raises(GitHubAppError, match="owner and repository name"):
        repo_owner_name("https://github.com/mitodl/agent-kit/tree/main")


def test_repo_owner_name_rejects_a_host_the_api_does_not_answer_for():
    """The clone uses the whole URI; the check uses only owner/name.

    Left unchecked, `https://other.example/mitodl/agent-kit` would be approved
    on `github.com/mitodl/agent-kit`'s visibility and then cloned from
    `other.example` — the guard satisfied by a different repository entirely.
    """
    with pytest.raises(GitHubAppError, match="answers for 'github.com'"):
        repo_owner_name("https://other.example/mitodl/agent-kit")


def test_repo_owner_name_follows_an_enterprise_api_host():
    api = "https://ghe.example/api/v3"
    assert repo_owner_name("https://ghe.example/mitodl/agent-kit", api_url=api) == (
        "mitodl",
        "agent-kit",
    )
    # And github.com is then the mismatched host, not the privileged one.
    with pytest.raises(GitHubAppError, match="answers for 'ghe.example'"):
        repo_owner_name("https://github.com/mitodl/agent-kit", api_url=api)


@pytest.mark.parametrize(
    ("api_url", "expected"),
    [
        ("https://api.github.com", "github.com"),
        ("https://ghe.example/api/v3", "ghe.example"),
        ("https://API.GITHUB.COM/", "github.com"),
    ],
)
def test_api_repo_host(api_url, expected):
    assert api_repo_host(api_url) == expected


def test_repo_is_private_asks_github_as_the_installation():
    seen = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["Authorization"]
        seen["method"] = request.method
        return httpx2.Response(200, json={"private": True})

    private = repo_is_private(
        "https://github.com/mitodl/secret-thing", "ghs_x", client=_client(handler)
    )

    assert private is True
    assert seen["method"] == "GET"
    assert seen["url"] == "https://api.github.com/repos/mitodl/secret-thing"
    # The installation token, not the App JWT: the App itself cannot see repos.
    assert seen["auth"] == "Bearer ghs_x"


def test_repo_is_private_is_false_for_a_public_repo():
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"private": False})

    assert (
        repo_is_private(
            "https://github.com/mitodl/agent-kit", "ghs_x", client=_client(handler)
        )
        is False
    )


def test_repo_is_private_raises_on_a_404_rather_than_calling_it_public():
    """An installation that cannot see a repo has not answered the question."""

    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(404, json={"message": "Not Found"})

    with pytest.raises(GitHubAppError, match="would not describe"):
        repo_is_private(
            "https://github.com/mitodl/gone", "ghs_x", client=_client(handler)
        )


@pytest.mark.parametrize("body", [{}, {"private": "yes"}])
def test_repo_is_private_raises_when_the_answer_is_not_a_boolean(body):
    def handler(_: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=body)

    with pytest.raises(GitHubAppError):
        repo_is_private(
            "https://github.com/mitodl/agent-kit", "ghs_x", client=_client(handler)
        )


def test_an_echoed_token_is_redacted_from_a_failed_lookup():
    token = "ghs_MadeUpTokenForTests0123456789"

    def handler(request: httpx2.Request) -> httpx2.Response:
        echoed = request.headers["Authorization"]
        return httpx2.Response(502, text=f"Bad gateway. Authorization: {echoed}")

    with pytest.raises(GitHubAppError, match="Bad gateway.*<redacted>") as caught:
        repo_is_private(
            "https://github.com/mitodl/agent-kit", token, client=_client(handler)
        )
    assert token not in str(caught.value)


@pytest.mark.parametrize(
    "uri",
    [
        "http://[",
        "https://s3cret@github.com/mitodl/agent-kit",
        "https://user:s3cret@[",
        "https://github.com/mitodl/agent-kit/x?token=s3cret",
        "https://user:s3cret/x@github.com/mitodl/agent-kit",
        "s3cret@github.com:mitodl/agent-kit.git",
        "https://bob:s3cret\uff20github.com/o/n",
        "bob:s3cret\uff20github.com/o/n",
        "https://[s3cret/o/n",
        "https://github.com/s3cret/o/n",
        "http://github.com/s3cret/n",
        "https://github.com/o/n?private_token=s3cret",
        "https://github.com/o/n#s3cret",
        "https://github.com/o/n;s3cret",
        "https://x:s3cret%40github.com/o/n",
        "https://s3cret%40github.com/o/n",
        "https://github.com/o/../s3cret",
        "https://github.com/../s3cret",
        "https://github.com/s3cret/..",
        "https://github.com/s3cret/.git",
        "https://github.com//s3cret/n",
        "https://github.com/o/n\ns3cret",
        "https://github.com/o/s3cret\n",
    ],
)
def test_repo_owner_name_refuses_without_echoing_credentials(uri):
    with pytest.raises(GitHubAppError) as caught:
        repo_owner_name(uri)
    assert "s3cret" not in str(caught.value) + repr(caught.value)


@pytest.mark.parametrize(
    "token",
    [
        *(f"{kind}_{'a1B2' * 9}" for kind in ("ghp", "gho", "ghu", "ghs", "ghr")),
        f"ghs_123_eyJ{'a1B2' * 9}.{'a1B2' * 9}.x-y_z",
        f"github_pat_{'a1B2' * 9}",
        "0123456789" * 4,
    ],
)
@pytest.mark.parametrize("uri", ["{}/{}/n", "{}/o/{}", "{}/o/{}.git"])
def test_a_token_in_place_of_an_owner_or_name_is_refused(uri, token):
    with pytest.raises(GitHubAppError, match="looks like a GitHub token") as caught:
        repo_owner_name(uri.format("https://github.com", token))
    assert token not in str(caught.value)


@pytest.mark.parametrize("name", ["ghs_tools", "laughs_and_more_words_than_twenty"])
def test_a_name_that_only_resembles_a_token_is_accepted(name):
    assert repo_owner_name(f"https://github.com/o/{name}") == ("o", name)


@pytest.mark.parametrize(
    "api_url",
    [
        "https://user:s3cret@ghe.example/api/v3",
        "s3cret@ghe.example",
        "https://bob:s3cret%40ghe.example",
        "https://s3cret%40ghe.example",
        "https://user:s3cre/t@ghe.example",
    ],
)
def test_a_visibility_refusal_does_not_quote_api_url_credentials(api_url):
    with pytest.raises(GitHubAppError) as caught:
        repo_owner_name("https://github.com/mitodl/agent-kit", api_url=api_url)
    assert "s3cre" not in str(caught.value)


@pytest.mark.parametrize("body", [b'{"s3cret": ', b"s3cret \xff"])
def test_repo_is_private_does_not_chain_the_response_body(body):
    client = _client(lambda _: httpx2.Response(200, content=body))
    with pytest.raises(GitHubAppError, match="no `private` field") as caught:
        repo_is_private("https://github.com/mitodl/agent-kit", "ghs_x", client=client)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_repo_is_private_refuses_api_url_userinfo_before_any_request():
    requests = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        requests.append(request)
        return httpx2.Response(502, text=str(request.headers))

    with pytest.raises(GitHubAppError, match="userinfo"):
        repo_is_private(
            "https://github.com/mitodl/agent-kit",
            "ghs_x",
            client=_client(handler),
            api_url="http://bob:s3cret@api.github.com",
        )
    assert requests == []


def test_repo_is_private_raises_when_github_is_unreachable():
    def handler(_: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("no route")

    with pytest.raises(GitHubAppError, match="Could not reach"):
        repo_is_private(
            "https://github.com/mitodl/agent-kit", "ghs_x", client=_client(handler)
        )


def test_repo_is_private_leaves_a_caller_supplied_client_open():
    client = _client(lambda _: httpx2.Response(200, json={"private": False}))
    repo_is_private("https://github.com/mitodl/agent-kit", "ghs_x", client=client)
    assert not client.is_closed


# ── main --visibility ─────────────────────────────────────────────────────────


def test_main_visibility_prints_the_answer(tmp_path, pem, monkeypatch, capsys):
    for name, value in app_env(ENV_PREFIX, tmp_path, pem).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(GH_TOKEN_ENV_VAR, "ghs_already_minted")
    seen = {}

    def fake(repo, token, *, api_url):
        seen.update(repo=repo, token=token, api_url=api_url)
        return True

    monkeypatch.setattr("witan_code.github_app.repo_is_private", fake)
    assert main(["--visibility", "https://github.com/mitodl/x"]) == EXIT_OK
    assert capsys.readouterr().out.strip() == "private"
    # Reuses the token the entrypoint already minted rather than exchanging a
    # second App JWT for another one — see GH_TOKEN_ENV_VAR.
    assert seen["token"] == "ghs_already_minted"
    assert seen["repo"] == "https://github.com/mitodl/x"


def test_main_visibility_mints_a_token_when_none_is_in_the_environment(
    tmp_path, pem, monkeypatch, capsys
):
    for name, value in app_env(ENV_PREFIX, tmp_path, pem).items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv(GH_TOKEN_ENV_VAR, raising=False)
    monkeypatch.setattr(
        "witan_code.github_app.installation_token",
        lambda _creds, *, api_url: "ghs_fresh",
    )
    monkeypatch.setattr(
        "witan_code.github_app.repo_is_private",
        lambda _repo, token, *, api_url: token == "ghs_fresh",
    )
    assert main(["--visibility", "https://github.com/mitodl/x"]) == EXIT_OK
    assert capsys.readouterr().out.strip() == "private"


def test_main_visibility_reports_not_configured_without_an_app(monkeypatch):
    """No App means no private repo could have been cloned in the first place."""
    for name in (APP_ID_ENV_VAR, INSTALLATION_ID_ENV_VAR, KEY_FILE_ENV_VAR):
        monkeypatch.delenv(name, raising=False)
    assert main(["--visibility", "https://github.com/mitodl/x"]) == EXIT_NOT_CONFIGURED


def test_main_visibility_reports_a_lookup_failure(tmp_path, pem, monkeypatch, capsys):
    for name, value in app_env(ENV_PREFIX, tmp_path, pem).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv(GH_TOKEN_ENV_VAR, "ghs_x")

    def boom(_repo, _token, *, api_url):
        raise GitHubAppError("GitHub said no")

    monkeypatch.setattr("witan_code.github_app.repo_is_private", boom)
    assert main(["--visibility", "https://github.com/mitodl/x"]) == EXIT_ERROR
    assert "GitHub said no" in capsys.readouterr().err


@pytest.mark.parametrize("argv", [["--visibility"], ["--visibility", "a", "b"]])
def test_main_rejects_a_malformed_visibility_invocation(
    argv, tmp_path, pem, monkeypatch
):
    """The usage error comes before any credential or network work."""
    for name, value in app_env(ENV_PREFIX, tmp_path, pem).items():
        monkeypatch.setenv(name, value)
    assert main(argv) == EXIT_ERROR
