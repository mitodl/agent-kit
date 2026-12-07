"""Reaping stale branch views from a shared code graph.

Two halves. The selection rules are pure and exercised against fabricated
ages — that is where the judgement calls live (never `main`, never a view with
no writes of its own, never anything when the window is 0). The rest runs
against a real omnigraph store, because the whole scheme rests on one
non-obvious claim about the binary: that `branch list` gives names only, and a
branch's own last write is recoverable from `commit list --branch` via
`manifest_branch`. If that stops being true the reaper silently ages everything
identically, so it is asserted rather than mocked.
"""

import contextlib
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from witan_code import config as cfg_module
from witan_code import reaper as reaper_module
from witan_code.graph import (
    OmnigraphClient,
    UnquotableBranchName,
    _gq_branch_name,
)
from witan_code.reaper import ViewAge, reap, select_stale
from witan_core.omnigraph import OmnigraphError, store_cli_args

from .conftest import requires_omnigraph

DAY = 86400.0
NOW = 1_800_000_000.0


def _age(view: str, days_idle: float | None) -> ViewAge:
    last = None if days_idle is None else NOW - days_idle * DAY
    return ViewAge(view=view, last_write=last)


def _names(ages) -> list[str]:
    return [a.view for a in ages]


# ── Selection ────────────────────────────────────────────────────────────────


def test_idle_views_past_the_window_are_selected():
    ages = [_age("act-alice/feature-x", 30), _age("act-bob/feature-y", 1)]
    assert _names(select_stale(ages, now=NOW, max_idle=14)) == ["act-alice/feature-x"]


def test_main_is_never_reaped_however_idle():
    """`main` is the committed index every reader falls back to. It is idle by
    design between merges, so idleness must not condemn it."""
    ages = [_age("main", 900)]
    assert select_stale(ages, now=NOW, max_idle=14) == []


def test_a_view_with_no_writes_of_its_own_is_never_reaped():
    """It holds nothing that isn't already on the branch it forked from, and
    there is no creation timestamp to age it by — so deleting it reclaims
    nothing and races whoever just created it."""
    ages = [_age("act-alice/just-created", None)]
    assert select_stale(ages, now=NOW, max_idle=14) == []


def test_a_zero_window_disables_reaping():
    """WITAN_CODE_VIEW_MAX_IDLE_DAYS=0 is the off switch, so the caller doesn't
    have to special-case it before calling."""
    ages = [_age("act-alice/ancient", 900)]
    assert select_stale(ages, now=NOW, max_idle=0) == []


def test_the_window_boundary_is_inclusive():
    assert _names(select_stale([_age("v", 14)], now=NOW, max_idle=14)) == ["v"]
    assert select_stale([_age("v", 13.9)], now=NOW, max_idle=14) == []


def test_stale_views_come_back_oldest_first():
    ages = [_age("recent", 20), _age("ancient", 400), _age("middling", 60)]
    assert _names(select_stale(ages, now=NOW, max_idle=14)) == [
        "ancient",
        "middling",
        "recent",
    ]


def test_a_view_reports_its_owner():
    """The sweep is reported per-owner, so a person can see their own views go."""
    assert _age("act-alice/feature-x", 1).owner == "act-alice"
    assert _age("feature-x", 1).owner is None


# ── The idle window ──────────────────────────────────────────────────────────


def test_max_idle_days_defaults_when_unset(monkeypatch):
    monkeypatch.delenv(reaper_module.MAX_IDLE_ENV_VAR, raising=False)
    assert reaper_module.max_idle_days() == reaper_module.DEFAULT_MAX_IDLE_DAYS


def test_max_idle_days_reads_the_env_var(monkeypatch):
    monkeypatch.setenv(reaper_module.MAX_IDLE_ENV_VAR, "3")
    assert reaper_module.max_idle_days() == 3.0


def test_a_malformed_window_is_an_error_not_a_default(monkeypatch):
    """Silently falling back to 14 days would let a typo'd cron env delete views
    the operator meant to keep for 90."""
    monkeypatch.setenv(reaper_module.MAX_IDLE_ENV_VAR, "two weeks")
    with pytest.raises(ValueError, match="not a number of days"):
        reaper_module.max_idle_days()


