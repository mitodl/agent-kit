"""Shared fixtures for witan tests.

Integration tests spin up a throwaway omnigraph graph per test and point the
FastMCP server's client at it, so the real query/mutation files and the real
omnigraph binary are exercised end-to-end. Tests are skipped when the binary
is not on PATH.
"""

import asyncio
import inspect
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from testsupport.omnigraph_server import (
    omnigraph_server_bin,  # noqa: F401 (a fixture)
    serve,
)

ROOT = Path(__file__).resolve().parent.parent
SCHEMA = ROOT / "schema" / "schema.pg"

omnigraph_available = shutil.which("omnigraph") is not None
requires_omnigraph = pytest.mark.skipif(
    not omnigraph_available, reason="omnigraph binary not on PATH"
)


def edge_rows(client, edge, src, dst) -> list[dict]:
    """Rows of one edge type between one pair, counted from `omnigraph export`.

    For asserting multiplicity: a traversal with set semantics reads one row
    whether the store holds one edge or several, so it cannot prove a re-link
    upserted rather than appended.
    """
    import json
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "export.jsonl"
        client.export_to(out, label="test export")
        rows = [json.loads(line) for line in out.read_text().splitlines() if line]
    return [
        r
        for r in rows
        if r.get("edge") == edge and r.get("from") == src and r.get("to") == dst
    ]


def topic_of(server, topic: str) -> dict | None:
    """A Topic and every memory tagged to it, through ``recall(topic=...)``.

    ``None`` when no such Topic exists. ``hops=0`` and ``include_superseded``
    turn off expansion and pruning, so the memories are exactly the tagged ones.
    """
    out = server.recall(topic=topic, hops=0, include_superseded=True, limit=1000)
    if out["topic"] is None:
        return None
    return {"topic": out["topic"], "memories": out["memories"]}


def _unwrap(tool):
    """Return the underlying function for a FastMCP-decorated tool."""
    return getattr(tool, "fn", tool)


class _NoElicitCtx:
    """A stand-in Context whose ``elicit`` always errors — simulates a client
    without elicitation support, so async tools fall back to their default
    (non-interactive) behavior. Tests that exercise elicitation pass their own
    fake ctx via ``ctx=...`` instead."""

    async def elicit(self, *args, **kwargs):
        raise RuntimeError("elicitation unsupported in tests")


class _Tools:
    """Attribute proxy that returns unwrapped, directly-callable tools.

    Async tools (those taking a ``ctx: Context``) are run to completion via
    ``asyncio.run`` with a no-elicit ctx injected, so the 50+ existing sync call
    sites keep working unchanged and get today's non-interactive behavior."""

    def __init__(self, module):
        self._module = module

    def __getattr__(self, name):
        fn = _unwrap(getattr(self._module, name))
        if inspect.iscoroutinefunction(fn):

            def runner(*args, **kwargs):
                kwargs.setdefault("ctx", _NoElicitCtx())
                return asyncio.run(fn(*args, **kwargs))

            return runner
        return fn


@pytest.fixture(autouse=True)
def no_real_remote(tmp_path_factory, monkeypatch):
    """Keep the developer's own ``[targets.*]`` out of the test run.

    Config resolution reads the REAL ``~/.config/witan/config.toml``, so on a
    machine whose current checkout matches a deployed target it answers with
    that deployment — and any test that reaches routing then behaves
    differently depending on who ran it, or talks to production outright.

    Not hypothetical: ``witan serve`` dispatches to the deployment when a
    remote target matches, so with a developer's production target in scope
    ``test_serve_defaults_to_stdio`` built a real proxying server and
    ``serve()`` blocked forever on a genuine stdio listener. Autouse, for the
    same reason ``no_background_optimize`` exists: the unit suite must not
    depend on — or touch — a real deployment.

    ★ Isolates the config SOURCE rather than stubbing ``load_remote_config``.
    Stubbing it is the obvious move and it is wrong: a dozen tests in
    test_config.py exist to check what that function returns, and a stub makes
    every one of them assert against the stub. Pointing ``WITAN_CONFIG`` at a
    path that does not exist leaves the real resolution running — it simply
    finds no targets. Tests that need targets set ``WITAN_CONFIG`` themselves,
    and the later ``setenv`` wins.

    The two environment overrides are cleared for the same reason: they bypass
    the file entirely, so leaving them set would reintroduce exactly the leak
    the temp path closes.
    """
    absent = tmp_path_factory.mktemp("witan-config") / "config.toml"
    monkeypatch.setenv("WITAN_CONFIG", str(absent))
    monkeypatch.delenv("WITAN_REMOTE_URL", raising=False)
    monkeypatch.delenv("WITAN_TARGET", raising=False)


