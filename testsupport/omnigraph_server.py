"""A real, throwaway one-graph ``omnigraph-server`` for a served test.

``omnigraph-server`` ships in the omnigraph release tarball but ``witan
setup`` installs only the CLI; ``bin/install_omnigraph_server.py`` fetches it.
Set ``OMNIGRAPH_SERVER_BIN``, or put it on PATH; otherwise a test marked
:data:`requires_omnigraph_server` skips, unless ``WITAN_REQUIRE_OMNIGRAPH`` is
set, as it is in CI.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

SERVER_BIN = os.environ.get("OMNIGRAPH_SERVER_BIN") or shutil.which("omnigraph-server")
#: A server on the other contract in ``SUPPORTED_HTTP_API_CONTRACTS`` (0.13.0
#: while the pin is 0.14), with its own ``omnigraph`` CLI beside it.
#: ``bin/install_omnigraph_server.py --release previous`` fetches both. When
#: set, every test taking :func:`omnigraph_server_bin` runs against both
#: servers, which is what shows the client negotiates the contract.
PREVIOUS_SERVER_BIN = os.environ.get("OMNIGRAPH_PREVIOUS_SERVER_BIN")
SERVER_BINS = [path for path in (SERVER_BIN, PREVIOUS_SERVER_BIN) if path]
_REQUIRED = os.environ.get("WITAN_REQUIRE_OMNIGRAPH", "") not in ("", "0", "false")
requires_omnigraph_server = pytest.mark.skipif(
    SERVER_BIN is None and not _REQUIRED,
    reason="omnigraph-server not found (set OMNIGRAPH_SERVER_BIN)",
)
STARTUP_TIMEOUT_SECONDS = 20


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _cli(server_bin: str) -> str:
    sibling = Path(server_bin).with_name("omnigraph")
    return str(sibling) if sibling.exists() else "omnigraph"


def _server_id(server_bin: str | None) -> str:
    """The test id for ``server_bin``: its sibling CLI's version line."""
    if server_bin is None:
        return "no-server"
    version = subprocess.run(
        [_cli(server_bin), "version"], capture_output=True, text=True, check=False
    ).stdout.split()
    return "-".join(version[:2]) or server_bin


def writes_format(server_bin: str | None) -> int:
    """The storage format :func:`serve` creates its graph at for ``server_bin``.

    Its sibling ``omnigraph`` applies the cluster, so this is that CLI's
    ``internal-schema`` (``internal-schema 18 (serves v14 to v18)`` on 0.17.1).
    """
    out = subprocess.run(
        [_cli(server_bin or SERVER_BIN), "version"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    line = next(ln for ln in out.splitlines() if ln.startswith("internal-schema"))
    return int(line.split()[1])


@pytest.fixture(params=SERVER_BINS or [None], ids=_server_id)
def omnigraph_server_bin(request) -> str | None:
    """Each configured ``omnigraph-server``, for :func:`serve`'s ``server_bin``."""
    return request.param


@contextmanager
def serve(
    workdir: Path,
    schema: Path,
    graph_id: str,
    server_bin: str | None = None,
    *,
    more_graphs: dict[str, Path] | None = None,
) -> Iterator[str]:
    """Apply a cluster under ``workdir`` and serve it unauthenticated.

    :param workdir: an empty directory for the cluster and the server log.
    :param schema: the ``.pg`` schema the graph is applied with.
    :param graph_id: the id the graph is served under.
    :param server_bin: the ``omnigraph-server`` to run, :data:`SERVER_BIN`
        when not given. Its sibling ``omnigraph`` applies the cluster.
    :param more_graphs: further graphs to serve beside it, by id, each with
        its schema (e.g. a repo's code graph and the bridge graph together).
    :returns: the server's base URL, once ``/readyz`` answers 200. ``/healthz``
        answers while the graph is still loading, and a graph-scoped request in
        that window gets 503 ``graph_unavailable``, which a test's own raw
        request does not retry.
    :rtype: str
    """
    cluster = workdir / "cluster"
    cluster.mkdir()
    graphs = {}
    for gid, pg in {graph_id: schema, **(more_graphs or {})}.items():
        shutil.copy(pg, cluster / f"{gid}.pg")
        graphs[gid] = {"schema": f"{gid}.pg"}
    # JSON is YAML.
    (cluster / "cluster.yaml").write_text(json.dumps({"version": 1, "graphs": graphs}))
    # 0.14 takes the root as `--target` (`--config` is the source only), and
    # its force-unlock takes no `--config`. Before 0.14 the root is the config
    # directory itself.
    from witan_core.omnigraph import cli_speaks_targets

    server_bin = server_bin or SERVER_BIN
    assert server_bin is not None, "no omnigraph-server (set OMNIGRAPH_SERVER_BIN)"
    cli = _cli(server_bin)
    root = ["--target", str(cluster.absolute())] if cli_speaks_targets(cli) else []
    unlock_scope = root or ["--config", str(cluster)]
    applied = subprocess.run(
        [cli, "cluster", "apply", "--config", str(cluster), *root],
        check=True,
        capture_output=True,
        text=True,
    )
    # Before 0.16 a direct apply leaves its admission lock behind for the
    # operator to release, and the server refuses to boot while it is held.
    # 0.16 releases it once a converged apply's writes settle (upstream #1360)
    # and still prints the id, so the lock file is what says it is held.
    if (cluster / "__cluster" / "lock.json").exists():
        lock = next(
            line.split()[2].rstrip(";")
            for line in applied.stderr.splitlines() + applied.stdout.splitlines()
            if line.startswith("Admission lock:")
        )
        subprocess.run(
            [cli, "cluster", "force-unlock", *unlock_scope, lock],
            check=True,
            capture_output=True,
        )
    port = _free_port()
    log_path = workdir / "server.log"
    with log_path.open("w") as log:
        proc = subprocess.Popen(
            [
                server_bin,
                "--cluster",
                str(cluster),
                "--unauthenticated",
                "--bind",
                f"127.0.0.1:{port}",
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        try:
            url = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
            while True:
                try:
                    urllib.request.urlopen(f"{url}/readyz", timeout=1).close()
                    break
                except OSError:
                    assert proc.poll() is None, log_path.read_text()
                    assert time.monotonic() < deadline, (
                        "omnigraph-server never became ready"
                    )
                    time.sleep(0.1)
            yield url
        finally:
            proc.terminate()
            proc.wait(10)
