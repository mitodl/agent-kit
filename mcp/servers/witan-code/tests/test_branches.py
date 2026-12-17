"""Tests for branch-aware indexing: git branch → omnigraph branch mapping."""

import asyncio
import inspect
import subprocess

import pytest

from witan_code import repo as repo_module
from witan_core.omnigraph import OmnigraphConflict, OmnigraphError

from .conftest import SAMPLE, requires_stack, schema_without

REPO = "https://github.com/test/cg"
LEAKED_REPO = "https://github.com/test/leaked-git-context"


def _git(base, *args):
    subprocess.run(
        ["git", "-C", str(base), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _git_repo(path, branch="main"):
    path.mkdir(exist_ok=True)
    _git(path, "init", "-q", "-b", branch)
    _git(
        path,
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "--allow-empty",
        "-q",
        "-m",
        "init",
    )
    return path


# ── sanitize_branch ───────────────────────────────────────────────


def test_sanitize_branch_replaces_unsafe_chars():
    assert repo_module.sanitize_branch("feature/foo bar") == "feature_foo_bar"
    assert repo_module.sanitize_branch("release-1.2.3") == "release-1.2.3"


def test_sanitize_branch_empty_falls_back_to_detached():
    assert repo_module.sanitize_branch("///") == repo_module.DETACHED_BRANCH


# ── store_branch ──────────────────────────────────────────────────


def test_store_branch_default_branch_maps_to_main(tmp_path):
    base = _git_repo(tmp_path / "r")
    assert repo_module.store_branch(base) is None


def test_store_branch_feature_branch_maps_to_sanitized_name(tmp_path):
    base = _git_repo(tmp_path / "r")
    _git(base, "checkout", "-q", "-b", "feature/thing")
    assert repo_module.store_branch(base) == "feature_thing"


def test_nondefault_branch_named_main_maps_to_reserved_name(tmp_path):
    """A feature branch literally named 'main' in a master-default repo must
    not collide with omnigraph's reserved main branch."""
    base = _git_repo(tmp_path / "r", branch="master")
    _git(base, "update-ref", "refs/remotes/origin/master", "HEAD")
    _git(base, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")
    _git(base, "checkout", "-q", "-b", "main")
    assert repo_module.store_branch(base) == "_main"


def test_no_origin_both_defaults_is_collision_free(tmp_path):
    """Without origin HEAD and with both main and master present, main wins
    the default slot deterministically and master gets its own store branch."""
    base = _git_repo(tmp_path / "r", branch="master")
    _git(base, "branch", "main")
    assert repo_module.store_branch(base) == "master"
    _git(base, "checkout", "-q", "main")
    assert repo_module.store_branch(base) is None


def test_local_branches_protects_reserved_main_mapping(tmp_path):
    base = _git_repo(tmp_path / "r", branch="master")
    _git(base, "branch", "main")
    branches = repo_module.local_branches(base)
    assert "_main" in branches, "prune must see the store name for a git 'main' branch"


def test_branch_store_name_reserves_main():
    assert repo_module.branch_store_name("main") == "_main"
    assert repo_module.branch_store_name("feature/x") == "feature_x"


def test_store_branch_detached_head_maps_to_scratch(tmp_path):
    base = _git_repo(tmp_path / "r")
    _git(base, "checkout", "-q", "--detach")
    assert repo_module.store_branch(base) == repo_module.DETACHED_BRANCH


def test_store_branch_outside_git_is_none(tmp_path):
    assert repo_module.store_branch(tmp_path) is None


def test_local_branches_use_store_names(tmp_path):
    base = _git_repo(tmp_path / "r")
    _git(base, "branch", "feature/x")
    # "main" maps through branch_store_name like store_branch does, so prune
    # compares like with like; the store's own "main" is never pruned anyway.
    assert repo_module.local_branches(base) == {"_main", "feature_x"}


# ── Integration: branch indexes land on omnigraph branches ───────


@requires_stack
def test_feature_branch_indexes_to_own_branch(tmp_path, monkeypatch):
    from witan_code import config as cfg_module
    from witan_code import indexer
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_module.load()

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    indexer.index_path(base, config=cfg)

    _git(base, "checkout", "-q", "-b", "feature/new-api")
    (base / "extra.py").write_text("def branch_only_symbol():\n    return 2\n")
    stats = indexer.index_path(base, config=cfg)
    assert stats.indexed >= 1

    store = str(cfg_module.store_path(REPO, cfg.code_dir))
    main_client = OmnigraphClient(store, cfg.queries_dir)
    assert "feature_new-api" in main_client.list_branches()

    branch_client = OmnigraphClient(store, cfg.queries_dir, branch="feature_new-api")
    on_branch = branch_client.read(
        "code_read.gq", "find_by_name", {"name": "branch_only_symbol"}
    )
    assert on_branch, "branch view should contain the branch-only symbol"
    # The fork copied main, so main's symbols are visible on the branch too.
    assert branch_client.read("code_read.gq", "find_by_name", {"name": "helper"})

    on_main = main_client.read(
        "code_read.gq", "find_by_name", {"name": "branch_only_symbol"}
    )
    assert not on_main, "main view must not see in-flight branch symbols"


@requires_stack
def test_a_view_opened_by_two_callers_at_once_is_not_an_error(tmp_path, monkeypatch):
    """Two concurrent `code_store_open` calls for one view both list branches
    before either creates it, so the second create fails with "already exists"
    (Sentry WITAN-4). The view exists, which is what both callers asked for."""
    from witan_code import config as cfg_module
    from witan_code import indexer
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_module.load()
    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    indexer.index_path(base, config=cfg)
    store = str(cfg_module.store_path(REPO, cfg.code_dir))

    winner = OmnigraphClient(store, cfg.queries_dir, branch="feature_race")
    loser = OmnigraphClient(store, cfg.queries_dir, branch="feature_race")
    stale = loser.list_branches()
    winner.ensure_branch()

    real_list = loser.list_branches
    listings = []

    def list_branches():
        listings.append(None)
        return stale if len(listings) == 1 else real_list()

    monkeypatch.setattr(loser, "list_branches", list_branches)
    loser.ensure_branch()
    assert len(listings) == 2, "the loser should have tried to create, then re-listed"
    assert "feature_race" in real_list()


@requires_stack
@pytest.mark.parametrize(
    ("exc", "listed"),
    [
        (
            OmnigraphError("omnigraph mutate failed (exit 1):\npermission denied"),
            ["main"],
        ),
        # The message alone is not trusted: the branch has to actually be there.
        # This is the CLI's shape, which carries no code.
        (
            OmnigraphError(
                "omnigraph mutate failed (exit 1):\n"
                "branch 'feature_race' already exists"
            ),
            ["main"],
        ),
        # What a format-17 graph raises for the same race: omnigraph-server
        # 0.17.1 answers a duplicate create with HTTP 409 code `conflict`,
        # `classify_disposition` reads it as retryable, and `ensure_branch`'s
        # `surface_conflict=True` is what turns that into this rather than a
        # retry budget spent re-racing. It still re-lists before deciding.
        (
            OmnigraphConflict(
                "branch 'feature_race' already exists (HTTP 409, conflict)"
            ),
            ["main"],
        ),
        # A format-18 graph names it, and the code is not trusted alone either.
        (
            OmnigraphError(
                "omnigraph branch create failed:\n"
                "branch 'feature_race' already exists (HTTP 409, branch_exists)",
                code="branch_exists",
            ),
            ["main"],
        ),
        # A coded refusal is decided by its code, whatever its message says.
        (
            OmnigraphError(
                "omnigraph branch create failed:\nalready exists (HTTP 403, forbidden)",
                code="forbidden",
            ),
            ["main"],
        ),
    ],
)
def test_a_create_failure_that_is_not_the_race_still_raises(
    tmp_path, monkeypatch, exc, listed
):
    from witan_code import config as cfg_module
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    client = OmnigraphClient(
        str(tmp_path / "store"), cfg_module.load().queries_dir, branch="feature_race"
    )
    monkeypatch.setattr(client, "list_branches", lambda: listed)

    def fail(*_args, **_kwargs):
        raise exc

    monkeypatch.setattr(client, "statement", fail)
    with pytest.raises(RuntimeError) as excinfo:
        client.ensure_branch()
    assert excinfo.value is exc


@requires_stack
def test_a_conflicting_create_is_retried_a_bounded_number_of_spaced_times(
    tmp_path, monkeypatch
):
    """The transient half of the 409, which the already-exists tests cannot see.

    0.11 answers the write-authority precondition with a 409 as well, and
    `classify_status` keys on the status, so `ensure_branch` cannot tell it
    from a duplicate create. It retries for that one, and the retry has to be
    both BOUNDED (a permanently conflicted graph must fail, not hang) and
    SPACED (`_retry_loop` raises on the first retryable under
    `surface_conflict`, before its own `time.sleep`, so three attempts inside
    one listing round trip would be no wait at all for a writer mid-commit).

    Neither property is visible in the other tests: they stub `list_branches`
    to a fixed value and never count.
    """
    from witan_code import config as cfg_module
    from witan_code import graph as graph_module
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    client = OmnigraphClient(
        str(tmp_path / "store"), cfg_module.load().queries_dir, branch="feature_race"
    )
    monkeypatch.setattr(client, "list_branches", lambda: ["main"])
    slept: list[float] = []
    monkeypatch.setattr(graph_module.time, "sleep", slept.append)

    attempts = []

    def always_conflicts(*_args, **_kwargs):
        attempts.append(None)
        raise OmnigraphConflict(
            "write authority 'graph_head:main' changed during preparation "
            "(HTTP 409, conflict)"
        )

    monkeypatch.setattr(client, "statement", always_conflicts)

    with pytest.raises(OmnigraphConflict):
        client.ensure_branch()

    assert len(attempts) == graph_module._ENSURE_BRANCH_ATTEMPTS
    assert slept == [
        graph_module._ENSURE_BRANCH_BACKOFF_SECONDS * n
        for n in range(1, graph_module._ENSURE_BRANCH_ATTEMPTS)
    ], "retries must be spaced, not merely counted"


def _branched_client(tmp_path, monkeypatch, *, branch="feature_race"):
    from witan_code import config as cfg_module
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    return OmnigraphClient(
        str(tmp_path / "store"), cfg_module.load().queries_dir, branch=branch
    )


@requires_stack
@pytest.mark.parametrize(
    ("listings", "raises"),
    [
        # The racer's create landed between this one's listing and its create.
        ([["main"], ["main", "feature_race"]], False),
        # A live branch above or below the name holds its Lance path. Retrying
        # cannot change that, so it fails after ONE create, unslept.
        ([["main", "feature_race/sub"], ["main", "feature_race/sub"]], True),
    ],
)
def test_branch_exists_ends_the_loop_and_the_listing_decides(
    tmp_path, monkeypatch, listings, raises
):
    """Measured on omnigraph-server 0.17.1 against a format-18 graph: a
    duplicate create and a hierarchy overlap both answer 409 `branch_exists`."""
    from witan_code import graph as graph_module

    client = _branched_client(tmp_path, monkeypatch)
    remaining = list(listings)
    monkeypatch.setattr(client, "list_branches", lambda: remaining.pop(0))
    monkeypatch.setattr(graph_module.time, "sleep", pytest.fail)
    exists = OmnigraphError(
        "omnigraph branch create failed:\nbranch 'feature_race' already exists "
        "(HTTP 409, branch_exists)",
        code="branch_exists",
    )
    attempts = []

    def refuse(*_args, **_kwargs):
        attempts.append(None)
        raise exists

    monkeypatch.setattr(client, "statement", refuse)
    if raises:
        with pytest.raises(OmnigraphError) as excinfo:
            client.ensure_branch()
        assert excinfo.value is exists
    else:
        client.ensure_branch()
    assert len(attempts) == 1
    assert remaining == []


_NOT_READY = OmnigraphError(
    "omnigraph query failed:\nbranch 'feature_race' is not ready: its create "
    "left no tree; delete it and create it again (branch_not_ready)",
    code="branch_not_ready",
)


@requires_stack
def test_a_half_made_local_view_is_created_again_and_read(tmp_path, monkeypatch):
    """A crash between a create's row and its tree leaves the view listed, so
    `ensure_branch` keeps it, and refusing every read until a delete ends it.
    On a local store this process owns the view and may delete it."""
    client = _branched_client(tmp_path, monkeypatch)
    calls = _script_reads(monkeypatch, client, [_NOT_READY, _NOT_READY, ROWS])

    assert client.read_view(*READ) == ROWS
    assert calls == [
        ("read", *READ),
        ("read", *READ),
        ("delete", "feature_race"),
        ("ensure",),
        ("read", *READ),
    ]


READ = ("code_read.gq", "all_file_hashes", {})
ROWS = [{"slug": "a"}]


def _script_reads(monkeypatch, client, results):
    """Stub ``read`` to answer ``results`` in turn, and record every call."""
    calls: list[tuple] = []
    answers = iter(results)

    def read(*args):
        calls.append(("read", *args))
        result = next(answers)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(client, "read", read)
    monkeypatch.setattr(client, "delete_branch", lambda n: calls.append(("delete", n)))
    monkeypatch.setattr(client, "ensure_branch", lambda: calls.append(("ensure",)))
    return calls


@requires_stack
def test_a_view_whose_create_finished_meanwhile_is_not_deleted(tmp_path, monkeypatch):
    """The second read runs under the write lock another process's create
    holds until its tree is written, so a create that was only in flight
    reads normally there."""
    client = _branched_client(tmp_path, monkeypatch)
    calls = _script_reads(monkeypatch, client, [_NOT_READY, ROWS])

    assert client.read_view(*READ) == ROWS
    assert [c[0] for c in calls] == ["read", "read"]


@requires_stack
def test_a_failed_heal_carries_the_refusal_that_started_it(tmp_path, monkeypatch):
    client = _branched_client(tmp_path, monkeypatch)
    _script_reads(monkeypatch, client, [_NOT_READY, _NOT_READY])
    denied = OmnigraphError("omnigraph branch delete failed", code="forbidden")

    def refuse(_name):
        raise denied

    monkeypatch.setattr(client, "delete_branch", refuse)
    with pytest.raises(OmnigraphError) as excinfo:
        client.read_view(*READ)
    assert excinfo.value is denied
    assert excinfo.value.__context__ is _NOT_READY


@requires_stack
@pytest.mark.parametrize(
    ("is_remote", "exc"),
    [
        # Cedar gives a user no `branch_delete` on a served graph; the reaper
        # retires it there.
        (True, _NOT_READY),
        (False, OmnigraphError("omnigraph query failed", code="not_found")),
    ],
)
def test_read_view_heals_nothing_else(tmp_path, monkeypatch, is_remote, exc):
    client = _branched_client(tmp_path, monkeypatch)
    client.is_remote = is_remote

    def read(*_args):
        raise exc

    monkeypatch.setattr(client, "read", read)
    monkeypatch.setattr(client, "delete_branch", pytest.fail)
    with pytest.raises(OmnigraphError) as excinfo:
        client.read_view("code_read.gq", "all_file_hashes", {})
    assert excinfo.value is exc


@requires_stack
def test_a_logged_in_writer_owns_the_views_it_indexes(
    tmp_path, monkeypatch, logged_in_actor
):
    """The other half of `witan_code.views`, which CI never reaches.

    A GitHub runner has no witan identity, so every branch-view assertion above
    is of the un-namespaced name. On a logged-in machine — every real user —
    the views carry their owner, on the local store too (there is no second
    naming rule for local stores). Asserting it here is what keeps the two
    halves from drifting.
    """
    from witan_code import config as cfg_module
    from witan_code import indexer
    from witan_code.graph import OmnigraphClient
    from witan_code.views import owner

    actor = logged_in_actor("act-alice")
    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_module.load()

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    indexer.index_path(base, config=cfg)

    _git(base, "checkout", "-q", "-b", "feature/new-api")
    (base / "extra.py").write_text("def branch_only_symbol():\n    return 2\n")
    indexer.index_path(base, config=cfg)

    view = f"{actor}/feature_new-api"
    store = str(cfg_module.store_path(REPO, cfg.code_dir))
    main_client = OmnigraphClient(store, cfg.queries_dir)
    assert view in main_client.list_branches()
    assert "feature_new-api" not in main_client.list_branches(), (
        "the un-namespaced name is the collision this scheme replaced"
    )
    assert owner(view) == actor

    branch_client = OmnigraphClient(store, cfg.queries_dir, branch=view)
    assert branch_client.read(
        "code_read.gq", "find_by_name", {"name": "branch_only_symbol"}
    )


@requires_stack
def test_branch_index_writes_to_bridge_overlay_not_main(tmp_path, monkeypatch):
    """A non-default branch's bridge writes land on its repo-qualified
    overlay branch (docs/BRANCH_INDEXING.md § Bridge store) — visible when
    reading that branch, invisible on bridge main."""
    from witan_code import config as cfg_module
    from witan_code import indexer
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_module.load()

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    indexer.index_path(base, config=cfg)

    _git(base, "checkout", "-q", "-b", "feature/pkg")
    (base / "package.json").write_text('{"name": "@mitodl/branch-pkg"}')
    stats = indexer.index_path(base, config=cfg)

    assert stats.bindings > 0
    bridge_store = cfg_module.bridge_store_path(cfg.code_dir)
    assert bridge_store.exists()

    bridge_branch = f"{cfg_module.sanitize_slug(REPO)}/feature_pkg"
    main_client = OmnigraphClient(str(bridge_store), cfg.queries_dir)
    assert bridge_branch in main_client.list_branches()

    main_rows = main_client.read("bridge.gq", "all_bindings", {})
    assert not any(r["key_norm"] == "@mitodl/branch-pkg" for r in main_rows), (
        "in-flight branch binding must not pollute the shared bridge main view"
    )

    branch_client = OmnigraphClient(
        str(bridge_store), cfg.queries_dir, branch=bridge_branch
    )
    branch_rows = branch_client.read("bridge.gq", "all_bindings", {})
    assert any(r["key_norm"] == "@mitodl/branch-pkg" for r in branch_rows), (
        "the repo-qualified overlay branch should see the in-flight binding"
    )


OTHER_REPO = "https://github.com/test/other-cg"


@requires_stack
def test_bridge_overlay_includes_other_repos_main_bindings(tmp_path, monkeypatch):
    """The overlay branch forks from bridge main, so it starts as a full copy:
    a repo's in-flight branch view still sees every OTHER repo's main
    bindings, not just its own in-flight ones."""
    from witan_code import config as cfg_module
    from witan_code import indexer
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_module.load()

    other = _git_repo(tmp_path / "other")
    (other / "package.json").write_text('{"name": "@mitodl/other-pkg"}')
    monkeypatch.setenv("WITAN_REPO", OTHER_REPO)
    indexer.index_path(other, config=cfg)

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    monkeypatch.setenv("WITAN_REPO", REPO)
    indexer.index_path(base, config=cfg)

    _git(base, "checkout", "-q", "-b", "feature/pkg")
    (base / "package.json").write_text('{"name": "@mitodl/branch-pkg"}')
    indexer.index_path(base, config=cfg)

    bridge_store = cfg_module.bridge_store_path(cfg.code_dir)
    bridge_branch = f"{cfg_module.sanitize_slug(REPO)}/feature_pkg"
    branch_client = OmnigraphClient(
        str(bridge_store), cfg.queries_dir, branch=bridge_branch
    )
    branch_rows = branch_client.read("bridge.gq", "all_bindings", {})
    key_norms = {r["key_norm"] for r in branch_rows}
    assert "@mitodl/branch-pkg" in key_norms, "this repo's own in-flight binding"
    assert "@mitodl/other-pkg" in key_norms, (
        "the OTHER repo's main binding should still be visible on the overlay"
    )


@requires_stack
@pytest.mark.parametrize(
    "lost", ["half made", "half made, then bridge write fails", "reaped"]
)
def test_a_lost_bridge_view_gets_every_files_bindings_again(
    lost, tmp_path, monkeypatch
):
    """A bridge view that is gone is forked from bridge main again, which holds
    main's bindings for this repo. The repo's own view is healthy, so its
    hashes skip `client.ts` as unchanged; the run must re-parse it anyway, or
    the view keeps main's endpoint for it on every later run too. A run that
    deletes a half-made view and then fails to write leaves a view without its
    `ViewComplete` row, which gives the next run the same answer."""
    from witan_code import config as cfg_module
    from witan_code import indexer
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_module.load()
    bridge_store = str(cfg_module.bridge_store_path(cfg.code_dir))

    base = _git_repo(tmp_path / "r")
    (base / "client.ts").write_text('const a = fetch("/api/v0/on-main/");\n')
    indexer.index_path(base, config=cfg)
    _git(base, "checkout", "-q", "-b", "feature/torn")
    (base / "client.ts").write_text('const a = fetch("/api/v0/on-branch/");\n')
    indexer.index_path(base, config=cfg)

    (view,) = [
        b
        for b in OmnigraphClient(bridge_store, cfg.queries_dir).list_branches()
        if b.endswith(f"{cfg_module.sanitize_slug(REPO)}/feature_torn")
    ]

    def endpoints():
        rows = OmnigraphClient(bridge_store, cfg.queries_dir, branch=view).read(
            "bridge.gq", "all_bindings", {}
        )
        return {r["key_norm"] for r in rows if r["file"] == "client.ts"}

    assert any("on-branch" in k for k in endpoints())

    if lost == "reaped":
        OmnigraphClient(bridge_store, cfg.queries_dir).delete_branch(view)
    else:
        real_read = OmnigraphClient.read
        # Twice: the view is read again under the write lock before deleting.
        torn = [OmnigraphError("branch not ready", code="branch_not_ready")] * 2

        def read(self, query_file, query_name, params):
            if self.branch == view and query_file == "bridge.gq" and torn:
                raise torn.pop()
            return real_read(self, query_file, query_name, params)

        monkeypatch.setattr(OmnigraphClient, "read", read)
    if lost == "half made, then bridge write fails":
        real_load = OmnigraphClient.load

        def load(self, *args, **kwargs):
            # The bridge view's load, after `write_bindings` forked it.
            if self.branch == view:
                raise RuntimeError("bridge load failed")
            return real_load(self, *args, **kwargs)

        with monkeypatch.context() as m:
            m.setattr(OmnigraphClient, "load", load)
            stats = indexer.index_path(base, config=cfg)
        assert stats.bridge_failed
        # Forked again but never finished: present, without its ViewComplete.
        assert view in OmnigraphClient(bridge_store, cfg.queries_dir).list_branches()

    indexer.index_path(base, config=cfg)

    assert lost == "reaped" or not torn, "the bridge view was never read"
    assert any("on-branch" in k for k in endpoints())
    assert not any("on-main" in k for k in endpoints())


class _FinishedView:
    """A checkout on `feature/done` whose bridge view finished one write."""

    def __init__(self, tmp_path, monkeypatch):
        from witan_code import config as cfg_module
        from witan_code import indexer
        from witan_code.graph import OmnigraphClient

        monkeypatch.setenv("WITAN_REPO", REPO)
        monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
        self.monkeypatch = monkeypatch
        self.cfg = cfg_module.load()
        self.index_path = indexer.index_path
        self.base = _git_repo(tmp_path / "r")
        self.write("client.ts", "on-main")
        self.write("other.ts", "other")
        self.index()
        _git(self.base, "checkout", "-q", "-b", "feature/done")
        self.write("client.ts", "first")
        self.index()
        store = str(cfg_module.bridge_store_path(self.cfg.code_dir))
        (self.view,) = [
            b
            for b in OmnigraphClient(store, self.cfg.queries_dir).list_branches()
            if b.endswith(f"{cfg_module.sanitize_slug(REPO)}/feature_done")
        ]
        self.client = OmnigraphClient(store, self.cfg.queries_dir, branch=self.view)
        assert self.complete()
        assert self.files() == {"client.ts", "other.ts"}

    def write(self, name, endpoint):
        (self.base / name).write_text(f'const a = fetch("/api/v0/{endpoint}/");\n')

    def index(self, **kwargs):
        return self.index_path(self.base, config=self.cfg, **kwargs)

    def drop_repo_view(self):
        """What a code-graph schema upgrade does: the bridge view stays."""
        from witan_code import config as cfg_module
        from witan_code.graph import OmnigraphClient

        code = OmnigraphClient(
            str(cfg_module.store_path(REPO, self.cfg.code_dir)), self.cfg.queries_dir
        )
        (view,) = [b for b in code.list_branches() if b.endswith("feature_done")]
        code.delete_branch(view)

    def index_with_failing_load(self, **kwargs):
        from witan_code.graph import OmnigraphClient

        real_load = OmnigraphClient.load

        def load(client, *args, **kw):
            if client.branch == self.view:
                raise RuntimeError("bridge load failed")
            return real_load(client, *args, **kw)

        with self.monkeypatch.context() as m:
            m.setattr(OmnigraphClient, "load", load)
            stats = self.index(**kwargs)
        assert stats.bridge_failed
        assert "client.ts" not in self.files(), "the purge landed, the load did not"

    def complete(self):
        return bool(self.client.read("bridge.gq", "view_complete", {"slug": self.view}))

    def endpoints(self):
        rows = self.client.read("bridge.gq", "all_bindings", {})
        return {(r["file"], r["key_norm"]) for r in rows if r["repo"] == REPO}

    def files(self):
        return {file for file, _ in self.endpoints()}

    def assert_next_run_restores_every_file(self):
        stats = self.index()
        assert stats.skipped == 0, "every file is parsed again"
        assert self.files() == {"client.ts", "other.ts"}
        assert any("second" in key for _, key in self.endpoints())
        assert not any("first" in key for _, key in self.endpoints())
        assert self.complete()
        assert self.index().indexed == 0, "incremental again"


@requires_stack
@pytest.mark.parametrize(
    "failed", ["load", "load of a forced run", "second purge chunk"]
)
def test_a_failed_write_on_a_finished_view_gets_every_files_bindings_again(
    failed, tmp_path, monkeypatch
):
    """A run whose bridge purge commits, in whole or in part, and which then
    fails has already stored its files' hashes, so the next run would skip
    them with their bindings gone. The purge deletes the `ViewComplete` row of
    the earlier run in its first commit, so that next run re-parses the whole
    checkout."""
    from witan_code import bridge
    from witan_code.graph import OmnigraphClient

    repo = _FinishedView(tmp_path, monkeypatch)
    repo.write("client.ts", "second")
    if failed == "second purge chunk":
        real_change = OmnigraphClient.change

        def change(client, query_file, query_name, *args, **kwargs):
            if client.branch == repo.view and query_name == "delete_bindings_in_file":
                raise RuntimeError("purge chunk failed")
            return real_change(client, query_file, query_name, *args, **kwargs)

        with monkeypatch.context() as m:
            m.setattr(bridge, "_PURGE_BATCH_SIZE", 1)
            m.setattr(OmnigraphClient, "change", change)
            assert repo.index().bridge_failed
    else:
        repo.index_with_failing_load(force=failed == "load of a forced run")
    assert not repo.complete()

    repo.assert_next_run_restores_every_file()


@requires_stack
@pytest.mark.parametrize("missed", ["the check fails", "the repo view is new"])
def test_a_run_that_skips_files_does_not_finish_a_lost_view(
    missed, tmp_path, monkeypatch
):
    """The run after a failed load can go ahead without learning the bridge
    view is lost: the check itself fails, or the repo view was dropped and
    forked again so nothing is asked. It skips files whose bindings are
    missing, so it must leave the view unmarked for the run after it."""
    from witan_code import bridge

    repo = _FinishedView(tmp_path, monkeypatch)
    repo.write("client.ts", "second")
    repo.index_with_failing_load(force=True)
    assert repo.files() == set(), "a forced run purges every file"

    with monkeypatch.context() as m:
        if missed == "the check fails":
            real_check = bridge._view_complete
            failures = [RuntimeError("bridge unavailable")]

            def check(client):
                if failures:
                    raise failures.pop()
                return real_check(client)

            m.setattr(bridge, "_view_complete", check)
        else:
            repo.drop_repo_view()
        stats = repo.index()

    assert not stats.bridge_failed
    assert stats.skipped
    assert "other.ts" not in repo.files()
    assert not repo.complete()

    repo.assert_next_run_restores_every_file()


@requires_stack
def test_a_recovery_run_that_cannot_list_the_checkout_does_not_finish_the_view(
    tmp_path, monkeypatch
):
    """The run after a failed load is forced and covers the whole repo, but git
    fails to list it. That run parses nothing, so marking the view complete
    would have the run after it skip every file with its bindings gone."""
    from witan_code import repo as repo_module

    repo = _FinishedView(tmp_path, monkeypatch)
    repo.write("client.ts", "second")
    repo.index_with_failing_load(force=True)

    def unlistable(directory, *, on_error=None):
        if on_error is not None:
            on_error(OSError(128, "git ls-files failed", str(directory)))
        return []

    with monkeypatch.context() as m:
        m.setattr(repo_module, "unignored_files", unlistable)
        stats = repo.index()
    assert (stats.scanned, stats.bridge_failed) == (0, False)
    assert not repo.complete()

    repo.assert_next_run_restores_every_file()


@requires_stack
def test_a_new_repo_view_does_not_trust_an_older_complete_bridge_view(
    tmp_path, monkeypatch
):
    """A repo view forked from main again skips the files that match main. The
    complete bridge view from before can hold this branch's earlier bindings
    for one of them, here `client.ts` after its change was reverted, so that
    run must not mark the view complete again."""
    repo = _FinishedView(tmp_path, monkeypatch)
    repo.drop_repo_view()
    repo.write("client.ts", "on-main")

    stats = repo.index()
    assert (stats.indexed, stats.bridge_failed) == (0, False)
    assert not repo.complete()

    assert repo.index().skipped == 0, "every file is parsed again"
    assert not any("first" in key for _, key in repo.endpoints())
    assert any("on-main" in key for _, key in repo.endpoints())
    assert repo.complete()


@requires_stack
@pytest.mark.parametrize("early_migration", ["succeeds", "fails"])
def test_the_first_branch_run_after_a_bridge_schema_change_keeps_its_bindings(
    tmp_path, monkeypatch, early_migration
):
    """Taking a new bridge node drops the local bridge's views. Run in
    `write_bindings`, that drop came after the repo view's hashes had skipped
    the unchanged `client.ts`, so the bridge view re-forked from main was
    marked complete holding main's endpoint for it. The first run after the
    upgrade here is an edit hook batch naming only `util.ts`: the code view it
    keeps has to send it through the whole checkout, or `client.ts` is never
    parsed again. When the migration before the hash read fails, the one in
    `write_bindings` can still drop the views, so that run has to re-parse
    everything too."""
    import dataclasses

    from witan_code import bridge, indexer
    from witan_code import config as cfg_module
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_module.load()
    bridge_store = str(cfg_module.bridge_store_path(cfg.code_dir))
    old_schema = schema_without(
        cfg.bridge_schema_file, "ViewComplete", tmp_path / "bridge-before.pg"
    )
    old_cfg = dataclasses.replace(cfg, bridge_schema_file=old_schema)

    real_load = OmnigraphClient.load

    def load_without_view_complete(self, records, *args, **kwargs):
        # The writer from before the node, which never sent the row.
        records = [r for r in records if r.get("type") != "ViewComplete"]
        return real_load(self, records, *args, **kwargs)

    base = _git_repo(tmp_path / "r")
    (base / "client.ts").write_text('const a = fetch("/api/v0/on-main/");\n')
    (base / "util.ts").write_text("export const n = 1;\n")
    with monkeypatch.context() as m:
        m.setattr(OmnigraphClient, "load", load_without_view_complete)
        indexer.index_path(base, config=old_cfg)
        _git(base, "checkout", "-q", "-b", "feature/upgrade")
        (base / "client.ts").write_text('const a = fetch("/api/v0/on-branch/");\n')
        indexer.index_path(base, config=old_cfg)

    if early_migration == "fails":
        real_ensure = bridge.ensure_bridge_store
        calls = []

        def ensure_failing_once(config):
            calls.append(config)
            if len(calls) == 1:
                raise OmnigraphError("schema apply: transient")
            return real_ensure(config)

        monkeypatch.setattr(bridge, "ensure_bridge_store", ensure_failing_once)

    (base / "util.ts").write_text("export const n = 2;\n")
    indexer.index_paths([base / "util.ts"], config=cfg)

    (view,) = [
        b
        for b in OmnigraphClient(bridge_store, cfg.queries_dir).list_branches()
        if b.endswith(f"{cfg_module.sanitize_slug(REPO)}/feature_upgrade")
    ]
    rows = OmnigraphClient(bridge_store, cfg.queries_dir, branch=view).read(
        "bridge.gq", "all_bindings", {}
    )
    endpoints = {r["key_norm"] for r in rows if r["file"] == "client.ts"}
    assert any("on-branch" in k for k in endpoints)
    assert not any("on-main" in k for k in endpoints)


def _fn(tool):
    """Unwrap + run a (possibly async) FastMCP tool directly, as the CLI does."""
    fn = getattr(tool, "fn", tool)
    if inspect.iscoroutinefunction(fn):

        def runner(*args, **kwargs):
            return asyncio.run(fn(*args, **kwargs))

        return runner
    return fn


# ── Git-context caching (server.py) ───────────────────────────────


def test_cached_git_amortizes_repeated_calls_within_ttl(monkeypatch):
    """_cached_detect/_cached_store_branch spawn a git subprocess via
    repo_module at most once per TTL window, not once per tool call."""
    from witan_code import server as srv

    srv._git_context.clear()
    calls = {"detect": 0, "store_branch": 0}
    monkeypatch.setattr(
        srv.repo_module,
        "detect",
        lambda **_kw: calls.__setitem__("detect", calls["detect"] + 1) or "r",
    )
    monkeypatch.setattr(
        srv.repo_module,
        "store_branch",
        lambda: calls.__setitem__("store_branch", calls["store_branch"] + 1) or "b",
    )

    for _ in range(5):
        assert srv._cached_detect() == "r"
        assert srv._cached_store_branch() == "b"

    assert calls == {"detect": 1, "store_branch": 1}


def test_cached_git_refreshes_after_ttl(monkeypatch):
    from witan_code import server as srv

    srv._git_context.clear()
    values = iter(["a", "b"])
    monkeypatch.setattr(srv.repo_module, "detect", lambda **_kw: next(values))

    assert srv._cached_detect() == "a"
    srv._git_context["detect"] = (
        srv._git_context["detect"][0] - srv._GIT_CONTEXT_TTL - 1,
        "a",
    )
    assert srv._cached_detect() == "b"


# These two run as a pair, in order: the first leaves residue the second must
# not see. Without the autouse ``_fresh_git_context`` fixture the second fails,
# because the 2s TTL has not expired between two adjacent tests. That is the
# exact mechanism that made test_crossrepo's fan-out collapse to one repo.
def test_git_context_survives_within_a_test(monkeypatch):
    # Seed from a known-clean state rather than inheriting whatever the
    # preceding test memoized: test_cached_git_refreshes_after_ttl leaves a
    # fresh "b" behind, which within the 2s TTL would make _cached_detect()
    # below return "b" and fail this test for the wrong reason. That matters
    # precisely when the autouse fixture is toggled off to check that the pair
    # still detects its removal — the residue the next test sees must
    # provably be LEAKED_REPO, set here, and not an unrelated predecessor's.
    from witan_code import server as srv

    srv._git_context.clear()
    monkeypatch.setattr(srv.repo_module, "detect", lambda **_kw: LEAKED_REPO)
    assert srv._cached_detect() == LEAKED_REPO
    assert srv._git_context["detect"][1] == LEAKED_REPO


def test_git_context_does_not_leak_into_the_next_test():
    """The previous test's memoized repo must not be visible here."""
    from witan_code import server as srv

    assert srv._git_context == {}, (
        "a previous test's git context leaked; _fresh_git_context must clear it"
    )


@requires_stack
def test_bridge_client_follows_current_checkout_branch(tmp_path, monkeypatch):
    """code_interface_providers auto-detects the cwd's repo+branch: sees the
    in-flight overlay while checked out on the branch, falls back to bridge
    main (which doesn't have it) once back on the default branch."""
    from witan_code import config as cfg_mod
    from witan_code import indexer
    from witan_code import server as srv

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    monkeypatch.setattr(srv, "cfg", cfg_mod.load())
    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    indexer.index_path(base, config=srv.cfg)

    _git(base, "checkout", "-q", "-b", "feature/pkg")
    (base / "package.json").write_text('{"name": "@mitodl/branch-pkg"}')
    indexer.index_path(base, config=srv.cfg)

    monkeypatch.chdir(base)
    on_branch = _fn(srv.code_interface_providers)("package", "@mitodl/branch-pkg")
    assert any(p["repo"] == REPO for p in on_branch), (
        "cwd on the feature branch should see its own overlay"
    )

    _git(base, "checkout", "-q", "main")
    srv._git_context.clear()  # the 2s TTL would otherwise still see feature/pkg
    on_main = _fn(srv.code_interface_providers)("package", "@mitodl/branch-pkg")
    assert on_main == [], "back on main, the in-flight-only binding is invisible"


# ── Per-writer branch views ───────────────────────────────────────
#
# The reason this exists: on a shared graph the git branch alone is not a
# unique key. Two checkouts of `feature-x` — two developers, one developer in
# two worktrees, an agent and its human — are two working trees.


@requires_stack
def test_two_writers_on_one_branch_do_not_overwrite_each_other(tmp_path, monkeypatch):
    """The collision, driven end to end. Both index `feature/shared` into the
    same store; each writer's symbol must survive in its own view."""
    from witan_code import config as cfg_module
    from witan_code import identity as identity_module
    from witan_code import indexer
    from witan_code.graph import OmnigraphClient

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    cfg = cfg_module.load()

    def _index_as(actor: str, checkout, symbol: str):
        monkeypatch.setenv(identity_module.ACTOR_ENV_VAR, actor)
        identity_module.reset_cache()
        (checkout / "wip.py").write_text(f"def {symbol}():\n    return 1\n")
        indexer.index_path(checkout, config=cfg)

    # Two independent checkouts of the same repo, both on the same branch.
    alice = _git_repo(tmp_path / "alice")
    (alice / "svc.py").write_text(SAMPLE)
    _git(alice, "checkout", "-q", "-b", "feature/shared")
    bob = _git_repo(tmp_path / "bob")
    (bob / "svc.py").write_text(SAMPLE)
    _git(bob, "checkout", "-q", "-b", "feature/shared")

    _index_as("act-alice", alice, "alice_only_symbol")
    _index_as("act-bob", bob, "bob_only_symbol")

    store = str(cfg_module.store_path(REPO, cfg.code_dir))
    names = OmnigraphClient(store, cfg.queries_dir).list_branches()
    assert "act-alice/feature_shared" in names
    assert "act-bob/feature_shared" in names

    def _has(view: str, symbol: str) -> bool:
        client = OmnigraphClient(store, cfg.queries_dir, branch=view)
        return bool(client.read("code_read.gq", "find_by_name", {"name": symbol}))

    assert _has("act-alice/feature_shared", "alice_only_symbol")
    assert _has("act-bob/feature_shared", "bob_only_symbol")
    # The point: neither writer's view was clobbered by the other's.
    assert not _has("act-alice/feature_shared", "bob_only_symbol")
    assert not _has("act-bob/feature_shared", "alice_only_symbol")


@requires_stack
def test_callees_follow_the_checkouts_branch_view(tmp_path, monkeypatch):
    """`code_callers(direction="callees")` routes by symbol id like the callers
    query does, so on a feature branch it reads that branch's view: a call the
    branch added shows up there and nowhere on main."""
    from witan_code import config as cfg_mod
    from witan_code import indexer
    from witan_code import server as srv

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    monkeypatch.setattr(srv, "cfg", cfg_mod.load())

    def reset():
        srv._clients.clear()
        srv._store_branches.clear()
        srv._git_context.clear()

    reset()
    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    indexer.index_path(base, config=srv.cfg)

    _git(base, "checkout", "-q", "-b", "feature/x")
    (base / "svc.py").write_text(
        SAMPLE.replace("return helper()", "audit()\n        return helper()")
        + "\n\ndef audit():\n    return 0\n"
    )
    indexer.index_path(base, config=srv.cfg)

    run_id = f"{REPO}#svc.py::Service.run"
    monkeypatch.chdir(base)
    reset()
    on_branch = _fn(srv.code_callers)(run_id, direction="callees")
    assert {c["qualified_name"] for c in on_branch} == {"audit", "helper"}

    _git(base, "checkout", "-q", "main")
    reset()
    on_main = _fn(srv.code_callers)(run_id, direction="callees")
    assert {c["qualified_name"] for c in on_main} == {"helper"}


@requires_stack
def test_a_reader_can_enumerate_every_writers_view_of_a_branch(tmp_path, monkeypatch):
    """Isolation and visibility are not in tension: the views are separated by
    writer AND every one of them is readable. This is the payoff the "branch
    views live on the shared graph" decision was taken for."""
    from witan_code import config as cfg_mod
    from witan_code import identity as identity_module
    from witan_code import indexer
    from witan_code import server as srv

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    monkeypatch.setattr(srv, "cfg", cfg_mod.load())
    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    _git(base, "checkout", "-q", "-b", "feature/x")
    for actor in ("act-alice", "act-bob"):
        monkeypatch.setenv(identity_module.ACTOR_ENV_VAR, actor)
        identity_module.reset_cache()
        indexer.index_path(base, config=srv.cfg)

    rows = _fn(srv.code_indexed_branches)(branch="feature/x")

    assert [r["repo"] for r in rows] == [REPO]
    assert [(v["actor"], v["view"]) for v in rows[0]["views"]] == [
        ("act-alice", "act-alice/feature_x"),
        ("act-bob", "act-bob/feature_x"),
    ]


@requires_stack
def test_a_returned_view_is_queryable_as_the_branch_argument(tmp_path, monkeypatch):
    """The listing is only useful if what it returns can be fed straight back
    — that is how an agent reads a teammate's in-flight work."""
    from witan_code import config as cfg_mod
    from witan_code import identity as identity_module
    from witan_code import indexer
    from witan_code import server as srv

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    monkeypatch.setattr(srv, "cfg", cfg_mod.load())
    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    indexer.index_path(base, config=srv.cfg)

    _git(base, "checkout", "-q", "-b", "feature/x")
    (base / "wip.py").write_text("def bobs_wip_symbol():\n    return 1\n")
    monkeypatch.setenv(identity_module.ACTOR_ENV_VAR, "act-bob")
    identity_module.reset_cache()
    indexer.index_path(base, config=srv.cfg)

    # Read as somebody else entirely, from outside any checkout of the repo.
    monkeypatch.setenv(identity_module.ACTOR_ENV_VAR, "act-alice")
    identity_module.reset_cache()
    srv._git_context.clear()

    found = _fn(srv.code_find_definition)(
        "bobs_wip_symbol", repo=REPO, branch="act-bob/feature_x"
    )
    assert found, "a named view must be queryable by whoever asks"

    on_main = _fn(srv.code_find_definition)("bobs_wip_symbol", repo=REPO)
    assert not on_main, "and must not leak into the view everyone falls back to"


@requires_stack
def test_reads_prefer_this_actors_own_view_of_the_branch(tmp_path, monkeypatch):
    """Default reads follow the checkout's branch — but to MY view of it, not
    a colleague's half-written state."""
    from witan_code import config as cfg_mod
    from witan_code import identity as identity_module
    from witan_code import indexer
    from witan_code import server as srv

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    monkeypatch.setattr(srv, "cfg", cfg_mod.load())
    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    _git(base, "checkout", "-q", "-b", "feature/x")

    monkeypatch.setenv(identity_module.ACTOR_ENV_VAR, "act-bob")
    identity_module.reset_cache()
    (base / "wip.py").write_text("def bobs_wip_symbol():\n    return 1\n")
    indexer.index_path(base, config=srv.cfg)

    monkeypatch.setenv(identity_module.ACTOR_ENV_VAR, "act-alice")
    identity_module.reset_cache()
    (base / "wip.py").write_text("def alices_wip_symbol():\n    return 1\n")
    indexer.index_path(base, config=srv.cfg)

    monkeypatch.chdir(base)
    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()

    assert _fn(srv.code_find_definition)("alices_wip_symbol")
    assert not _fn(srv.code_find_definition)("bobs_wip_symbol")


@requires_stack
def test_reads_fall_back_to_another_writers_view(tmp_path, monkeypatch):
    """Before you have indexed a branch yourself, the closest thing to "the
    code on feature-x" is whoever's view of it does exist. Reading, unlike
    writing, is not the operation that needs an owner."""
    from witan_code import config as cfg_mod
    from witan_code import identity as identity_module
    from witan_code import indexer
    from witan_code import server as srv

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    monkeypatch.setattr(srv, "cfg", cfg_mod.load())
    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    _git(base, "checkout", "-q", "-b", "feature/x")
    monkeypatch.setenv(identity_module.ACTOR_ENV_VAR, "act-bob")
    identity_module.reset_cache()
    (base / "wip.py").write_text("def bobs_wip_symbol():\n    return 1\n")
    indexer.index_path(base, config=srv.cfg)

    # Alice has never indexed this branch, so she has no view of her own.
    monkeypatch.setenv(identity_module.ACTOR_ENV_VAR, "act-alice")
    identity_module.reset_cache()
    monkeypatch.chdir(base)
    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()

    assert _fn(srv.code_find_definition)("bobs_wip_symbol")


@requires_stack
def test_a_branch_name_with_a_slash_is_not_read_as_a_view_name(tmp_path, monkeypatch):
    """`feature/new-api` and `act-bob/feature_x` both contain "/". Only the
    actor prefix tells them apart, and getting that wrong would send every
    request for a slashed git branch to main."""
    from witan_code import config as cfg_mod
    from witan_code import identity as identity_module
    from witan_code import indexer
    from witan_code import server as srv

    monkeypatch.setenv("WITAN_REPO", REPO)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    monkeypatch.setattr(srv, "cfg", cfg_mod.load())
    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()

    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text(SAMPLE)
    indexer.index_path(base, config=srv.cfg)

    _git(base, "checkout", "-q", "-b", "feature/new-api")
    (base / "wip.py").write_text("def slashed_branch_symbol():\n    return 1\n")
    monkeypatch.setenv(identity_module.ACTOR_ENV_VAR, "act-alice")
    identity_module.reset_cache()
    indexer.index_path(base, config=srv.cfg)

    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()

    found = _fn(srv.code_find_definition)(
        "slashed_branch_symbol", repo=REPO, branch="feature/new-api"
    )
    assert found, "a raw git branch with a slash must map through sanitization"


# ── `branch` on the id- and file-routed tools ─────────────────────
#
# Locally, these tools follow the checkout's branch view once it is indexed.
# A symbol that branch removed is gone from that view, so a caller asking
# "what did this removal break" needs to read main: `branch="main"`.

MAIN_SVC = SAMPLE + (
    '\n\ndef retired():\n    return os.environ["SHARED_URL"] or helper()\n'
)
BRANCH_SVC = SAMPLE + "\n\ndef fresh():\n    return helper()\n"
PROVIDER = "https://github.com/test/infra"


@pytest.fixture
def removal_on_an_indexed_branch(tmp_path, monkeypatch):
    """`retired` on main, gone on `feature/x` (indexed), `fresh` added there.

    `retired` reads SHARED_URL, which a second repo provides, so it has a
    cross-repo surface on main and none in the branch's overlay.
    """
    from witan_code import config as cfg_mod
    from witan_code import indexer
    from witan_code import server as srv

    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    monkeypatch.setattr(srv, "cfg", cfg_mod.load())

    infra = tmp_path / "infra"
    infra.mkdir()
    (infra / "Pulumi.QA.yaml").write_text(
        'config:\n  app:env_vars:\n    SHARED_URL: "https://x.example.com"\n'
    )
    indexer.index_path(infra, repo_override=PROVIDER, config=srv.cfg)

    monkeypatch.setenv("WITAN_REPO", REPO)
    base = _git_repo(tmp_path / "r")
    (base / "svc.py").write_text("import os\n" + MAIN_SVC)
    indexer.index_path(base, config=srv.cfg)
    _git(base, "checkout", "-q", "-b", "feature/x")
    (base / "svc.py").write_text("import os\n" + BRANCH_SVC)
    indexer.index_path(base, config=srv.cfg)

    monkeypatch.chdir(base)
    srv._clients.clear()
    srv._store_branches.clear()
    srv._git_context.clear()
    return srv


@requires_stack
def test_symbols_in_file_reads_the_named_branchs_view(removal_on_an_indexed_branch):
    srv = removal_on_an_indexed_branch

    def names(**kwargs):
        rows = _fn(srv.code_symbols_in_file)("svc.py", repo=REPO, **kwargs)
        return {r["qualified_name"] for r in rows}

    on_branch, on_main = names(), names(branch="main")
    assert "fresh" in on_branch and "retired" not in on_branch
    assert "retired" in on_main and "fresh" not in on_main


@requires_stack
def test_impact_walks_the_named_branchs_view(removal_on_an_indexed_branch):
    srv = removal_on_an_indexed_branch
    helper = f"{REPO}#svc.py::helper"

    def callers(**kwargs):
        impact = _fn(srv.code_impact)(helper, max_depth=1, **kwargs)
        return {c["qualified_name"] for c in impact["impacted"]}

    on_branch, on_main = callers(), callers(branch="main")
    assert "fresh" in on_branch and "retired" not in on_branch
    assert "retired" in on_main and "fresh" not in on_main


@requires_stack
def test_cross_repo_impact_reads_the_named_branchs_overlay(
    removal_on_an_indexed_branch,
):
    srv = removal_on_an_indexed_branch
    retired = f"{REPO}#svc.py::retired"

    on_branch = _fn(srv.code_cross_repo_impact)(retired)
    assert on_branch["cross_repo"] == [], "the branch's overlay no longer has it"

    on_main = _fn(srv.code_cross_repo_impact)(retired, branch="main")
    assert {b["repo"] for b in on_main["cross_repo"]} == {PROVIDER}


@requires_stack
def test_callers_reads_the_named_branchs_view(removal_on_an_indexed_branch):
    srv = removal_on_an_indexed_branch
    helper = f"{REPO}#svc.py::helper"

    def callers(**kwargs):
        return {c["qualified_name"] for c in _fn(srv.code_callers)(helper, **kwargs)}

    on_branch, on_main = callers(), callers(branch="main")
    assert "fresh" in on_branch and "retired" not in on_branch
    assert "retired" in on_main and "fresh" not in on_main


@requires_stack
def test_callers_reads_a_branch_from_a_server_with_no_checkout(
    removal_on_an_indexed_branch, tmp_path, monkeypatch
):
    """A deployed server has no checkout to follow, so without `branch` it
    reads main, and `branch` is the only way to reach a branch's edges."""
    srv = removal_on_an_indexed_branch
    elsewhere = tmp_path / "not-a-repo"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.delenv("WITAN_REPO")
    srv._git_context.clear()
    assert srv._cached_detect() is None
    helper = f"{REPO}#svc.py::helper"

    def callers(**kwargs):
        return {c["qualified_name"] for c in _fn(srv.code_callers)(helper, **kwargs)}

    default, on_branch = callers(), callers(branch="feature/x")
    assert "retired" in default and "fresh" not in default
    assert "fresh" in on_branch and "retired" not in on_branch


@requires_stack
def test_callers_keeps_the_branch_after_the_reindex_offer(
    removal_on_an_indexed_branch, monkeypatch
):
    """The missing-store fallback indexes the checkout, then must still read
    the view `branch` names, not the checkout's own (feature/x here)."""
    from witan_code import indexer

    from .test_elicit import _AcceptCtx

    srv = removal_on_an_indexed_branch
    indexed = []
    real_client_for_symbol = srv._client_for_symbol
    monkeypatch.setattr(
        srv,
        "_client_for_symbol",
        lambda sid, branch=None: (
            real_client_for_symbol(sid, branch) if indexed else None
        ),
    )
    monkeypatch.setattr(
        indexer, "index_path", lambda *args, **kwargs: indexed.append(True)
    )
    helper = f"{REPO}#svc.py::helper"

    rows = _fn(srv.code_callers)(helper, branch="main", ctx=_AcceptCtx(True))

    assert indexed
    names = {c["qualified_name"] for c in rows}
    assert "retired" in names and "fresh" not in names
