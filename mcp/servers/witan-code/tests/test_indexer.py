"""End-to-end tests for the tree-sitter indexer and omnigraph store queries."""

from pathlib import Path

import pytest

from .conftest import requires_stack


@requires_stack
def test_index_extracts_symbols_and_edges(sample_repo):
    from witan_code import config as cfg_mod
    from witan_code import indexer
    from witan_code import repo as repo_mod
    from witan_code import store as store_mod
    from witan_code.graph import OmnigraphClient

    cfg = cfg_mod.load()
    stats = indexer.index_path(sample_repo, config=cfg)
    assert stats.indexed >= 1
    assert stats.symbols >= 3
    assert stats.errors == 0

    slug = repo_mod.detect()
    store = store_mod.store_for_repo(slug, cfg)
    # The destination the summary reports comes off the run itself, so this is
    # what stops that line drifting from where the rows actually landed.
    assert stats.store == str(store)
    client = OmnigraphClient(str(store), cfg.queries_dir)

    runs = client.read("code_read.gq", "find_by_name", {"name": "run"})
    assert any(r["qualified_name"] == "Service.run" for r in runs)

    helpers = client.read("code_read.gq", "find_by_name", {"name": "helper"})
    assert helpers
    # heuristic Calls edge traversal: Service.run calls helper
    callers = client.read("code_read.gq", "callers", {"id": helpers[0]["slug"]})
    assert "Service.run" in {c["qualified_name"] for c in callers}

    hits = client.read("code_read.gq", "search_symbols", {"query": "helper"})
    assert any(h["name"] == "helper" for h in hits)


@requires_stack
def test_incremental_reindex_skips_unchanged(sample_repo):
    from witan_code import config as cfg_mod
    from witan_code import indexer

    cfg = cfg_mod.load()
    first = indexer.index_path(sample_repo, config=cfg)
    assert first.indexed >= 1

    second = indexer.index_path(sample_repo, config=cfg)
    assert second.indexed == 0
    assert second.skipped >= 1


# ── Which stored row lets a file skip its parse ──────────────────────────────

SHA = "a" * 64


def test_a_row_under_the_current_index_version_skips_either_way():
    from witan_code.indexer import INDEX_VERSION, _StoredFile, _unchanged

    stored = _StoredFile(SHA, INDEX_VERSION)
    assert _unchanged(stored, SHA, check_version=True)
    assert _unchanged(stored, SHA, check_version=False)


def test_an_older_index_version_reparses_only_when_the_version_is_checked():
    from witan_code.indexer import INDEX_VERSION, _StoredFile, _unchanged

    stored = _StoredFile(SHA, INDEX_VERSION - 1)
    assert not _unchanged(stored, SHA, check_version=True)
    assert _unchanged(stored, SHA, check_version=False)


def test_a_row_from_before_the_version_was_recorded_is_version_1():
    from witan_code.indexer import _StoredFile, _unchanged

    assert not _unchanged(_StoredFile(SHA, None), SHA, check_version=True)
    assert _unchanged(_StoredFile(SHA, None), SHA, check_version=False)


def test_changed_content_pending_and_missing_rows_always_reparse():
    from witan_code.indexer import (
        _PENDING_CONTENT_HASH,
        INDEX_VERSION,
        _StoredFile,
        _unchanged,
    )

    for check_version in (True, False):
        for stored in (
            _StoredFile("b" * 64, INDEX_VERSION),
            _StoredFile(_PENDING_CONTENT_HASH, INDEX_VERSION),
            _StoredFile(None, None),
            None,
        ):
            assert not _unchanged(stored, SHA, check_version=check_version)


def test_only_a_remote_branch_view_skips_the_version_check():
    from witan_code.indexer import _checks_index_version

    assert _checks_index_version(None, is_remote=True)
    assert _checks_index_version(None, is_remote=False)
    assert _checks_index_version("feature/x", is_remote=False)
    assert not _checks_index_version("feature/x", is_remote=True)


# ── A failing bridge write must be reported, not swallowed ──────────────────
#
# It was swallowed, and that cost 15 hours of silently-frozen cross-repo
# bindings on production: every CI cycle logged a warning nothing read,
# reported `bindings=0 errors=0`, and exited 0. Sentry never saw it because its
# LoggingIntegration fires at ERROR and the site logged at WARNING — which by
# that integration's own contract declares a failure "expected and already
# handled".


