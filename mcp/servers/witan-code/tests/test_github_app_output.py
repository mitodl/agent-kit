"""A failing ``python -m witan_code.github_app`` prints no credential.

The indexer's job log takes stderr as is. Each case runs the module in a child
process, because what gets printed depends on logging being unconfigured, as it
is there and is not inside this test process.
"""

import base64
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from joserfc.jwk import RSAKey

from witan_code.github_app import (
    API_URL_ENV_VAR,
    APP_ID_ENV_VAR,
    EXIT_ERROR,
    GH_TOKEN_ENV_VAR,
    INSTALLATION_ID_ENV_VAR,
    KEY_FILE_ENV_VAR,
)

TOKEN = "ghs_MadeUpTokenForTests0123456789"
# Long enough to identify a leak, short enough to survive a truncating renderer.
_PREFIX = 20


@pytest.fixture(scope="module")
def pem() -> str:
    return RSAKey.generate_key(2048).as_pem(private=True).decode()


@pytest.fixture
def github():
    """A local API that records what was presented and then fails the request.

    A lookup gets a 404. A mint gets the connection closed, so the error comes
    from inside the HTTP client.
    """
    presented: list[str] = []

    class Refuse(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            presented.append(self.headers["Authorization"].removeprefix("Bearer "))
            self.send_response(404)
            self.end_headers()
            self.wfile.write(json.dumps({"message": "Not Found"}).encode())

        def do_POST(self):
            presented.append(self.headers["Authorization"].removeprefix("Bearer "))
            self.close_connection = True

    server = ThreadingHTTPServer(("127.0.0.1", 0), Refuse)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"127.0.0.1:{server.server_port}", presented
    server.shutdown()
    server.server_close()


def _run(tmp_path, key: bytes, host: str, *args: str, **extra: str):
    key_file = tmp_path / "app.pem"
    key_file.write_bytes(key)
    env = {
        **os.environ,
        APP_ID_ENV_VAR: "1",
        INSTALLATION_ID_ENV_VAR: "2",
        KEY_FILE_ENV_VAR: str(key_file),
        API_URL_ENV_VAR: f"http://{host}",
        # Unwrapped, so a leaked value cannot hide across a line break.
        "COLUMNS": "1000",
        **extra,
    }
    return subprocess.run(
        [sys.executable, "-m", "witan_code.github_app", *args],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_clean(result, pem: str, *secrets: str) -> None:
    assert result.returncode == EXIT_ERROR
    assert result.stdout == ""
    assert "witan.code.github_app.failed" in result.stderr
    output = result.stdout + result.stderr
    for secret in (TOKEN, *pem.strip().splitlines()[1:-1], *secrets):
        assert secret[:_PREFIX] not in output


def test_a_failed_visibility_lookup_does_not_print_the_token(tmp_path, pem, github):
    host, presented = github
    result = _run(
        tmp_path,
        pem.encode(),
        host,
        "--visibility",
        f"https://{host}/o/n",
        **{GH_TOKEN_ENV_VAR: TOKEN},
    )
    assert presented == [TOKEN]
    _assert_clean(result, pem)
    assert "HTTP 404" in result.stderr


def test_a_token_that_is_not_a_legal_header_is_not_printed(tmp_path, pem, github):
    host, _ = github
    result = _run(
        tmp_path,
        pem.encode(),
        host,
        "--visibility",
        f"https://{host}/o/n",
        **{GH_TOKEN_ENV_VAR: f"{TOKEN}\rx"},
    )
    _assert_clean(result, pem)
    assert "LocalProtocolError" in result.stderr


def test_a_failed_mint_does_not_print_the_jwt(tmp_path, pem, github):
    host, presented = github
    result = _run(tmp_path, pem.encode(), host)
    _assert_clean(result, pem, presented[0])
    assert "Could not reach" in result.stderr


def test_a_corrupt_key_is_not_printed(tmp_path, pem, github):
    host, _ = github
    result = _run(tmp_path, pem[: len(pem) // 2].encode(), host)
    _assert_clean(result, pem)
    assert "usable RSA PEM" in result.stderr


def test_a_key_file_that_is_not_utf8_is_not_printed(tmp_path, pem, github):
    host, _ = github
    result = _run(tmp_path, pem.encode() + b"\xff", host)
    _assert_clean(result, pem)
    assert "Cannot read" in result.stderr


@pytest.mark.parametrize(
    ("args", "api_url"),
    [
        ((), "http://["),
        (("--visibility", "https://github.com/o/n"), "http://["),
        ((), "http://127.0.0.1:port"),
    ],
)
def test_a_malformed_api_url_is_logged_not_raised(tmp_path, pem, github, args, api_url):
    host, _ = github
    result = _run(
        tmp_path,
        pem.encode(),
        host,
        *args,
        **{API_URL_ENV_VAR: api_url, GH_TOKEN_ENV_VAR: TOKEN},
    )
    _assert_clean(result, pem)
    assert "Traceback" not in result.stderr


def test_a_key_given_as_the_installation_id_is_not_printed(tmp_path, pem, github):
    host, _ = github
    result = _run(tmp_path, pem.encode(), host, **{INSTALLATION_ID_ENV_VAR: pem})
    _assert_clean(result, pem)
    assert INSTALLATION_ID_ENV_VAR in result.stderr


@pytest.mark.parametrize(
    "args", [("--check",), (), ("--visibility", "https://github.com/o/n")]
)
def test_userinfo_in_the_api_url_is_refused_unquoted(tmp_path, pem, github, args):
    host, presented = github
    api_url = f"http://bob:s3cretpassword@{host}"
    result = _run(
        tmp_path,
        pem.encode(),
        host,
        *args,
        **{API_URL_ENV_VAR: api_url, GH_TOKEN_ENV_VAR: TOKEN},
    )
    basic = base64.b64encode(b"bob:s3cretpassword").decode()
    _assert_clean(result, pem, "s3cretpassword", basic)
    assert "userinfo" in result.stderr
    assert presented == []


def test_key_text_where_the_path_belongs_is_not_printed(tmp_path, pem, github):
    host, _ = github
    result = _run(tmp_path, b"", host, **{KEY_FILE_ENV_VAR: pem})
    _assert_clean(result, pem)
    assert KEY_FILE_ENV_VAR in result.stderr


_INDEX_SCRIPT = Path(__file__).parents[4] / "docker" / "witan-ci-index.sh"


def _index(tmp_path, uri: str, mint: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python"
    python.write_text(
        "#!/bin/sh\n"
        'case "${3:-}" in\n'
        "    --check) exit 0 ;;\n"
        f'    --visibility) exec "{sys.executable}" "$@" ;;\n'
        f"    *) {mint} ;;\n"
        "esac\n"
    )
    python.chmod(0o755)
    return subprocess.run(
        ["sh", str(_INDEX_SCRIPT)],
        env={
            **os.environ,
            "HOME": str(tmp_path),
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "WITAN_CODE_CI_REPOS": uri,
            "WITAN_CODE_CI_ALLOW_LOCAL_STORE": "1",
            "WITAN_CODE_CI_WORKDIR": str(tmp_path / "work" / "index"),
            INSTALLATION_ID_ENV_VAR: "2",
        },
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "uri",
    [
        f"https://x:{TOKEN}@github.com/o/n",
        f"https://github.com/{TOKEN}/o/n",
        f"https://github.com/o/n?token={TOKEN}",
        f"https://github.com/{TOKEN}/n",
        f"https://github.com/o/{TOKEN}",
        f"https://github.com/o/github_pat_{TOKEN}",
        f"https://github.com/{'0123456789' * 4}/n",
        f"https://x:{TOKEN}%40github.com/o/n",
    ],
)
@pytest.mark.parametrize("mint", ["echo ghs_minted", "exit 1"])
def test_the_indexer_does_not_print_a_repo_uri_with_a_credential(tmp_path, uri, mint):
    """The script names a refused repo itself, whatever this module printed."""
    result = _index(tmp_path, uri, mint)
    assert result.returncode == 1
    assert "failed 1 — #1(URI not shown)" in result.stdout
    printed = result.stdout + result.stderr
    assert TOKEN[:_PREFIX] not in printed
    assert "0123456789" * 2 not in printed


def test_the_indexer_names_an_ordinary_repo(tmp_path):
    result = _index(tmp_path, "https://github.com/o/n", "exit 1")
    assert "failed 1 — https://github.com/o/n" in result.stdout