def test_survey_workers_defaults_when_unset(monkeypatch):
    monkeypatch.delenv(reaper_module.SURVEY_WORKERS_ENV_VAR, raising=False)
    assert reaper_module.survey_workers() == reaper_module.DEFAULT_SURVEY_WORKERS


def test_survey_workers_reads_the_env_var(monkeypatch):
    monkeypatch.setenv(reaper_module.SURVEY_WORKERS_ENV_VAR, "3")
    assert reaper_module.survey_workers() == 3


def test_survey_workers_below_one_means_one(monkeypatch):
    monkeypatch.setenv(reaper_module.SURVEY_WORKERS_ENV_VAR, "0")
    assert reaper_module.survey_workers() == 1


def test_malformed_survey_workers_is_an_error_not_a_default(monkeypatch):
    monkeypatch.setenv(reaper_module.SURVEY_WORKERS_ENV_VAR, "lots")
    with pytest.raises(ValueError, match="not a whole number of workers"):
        reaper_module.survey_workers()


# ── Authority ────────────────────────────────────────────────────────────────


def _cfg(role: str = cfg_module.INDEX_ROLE_CLIENT) -> cfg_module.Config:
    return cfg_module.Config(
        code_dir=Path("/code"),
        author="test",
        queries_dir=Path("/queries"),
        schema_file=Path("/schema.pg"),
        bridge_schema_file=Path("/bridge.pg"),
        index_role=role,
    )


class _FakeClient:
    """A graph with one ancient view and one fresh one."""

    def __init__(self, *, is_remote: bool):
        self.is_remote = is_remote
        self.deleted: list[str] = []

    def list_branches(self):
        return ["main", "act-alice/ancient", "act-bob/fresh"]

    def branch_last_write(self, name):
        return NOW - (400 * DAY if name == "act-alice/ancient" else DAY)

    def delete_branch(self, name):
        self.deleted.append(name)


def test_a_shared_graph_is_only_reapable_by_ci():
    """Reaping deletes views this process does not own — exactly what no
    ordinary client may do. Cedar grants branch_delete to witan-ci alone; this
    turns that into a local error instead of a server denial."""
    client = _FakeClient(is_remote=True)
    with pytest.raises(PermissionError, match="WITAN_CODE_INDEX_ROLE=ci"):
        reap(client, graph="code-x", now=NOW, max_idle=14, apply=True, cfg=_cfg())
    assert client.deleted == []


def test_ci_may_reap_a_shared_graph():
    client = _FakeClient(is_remote=True)
    report = reap(
        client,
        graph="code-x",
        now=NOW,
        max_idle=14,
        apply=True,
        cfg=_cfg(cfg_module.INDEX_ROLE_CI),
    )
    assert client.deleted == ["act-alice/ancient"]
    assert report.deleted == ["act-alice/ancient"]


def test_a_local_store_needs_no_role():
    """No policy engine in front of it and one user who owns everything."""
    client = _FakeClient(is_remote=False)
    reap(client, graph="local", now=NOW, max_idle=14, apply=True, cfg=_cfg())
    assert client.deleted == ["act-alice/ancient"]


def test_reporting_a_shared_graph_needs_no_role():
    """The refusal is about deleting, not looking — anyone may see what is
    stale, including to check the window before a job runs with it."""
    client = _FakeClient(is_remote=True)
    report = reap(client, graph="code-x", now=NOW, max_idle=14, cfg=_cfg())
    assert client.deleted == []
    assert [a.view for a in report.stale] == ["act-alice/ancient"]


def test_without_apply_nothing_is_deleted():
    client = _FakeClient(is_remote=False)
    report = reap(client, graph="local", now=NOW, max_idle=14, cfg=_cfg())
    assert client.deleted == []
    assert report.deleted == []
    assert report.scanned == 2  # main is not a view