def _failing_bridge(monkeypatch):
    """Make the bridge write raise the way the production barrier did."""
    from witan_code import bridge as bridge_module

    def _raise(*args, **kwargs):
        raise RuntimeError(
            "omnigraph branch failed after 6 attempts — a recovery barrier on "
            "the branch kept blocking the read"
        )

    monkeypatch.setattr(bridge_module, "write_bindings", _raise)


@requires_stack
def test_a_failing_bridge_write_is_counted_and_flagged(sample_repo, monkeypatch):
    """`bindings=0` alone cannot distinguish "nothing to write" from "the write
    threw", so the failure has to show up as both an error count and a flag."""
    from witan_code import config as cfg_mod
    from witan_code import indexer

    _failing_bridge(monkeypatch)

    stats = indexer.index_path(sample_repo, config=cfg_mod.load())

    assert stats.bridge_failed is True
    assert stats.errors >= 1
    # Still not fatal: the per-repo half succeeded and is worth keeping.
    assert stats.indexed >= 1
    assert stats.symbols >= 1


@requires_stack
def test_a_failing_bridge_write_logs_at_error_so_sentry_sees_it(
    sample_repo, monkeypatch
):
    """THE level is the mechanism.

    `configure_sentry` installs `LoggingIntegration(event_level=ERROR)` so a
    site like this needs no `capture_exception` call. That makes the level the
    difference between a Sentry issue and a breadcrumb, which is why this
    asserts it explicitly rather than trusting the call site to stay right.
    """
    import structlog

    from witan_code import config as cfg_mod
    from witan_code import indexer

    _failing_bridge(monkeypatch)

    with structlog.testing.capture_logs() as entries:
        indexer.index_path(sample_repo, config=cfg_mod.load())

    bridge = [e for e in entries if e.get("event") == "witan.code.index.bridge_failed"]
    assert bridge, "the bridge failure was not logged at all"
    assert bridge[0]["log_level"] == "error", (
        f"logged at {bridge[0]['log_level']!r}; Sentry's event_level is ERROR, "
        "so anything below it is a breadcrumb and raises no issue"
    )


def test_the_summary_line_says_when_the_bridge_failed():
    """The one line anybody reads has to carry it."""
    from witan_code import cli, indexer

    printed: list[str] = []
    ok = indexer.IndexStats(scanned=1, indexed=1, bindings=0)
    failed = indexer.IndexStats(scanned=1, indexed=1, bindings=0, bridge_failed=True)

    import builtins

    original = builtins.print
    builtins.print = lambda *a, **k: printed.append(" ".join(str(x) for x in a))
    try:
        cli._print_summary("index", Path("."), ok)
        cli._print_summary("index", Path("."), failed)
    finally:
        builtins.print = original

    assert "bridge=FAILED" not in printed[0], "a clean run must not cry wolf"
    assert "bridge=FAILED" in printed[1]


# ── Calls through a generated client instance ────────────────────────────────

_CLIENTS_TS = """\
import { ProgramEnrollmentsApi } from "@mitodl/mitxonline-api-axios/v3"

export const programEnrollmentsApi = new ProgramEnrollmentsApi(undefined, "")
"""

_HOOK_TS = """\
import { programEnrollmentsApi as enrollments } from "./clients"

export function listProgramEnrollments() {
  return enrollments.v3ProgramEnrollmentsList()
}

export function notAClient(other) {
  return other.v3ProgramEnrollmentsList()
}
"""


