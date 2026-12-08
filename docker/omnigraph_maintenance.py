#!/usr/bin/env python3
"""Nightly maintenance window for the omnigraph data tier (omnigraph 0.18).

`omnigraph optimize` and `cleanup` are direct writers of the storage root.
From 0.12 on a direct writer is refused with `state_lock_held` while the
server holds its `serve` lock, and there are no HTTP maintenance routes (0.14
has none either), so maintenance needs the server stopped. This command owns
that window:

    skip if a migration is armed or the Deployment is already at 0 replicas
    take the unlock Lease, waiting out a server that has just booted
    scale the server Deployment to 0
    wait until no live pod matches the Deployment's own selector
    lock    -> force-unlock the `serve` lock; any other lock: stop
    per graph: optimize --claim, force-unlock
    on a cleanup day, per graph: cleanup --claim, force-unlock
    restore the replica count, release the Lease

The last line also runs when the window is cut short: by SIGTERM (the Job's
`activeDeadlineSeconds`, a drain), by a failed step, or by the window's own
deadline. A running command is stopped first, and the lock it left is removed
only while the Lease is still confirmed. After SIGTERM, stopping the command
(at most 10s), the status, the unlock and the scale-up share one budget: the
pod's `terminationGracePeriodSeconds` (OMNIGRAPH_TERMINATION_GRACE_SECONDS,
120 by default) less a 40s margin, so the close ends before the kubelet's
SIGKILL. A step the budget does not reach is skipped as if it had failed: a
lock left in place keeps the server down, as below.

The exit status is 0 only if every graph was maintained and the window was
closed: the root unlocked, and the server either scaled back up or left down
for a migration.

WHAT IS RESTORED, AND WHEN IT IS NOT

- The replica count is restored only if the Deployment is still at 0 and does
  not carry the migration-armed annotation. Arming a storage-format migration
  sets `replicas: 0` and the annotation in one update, and nothing reconciles
  the count afterwards, so an unconditional restore would start a server under
  an armed migration. The write is conditional on the Deployment's
  `resourceVersion`, so an arm that lands between the read and the write is
  seen on the retry.
- If this window's own lock could not be removed, or the lock's state could
  not be read (the Lease was lost, `cluster status` or `force-unlock` failed),
  the Deployment stays at 0. A server started on that root would refuse the
  `graph_operation` lock on every boot. The council probe's first run after
  the window is the alert, and the runbook clears the lock and scales back up.

On 0.14 a server stopped cleanly leaves no `serve` lock, so the unlock after
the scale-down only runs when the server was killed or had uncertain storage
work. Every command still leaves its `graph_operation` lock on 0.14: only a
server's `serve` lock is leased and released on its own (omnigraph v0.14.0
`crates/omnigraph-cluster/src/state_lock.rs:74-87`).

From 0.18 a cluster server claims each graph's `main` writer epoch when it
starts, and a direct `optimize` or `cleanup` that holds no epoch is fenced:
"writer fenced on branch 'main': the branch is at writer epoch 1 and this
process held no epoch there; nothing was published". So both pass `--claim`,
which raises the epoch for the command's own process and needs `branch_claim`
on `main` in the graph's policy as well as `maintain` or `reclaim`. The next
server start claims `main` back the same way. A fenced command and a claimed
one both still leave their `graph_operation` lock ("cluster admission
retained"), so the unlock after each command stays. The 0.17.1 CLI refuses
`--claim` as an unexpected argument, so this window needs the 0.18 CLI.

Design: docs/internals/design/omnigraph-0-13-upgrade-spec.md (D5),
omnigraph-0-14-upgrade-spec.md (D3), and omnigraph-0-18-upgrade-spec.md
("Maintenance passes `--claim`, still unlocks its own lock, and its actor
gains `branch_claim`"). The Lease, the pod check, the CLI
wrappers and their two dialects are the server entrypoint's
(omnigraph_server_entrypoint.py), which this is installed beside.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import omnigraph_server_entrypoint as handoff
from omnigraph_server_entrypoint import (
    BootRefused,
    Cluster,
    CommandTimedOut,
    KubernetesApi,
    KubernetesError,
    Termination,
    UnlockLease,
    log,
)

MIGRATION_ARMED_ANNOTATION = "ol.mit.edu/migration-armed"

# A server that has just booted keeps the Lease until it expires, up to
# LEASE_DURATION_SECONDS plus the clock-skew margin after its last renewal.
LEASE_WAIT_SECONDS = 90
LEASE_RETRY_SECONDS = 5
# The server pod's terminationGracePeriodSeconds plus the time the kubelet and
# the Deployment controller take to act on the scale-down. ol-infrastructure
# passes OMNIGRAPH_SERVER_STOP_SECONDS from the same two numbers.
SERVER_STOP_MARGIN_SECONDS = 55
DEFAULT_SERVER_STOP_SECONDS = (
    handoff.DEFAULT_TERMINATION_GRACE_SECONDS + SERVER_STOP_MARGIN_SECONDS
)
DEFAULT_COMMAND_TIMEOUT_SECONDS = 600
# This pod's own terminationGracePeriodSeconds (ol-infrastructure
# applications/omnigraph/maintenance.py TERMINATION_GRACE_SECONDS).
DEFAULT_TERMINATION_GRACE_SECONDS = 120
# The part of that grace the close after SIGTERM leaves unspent. Once the
# budget is out, a restore attempt already under way (two Kubernetes calls of
# KUBERNETES_TIMEOUT_SECONDS) still finishes, then releasing the Lease waits
# out an in-flight renewal and writes once, and the process exits. A Lease
# confirm that also waits on an in-flight renewal can run past the margin;
# by then the unlock it precedes is out of budget, the close has already
# decided to leave the server down, and SIGKILL can only cut the release
# write, after which the Lease expires on its own.
SIGTERM_CLOSE_MARGIN_SECONDS = 40
RESTORE_ATTEMPTS = 10
# The CLI parses `cleanup --keep` as a u32.
MAX_CLEANUP_KEEP = 2**32 - 1


class WindowTerminated(Exception):
    """SIGTERM arrived and the window has to close now."""


@dataclass(frozen=True)
class Settings:
    """What the CronJob supplies through the environment.

    :param cleanup_retention: the retention arguments passed to `cleanup`,
        ``--keep N`` or ``--older-than D`` (see ``parse_cleanup_retention``).
    :param cleanup_iso_weekdays: the UTC days `cleanup` also runs on (1 is
        Monday, 7 is Sunday). Empty, it never runs.
    :param window_seconds: how long after the start a new command may still
        begin. The Job's ``activeDeadlineSeconds`` has to be longer, by one
        command's timeout and the restore.
    :param close_seconds: how long the close may take after SIGTERM: this
        pod's termination grace less ``SIGTERM_CLOSE_MARGIN_SECONDS``.
    :param actor: passed to `optimize` and `cleanup` as ``--as`` (see
        ``maintenance_actor``).
    """

    config_dir: Path
    deployment: str
    lease_name: str
    pod_name: str
    cleanup_retention: tuple[str, str]
    cleanup_iso_weekdays: frozenset[int]
    window_seconds: float
    command_timeout_seconds: float
    server_stop_seconds: float
    close_seconds: float
    actor: str | None

    @classmethod
    def from_env(cls, env: dict[str, str]) -> Settings:
        config_dir = Path(env.get("OMNIGRAPH_CLUSTER_DIR", handoff.DEFAULT_CLUSTER_DIR))
        return cls(
            config_dir=config_dir,
            deployment=env["OMNIGRAPH_SERVER_DEPLOYMENT"],
            lease_name=env["OMNIGRAPH_UNLOCK_LEASE"],
            pod_name=env.get("POD_NAME") or env["HOSTNAME"],
            cleanup_retention=parse_cleanup_retention(
                env.get("OMNIGRAPH_CLEANUP_KEEP", ""),
                env.get("OMNIGRAPH_CLEANUP_OLDER_THAN", ""),
            ),
            cleanup_iso_weekdays=parse_iso_weekdays(
                env.get("OMNIGRAPH_CLEANUP_ISO_WEEKDAY", "")
            ),
            window_seconds=float(env["OMNIGRAPH_WINDOW_SECONDS"]),
            command_timeout_seconds=float(
                env.get(
                    "OMNIGRAPH_COMMAND_TIMEOUT_SECONDS",
                    DEFAULT_COMMAND_TIMEOUT_SECONDS,
                )
            ),
            server_stop_seconds=float(
                env.get("OMNIGRAPH_SERVER_STOP_SECONDS", DEFAULT_SERVER_STOP_SECONDS)
            ),
            close_seconds=sigterm_close_seconds(
                float(
                    env.get(
                        "OMNIGRAPH_TERMINATION_GRACE_SECONDS",
                        DEFAULT_TERMINATION_GRACE_SECONDS,
                    )
                )
            ),
            actor=maintenance_actor(
                config_dir, env.get("OMNIGRAPH_MAINTENANCE_ACTOR", "")
            ),
        )


def maintenance_actor(config_dir: Path, actor: str) -> str | None:
    """The actor `optimize` and `cleanup` name, ``None`` without policy.

    From 0.16 a direct maintenance command on a cluster graph is judged by the
    graph's applied policy: `optimize` needs `maintain` on `main` and `cleanup`
    needs `reclaim`, and a command naming no actor is denied (upstream #1423).
    The bundles baked beside cluster.yaml are the ones the server applies, so
    their presence is what says the root has policy.

    :raises ValueError: on bundles without an actor. Settings are read before
        the server is stopped, so this fails the run without opening a window,
        where every graph's maintenance would otherwise be refused.
    """
    actor = actor.strip()
    if actor or not any(config_dir.glob("*.policy.yaml")):
        return actor or None
    msg = (
        "policy bundles present but OMNIGRAPH_MAINTENANCE_ACTOR is unset; "
        "omnigraph refuses optimize and cleanup that name no actor"
    )
    raise ValueError(msg)


def sigterm_close_seconds(grace: float) -> float:
    """The close's budget after SIGTERM, out of this pod's ``grace``.

    :raises ValueError: if the grace leaves no time to stop the running
        command. Settings are read before the server is stopped, so this fails
        the run without opening a window.
    """
    budget = grace - SIGTERM_CLOSE_MARGIN_SECONDS
    if budget <= handoff.SIGTERM_STOP_SECONDS:
        msg = (
            f"OMNIGRAPH_TERMINATION_GRACE_SECONDS={grace:.0f} leaves no time to "
            "close the window after SIGTERM; it has to exceed "
            f"{SIGTERM_CLOSE_MARGIN_SECONDS + handoff.SIGTERM_STOP_SECONDS}"
        )
        raise ValueError(msg)
    return budget


def parse_cleanup_retention(keep: str, older_than: str) -> tuple[str, str]:
    """The `cleanup` retention arguments, ``--keep`` or ``--older-than``.

    Both together are refused because a cutoff makes cleanup read the commit
    time of every `__manifest` version below the newest ``keep`` (omnigraph
    #1188, `collector.rs` `retained_versions`), so the pair's plan grows with
    history as ``--older-than`` alone does, and a config meant to bound the
    plan by ``--keep`` would not.

    :raises ValueError: on neither or both, or a ``keep`` that is not a whole
        number from 1 to ``MAX_CLEANUP_KEEP``. Settings are read before the server is stopped,
        so this fails the run without opening a window.
    """
    keep = keep.strip()
    older_than = older_than.strip()
    if bool(keep) == bool(older_than):
        msg = (
            "set exactly one of OMNIGRAPH_CLEANUP_KEEP and "
            f"OMNIGRAPH_CLEANUP_OLDER_THAN, not keep={keep!r} "
            f"older_than={older_than!r}"
        )
        raise ValueError(msg)
    if older_than:
        return ("--older-than", older_than)
    if (
        not (keep.isascii() and keep.isdigit())
        or not 1 <= int(keep) <= MAX_CLEANUP_KEEP
    ):
        msg = (
            f"OMNIGRAPH_CLEANUP_KEEP is a whole number from 1 to {MAX_CLEANUP_KEEP}, "
            f"not {keep!r}"
        )
        raise ValueError(msg)
    return ("--keep", keep)


def parse_iso_weekdays(value: str) -> frozenset[int]:
    """The ISO weekdays in a comma-separated list such as ``1,3,5``.

    A single day (``7``) is a one-element set. The deployed CronJob sets one,
    and this image can ship before that config changes.

    :raises ValueError: on a day outside 1-7, one that is not a number, or one
        listed twice. Settings are read before the server is stopped, so a
        mistyped list fails the run without opening a window.
    """
    if not value.strip():
        return frozenset()
    days = [item.strip() for item in value.split(",")]
    # A membership test, not isdigit(): that accepts "²" and the non-ASCII
    # digits int() then parses or rejects with a message that is not this one.
    if not all(day in {"1", "2", "3", "4", "5", "6", "7"} for day in days):
        msg = f"ISO weekdays are 1 (Monday) to 7 (Sunday), not {value!r}"
        raise ValueError(msg)
    weekdays = frozenset(int(day) for day in days)
    if len(weekdays) != len(days):
        msg = f"an ISO weekday is listed twice in {value!r}"
        raise ValueError(msg)
    return weekdays


def cleanup_nights_before(day: date, weekdays: frozenset[int]) -> int:
    """How many of ``weekdays`` fell before ``day``, counted from 0001-01-01.

    Consecutive cleanup nights differ by one whichever days are listed. A
    plain day number would step by 7 under a single weekly day, which never
    moves the start point when there are 7 graphs.
    """
    # Ordinal 1, 0001-01-01, is a Monday.
    weeks = (day.toordinal() - 1) // 7
    return weeks * len(weekdays) + sum(
        1 for weekday in weekdays if weekday < day.isoweekday()
    )


def migration_armed(deployment: dict[str, Any]) -> bool:
    annotations = deployment["metadata"].get("annotations") or {}
    return MIGRATION_ARMED_ANNOTATION in annotations


def pod_selector(deployment: dict[str, Any]) -> str:
    """The label selector of the Deployment's own pods.

    Read from the Deployment and not configured beside it: a selector that
    matched no pod would show the server as stopped while it was still
    running, and its `serve` lock would be removed under it.

    :raises BootRefused: on a selector this cannot render exactly.
    """
    selector = deployment["spec"]["selector"]
    labels = selector.get("matchLabels")
    if not labels or selector.get("matchExpressions"):
        msg = (
            f"cannot tell which pods are {deployment['metadata']['name']}'s from "
            f"its selector {selector!r} (matchLabels only)"
        )
        raise BootRefused(msg)
    return ",".join(f"{key}={value}" for key, value in sorted(labels.items()))


class Window:
    """One stop window: the server is down from ``open`` until ``close``.

    :param deployment: the server Deployment as read at the start, with a
        non-zero replica count and no migration armed.
    """

    def __init__(
        self,
        api: KubernetesApi,
        lease: UnlockLease,
        settings: Settings,
        deployment: dict[str, Any],
    ) -> None:
        self._api = api
        self._lease = lease
        self._settings = settings
        self._replicas = deployment["spec"]["replicas"]
        self._resource_version = deployment["metadata"]["resourceVersion"]
        self._selector = pod_selector(deployment)
        self._terminated = Termination(settings.close_seconds)
        self._cluster = Cluster(
            settings.config_dir, settings.actor, lease, self._terminated
        )
        _, self._graphs = handoff.cluster_layout(settings.config_dir)
        self._deadline = time.monotonic() + settings.window_seconds
        self._may_have_stopped_server = False
        self._ran_command = False
        self.failed: list[str] = []

    def terminate(self) -> None:
        """Ask the window to close. Safe to call from a signal handler.

        The close then has ``Settings.close_seconds`` from now: stopping the
        running command, the lock commands and the restore all fit in it.
        """
        self._terminated.note()

    def _check_terminated(self) -> None:
        if self._terminated.is_set():
            raise WindowTerminated

    def take_lease(self) -> None:
        """Take the unlock Lease, waiting for a recent holder's to expire.

        A server that booted in the last minute still holds it, and the hourly
        token-sync restart can fall right before a window.

        :raises BootRefused: if it is still held after ``LEASE_WAIT_SECONDS``.
        """
        deadline = time.monotonic() + LEASE_WAIT_SECONDS
        while True:
            self._check_terminated()
            try:
                self._lease.acquire()
            except BootRefused as refusal:
                if time.monotonic() >= deadline:
                    raise
                log(f"waiting for the Lease: {refusal}")
                time.sleep(LEASE_RETRY_SECONDS)
            else:
                return

    def open(self) -> None:
        """Stop the server and take over the lock it leaves.

        The scale-down is conditional on the Deployment's ``resourceVersion``
        as read when the replica count was recorded, so a change since then
        (an armed migration) refuses it instead of being overwritten.
        """
        settings = self._settings
        self._check_terminated()
        # Before the request: one that is applied but whose response is lost
        # has stopped the server all the same, and `close` has to restore it.
        self._may_have_stopped_server = True
        try:
            self._api.replace_scale(settings.deployment, 0, self._resource_version)
        except KubernetesError as exc:
            msg = f"could not scale {settings.deployment} to 0: {exc}"
            raise BootRefused(msg) from exc
        log(f"scaled {settings.deployment} from {self._replicas} to 0")
        self._wait_for_server_to_stop()
        lock = self._cluster.lock()
        if not lock["locked"]:
            return
        if lock["lock_operation"] != "serve":
            # A `deployment` lock is an interrupted boot's, which the server
            # entrypoint reconciles on its next start. A `graph_operation`
            # lock is an earlier window's or an operator's, and the runbook's.
            msg = (
                f"the cluster is locked by a {lock['lock_operation']!r} operation "
                f"(lock id {lock['lock_id']}), not by the server that just stopped"
            )
            raise BootRefused(msg)
        log("releasing the serve lock left by the stopped server")
        self._cluster.force_unlock(lock["lock_id"])

    def _wait_for_server_to_stop(self) -> None:
        """Return once no live pod matches the server Deployment's selector.

        :raises BootRefused: if one is still live after the configured wait,
            or the Lease is lost.
        """
        wait_seconds = self._settings.server_stop_seconds
        deadline = time.monotonic() + wait_seconds
        while True:
            self._check_terminated()
            if self._lease.lost():
                msg = "lost the unlock Lease while waiting for the server to stop"
                raise BootRefused(msg)
            try:
                live = handoff.live_pod_names(self._api.list_pods(self._selector))
            except KubernetesError as exc:
                msg = f"cannot list pods matching {self._selector!r}: {exc}"
                raise BootRefused(msg) from exc
            if not live:
                return
            if time.monotonic() >= deadline:
                msg = f"server pods are still live after {wait_seconds:.0f}s: {live}"
                raise BootRefused(msg)
            log(f"waiting for server pods to exit: {live}")
            time.sleep(handoff.PEER_POLL_SECONDS)

    def run(self, *, cleanup: bool) -> None:
        """Maintain every graph, carrying on past one that fails.

        One unopenable graph would otherwise cost every graph after it its
        maintenance. The failures are collected in ``failed``.

        Every graph is optimized before any is cleaned, and the cleanup pass
        starts one graph further along each cleanup night. A window that runs
        out then delays a graph's cleanup to a later night, where a fixed
        order would skip the same graphs at the end of the list every time.
        That only helps a graph whose cleanup fits inside the command timeout.
        omnigraph 0.13 plans every table version before deleting any, and a
        cleanup stopped while planning deletes nothing, so one that outlasts
        the timeout fails wherever the pass starts.
        """
        for graph in self._graphs:
            self._maintain(graph, "optimize", "--claim")
        if not cleanup:
            return
        night = cleanup_nights_before(
            datetime.now(UTC).date(), self._settings.cleanup_iso_weekdays
        )
        first = night % len(self._graphs)
        for graph in self._graphs[first:] + self._graphs[:first]:
            # `--yes` because an s3:// root is a non-local scope, and a
            # destructive write there refuses without a TTY (seen on 0.13 and
            # 0.14; 0.15's S3 qualification passes with it).
            self._maintain(
                graph,
                "cleanup",
                *self._settings.cleanup_retention,
                "--confirm",
                "--yes",
                "--claim",
            )

    def _maintain(self, graph: str, command: str, *args: str) -> None:
        step = f"{command} {graph}"
        self._check_terminated()
        if time.monotonic() >= self._deadline:
            log(f"skipping {step}: the window is over")
            self.failed.append(step)
            return
        log(f"=== omnigraph {step}")
        self._ran_command = True
        try:
            result = handoff.run_omnigraph(
                self._cluster.graph_command(command, graph, *args),
                self._lease,
                timeout_seconds=self._settings.command_timeout_seconds,
                interrupt=self._check_terminated,
                terminated=self._terminated,
            )
        except CommandTimedOut as exc:
            log(f"!!! {exc}")
            self.failed.append(step)
        else:
            sys.stdout.write(result.stdout)
            if result.returncode != 0:
                log(f"!!! omnigraph {step} failed (exit {result.returncode})")
                self.failed.append(step)
        # A command that fails or is stopped keeps its lock too.
        self._release_own_lock()

    def _release_own_lock(self) -> None:
        """Remove the `graph_operation` lock a command of this window left.

        Only once this window has started a command. The root was unlocked
        before that command started, the Lease excludes every other unlocker,
        and no server pod is live, so a `graph_operation` lock found then is
        that command's. One found before any command ran is somebody else's.
        A `serve` lock is a server's that this window did not see stop.
        """
        if not self._ran_command:
            return
        lock = self._cluster.lock()
        if lock["locked"] and lock["lock_operation"] == "graph_operation":
            self._cluster.force_unlock(lock["lock_id"])

    def close(self) -> bool:
        """Leave the root unlocked and the server running again.

        :returns: whether the window was closed: its own lock is gone, and the
            server is scaled back up or deliberately left down for a
            migration. ``False`` leaves the Deployment for the runbook.
        """
        if not self._may_have_stopped_server:
            return True
        try:
            self._release_own_lock()
        except Exception as exc:  # noqa: BLE001
            # Whatever went wrong, the lock's state is unknown, and a server
            # started on a root this window left locked cannot boot.
            log(
                f"!!! {exc}; leaving {self._settings.deployment} at 0 replicas "
                "(runbook: clear the lock, then scale up)"
            )
            return False
        return self._restore()

    def _restore(self) -> bool:
        name = self._settings.deployment
        for _ in range(RESTORE_ATTEMPTS):
            if self._terminated.remaining() <= 0:
                log(f"!!! the close after SIGTERM ran out of time restoring {name}")
                break
            try:
                deployment = self._api.get_deployment(name)
                if migration_armed(deployment):
                    log(f"a migration was armed during the window; leaving {name} at 0")
                    return True
                current = deployment["spec"].get("replicas")
                if current != 0:
                    log(f"{name} is at {current} replicas; nothing to restore")
                    return True
                self._api.replace_scale(
                    name, self._replicas, deployment["metadata"]["resourceVersion"]
                )
            except KubernetesError as exc:
                log(f"could not restore {name}: {exc}")
                time.sleep(handoff.PEER_POLL_SECONDS)
            else:
                log(f"restored {name} to {self._replicas} replicas")
                return True
        log(f"!!! {name} is still at 0 replicas (runbook: scale it back up)")
        return False


def main(env: dict[str, str]) -> int:
    handoff.LOG_PREFIX = "omnigraph-maintenance"
    settings = Settings.from_env(env)
    api = KubernetesApi.in_cluster()
    deployment = api.get_deployment(settings.deployment)
    if migration_armed(deployment):
        log("a storage-format migration is armed; skipping this window")
        return 0
    if not deployment["spec"].get("replicas"):
        log(f"{settings.deployment} is at 0 replicas; skipping this window")
        return 0
    cleanup = datetime.now(UTC).isoweekday() in settings.cleanup_iso_weekdays

    lease = UnlockLease(api, settings.lease_name, settings.pod_name)
    try:
        window = Window(api, lease, settings, deployment)
    except BootRefused as refusal:
        log(f"!!! not opening a window: {refusal}")
        return 1
    # The handler only sets a flag, which the window checks between steps and
    # once a second while a command runs. Nothing is interrupted mid-call, and
    # the close below runs to its end whenever the signal arrives.
    previous_handler = signal.signal(
        signal.SIGTERM, lambda signum, frame: window.terminate()
    )
    cut_short = False
    try:
        window.take_lease()
        window.open()
        window.run(cleanup=cleanup)
    except BootRefused as refusal:
        log(f"!!! window cut short: {refusal}")
        cut_short = True
    except WindowTerminated:
        log("!!! SIGTERM: closing the window")
        cut_short = True
    finally:
        try:
            closed = window.close()
        finally:
            lease.release()
            signal.signal(signal.SIGTERM, previous_handler)
    if window.failed:
        log(f"!!! failed or skipped: {', '.join(window.failed)}")
    if cut_short or not closed or window.failed:
        return 1
    log("maintenance window complete: all graphs maintained")
    return 0


if __name__ == "__main__":
    sys.exit(main(dict(os.environ)))