def test_one_undeletable_view_does_not_strand_the_sweep():
    """A scheduled job that aborts on the first failure never gets past it."""

    class _Stubborn(_FakeClient):
        def list_branches(self):
            return ["act-alice/ancient", "act-bob/older"]

        def branch_last_write(self, name):
            return NOW - 400 * DAY

        def delete_branch(self, name):
            if name == "act-alice/ancient":
                raise RuntimeError("branch is locked")
            super().delete_branch(name)

    report = reap(
        _Stubborn(is_remote=False), graph="local", now=NOW, max_idle=14, apply=True
    )
    assert report.deleted == ["act-bob/older"]
    assert report.failed == [("act-alice/ancient", "branch is locked")]


def test_a_name_the_client_cannot_quote_is_recorded_rather_than_raised():
    """The same rule, for the one failure this client can produce BEFORE it
    reaches the engine. `branch list` returns whatever any client ever created,
    so a name outside `_QUOTABLE_BRANCH` is reachable here and nowhere else.

    It is pinned because the exception TYPE is load-bearing and invisible: the
    handler above catches `RuntimeError`, `select_stale` sorts oldest-first,
    and a sibling type would therefore abort the sweep at the oldest poison
    name, stranding every newer stale view behind it and returning no report at
    all.
    """

    class _WithAnUnquotableName(_FakeClient):
        def list_branches(self):
            return ['act-alice/we"ird', "act-bob/older"]

        def branch_last_write(self, name):
            # Oldest first out of `select_stale`, so the bad one is reached
            # before the good one, which is the case that used to strand.
            return NOW - (500 * DAY if '"' in name else 400 * DAY)

        def delete_branch(self, name):
            _gq_branch_name(name)  # what the real client does first
            super().delete_branch(name)

    report = reap(
        _WithAnUnquotableName(is_remote=False),
        graph="local",
        now=NOW,
        max_idle=14,
        apply=True,
    )

    assert report.deleted == ["act-bob/older"]
    assert [view for view, _ in report.failed] == ['act-alice/we"ird']


def test_the_unquotable_name_error_is_a_runtime_error():
    """What the test above rests on, stated directly so a change to the class
    fails here rather than as a stranded sweep."""
    assert issubclass(UnquotableBranchName, RuntimeError)


def test_a_disabled_window_ages_nothing_rather_than_ageing_and_discarding():
    """`select_stale` would return nothing anyway — but only after a
    `commit list` subprocess per view. On a shared graph carrying every
    developer's every branch that is a full scan on every scheduled run to
    reach a foregone conclusion."""
    asked: list[str] = []

    class _Counting(_FakeClient):
        def branch_last_write(self, name):
            asked.append(name)
            return super().branch_last_write(name)

    report = reap(_Counting(is_remote=False), graph="local", now=NOW, max_idle=0)
    assert asked == []
    assert report.scanned == 0
    assert report.stale == []


def test_the_role_refusal_outranks_a_disabled_window():
    """A job running with the wrong role is a misconfiguration the operator
    should hear about, even on a sweep that would have deleted nothing."""
    with pytest.raises(PermissionError):
        reap(
            _FakeClient(is_remote=True),
            graph="code-x",
            now=NOW,
            max_idle=0,
            apply=True,
            cfg=_cfg(),
        )


# ── Against the real binary ──────────────────────────────────────────────────


