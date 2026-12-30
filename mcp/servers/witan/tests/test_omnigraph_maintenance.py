"""Tests for docker/omnigraph_maintenance.py and docker/omnigraph_plan_gate.py.

The maintenance window stops the data tier every night and removes cluster
locks, so the cases that matter are the ways it ends: the server is back, or
it is deliberately left down (a migration was armed, or the window's own lock
could not be removed), and no lock is removed that the window did not own.

The last section runs a window against the real binary on PATH and is skipped
before 0.16.
"""

from __future__ import annotations

import importlib.util
import itertools
import os
import signal
import sys
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from .test_omnigraph_server_entrypoint import (
    LEASE,
    REPO_ROOT,
    ROOT,
    FakeKubernetes,
    FakeOmnigraph,
    FakeServed,
    change_stub_schema,
    cluster_dir,  # noqa: F401  (fixture)
    config_dir,  # noqa: F401  (fixture)
    converge_with_memory_branches,
    drop_plan,
    entrypoint,
    pod,
    real_branch,
    real_env,
    real_lock,
    requires_omnigraph_server,
    requires_persisted_locks,
    serve_until_locked_then_stop,
)

BootRefused = entrypoint.BootRefused
KubernetesError = entrypoint.KubernetesError


def _load(name: str):
    # The scripts import the entrypoint by the name it is installed under,
    # which the entrypoint's own test module has already registered.
    spec = importlib.util.spec_from_file_location(
        name, REPO_ROOT / "docker" / f"{name}.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


maintenance = _load("omnigraph_maintenance")
plan_gate = _load("omnigraph_plan_gate")

DEPLOYMENT = "omnigraph-server"
SERVER_POD = "omnigraph-server-7d9f-abcde"
JOB_POD = "omnigraph-maintenance-28801-xk2p"
ARMED = maintenance.MIGRATION_ARMED_ANNOTATION
GRAPHS = ["council", "code-bridge"]


class FakeCluster(FakeKubernetes):
    """The Lease and pods, plus the server Deployment and its scale."""

    def __init__(self) -> None:
        super().__init__()
        self.pods = [pod(SERVER_POD)]
        self.replicas = 1
        self.annotations: dict[str, str] = {}
        self.deployment_version = 10
        self.scaled: list[int] = []
        self.pods_stop = True
        self.before_scale = None
        self.after_scale = None
        self.match_labels = {"app.kubernetes.io/name": "omnigraph-server"}

    def get_deployment(self, name: str) -> dict:
        assert name == DEPLOYMENT
        return {
            "metadata": {
                "name": name,
                "resourceVersion": str(self.deployment_version),
                "annotations": dict(self.annotations),
            },
            "spec": {
                "replicas": self.replicas,
                "selector": {"matchLabels": dict(self.match_labels)},
            },
        }

    def replace_scale(self, name: str, replicas: int, resource_version: str) -> dict:
        assert name == DEPLOYMENT
        if self.before_scale:
            hook, self.before_scale = self.before_scale, None
            hook()
        if resource_version != str(self.deployment_version):
            raise KubernetesError(409, "the object has been modified")
        self.deployment_version += 1
        self.replicas = replicas
        self.scaled.append(replicas)
        if replicas == 0 and self.pods_stop:
            self.pods = []
        if self.after_scale:
            hook, self.after_scale = self.after_scale, None
            hook()
        return {}

    def arm_migration(self) -> None:
        """Pulumi's arming update: replicas 0 and the annotation, together."""
        self.deployment_version += 1
        self.replicas = 0
        self.annotations[ARMED] = "true"


class FakeCli(FakeOmnigraph):
    """`FakeOmnigraph` plus `optimize` and `cleanup`, which keep a lock too."""

    def __init__(self, config, **kwargs) -> None:
        super().__init__(config, **kwargs)
        self.maintained: list[list[str]] = []
        self.fails: set[str] = set()
        self.during: dict[str, object] = {}
        self.lock_output: str | None = None
        self._op_ids = (f"01GRAPHOP{n}" for n in itertools.count(1))

    def __call__(
        self,
        args: list[str],
        lease,
        timeout_seconds=None,
        interrupt=None,
        terminated=None,
    ) -> object:
        if args[0] not in ("optimize", "cleanup"):
            if terminated is not None and terminated.remaining() <= 0:
                # run_omnigraph stops a command at the end of the budget.
                self.calls.append(args[1:])
                msg = "outlasted the cleanup budget after SIGTERM"
                raise entrypoint.CommandTimedOut(msg)
            if self.lock_output is not None and args[1] == "plan":
                self.calls.append(args[1:])
                return entrypoint.CommandResult(0, self.lock_output)
            return super().__call__(args, lease)
        graph = args[args.index("--graph") + 1]
        assert args[1:3] == ["--target", ROOT], args
        if self.lock:
            return self._result(1, {"error": "state_lock_held"})
        self.maintained.append([args[0], graph, *args[5:]])
        self.lock = {"id": next(self._op_ids), "operation": "graph_operation"}
        hook = self.during.pop(graph, None)
        if hook:
            hook()
        if interrupt:
            # The real one polls this about once a second while the command runs.
            interrupt()
        return self._result(1 if graph in self.fails else 0, {})


@pytest.fixture
def kube(monkeypatch) -> FakeCluster:
    fake = FakeCluster()
    monkeypatch.setattr(entrypoint.KubernetesApi, "in_cluster", lambda: fake)
    monkeypatch.setattr(entrypoint, "PEER_POLL_SECONDS", 0)
    monkeypatch.setattr(maintenance, "LEASE_WAIT_SECONDS", 0)
    monkeypatch.setattr(maintenance, "LEASE_RETRY_SECONDS", 0)
    return fake


@pytest.fixture
def cli(monkeypatch, config_dir) -> FakeCli:  # noqa: F811
    fake = FakeCli(config_dir, lock={"id": "01SERVE", "operation": "serve"})
    monkeypatch.setattr(entrypoint, "run_omnigraph", fake)
    return fake


@pytest.fixture
def env(tmp_path, config_dir) -> dict[str, str]:  # noqa: F811
    (tmp_path / "cluster.yaml").write_text(
        yaml.safe_dump(
            {"storage": ROOT, "graphs": {graph: {} for graph in GRAPHS}},
            sort_keys=False,
        )
    )
    return {
        "OMNIGRAPH_CLUSTER_DIR": str(tmp_path),
        "OMNIGRAPH_SERVER_DEPLOYMENT": DEPLOYMENT,
        "OMNIGRAPH_UNLOCK_LEASE": LEASE,
        "POD_NAME": JOB_POD,
        "OMNIGRAPH_CLEANUP_OLDER_THAN": "30d",
        "OMNIGRAPH_WINDOW_SECONDS": "1500",
        "OMNIGRAPH_SERVER_STOP_SECONDS": "0",
    }


# ── A whole window ───────────────────────────────────────────────────────────


def test_a_window_stops_the_server_maintains_every_graph_and_restores(kube, cli, env):
    assert maintenance.main(env) == 0
    assert kube.scaled == [0, 1]
    assert cli.maintained == [
        ["optimize", "council", "--claim"],
        ["optimize", "code-bridge", "--claim"],
    ]
    assert cli.unlocked == ["01SERVE", "01GRAPHOP1", "01GRAPHOP2"]
    assert cli.lock is None
    assert kube.spec["holderIdentity"] == ""


def test_the_recorded_replica_count_is_what_is_restored(kube, cli, env):
    kube.replicas = 2
    assert maintenance.main(env) == 0
    assert kube.scaled == [0, 2]


def test_cleanup_follows_optimize_on_its_day(kube, cli, env):
    today = str(datetime.now(UTC).isoweekday())
    assert maintenance.main({**env, "OMNIGRAPH_CLEANUP_ISO_WEEKDAY": today}) == 0
    retention = ["--older-than", "30d", "--confirm", "--yes", "--claim"]
    assert cli.maintained[:2] == [
        ["optimize", "council", "--claim"],
        ["optimize", "code-bridge", "--claim"],
    ]
    assert sorted(cli.maintained[2:]) == [
        ["cleanup", "code-bridge", *retention],
        ["cleanup", "council", *retention],
    ]
    assert cli.lock is None


def test_cleanup_keeps_a_count_instead_of_an_age(kube, cli, env):
    today = str(datetime.now(UTC).isoweekday())
    env = {k: v for k, v in env.items() if k != "OMNIGRAPH_CLEANUP_OLDER_THAN"}
    keep_one = {**env, "OMNIGRAPH_CLEANUP_KEEP": "1"}
    assert maintenance.main({**keep_one, "OMNIGRAPH_CLEANUP_ISO_WEEKDAY": today}) == 0
    assert sorted(cli.maintained[2:]) == [
        ["cleanup", "code-bridge", "--keep", "1", "--confirm", "--yes", "--claim"],
        ["cleanup", "council", "--keep", "1", "--confirm", "--yes", "--claim"],
    ]


def test_every_maintenance_command_names_the_actor(kube, cli, env):
    """0.16 judges direct maintenance on a cluster graph by its policy, which
    denies a command that names no actor (upstream #1423)."""
    today = str(datetime.now(UTC).isoweekday())
    acting = {
        **env,
        "OMNIGRAPH_MAINTENANCE_ACTOR": "svc-witan-admin",
        "OMNIGRAPH_CLEANUP_ISO_WEEKDAY": today,
    }
    assert maintenance.main(acting) == 0
    assert len(cli.maintained) == 4
    assert all(
        command[2:4] == ["--as", "svc-witan-admin"] for command in cli.maintained
    )


def test_policy_without_an_actor_fails_before_the_server_stops(kube, cli, env):
    """Every graph's optimize and cleanup would be refused, with the server
    stopped for nothing."""
    config = Path(env["OMNIGRAPH_CLUSTER_DIR"])
    (config / "memory.policy.yaml").write_text("version: 1\n")
    with pytest.raises(ValueError, match="OMNIGRAPH_MAINTENANCE_ACTOR"):
        maintenance.main(env)
    assert kube.scaled == []
    assert cli.calls == []


@pytest.mark.parametrize(
    ("keep", "older_than"),
    [
        ("", ""),
        ("1", "2d"),
        ("0", ""),
        ("-1", ""),
        ("x", ""),
        ("²", ""),
        ("4294967296", ""),
    ],
)
def test_an_invalid_cleanup_retention_fails_before_the_server_stops(
    kube, cli, env, keep, older_than
):
    retention = {
        "OMNIGRAPH_CLEANUP_KEEP": keep,
        "OMNIGRAPH_CLEANUP_OLDER_THAN": older_than,
    }
    with pytest.raises(ValueError, match="OMNIGRAPH_CLEANUP_KEEP"):
        maintenance.main({**env, **retention})
    assert kube.scaled == []
    assert cli.calls == []


def test_cleanup_runs_on_a_day_in_a_list(kube, cli, env):
    today = datetime.now(UTC).isoweekday()
    days = ",".join(str(day) for day in {today, today % 7 + 1})
    assert maintenance.main({**env, "OMNIGRAPH_CLEANUP_ISO_WEEKDAY": days}) == 0
    assert [step[0] for step in cli.maintained] == ["optimize"] * 2 + ["cleanup"] * 2


def test_cleanup_does_not_run_on_another_day(kube, cli, env):
    today = datetime.now(UTC).isoweekday()
    others = ",".join(str(day) for day in range(1, 8) if day != today)
    assert maintenance.main({**env, "OMNIGRAPH_CLEANUP_ISO_WEEKDAY": others}) == 0
    assert [step[0] for step in cli.maintained] == ["optimize", "optimize"]


def test_cleanup_never_runs_without_a_day(kube, cli, env):
    assert maintenance.main(env) == 0
    assert maintenance.main({**env, "OMNIGRAPH_CLEANUP_ISO_WEEKDAY": ""}) == 0
    assert [step[0] for step in cli.maintained] == ["optimize"] * 4


@pytest.mark.parametrize(
    ("value", "weekdays"),
    [
        ("7", {7}),
        ("1,2,3,4,5,6,7", set(range(1, 8))),
        ("6, 7", {6, 7}),
        ("", set()),
        (" ", set()),
    ],
)
def test_cleanup_weekdays_parse(value, weekdays):
    assert maintenance.parse_iso_weekdays(value) == weekdays


@pytest.mark.parametrize("value", ["0", "8", "x", "1,1", "1,,2", "-1"])
def test_an_invalid_cleanup_weekday_fails_before_the_server_stops(
    kube, cli, env, value
):
    with pytest.raises(ValueError, match="ISO weekday"):
        maintenance.main({**env, "OMNIGRAPH_CLEANUP_ISO_WEEKDAY": value})
    assert kube.scaled == []
    assert cli.calls == []


def _first_cleaned_on(days, weekdays, kube, cli, env, monkeypatch) -> list[str]:
    class Day(datetime):
        day = days[0]

        @classmethod
        def now(cls, tz=None):
            return datetime.combine(cls.day, datetime.min.time(), tzinfo=tz)

    monkeypatch.setattr(maintenance, "datetime", Day)
    first_cleaned = []
    for night, Day.day in enumerate(days):
        cli.maintained.clear()
        cli.lock = {"id": f"01SERVE{night}", "operation": "serve"}
        kube.pods = [pod(SERVER_POD)]
        assert maintenance.main({**env, "OMNIGRAPH_CLEANUP_ISO_WEEKDAY": weekdays}) == 0
        first_cleaned.append(next(s[1] for s in cli.maintained if s[0] == "cleanup"))
    return first_cleaned


def test_the_cleanup_pass_starts_one_graph_further_each_night(
    kube, cli, env, monkeypatch
):
    """A night that runs out must not leave the same graph uncleaned again.

    Two nights in one ISO week (Monday and Tuesday of week 43), so a rotation
    keyed on the ISO week would start both at the same graph and fail this.
    """
    first_cleaned = _first_cleaned_on(
        [date(2026, 10, 19), date(2026, 10, 20)],
        "1,2,3,4,5,6,7",
        kube,
        cli,
        env,
        monkeypatch,
    )
    assert sorted(first_cleaned) == sorted(GRAPHS)


def test_a_weekly_cleanup_still_rotates(kube, cli, env, monkeypatch):
    """Seven graphs and a step of 7 days would start at the same one weekly."""
    graphs = [f"g{n}" for n in range(7)]
    (Path(env["OMNIGRAPH_CLUSTER_DIR"]) / "cluster.yaml").write_text(
        yaml.safe_dump({"storage": ROOT, "graphs": {graph: {} for graph in graphs}})
    )
    sundays = [date(2026, 10, 18) + timedelta(weeks=week) for week in range(7)]
    first_cleaned = _first_cleaned_on(sundays, "7", kube, cli, env, monkeypatch)
    assert sorted(first_cleaned) == sorted(graphs)


def test_consecutive_cleanup_nights_are_counted_one_apart():
    weekdays = frozenset({1, 4})
    nights = [
        maintenance.cleanup_nights_before(
            date(2026, 10, 19) + timedelta(days=n), weekdays
        )
        for n in range(14)
        if (date(2026, 10, 19) + timedelta(days=n)).isoweekday() in weekdays
    ]
    assert nights == list(range(nights[0], nights[0] + 4))


# ── Windows that do not open ─────────────────────────────────────────────────


def test_an_armed_migration_skips_the_window(kube, cli, env):
    kube.annotations[ARMED] = "true"
    assert maintenance.main(env) == 0
    assert kube.scaled == []
    assert kube.spec == {}
    assert cli.calls == []


def test_a_deployment_already_at_zero_skips_the_window(kube, cli, env):
    kube.replicas = 0
    assert maintenance.main(env) == 0
    assert kube.scaled == []
    assert kube.spec == {}


def test_a_lease_still_held_after_the_wait_fails_the_run(kube, cli, env):
    kube.hold_as(f"{SERVER_POD}#1f", renewed_ago=5)
    assert maintenance.main(env) == 1
    assert kube.scaled == []
    assert kube.spec["holderIdentity"] == f"{SERVER_POD}#1f"
    assert cli.calls == []


def test_the_window_waits_out_the_lease_of_a_server_that_just_booted(
    kube, cli, env, monkeypatch
):
    """The entrypoint does not release the Lease at exec; it expires."""
    monkeypatch.setattr(maintenance, "LEASE_WAIT_SECONDS", 30)
    kube.hold_as(f"{SERVER_POD}#1f", renewed_ago=64.9)
    assert maintenance.main(env) == 0
    assert kube.scaled == [0, 1]


def test_a_selector_this_cannot_render_exactly_opens_no_window(kube, cli, env):
    """A selector that missed the pods would show a running server as stopped."""
    kube.match_labels = {}
    assert maintenance.main(env) == 1
    assert kube.scaled == []
    assert kube.spec == {}
    assert cli.calls == []


def test_a_deployment_changed_since_it_was_read_is_not_scaled(kube, cli, env):
    kube.before_scale = kube.arm_migration
    assert maintenance.main(env) == 1
    assert kube.scaled == []
    assert cli.calls == []
    assert kube.spec["holderIdentity"] == ""


# ── Windows cut short ────────────────────────────────────────────────────────


def test_a_failed_graph_does_not_cost_the_others_their_maintenance(kube, cli, env):
    cli.fails = {"council"}
    assert maintenance.main(env) == 1
    assert [step[1] for step in cli.maintained] == GRAPHS
    assert cli.lock is None
    assert kube.scaled == [0, 1]


def test_a_server_that_does_not_stop_keeps_its_lock_and_is_scaled_back(kube, cli, env):
    kube.pods_stop = False
    assert maintenance.main(env) == 1
    assert cli.unlocked == []
    assert cli.maintained == []
    assert kube.scaled == [0, 1]


@pytest.mark.parametrize("operation", ["deployment", "graph_operation"])
def test_a_lock_the_server_did_not_leave_is_never_removed(kube, cli, env, operation):
    """Not on the way in, and not by the close either."""
    cli.lock = {"id": "01OTHER", "operation": operation}
    assert maintenance.main(env) == 1
    assert cli.unlocked == []
    assert cli.maintained == []
    assert cli.lock == {"id": "01OTHER", "operation": operation}
    assert kube.scaled == [0, 1]


def test_a_scale_down_whose_response_was_lost_is_still_restored(kube, cli, env):
    def lose_response() -> None:
        raise KubernetesError(None, "timed out")

    kube.after_scale = lose_response
    assert maintenance.main(env) == 1
    assert kube.scaled == [0, 1]
    assert cli.unlocked == []


def test_a_window_past_its_deadline_starts_nothing_and_restores(kube, cli, env):
    assert maintenance.main({**env, "OMNIGRAPH_WINDOW_SECONDS": "0"}) == 1
    assert cli.maintained == []
    assert cli.unlocked == ["01SERVE"]
    assert kube.scaled == [0, 1]


def test_sigterm_mid_command_releases_that_commands_lock_and_restores(kube, cli, env):
    cli.during["council"] = lambda: os.kill(os.getpid(), signal.SIGTERM)
    assert maintenance.main(env) == 1
    assert cli.maintained == [["optimize", "council", "--claim"]]
    assert cli.unlocked == ["01SERVE", "01GRAPHOP1"]
    assert cli.lock is None
    assert kube.scaled == [0, 1]
    assert kube.spec["holderIdentity"] == ""


def test_a_lost_lease_leaves_the_lock_and_the_server_down(kube, cli, env):
    """Nothing shows the lock is still this window's, so nothing removes it."""
    cli.during["council"] = lambda: kube.hold_as("operator#aa", renewed_ago=0)
    assert maintenance.main(env) == 1
    assert cli.unlocked == ["01SERVE"]
    assert cli.lock == {"id": "01GRAPHOP1", "operation": "graph_operation"}
    assert kube.scaled == [0]
    assert kube.spec["holderIdentity"] == "operator#aa"


def test_sigterm_before_the_scale_down_stops_nothing(kube, cli, env, monkeypatch):
    acquire = entrypoint.UnlockLease.acquire

    def acquire_then_sigterm(self) -> None:
        acquire(self)
        os.kill(os.getpid(), signal.SIGTERM)

    monkeypatch.setattr(entrypoint.UnlockLease, "acquire", acquire_then_sigterm)
    assert maintenance.main(env) == 1
    assert kube.scaled == []
    assert cli.calls == []
    assert kube.spec["holderIdentity"] == ""


def test_an_unreadable_lock_state_at_close_leaves_the_server_down(kube, cli, env):
    """Logged and exited 1, with the Lease released, not a traceback."""

    def break_lock_read() -> None:
        cli.lock_output = "<html>503</html>"
        raise maintenance.WindowTerminated

    cli.during["council"] = break_lock_read
    assert maintenance.main(env) == 1
    assert kube.scaled == [0]
    assert kube.spec["holderIdentity"] == ""


def sigterm_with_budget(env, monkeypatch, budget: float) -> dict[str, str]:
    """``env`` with a pod grace that leaves the close ``budget`` seconds."""
    monkeypatch.setattr(entrypoint, "SIGTERM_STOP_SECONDS", 0)
    grace = maintenance.SIGTERM_CLOSE_MARGIN_SECONDS + budget
    return {**env, "OMNIGRAPH_TERMINATION_GRACE_SECONDS": str(grace)}


def test_the_close_budget_is_the_pods_grace_less_the_margin(kube, cli, env):
    margin = maintenance.SIGTERM_CLOSE_MARGIN_SECONDS
    assert maintenance.Settings.from_env(env).close_seconds == (
        maintenance.DEFAULT_TERMINATION_GRACE_SECONDS - margin
    )
    settings = maintenance.Settings.from_env(
        {**env, "OMNIGRAPH_TERMINATION_GRACE_SECONDS": "300"}
    )
    assert settings.close_seconds == 300 - margin


def test_a_grace_too_short_to_close_fails_before_the_server_stops(kube, cli, env):
    short = {**env, "OMNIGRAPH_TERMINATION_GRACE_SECONDS": "45"}
    with pytest.raises(ValueError, match="OMNIGRAPH_TERMINATION_GRACE_SECONDS=45"):
        maintenance.main(short)
    assert kube.scaled == []
    assert cli.calls == []


def test_a_close_past_its_budget_leaves_the_lock_and_the_server_down(
    kube, cli, env, monkeypatch
):
    """The lock read after SIGTERM is bounded by the grace, not its own 60s."""

    def sigterm_then_use_up_the_budget() -> None:
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(0.05)

    cli.during["council"] = sigterm_then_use_up_the_budget
    assert maintenance.main(sigterm_with_budget(env, monkeypatch, 0.01)) == 1
    assert cli.unlocked == ["01SERVE"]
    assert cli.lock == {"id": "01GRAPHOP1", "operation": "graph_operation"}
    assert kube.scaled == [0]
    assert kube.spec["holderIdentity"] == ""


def test_the_restore_after_sigterm_stops_retrying_at_the_budget(
    kube, cli, env, monkeypatch
):
    attempts = []

    def unreachable(name: str, replicas: int, resource_version: str) -> dict:
        attempts.append(replicas)
        time.sleep(0.2)
        raise KubernetesError(None, "connection refused")

    def sigterm_then_lose_the_api() -> None:
        os.kill(os.getpid(), signal.SIGTERM)
        kube.replace_scale = unreachable

    cli.during["council"] = sigterm_then_lose_the_api
    assert maintenance.main(sigterm_with_budget(env, monkeypatch, 0.5)) == 1
    assert cli.lock is None
    assert 0 < len(attempts) < maintenance.RESTORE_ATTEMPTS


# ── The restore ──────────────────────────────────────────────────────────────


def test_a_migration_armed_during_the_window_is_not_scaled_back_up(kube, cli, env):
    cli.during["council"] = kube.arm_migration
    assert maintenance.main(env) == 0
    assert kube.scaled == [0]
    assert kube.replicas == 0
    assert cli.lock is None


def test_an_arm_between_the_restores_read_and_write_is_seen(kube, cli, env):
    cli.during["code-bridge"] = lambda: setattr(
        kube, "before_scale", kube.arm_migration
    )
    assert maintenance.main(env) == 0
    assert kube.scaled == [0]
    assert kube.replicas == 0


def test_a_deployment_someone_else_scaled_up_is_left_alone(kube, cli, env):
    def scale_up() -> None:
        kube.deployment_version += 1
        kube.replicas = 3

    cli.during["code-bridge"] = scale_up
    assert maintenance.main(env) == 0
    assert kube.scaled == [0]
    assert kube.replicas == 3


def test_the_restore_retries_an_unreachable_api(kube, cli, env):
    def fail_once() -> None:
        raise KubernetesError(None, "connection refused")

    cli.during["code-bridge"] = lambda: setattr(kube, "before_scale", fail_once)
    assert maintenance.main(env) == 0
    assert kube.scaled == [0, 1]


def test_a_restore_that_never_succeeds_fails_the_run(kube, cli, env, monkeypatch):
    """The Job must not report success with the server still down."""
    monkeypatch.setattr(maintenance, "RESTORE_ATTEMPTS", 3)
    real_scale = kube.replace_scale

    def refuse_scale_up(name: str, replicas: int, resource_version: str) -> dict:
        if replicas:
            raise KubernetesError(None, "connection refused")
        return real_scale(name, replicas, resource_version)

    kube.replace_scale = refuse_scale_up
    assert maintenance.main(env) == 1
    assert kube.scaled == [0]
    assert cli.lock is None


# ── Running a command ────────────────────────────────────────────────────────


def test_a_command_is_stopped_when_its_interrupt_raises(tmp_path, monkeypatch):
    """What SIGTERM does to a running optimize: the child exits first."""
    stopped = tmp_path / "stopped"
    fake = tmp_path / "omnigraph"
    fake.write_text(
        f"#!/bin/sh\ntrap 'touch {stopped}; exit 143' TERM\nsleep 60 &\nwait\n"
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    def interrupt() -> None:
        raise maintenance.WindowTerminated

    started = time.monotonic()
    with pytest.raises(maintenance.WindowTerminated):
        entrypoint.run_omnigraph(
            ["optimize"], entrypoint.NoPeers(may_unlock=True), interrupt=interrupt
        )
    assert stopped.exists()
    assert time.monotonic() - started < 10


def test_a_command_past_its_timeout_is_stopped(tmp_path, monkeypatch):
    stopped = tmp_path / "stopped"
    fake = tmp_path / "omnigraph"
    fake.write_text(
        f"#!/bin/sh\ntrap 'touch {stopped}; exit 143' TERM\nsleep 60 &\nwait\n"
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    started = time.monotonic()
    with pytest.raises(entrypoint.CommandTimedOut, match="did not finish in 1s"):
        entrypoint.run_omnigraph(
            ["optimize"], entrypoint.NoPeers(may_unlock=True), timeout_seconds=1
        )
    assert stopped.exists()
    assert time.monotonic() - started < 10


def test_a_command_after_sigterm_ends_with_the_budget(tmp_path, monkeypatch):
    """Its own timeout and the 30s stop give way to what the grace has left."""
    fake = tmp_path / "omnigraph"
    # Ignores SIGTERM, so only SIGKILL at the end of the budget ends it.
    fake.write_text("#!/bin/sh\ntrap '' TERM\nsleep 60 &\nwait\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    terminated = entrypoint.Termination(1)
    terminated.note()
    started = time.monotonic()
    with pytest.raises(entrypoint.CommandTimedOut, match="cleanup budget"):
        entrypoint.run_omnigraph(
            ["cluster", "status"],
            entrypoint.NoPeers(may_unlock=True),
            timeout_seconds=60,
            terminated=terminated,
        )
    assert time.monotonic() - started < 5


def test_a_command_is_not_started_once_the_budget_is_spent(tmp_path, monkeypatch):
    """A fast force-unlock must not run in the margin left for the exit."""
    ran = tmp_path / "ran"
    fake = tmp_path / "omnigraph"
    fake.write_text(f"#!/bin/sh\ntouch {ran}\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    terminated = entrypoint.Termination(0)
    terminated.note()
    with pytest.raises(entrypoint.CommandTimedOut, match="cleanup budget"):
        entrypoint.run_omnigraph(
            ["cluster", "force-unlock", "01LOCK"],
            entrypoint.NoPeers(may_unlock=True),
            timeout_seconds=60,
            terminated=terminated,
        )
    assert not ran.exists()


def test_the_storage_root_defaults_to_the_config_directory(tmp_path):
    (tmp_path / "cluster.yaml").write_text(yaml.safe_dump({"graphs": {"memory": {}}}))
    assert entrypoint.cluster_layout(tmp_path) == (str(tmp_path), ["memory"])


# ── The plan gate ────────────────────────────────────────────────────────────


@pytest.fixture
def gate_cli(monkeypatch, config_dir):  # noqa: F811
    def install(**kwargs) -> FakeOmnigraph:
        fake = FakeOmnigraph(config_dir, **kwargs)
        monkeypatch.setattr(entrypoint, "run_omnigraph", fake)
        return fake

    return install


def test_the_gate_passes_a_plan_the_boot_would_apply(gate_cli, tmp_path):
    fake = gate_cli(lock={"id": "01SERVE", "operation": "serve"})
    assert plan_gate.main({"OMNIGRAPH_CLUSTER_DIR": str(tmp_path)}) == 0
    assert fake.commands == ["plan"]
    assert fake.lock == {"id": "01SERVE", "operation": "serve"}


def test_the_gate_fails_on_a_graph_removal_that_is_not_allow_listed(gate_cli, tmp_path):
    removal = {
        "ok": True,
        "diagnostics": [],
        "changes": [{"resource": "graph.bridge", "operation": "delete"}],
    }
    fake = gate_cli(plan=removal)
    env = {"OMNIGRAPH_CLUSTER_DIR": str(tmp_path)}
    assert plan_gate.main(env) == 1
    assert plan_gate.main({**env, "OMNIGRAPH_GRAPH_REMOVAL_ALLOWLIST": "bridge"}) == 0
    assert fake.commands == ["plan", "plan"]


def test_the_gate_fails_on_a_schema_drop_that_is_not_allow_listed(
    gate_cli, tmp_path, capsys
):
    drop = {
        "ok": True,
        "diagnostics": [],
        "changes": [
            {
                "resource": "schema.council",
                "operation": "update",
                "migration": {
                    "supported": True,
                    "steps": [
                        {
                            "kind": "drop_type",
                            "type_kind": "node",
                            "name": "ExternalRef",
                        }
                    ],
                },
            }
        ],
    }
    gate_cli(plan=drop)
    env = {"OMNIGRAPH_CLUSTER_DIR": str(tmp_path)}
    assert plan_gate.main(env) == 1
    assert "council:ExternalRef" in capsys.readouterr().err
    allowed = {**env, "OMNIGRAPH_SCHEMA_DROP_ALLOWLIST": "council:ExternalRef"}
    assert plan_gate.main(allowed) == 0


SERVING = {"id": "01SERVE", "operation": "serve"}


@pytest.fixture
def gate_views(monkeypatch, config_dir, tmp_path):  # noqa: F811
    """A served root whose code graph has a view blocking its schema change.

    :returns: the scripted CLI, whose branches the serving pod's API reads and
        deletes, and the gate's environment with that graph allow-listed.
    """
    (tmp_path / "cluster.yaml").write_text(
        yaml.safe_dump(
            {
                "storage": ROOT,
                "graphs": {
                    "council": {"schema": "./schema.pg"},
                    "code-a": {"schema": "./code-schema.pg"},
                },
            }
        )
    )
    fake = FakeOmnigraph(
        config_dir,
        lock=dict(SERVING),
        branches={"code-a": ["act-1/feat"]},
        schema_changes=["code-a"],
    )
    monkeypatch.setattr(entrypoint, "run_omnigraph", fake)
    monkeypatch.setattr(plan_gate, "ServedGraphs", lambda url, token: FakeServed(fake))
    monkeypatch.setattr(plan_gate, "view_drop_token", lambda env: "t3")
    env = {
        "OMNIGRAPH_CLUSTER_DIR": str(tmp_path),
        "OMNIGRAPH_VIEW_DROP_SERVER_URL": "http://omnigraph-server:8080",
        "OMNIGRAPH_BRANCH_DROP_ALLOWLIST": "code-a",
    }
    return fake, env


def test_the_gate_drops_views_through_the_serving_pod(gate_views):
    fake, env = gate_views
    assert plan_gate.main({**env, "OMNIGRAPH_BRANCH_DROP_ALLOWLIST": ""}) == 1
    assert fake.branches == {"code-a": ["act-1/feat"]}

    assert plan_gate.main(env) == 0
    assert fake.deleted == [("code-a", "act-1/feat")]
    # Served writes: the serving pod's lock is untouched.
    assert fake.lock == SERVING
    assert fake.commands == ["plan", "plan", "plan"]


def test_the_gate_leaves_the_views_to_the_boot_when_the_pod_is_down(gate_views):
    fake, env = gate_views
    fake.unavailable = True
    assert plan_gate.main(env) == 0
    assert fake.branches == {"code-a": ["act-1/feat"]}


def test_the_gate_fails_when_a_serving_pod_cannot_list_the_views(gate_views, capsys):
    """A 5xx from a pod that is up: a drop could be hidden, and it can stay up."""
    fake, env = gate_views
    fake.unavailable = fake.healthy = True
    assert plan_gate.main(env) == 1
    assert "connection refused" in capsys.readouterr().err
    assert fake.branches == {"code-a": ["act-1/feat"]}


def write_views_after_each_drop(fake, monkeypatch, *names: str) -> None:
    """CI writes the next of ``names`` as each round's deletes finish."""
    pending = list(names)
    drop = plan_gate.drop_branch_views

    def drop_then_index(*args) -> None:
        drop(*args)
        if pending:
            fake.branches["code-a"].append(pending.pop(0))

    monkeypatch.setattr(plan_gate, "drop_branch_views", drop_then_index)


def test_the_gate_drops_a_view_written_during_the_deletes(gate_views, monkeypatch):
    fake, env = gate_views
    write_views_after_each_drop(fake, monkeypatch, "ci/late")
    assert plan_gate.main(env) == 0
    assert fake.branches == {"code-a": []}


def test_the_gate_fails_on_a_drop_a_late_view_was_hiding(
    gate_views, monkeypatch, capsys
):
    fake, env = gate_views
    fake.hidden_refusal = drop_plan()
    write_views_after_each_drop(fake, monkeypatch, "ci/late")
    assert plan_gate.main(env) == 1
    assert "council:ExternalRef" in capsys.readouterr().err


def test_the_gate_fails_when_views_outlast_its_rounds(gate_views, monkeypatch, capsys):
    fake, env = gate_views
    names = [f"ci/{n}" for n in range(plan_gate.VIEW_DROP_ROUNDS)]
    write_views_after_each_drop(fake, monkeypatch, *names)
    assert plan_gate.main(env) == 1
    assert "still get new branch views" in capsys.readouterr().err


def test_the_gate_fails_when_a_pod_that_answered_stops(gate_views, monkeypatch):
    fake, env = gate_views

    def stop(*args) -> None:
        raise entrypoint.ServerUnavailable("HTTP 503")

    monkeypatch.setattr(plan_gate, "drop_branch_views", stop)
    assert plan_gate.main(env) == 1
    assert fake.branches == {"code-a": ["act-1/feat"]}


def test_the_gate_fails_on_branches_of_a_graph_that_is_not_allow_listed(gate_views):
    """The view-drop actor cannot read council, so its branch shows up as the
    refusal that outlasts the drop. The views were caches; council's stays."""
    fake, env = gate_views
    fake.branches["council"] = ["wip"]
    fake.schema_changes = ["council", "code-a"]
    assert plan_gate.main(env) == 1
    assert fake.branches == {"council": ["wip"], "code-a": []}


def test_the_gate_fails_on_a_refusal_the_drop_uncovers(gate_views):
    """The old pod still serves when this shows up, rather than a boot."""
    fake, env = gate_views
    fake.hidden_refusal = {
        "ok": False,
        "diagnostics": [{"code": "schema_migration_unsupported", "severity": "error"}],
        "changes": [],
    }
    assert plan_gate.main(env) == 1
    assert fake.branches == {"code-a": []}


# ── The real binary ──────────────────────────────────────────────────────────


@requires_persisted_locks
@requires_omnigraph_server
def test_real_window_takes_the_serve_lock_maintains_and_leaves_no_lock(
    cluster_dir,  # noqa: F811
    monkeypatch,
):
    env = real_env(cluster_dir)
    entrypoint.converge(cluster_dir, env, entrypoint.NoPeers(may_unlock=True))
    serve_until_locked_then_stop(cluster_dir, env, crash=True)
    assert real_lock(cluster_dir)["lock_operation"] == "serve"

    kube = FakeCluster()
    monkeypatch.setattr(entrypoint.KubernetesApi, "in_cluster", lambda: kube)
    status = maintenance.main(
        {
            "OMNIGRAPH_CLUSTER_DIR": str(cluster_dir),
            "OMNIGRAPH_SERVER_DEPLOYMENT": DEPLOYMENT,
            "OMNIGRAPH_UNLOCK_LEASE": LEASE,
            "POD_NAME": JOB_POD,
            "OMNIGRAPH_CLEANUP_OLDER_THAN": "30d",
            "OMNIGRAPH_CLEANUP_ISO_WEEKDAY": str(datetime.now(UTC).isoweekday()),
            "OMNIGRAPH_WINDOW_SECONDS": "300",
            "OMNIGRAPH_MAINTENANCE_ACTOR": "svc-witan-admin",
        }
    )
    assert status == 0
    assert kube.scaled == [0, 1]
    assert real_lock(cluster_dir)["locked"] is False
    # The server boots on the root the window left.
    entrypoint.converge(cluster_dir, env, entrypoint.NoPeers(may_unlock=True))
    serve_until_locked_then_stop(cluster_dir, env)


def real_gate(config: Path, *memory_branches: str) -> tuple[int, int, list]:
    """The gate's verdict without and with code-example allow-listed, run
    beside a real server it deletes views through, and the views left."""
    env = {**real_env(config), "OMNIGRAPH_CLUSTER_DIR": str(config)}
    converge_with_memory_branches(config, env, *memory_branches)
    real_branch(config, "code-example", "act-alice/feat_x")
    change_stub_schema(config)
    lease = entrypoint.NoPeers(may_unlock=True)
    # The serving pod, as the Deployment's would be during a deploy.
    with entrypoint.loopback_server(
        config, env, lease, entrypoint.Termination(30)
    ) as served:
        env["OMNIGRAPH_VIEW_DROP_SERVER_URL"] = served.base_url
        without = plan_gate.main(env)
        with_drop = plan_gate.main(
            {**env, "OMNIGRAPH_BRANCH_DROP_ALLOWLIST": "code-example"}
        )
        left = served.branches("code-example")
    assert real_lock(config)["locked"] is False
    return without, with_drop, left


@requires_persisted_locks
@requires_omnigraph_server
def test_real_gate_drops_code_graph_views_through_the_serving_pod(
    cluster_dir,  # noqa: F811
):
    assert real_gate(cluster_dir) == (1, 0, [])


@requires_persisted_locks
@requires_omnigraph_server
def test_real_gate_fails_on_a_memory_branch(
    cluster_dir,  # noqa: F811
):
    """The memory branch outlasts the views' drop, while the old pod serves."""
    assert real_gate(cluster_dir, "wip") == (1, 1, [])


@requires_persisted_locks
@requires_omnigraph_server
def test_real_gate_reads_a_served_root_without_touching_its_lock(
    cluster_dir,  # noqa: F811
):
    env = real_env(cluster_dir)
    entrypoint.converge(cluster_dir, env, entrypoint.NoPeers(may_unlock=True))
    serve_until_locked_then_stop(cluster_dir, env, crash=True)
    held = real_lock(cluster_dir)
    assert held["lock_operation"] == "serve"

    assert plan_gate.main({**env, "OMNIGRAPH_CLUSTER_DIR": str(cluster_dir)}) == 0
    assert real_lock(cluster_dir)["lock_id"] == held["lock_id"]

    schema = cluster_dir / "schema" / "stub.pg"
    schema.write_text("node Node {\n  slug: String @key\n  note: String\n}\n")
    assert plan_gate.main({**env, "OMNIGRAPH_CLUSTER_DIR": str(cluster_dir)}) == 1
    assert real_lock(cluster_dir)["lock_id"] == held["lock_id"]