@requires_stack
def test_a_reindexed_hook_resolves_its_client_through_an_unparsed_sibling(
    tmp_path, monkeypatch
):
    """Only the hook is parsed on the second run: the instance it calls is
    found in `clients.ts` on disk, through the hook's relative import."""
    from witan_code import config as cfg_mod
    from witan_code import indexer
    from witan_code.graph import OmnigraphClient

    from .conftest import git_checkout

    repo = "https://github.com/test/frontend"
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_mod.load()
    base = git_checkout(
        tmp_path / "frontend",
        files={"src/clients.ts": _CLIENTS_TS, "src/hook.ts": "export {}\n"},
    )
    indexer.index_path(base, repo_override=repo, config=cfg)

    (base / "src" / "hook.ts").write_text(_HOOK_TS)
    stats = indexer.index_path(base / "src" / "hook.ts", repo_override=repo, config=cfg)
    assert stats.indexed == 1

    bridge = OmnigraphClient(
        str(cfg_mod.bridge_store_path(cfg.code_dir)), cfg.queries_dir
    )
    rows = bridge.read(
        "bridge.gq", "bindings_in_file", {"repo": repo, "file": "src/hook.ts"}
    )
    assert [(r["key"], r["key_norm"], r["line"], r["symbol_id"]) for r in rows] == [
        (
            "enrollments.v3ProgramEnrollmentsList",
            "op:@mitodl/mitxonline-api-axios:v3programenrollmentslist",
            4,
            f"{repo}#src/hook.ts::listProgramEnrollments",
        )
    ]


_CLIENTS_A_TS = """\
import { ProgramEnrollmentsApi } from "@mitodl/a-api-axios"

export const programEnrollmentsApi = new ProgramEnrollmentsApi(undefined, "")
"""


def _hook_keys(cfg, repo: str) -> list[str]:
    from witan_code import config as cfg_mod
    from witan_code.graph import OmnigraphClient

    bridge = OmnigraphClient(
        str(cfg_mod.bridge_store_path(cfg.code_dir)), cfg.queries_dir
    )
    rows = bridge.read(
        "bridge.gq", "bindings_in_file", {"repo": repo, "file": "src/hook.ts"}
    )
    return sorted(r["key_norm"] for r in rows)


# The hook also fetches a path literal, a row its rebuild must keep.
_REBOUND_HOOK_TS = _HOOK_TS + 'export const me = () => fetch("/api/v0/users/me/")\n'


def _indexed_client_and_hook(tmp_path, monkeypatch, client="src/clients.ts"):
    from witan_code import config as cfg_mod
    from witan_code import indexer

    from .conftest import git_checkout

    repo = "https://github.com/test/frontend"
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_mod.load()
    base = git_checkout(
        tmp_path / "frontend",
        files={client: _CLIENTS_A_TS, "src/hook.ts": _REBOUND_HOOK_TS},
    )
    indexer.index_path(base, repo_override=repo, config=cfg)
    assert _hook_keys(cfg, repo) == [
        "/api/v0/users/me",
        "op:@mitodl/a-api-axios:v3programenrollmentslist",
    ]
    return base, repo, cfg


# The scheduled index of the whole repo, and the edit hook's of one file.
_REINDEX_TARGETS = pytest.mark.parametrize("target", [".", "src/clients.ts"])


@requires_stack
@_REINDEX_TARGETS
def test_an_unchanged_hook_follows_its_client_to_another_package(
    tmp_path, monkeypatch, target
):
    """Only `clients.ts` changes: the hook is skipped as unchanged, so its
    operation rows are rebuilt by the import relink, not by its own parse."""
    from witan_code import indexer

    base, repo, cfg = _indexed_client_and_hook(tmp_path, monkeypatch)
    (base / "src" / "clients.ts").write_text(
        _CLIENTS_A_TS.replace("@mitodl/a-api-axios", "@mitodl/b-api-axios")
    )
    stats = indexer.index_path(base / target, repo_override=repo, config=cfg)
    assert stats.indexed == 1

    assert _hook_keys(cfg, repo) == [
        "/api/v0/users/me",
        "op:@mitodl/b-api-axios:v3programenrollmentslist",
    ]


@requires_stack
@pytest.mark.parametrize(
    ("client", "target"),
    [
        ("src/clients.ts", "."),
        ("src/clients.ts", "src/clients.ts"),
        ("src/clients/index.ts", "."),
        ("src/clients/index.ts", "src/clients/index.ts"),
    ],
)
def test_an_unchanged_hook_loses_its_operations_with_its_client_module(
    tmp_path, monkeypatch, client, target
):
    from witan_code import indexer

    base, repo, cfg = _indexed_client_and_hook(tmp_path, monkeypatch, client)
    (base / client).unlink()
    stats = indexer.index_path(base / target, repo_override=repo, config=cfg)
    assert stats.purged == 1

    assert _hook_keys(cfg, repo) == ["/api/v0/users/me"]