@requires_omnigraph
def test_last_write_comes_from_the_branchs_own_commits(tmp_path, monkeypatch):
    """The claim the whole scheme rests on: `branch list` gives bare names, and
    a branch's own last write is recoverable from `commit list --branch` by
    filtering on `manifest_branch`. A branch that only inherited its parent's
    commits must read as never-written, or every fresh view would look as old
    as the store."""
    import subprocess
    import time

    store = tmp_path / "t.omni"
    schema = tmp_path / "s.pg"
    schema.write_text("node Node {\n  slug: String @key\n}\n")
    query = tmp_path / "ins.gq"
    query.write_text("query ins($slug: String) {\n    insert Node { slug: $slug }\n}\n")

    binary = OmnigraphClient._find_binary()
    subprocess.run(
        [binary, "init", "--schema", str(schema), str(store)],
        check=True,
        capture_output=True,
    )
    client = OmnigraphClient(str(store), tmp_path)
    for name in ("act-alice/written", "act-bob/untouched"):
        subprocess.run(
            [
                binary,
                "branch",
                "create",
                *store_cli_args(f"file://{store}", binary=binary),
                name,
            ],
            check=True,
            capture_output=True,
        )

    before = time.time()
    OmnigraphClient(str(store), tmp_path, branch="act-alice/written").change(
        "ins.gq", "ins", {"slug": "a"}
    )

    assert set(client.list_branches()) == {
        "main",
        "act-alice/written",
        "act-bob/untouched",
    }
    written = client.branch_last_write("act-alice/written")
    assert written is not None
    assert before - 1 <= written <= time.time() + 1
    assert client.branch_last_write("act-bob/untouched") is None


@requires_omnigraph
def test_the_reaper_deletes_what_it_selected(tmp_path):
    """End to end against a real store: a view aged past the window is gone
    from `branch list` afterwards, and `main` and the fresh view are not."""
    import subprocess

    store = tmp_path / "t.omni"
    schema = tmp_path / "s.pg"
    schema.write_text("node Node {\n  slug: String @key\n}\n")
    query = tmp_path / "ins.gq"
    query.write_text("query ins($slug: String) {\n    insert Node { slug: $slug }\n}\n")

    binary = OmnigraphClient._find_binary()
    subprocess.run(
        [binary, "init", "--schema", str(schema), str(store)],
        check=True,
        capture_output=True,
    )
    for name in ("act-alice/stale", "act-bob/fresh"):
        subprocess.run(
            [
                binary,
                "branch",
                "create",
                *store_cli_args(f"file://{store}", binary=binary),
                name,
            ],
            check=True,
            capture_output=True,
        )
        OmnigraphClient(str(store), tmp_path, branch=name).change(
            "ins.gq", "ins", {"slug": name}
        )

    client = OmnigraphClient(str(store), tmp_path)
    # Both views were just written, so age the clock forward instead of the
    # store: a 30-day-later `now` makes both stale, and a window that only
    # `act-alice/stale` exceeds is unreachable without fabricating timestamps
    # the store has no way to accept.
    stale_at = client.branch_last_write("act-alice/stale")
    report = reap(
        client,
        graph="local",
        now=stale_at + 30 * DAY,
        max_idle=14,
        apply=True,
        cfg=_cfg(),
    )

    assert set(report.deleted) == {"act-alice/stale", "act-bob/fresh"}
    assert client.list_branches() == ["main"]


@requires_omnigraph
def test_unparseable_commit_list_raises_rather_than_reading_as_never_written(
    tmp_path, monkeypatch
):
    """`None` means "never written", which tells the reaper never to touch this
    view. Degrading a parse failure to `None` would turn a format change or a
    stray warning line into a reaper that reports success forever while sprawl
    grows — the failure mode with no symptom."""
    client = OmnigraphClient(str(tmp_path / "t.omni"), tmp_path)
    monkeypatch.setattr(
        OmnigraphClient, "_run", lambda self, *a, **k: "warning: something\n"
    )
    with pytest.raises(RuntimeError, match="non-JSON"):
        client.branch_last_write("act-alice/x")

    monkeypatch.setattr(OmnigraphClient, "_run", lambda self, *a, **k: '{"oops": 1}')
    with pytest.raises(RuntimeError, match="no commit array"):
        client.branch_last_write("act-alice/x")