@pytest.fixture(autouse=True)
def no_real_merge_watermarks(tmp_path_factory, monkeypatch):
    """Keep merge watermarks out of the developer's real ``~/.config/witan``.

    ``witan migrate merge`` records a per-pair watermark, and the default path
    is a REAL user file next to the token cache. Any test that drives the merge
    CLI without overriding ``WITAN_MERGE_WATERMARKS`` therefore writes to the
    developer's own state.

    Not hypothetical, and not caught by the suite: on 2026-08-24 the file had
    ten entries keyed by ``/tmp/pytest-of-*/…/personal.omni`` from a single
    afternoon's runs — accumulating one per run, since each pytest tmp path is
    unique so nothing ever replaced anything. It surfaced only because the file
    was opened by hand before a real merge.

    Autouse for the same reason as ``no_real_remote`` above: the leak is a
    property of forgetting an override, so the guard has to be the default
    rather than something each test opts into. Tests that assert on watermark
    contents set the variable themselves, and the later ``setenv`` wins.
    """
    marks = tmp_path_factory.mktemp("witan-watermarks") / "merge-watermarks.json"
    monkeypatch.setenv("WITAN_MERGE_WATERMARKS", str(marks))


@pytest.fixture(autouse=True)
def no_real_github(monkeypatch):
    """Keep linked-PR lookups (``witan.live_pr``) from running the real ``gh``.

    The CLI's ``task show`` and ``project status`` and the context hook look up
    any GitHub URL a record carries, and fixtures use ``github.com`` URLs
    freely. Unguarded, a test would call GitHub as whoever runs it. Tests of
    the lookups turn them back on and put a stub ``gh`` first on ``PATH``.
    """
    monkeypatch.setenv("WITAN_LIVE_PR", "0")


@pytest.fixture
def outside_a_checkout(tmp_path, monkeypatch):
    """Run outside any git checkout, so a claim carries no CodeBranch steps.

    `task_claim` folds the caller's CodeBranch upsert into its own commit, and
    under local stdio it reads the branch from the working directory. Run from
    a developer's checkout, every claim would be a three-step batch; run from
    CI's detached HEAD, a single statement. Branch tracking is covered by
    test_codebranch.py and test_write_batching.py.
    """
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def tmp_state_dir(tmp_path, monkeypatch):
    """Redirect the system temp dir, which is where witan parks process state.

    ``workflow_session_start`` parks a session handle there and ``maintenance``
    keeps its optimize throttle stamp there, so without this a session-starting
    test litters the developer's real ``$TMPDIR`` with handle files. Note the
    redirect has to happen here rather than by patching a name on
    ``witan.server``: the readers resolve the path through
    ``session_state.session_state_path`` directly.
    """
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", None)
    return tmp_path


@pytest.fixture
def no_background_optimize(monkeypatch):
    """Stop ``session_checkpoint`` from touching the developer's real store.

    The Stop hook ends with ``spawn_background_optimize(cfg.graph_uri)``, and
    ``cfg_module.load()`` reads the *real* config — the ``server`` fixture
    isolates ``srv.client``, not the graph URI. Redirecting ``TMPDIR`` also hides
    the throttle stamp, so an optimize looks due on every run and would fork a
    detached ``witan optimize`` against ``~/.local/share/witan/graph.omni``.
    ``0`` disables auto-optimize; ``test_maintenance.py`` sets its own value.
    """
    monkeypatch.setenv("WITAN_OPTIMIZE_INTERVAL", "0")