@requires_omnigraph
def test_a_branch_client_does_not_leak_its_branch_into_commit_list(tmp_path):
    """`commit list` takes its own --branch. A client that injected the one it
    was constructed with would either duplicate the flag or silently answer
    about a different branch than the caller asked about."""
    import subprocess

    store = tmp_path / "t.omni"
    schema = tmp_path / "s.pg"
    schema.write_text("node Node {\n  slug: String @key\n}\n")

    binary = OmnigraphClient._find_binary()
    subprocess.run(
        [binary, "init", "--schema", str(schema), str(store)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            binary,
            "branch",
            "create",
            *store_cli_args(f"file://{store}", binary=binary),
            "other",
        ],
        check=True,
        capture_output=True,
    )
    branched = OmnigraphClient(str(store), tmp_path, branch="other")
    assert branched.branch_last_write("other") is None


def test_survey_skips_protected_views_entirely():
    """Not merely filtered out of the result — never aged. Ageing `main` costs
    a commit-log read per graph per sweep for an answer that cannot matter."""
    asked: list[str] = []

    client = SimpleNamespace(
        list_branches=lambda: ["main", "act-alice/x"],
        branch_last_write=lambda name: asked.append(name) or NOW,
    )
    reaper_module.survey(client, now=NOW, max_idle=14)
    assert asked == ["act-alice/x"]


def test_survey_ages_views_concurrently():
    """One `commit list` per view, serially, is what outgrew the CronJob's
    600s deadline on production's 309-view bridge graph. Each call waits at a
    barrier that opens only once `workers` calls are in flight together, so a
    serial survey breaks the barrier instead of passing."""
    workers = 4
    barrier = threading.Barrier(workers)

    def last_write(name):
        barrier.wait(timeout=5)
        return NOW

    client = SimpleNamespace(
        list_branches=lambda: [f"act-alice/v{i}" for i in range(workers)],
        branch_last_write=last_write,
    )
    ages, _ = reaper_module.survey(client, now=NOW, max_idle=14, workers=workers)
    assert len(ages) == workers


def test_a_concurrent_survey_pairs_each_view_with_its_own_last_write():
    """Completion order must not leak into the result: a view aged against
    its neighbour's timestamp is reaped, or kept, on someone else's evidence.
    Earlier views finish last here, so an order-of-completion bug shows."""
    names = [f"act-alice/v{i}" for i in range(6)]
    idle_days = {name: 30.0 - i for i, name in enumerate(names)}

    def last_write(name):
        time.sleep(0.01 * (len(names) - names.index(name)))
        return NOW - idle_days[name] * DAY

    client = SimpleNamespace(list_branches=lambda: names, branch_last_write=last_write)
    ages, _ = reaper_module.survey(client, now=NOW, max_idle=14, workers=3)

    assert [a.view for a in ages] == names
    assert {a.view: a.idle_days(NOW) for a in ages} == pytest.approx(idle_days)


def test_a_concurrent_survey_still_raises_on_a_failed_read():
    """The CLI turns a RuntimeError from the survey into `FAILED to survey`
    and a non-zero exit. Running the reads on a pool must not swallow it."""

    def last_write(name):
        if name == "act-alice/bad":
            raise RuntimeError("omnigraph commit list failed")
        return NOW

    client = SimpleNamespace(
        list_branches=lambda: ["act-alice/ok", "act-alice/bad", "act-bob/ok"],
        branch_last_write=last_write,
    )
    with pytest.raises(RuntimeError, match="commit list failed"):
        reaper_module.survey(client, now=NOW, max_idle=14, workers=3)


# ── Views left half made (omnigraph 0.17, format 18) ────────────────────────

# What omnigraph-server 0.17.1 answers for GET /commits on a view whose create
# was cut off between its row and its tree, as witan-core raises it.
# Reproduced by killing the server mid `branch create`; a cut-off `branch
# delete` answers `branch_deleted` the same way.
_NOT_READY = OmnigraphError(
    "omnigraph commit list failed:\nbranch 'act-alice/torn' is not ready: its "
    "create left no tree; delete it and create it again (HTTP 409, "
    "branch_not_ready)",
    code="branch_not_ready",
)


def test_a_half_made_view_is_selected_whatever_its_age():
    ages = [
        ViewAge(view="act-alice/torn", last_write=None, torn="branch_not_ready"),
        ViewAge(view="act-bob/gone", last_write=None, torn="branch_deleted"),
        _age("act-carol/fresh", 1),
        _age("act-dave/never", None),
        ViewAge(view="main", last_write=None, torn="branch_deleted"),
    ]
    stale = select_stale(ages, now=NOW, max_idle=14)
    assert _names(stale) == ["act-alice/torn", "act-bob/gone"]
    assert select_stale(ages, now=NOW, max_idle=0) == []


@pytest.mark.parametrize("workers", [1, 3])
def test_a_half_made_view_is_reaped_instead_of_aborting_the_survey(workers):
    """Its `commit list` refuses, and the survey raised the first failure:
    one half-made view stopped every sweep of its graph, and on a shared
    graph nothing else may delete it."""

    class _Torn(_FakeClient):
        def list_branches(self):
            return ["main", "act-alice/torn", "act-alice/ancient", "act-bob/fresh"]

        def branch_last_write(self, name):
            if name == "act-alice/torn":
                raise _NOT_READY
            return super().branch_last_write(name)

    client = _Torn(is_remote=True)
    report = reap(
        client,
        graph="code-x",
        now=NOW,
        max_idle=14,
        apply=True,
        cfg=_cfg(cfg_module.INDEX_ROLE_CI),
        workers=workers,
    )
    assert client.deleted == ["act-alice/torn", "act-alice/ancient"]
    assert report.stale[0].torn == "branch_not_ready"


def test_any_other_refusal_still_fails_the_survey():
    def last_write(name):
        raise OmnigraphError("omnigraph commit list failed", code="not_found")

    client = SimpleNamespace(
        list_branches=lambda: ["act-alice/x"], branch_last_write=last_write
    )
    with pytest.raises(OmnigraphError):
        reaper_module.survey(client, now=NOW, max_idle=14, workers=1)


def test_the_report_says_why_a_half_made_view_was_reaped(capsys):
    from witan_code.cli import _print_reap_report

    report = reaper_module.ReapReport(
        graph="code-x",
        now=NOW,
        scanned=2,
        stale=[
            ViewAge(view="act-alice/torn", last_write=None, torn="branch_not_ready"),
            _age("act-bob/old", 20),
        ],
        deleted=["act-alice/torn"],
    )
    _print_reap_report(report, idle=14)
    out = capsys.readouterr().out
    assert "code-x: 2 view(s), 1 idle ≥14d, 1 left half made" in out
    assert (
        "reaped act-alice/torn (owner act-alice, left half made, branch_not_ready)"
        in out
    )
    assert "stale  act-bob/old (owner act-bob, idle 20.0d)" in out


@pytest.mark.parametrize("healed", [True, False])
def test_a_local_half_made_view_is_aged_again_under_the_lock(healed):
    """An indexer on the same store heals a half-made view under the write
    lock and indexes onto it. One that did so after the survey has a healthy
    view the sweep must leave; one still half made is deleted, inside the
    lock its re-check ran under."""

    class _Local(_FakeClient):
        def __init__(self):
            super().__init__(is_remote=False)
            self.surveyed = False
            self.locked = 0
            self.events: list[tuple[str, int]] = []

        def list_branches(self):
            return ["main", "act-alice/torn"]

        @contextlib.contextmanager
        def hold_write_lock(self):
            self.locked += 1
            try:
                yield
            finally:
                self.locked -= 1

        def branch_last_write(self, name):
            self.events.append(("age", self.locked))
            if not self.surveyed or not healed:
                self.surveyed = True
                raise _NOT_READY
            return NOW - DAY

        def delete_branch(self, name):
            self.events.append(("delete", self.locked))
            super().delete_branch(name)

    client = _Local()
    report = reap(client, graph="code-x", now=NOW, max_idle=14, apply=True, cfg=_cfg())

    if healed:
        assert client.deleted == []
        assert report.spared == ["act-alice/torn"]
        assert client.events == [("age", 0), ("age", 1)]
    else:
        assert client.deleted == report.deleted == ["act-alice/torn"]
        assert client.events == [("age", 0), ("age", 1), ("delete", 1)]