@pytest.fixture
def server(tmp_path, monkeypatch, tmp_state_dir, no_background_optimize):
    if not omnigraph_available:
        pytest.skip("omnigraph binary not on PATH")

    store = tmp_path / "graph.omni"
    subprocess.run(
        ["omnigraph", "init", "--schema", str(SCHEMA), str(store)],
        check=True,
        capture_output=True,
        text=True,
    )

    monkeypatch.setenv("WITAN_REPO", "https://github.com/test/repo")
    monkeypatch.setenv("WITAN_AUTHOR", "pytest")
    # Isolate from the real agent session: memory_store auto-wires a
    # SessionProduced edge when the agent session id (CLAUDE_SESSION_ID, else
    # PI_SESSION_ID, else CODEX_SESSION_ID) resolves to a live session.
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    monkeypatch.delenv("PI_SESSION_ID", raising=False)
    monkeypatch.delenv("CODEX_SESSION_ID", raising=False)
    # `repo.current_branch` reads this before the working directory, so under
    # an agent session every CodeBranch a test writes would name the agent's
    # own checkout instead of the repo the test `chdir`s into.
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)

    from witan import config as cfg_mod
    from witan import graph as graph_mod
    from witan import server as srv

    client = graph_mod.OmnigraphClient(str(store), cfg_mod.load().queries_dir)
    monkeypatch.setattr(srv, "client", client)
    return _Tools(srv)


@pytest.fixture
def logged(server, monkeypatch):
    """The fields of each ``info`` line the server logs, by event name."""
    events: dict[str, list[dict]] = {}

    class Recorder:
        def info(self, event, **fields):
            events.setdefault(event, []).append(fields)

        def __getattr__(self, _name):
            return lambda *_args, **_fields: None

    monkeypatch.setattr(server._module, "logger", Recorder())
    # The bulk-read window counts across tests otherwise, and one actor makes
    # every call in the suite.
    monkeypatch.setattr(server._module, "_recent_reads", {})
    return events


# ── a real omnigraph-server ───────────────────────────────────────────
SERVED_GRAPH = "council"
SERVED_REPO = "https://github.com/test/repo"


@pytest.fixture
def served(
    tmp_path,
    monkeypatch,
    tmp_state_dir,
    no_background_optimize,
    omnigraph_server_bin,  # noqa: F811
):
    """witan's tools pointed at a fresh one-graph omnigraph-server, once per
    configured server (see ``testsupport.omnigraph_server.SERVER_BINS``)."""
    with serve(tmp_path, SCHEMA, SERVED_GRAPH, omnigraph_server_bin) as url:
        yield _served_tools(monkeypatch, url), url


def _served_tools(monkeypatch, url: str) -> "_Tools":
    monkeypatch.setenv("WITAN_REPO", SERVED_REPO)
    monkeypatch.setenv("WITAN_AUTHOR", "pytest")
    for var in ("CLAUDE_SESSION_ID", "PI_SESSION_ID", "CODEX_SESSION_ID"):
        monkeypatch.delenv(var, raising=False)

    from witan import config as cfg_mod
    from witan import graph as graph_mod
    from witan import server as srv

    client = graph_mod.OmnigraphClient(
        url, cfg_mod.load().queries_dir, graph_id=SERVED_GRAPH
    )
    assert client._groups_writes()
    monkeypatch.setattr(srv, "client", client)
    return _Tools(srv)


def _reset_launcher_state() -> None:
    from witan.cli.output import set_output_format
    from witan.cli.selected_target import set_selected_target

    set_output_format("txt")
    set_selected_target(None)
    try:
        from witan_code.output import set_output_format as set_code_output_format
    except ImportError:
        return
    set_code_output_format("txt")


@pytest.fixture
def launcher_state():
    """Reset the module-level state `main()`'s launcher sets for the process.

    The output format and the selected target are process-wide, so a test that
    drives the launcher leaks them into every later test. One test leaking a
    target once took out nine elsewhere. Request this fixture (or mark a module
    with it) rather than resetting a subset of that state locally.

    The launcher also exports ``--target`` as ``WITAN_TARGET``, so that is put
    back as it was too.
    """
    prior_target = os.environ.get("WITAN_TARGET")
    _reset_launcher_state()
    yield
    _reset_launcher_state()
    if prior_target is None:
        os.environ.pop("WITAN_TARGET", None)
    else:
        os.environ["WITAN_TARGET"] = prior_target
