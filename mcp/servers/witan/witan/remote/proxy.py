"""witan's binding of the shared MCP-client proxy (ADR 0005, path a).

The transport, argument mapping, and result-envelope unwrapping live in
:class:`witan_core.remote.proxy.RemoteMCPProxy`; :class:`RemoteServerProxy` here
binds witan's policy — which tools are in-cluster admin/break-glass ops to refuse
(:data:`_ADMIN_ONLY`), how ``repo=None`` and an omitted ``session_slug`` are
resolved client-side, and the exact refusal wording — so
``witan.cli._common._srv()`` gets a drop-in stand-in for the ``witan.server``
module. Nothing in the ~40 CLI call sites changes; the deployed server does the
ADR-0004 JWT→actor→token mapping.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import tempfile
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from witan_core.chunking import MCP_LOAD_MAX_BYTES, chunk_records, describe_budget
from witan_core.export_rows import normalize_export
from witan_core.remote.journal import JournalEntry
from witan_core.remote.proxy import (
    RemoteCredentialRejected,
    RemoteMCPProxy,
    RemoteNotSent,
    RemotePayloadTooLarge,
    RemoteToolFailed,
    RemoteToolUnavailable,
    RemoteUnreachable,
    RemoteWriteIndeterminate,
)
from witan_core.timeutil import parse_timestamp

from .. import merge_bounds, merge_report, prompts, readiness, session_state
from .. import repo as repo_module
from ..config import _QUERIES_DIR, RemoteConfig, S3Credentials

logger = logging.getLogger(__name__)

__all__ = [
    "RemoteCredentialRejected",
    "RemoteNotSent",
    "RemotePayloadTooLarge",
    "RemoteServerProxy",
    "RemoteToolFailed",
    "RemoteToolUnavailable",
    "RemoteUnreachable",
    "RemoteWriteIndeterminate",
]


@contextmanager
def _source_export(source: str, s3: S3Credentials | None = None) -> Iterator[Path]:
    """Yield a path to ``source``'s export, without buffering it in memory.

    Accepts the same two shapes ``witan.server.merge_store`` does: a store URI,
    which is exported here, or an already-exported ``.jsonl``, which is used
    where it lies. The export has to happen client-side — the deployment shares
    no filesystem with the caller, which is the whole reason this path exists.

    Streams the export straight to a file rather than capturing it, for the
    same reason ``_run_omnigraph`` does in-process: a real personal store's
    export is megabytes, and holding it as a string *and* as a parsed list at
    once doubles the peak for no gain.

    Unlike the in-process merge this does *not* export a target: the deployment
    reconciles against its own graph, which it already holds a client on. Only
    source rows cross the wire.

    ``s3`` is the source's own AWS profile/region, needed here for the same
    reason the in-process path needs it: exporting an ``s3://`` store shells out
    to omnigraph, and omnigraph resolves no named profile of its own. Only this
    end takes one — the destination is the deployment, which holds its own
    credentials.
    """
    source = source.removeprefix("file://")

    if source.endswith(".jsonl"):
        if source.startswith(("http://", "https://", "s3://")):
            raise RemoteToolUnavailable(
                f"{source}: a `.jsonl` source is read as an `omnigraph export` "
                "file, and witan does not fetch remote ones. Download it with "
                f"whatever already has access (e.g. `aws s3 cp {source} "
                "./export.jsonl`) and pass the local path."
            )
        if not Path(source).is_file():
            raise RemoteToolUnavailable(
                f"{source}: no such export file. A `.jsonl` source is read as "
                "an `omnigraph export`, not a store — produce one with "
                f"`omnigraph export --target <store> > {source}` (`--store` before "
                "omnigraph 0.14)."
            )
        yield Path(source)
        return

    from ..graph import OmnigraphClient

    # Through the client rather than a bare `omnigraph export`, so a source on a
    # deployed server goes over HTTP: the 0.14 CLI refuses a plain-http server
    # target. Export reads no query file, so the queries dir is only a formality.
    client = OmnigraphClient(
        source,
        _QUERIES_DIR,
        s3_profile=s3.profile if s3 else None,
        s3_region=s3.region if s3 else None,
    )
    with tempfile.TemporaryDirectory(prefix="witan-remote-merge-") as tmp:
        export = Path(tmp) / "source.jsonl"
        try:
            client.export_to(export, label="export (source)")
        except RuntimeError as exc:
            raise RemoteToolUnavailable(
                f"omnigraph export of {source} failed:\n{exc}"
            ) from exc
        yield export


def _merge_batch_refusal(
    exc: BaseException, *, batch: int, budget: int, dry_run: bool
) -> str:
    """Add merge-specific context to the neutral 413 refusal from witan_core.

    The base message cannot say any of this: it fires for every tool call, so
    asserting a batch budget and a half-applied write there was false for a
    refused `memory_store` and actively misleading — it told someone whose
    graph was untouched that it had been partly mutated.

    Here all three are known rather than assumed. ``batch`` is the count that
    already succeeded, so "nothing was applied" and "the merge stopped
    part-way" are distinguishable, and a ``--dry-run`` is stated as writing
    nothing at all instead of being described as a partial write.
    """
    size = describe_budget(budget)
    if dry_run:
        applied = "Nothing was written — this was a --dry-run."
    elif batch:
        applied = (
            f"The {batch} batch(es) before this one were applied: the merge "
            "stopped part-way, it did not roll back. Re-running is safe — the "
            "merge is idempotent, and rows already present are kept."
        )
    else:
        applied = "Nothing was applied: this was the first batch."
    return (
        f"{exc} This was batch {batch + 1} of the merge, sized against a budget of "
        f"{size} — so the refusal means either a single record too large to "
        f"split, or a deployment whose cap is below {size}. {applied}"
    )


def _merge_batch_indeterminate(exc: BaseException, *, batch: int, dry_run: bool) -> str:
    """Add merge-specific context to the neutral indeterminate-write message.

    The base message can only tell the caller to re-read before retrying, which
    is the right advice for a lone ``memory_store`` and needlessly frightening
    here: ``store_merge`` reconciles newest-record-wins, so re-running it is the
    remedy rather than the risk. The two facts that make that safe — how far the
    merge got, and that it is idempotent — are known only at this call site.
    """
    if dry_run:
        return (
            f"{exc} This was batch {batch + 1} of a --dry-run, which writes "
            "nothing: the interrupted call cannot have changed the graph. "
            "Re-run the dry run."
        )
    return (
        f"{exc} This was batch {batch + 1} of the merge. The {batch} batch(es) "
        "before it were applied and this one may or may not have been. Re-run "
        "`witan migrate merge` — the merge is idempotent (newest-record-wins), "
        "so a batch that did land is reconciled rather than duplicated."
    )


def _read_export(path: Path) -> list[dict]:
    """Parse an export file into load records, one line at a time.

    Materialised rather than streamed because ``chunk_records`` has to hold the
    whole set anyway — it emits every node before any edge, which cannot be
    decided without seeing all of them. Parsing per line at least avoids a
    second full copy as one big string.
    """
    rows: list[dict] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise RemoteToolUnavailable(
                    f"{path}: corrupted export line, not valid JSON: {line!r}"
                ) from exc
    return rows


# In-process-only module functions (deliberately not @mcp.tool): schema/
# migration/merge admin ops with no per-user identity. They belong to the
# in-cluster svc-witan-admin path (ADR-0005 path b), never the remote CLI.
#
# Not registering them is what makes them unreachable — this client-side list is
# only a better error message than the generic "no such tool" a remote dispatch
# would otherwise produce. `test_admin_only_functions_are_not_registered_as_tools`
# pins the invariant that the server keeps them off the tool surface.
#
# `merge_store` is deliberately NOT here. It is the one former member with a
# per-actor form: `RemoteServerProxy.merge_store` below exports the local store
# client-side and ships the rows through the deployment's `store_merge` tool,
# so the write is authorized as the calling user (ADR-0007 D5). The in-process
# `witan.server.merge_store` still exists for the in-cluster path and is still
# not a tool — the two are different transports for one operation, which is why
# they share a name and a call site.
_ADMIN_ONLY = frozenset(
    {
        "apply_schema",
        "migrate_topics",
        "migrate_repo_keys",
        "migrate_external_refs",
        "migrate_dedupe_sessions",
        "migrate_storage_format",
        "_topic_schema_present",
    }
)


# witan's read-only tool surface: the tools whose outcome after a gateway
# cut-off is uninteresting because they changed nothing.
#
# The READS are listed rather than the writes, so that the default for a tool
# nobody has classified yet is "assume it wrote" — see
# ``RemoteMCPProxy._writes``. A tool added to the server and forgotten here gets
# an over-careful message; the inverse mistake tells someone their write did not
# happen when it may have. `test_read_only_tools_are_all_registered` keeps the
# list from going stale in the other direction (an entry that no longer exists).
#
# `workflow_trace_mine` is NOT here, and is the one that looks like it should
# be: it reads sessions but writes the Memory nodes it mines out of them.
_READ_ONLY = frozenset(
    {
        "memory_contradictions",
        "memory_for_prompt",
        "memory_get",
        "memory_list",
        "memory_search",
        "memory_stale_refs",
        "recall",
        "task_for_branch",
        "task_get",
        "task_list",
        "task_ready",
        "task_search",
        "workflow_project_get",
        "workflow_project_list",
        "workflow_project_memories",
        "workflow_project_status",
        "workflow_session_list",
        "workflow_trace_get",
        "workflow_trace_list",
    }
)


# The two meanings of `repo=None`, split by what the tool does with the value.
#
# `RemoteMCPProxy._map_args` resolves an omitted `repo` client-side, because the
# deployed server has no checkout to detect one from. That is right for a tool
# that scopes a read or stamps a new row — and wrong for one that updates an
# existing row, where every parameter is "only applied if non-null" and an
# omitted `repo` means "leave it". Injecting there rewrote the stored value to
# whichever repo the caller happened to be sitting in, silently re-scoping the
# memory out of the repo it documents (#268). It reproduces only over the
# proxy: under local stdio nothing injects, and detection usually agrees anyway.
_REPO_IS_UPDATE_FIELD = frozenset({"memory_update", "task_update"})

_REPO_IS_SCOPE_OR_STAMP = frozenset(
    {
        "memory_contradictions",
        "memory_list",
        "memory_search",
        "memory_stale_refs",
        "memory_store",
        "recall",
        "task_claim",
        "task_create",
        "task_for_branch",
        "task_list",
        "task_ready",
        "task_search",
        "workflow_project_list",
        "workflow_session_start",
        "workflow_trace_list",
    }
)

# Listed only so a tool declaring `repo` cannot be added without someone
# deciding which meaning it carries — `test_every_repo_tool_is_classified`
# fails until it appears in one of the two. Neither set is consulted for
# membership at runtime: `_repo_means_detect` treats "not an update field" as
# detect, so a tool missed here still behaves as it does today.
_REPO_TOOLS = _REPO_IS_UPDATE_FIELD | _REPO_IS_SCOPE_OR_STAMP


# Tools whose `branch` parameter means "the git branch the caller is on", and so
# has to be filled in client-side. OPT-IN, unlike `repo` — `_branch_means_checkout`
# explains why the default has to be the other way round for this name.
#
# Both of these write a `CodeBranch` keyed on (repo, branch) as metadata riding
# alongside their real work. Before they took the value as a parameter they read
# it from `repo_module.current_branch()` on the SERVER, which under a deployment
# runs in a container with no checkout: it returned None, `_code_branch_steps`
# took its `if not branch: return []` early exit, and the edge was never written
# — with no error, because that exit is not the failure path. Every branch→task
# link was therefore local-only, which is what made `task_for_branch` answer zero
# for a branch that had just been claimed on.
_BRANCH_IS_CHECKOUT = frozenset({"task_claim", "workflow_session_start"})

# Tools whose `branch` the caller states outright — it names a branch they are
# asking ABOUT, which is not necessarily the one they are on. Listed only so
# `test_every_branch_tool_is_classified` fails on a tool nobody has considered;
# nothing reads this set at runtime, and being absent from both sets behaves
# exactly like being in this one.
#
# `task_record_outcome`'s is the branch the worker pushed for review
# (`fanout/<slug>`), which need not be the local checkout's name, and a
# defaulted branch would satisfy `ready_for_review`'s evidence check with a
# branch nobody can fetch.
_BRANCH_IS_EXPLICIT = frozenset({"task_for_branch", "task_record_outcome"})


# Task writes queued in the journal when the deployment cannot be reached (see
# `witan_core.remote.journal`). Only when the connection never opened, so the
# call provably was not sent. `task_claim` is deliberately absent: a claim that
# is not live when it is made means nothing, and replaying it later would steal
# a task someone else picked up in the meantime.
#
# `task_record_outcome` is absent too. A journal replays only when the same
# machine next calls the deployment, and a fan-out worker's container may exit
# first, so a queued outcome might never land while the claim lapses back into
# ready work. Failing the call lets the runner that launched the worker see
# that the attempt's ending was not recorded and act on it.
_BUFFERED_WRITES = frozenset(
    {"task_comment", "task_create", "task_update", "task_close", "task_release"}
)

# The subset also queued after a gateway cut a DISPATCHED call off, when it may
# already have landed. Each sets fields to absolute values, so applying it twice
# leaves the same row. `task_comment` and `task_create` are not here: each call
# adds a node, so a replay of one that did land writes a duplicate.
_IDEMPOTENT_WRITES = frozenset({"task_update", "task_close", "task_release"})

# Queued writes that act on a task someone else may have taken in the meantime.
# Replay re-reads the task first and turns the write into a comment if so.
_HOLDER_CHECKED = _IDEMPOTENT_WRITES

# The subset that can clear a recorded outcome (a release, an update to
# in_progress or out of closed). Replay's read cannot see an outcome recorded
# after it, so these also carry `if_no_outcome_since`, which the tool checks
# on the row its write is fenced on.
_OUTCOME_FENCED = frozenset({"task_update", "task_release"})


# Graph and journal timestamps go through `parse_timestamp`: the graph hands
# back naive ISO strings while the journal stamps `now_iso()`'s `+00:00`, and
# both are UTC. Both are also only millisecond-precise, so a write and a queued
# entry can carry the same stamp. Replay counts a tie as "since": it cannot be
# ordered, and treating it as later turns the queued write into a comment
# instead of applying it over a change it never saw.


def _replay_conflict(task: dict, entry: JournalEntry) -> str | None:
    """Why a queued write to ``task`` no longer applies, or None if it does.

    Holders are compared as people, ignoring the ``#<session>`` qualifier, the
    same rule ``task_release`` applies: a close queued from a plain shell on a
    task one of your agent sessions claimed is still yours to close.

    A ``task_release`` or ``task_close`` that named its ``assignee`` is
    compared as that holder, because the tool acts as it
    (``server._claim_holder`` lets an explicit assignee override the caller's
    identity): a worker that claimed as ``ci-worker`` releases and closes as
    ``ci-worker``, not as its token's user. ``task_update``'s ``assignee`` is
    the task's new holder, not the caller, so it is not read this way.

    A write queued with ``force`` skips the holder comparison: the caller
    already said to override another person's claim, and the tool will.
    """
    holder = entry.holder
    if entry.tool in ("task_release", "task_close") and "assignee" in entry.args:
        holder = entry.args["assignee"]
    assignee = task.get("assignee")
    if (
        assignee
        and not entry.args.get("force")
        and readiness.holder_identity(assignee) != readiness.holder_identity(holder)
    ):
        return f"the task is now held by {assignee}"
    closed_at = task.get("closed_at")
    if closed_at and parse_timestamp(closed_at) >= parse_timestamp(entry.ts):
        return f"the task was closed at {closed_at}"
    # A recorded outcome leaves the task open with no holder, so neither check
    # above sees it, and a release or an update to in_progress clears it: a
    # write queued before it would erase a worker's question or its branch
    # under review.
    set_at = task.get("outcome_set_at")
    if set_at and parse_timestamp(set_at) >= parse_timestamp(entry.ts):
        return _outcome_conflict(task)
    return None


def _outcome_conflict(task: dict) -> str:
    """The conflict reason for an outcome a queued write would have cleared."""
    return (
        f"{task.get('outcome_set_by')} recorded {task.get('outcome')} "
        f"at {task.get('outcome_set_at')}"
    )


def _conflict_comment(entry: JournalEntry, reason: str) -> JournalEntry:
    """The comment a queued task write that no longer applies is replayed as."""
    body = (
        f"buffered {entry.tool} from {entry.ts} by {entry.holder} "
        f"not applied: {reason}. Intended: {json.dumps(entry.args)}"
    )
    return dataclasses.replace(
        entry,
        tool="task_comment",
        args={"slug": entry.args["slug"], "body": body},
        context=None,
    )


# Rows per page of the exact-title scan, growing to the tool's own maximum.
_TITLE_SCAN_LIMITS = (100, 1000, 10000)


async def _created_since(
    call: Callable[..., Awaitable[Any]], title: str, ts: str
) -> str | None:
    """The slug of a task titled exactly ``title`` created at or after ``ts``.

    Not ``task_search``: it is relevance-ranked and capped at 20 rows with
    description matches ahead of title-only ones, so a duplicate can rank
    outside it. This walks every task by ``updated_at`` desc instead
    (``task_list(all_repos=True)``) and stops once a page reaches rows updated before
    ``ts``. A task created since ``ts`` has ``updated_at >= created_at >= ts``,
    so nothing past that point can be one.
    """
    since = parse_timestamp(ts)
    for limit in _TITLE_SCAN_LIMITS:
        rows = await call("task_list", {"all_repos": True, "limit": limit})
        for row in rows:
            if row["title"] == title and parse_timestamp(row["created_at"]) >= since:
                return row["slug"]
        if len(rows) < limit or (
            rows and parse_timestamp(rows[-1]["updated_at"]) < since
        ):
            return None
    return None


class RemoteServerProxy(RemoteMCPProxy):
    """Mirrors the ``witan.server`` tool surface, dispatching over MCP."""

    def __init__(
        self,
        cfg: RemoteConfig,
        token_provider: Callable[[], str],
        token_refresher: Callable[[], str] | None = None,
        *,
        buffer_writes: bool = True,
    ) -> None:
        super().__init__(
            cfg.url, token_provider, token_refresher, buffer_writes=buffer_writes
        )
        self._url_source = cfg.url_source

    def _is_admin_tool(self, name: str) -> bool:
        return name in _ADMIN_ONLY

    def _writes(self, name: str) -> bool:
        return name not in _READ_ONLY

    def _repo_means_detect(self, name: str) -> bool:
        return name not in _REPO_IS_UPDATE_FIELD

    def _branch_means_checkout(self, name: str) -> bool:
        return name in _BRANCH_IS_CHECKOUT

    def _buffers(self, name: str, *, dispatched: bool) -> bool:
        return name in (_IDEMPOTENT_WRITES if dispatched else _BUFFERED_WRITES)

    def _journal_holder(self, token: str) -> str | None:
        # The holder string `task_claim` records for this caller
        # (`server._claim_holder`), so replay can compare it to the assignee.
        identity = super()._journal_holder(token)
        suffix = readiness.session_suffix(self._resolve_session_id())
        return f"{identity}#{suffix}" if identity and suffix else identity

    async def _replay_plan(
        self,
        entry: JournalEntry,
        call: Callable[..., Awaitable[Any]],
    ) -> JournalEntry | None:
        if entry.tool in _HOLDER_CHECKED:
            task = await call("task_get", {"slug": entry.args["slug"]})
            reason = _replay_conflict(task, entry) if task else None
            if reason is not None:
                return _conflict_comment(entry, reason)
            # Only to a deployment that returns the outcome fields: an older
            # one refuses the parameter, and has no outcome to clear.
            if task and entry.tool in _OUTCOME_FENCED and "outcome_set_at" in task:
                return dataclasses.replace(
                    entry, args={**entry.args, "if_no_outcome_since": entry.ts}
                )
        elif entry.tool == "task_create":
            title = entry.args["title"]
            duplicate = await _created_since(call, title, entry.ts)
            if duplicate is not None:
                logger.warning(
                    "skipped journal entry %s: task_create %r from %s, but %s "
                    "with that title was created since",
                    entry.id,
                    title,
                    entry.ts,
                    duplicate,
                )
                return None
        return entry

    def _replay_result(
        self, entry: JournalEntry, plan: JournalEntry, result: Any
    ) -> JournalEntry | None:
        # `_replay_plan` checked the holder and the outcome on its own read, so
        # a claim or an outcome that lands between that read and the write is
        # refused by the tool itself, as an answer rather than an error.
        # Without this the replay reports it applied and the queued write is
        # gone.
        if (
            plan.tool != entry.tool
            or entry.tool not in _HOLDER_CHECKED
            or not isinstance(result, dict)
        ):
            return None
        if result.get("reason") == "outcome_recorded":
            return _conflict_comment(entry, _outcome_conflict(result))
        if result.get("closed") is False:
            return _conflict_comment(
                entry, f"the task is now held by {result['held_by']}"
            )
        return None

    @property
    def remote_url(self) -> str:
        """The deployment this proxy addresses.

        Public because a caller sometimes has to name the destination *before*
        making the call — ``witan migrate merge`` keys its merge watermark on
        the pair of stores, and has to look one up before it has a result to
        read the target off. Nothing else about the transport is exposed.
        """
        return self._url

    def _unreachable_hint(self) -> str:
        # Name the setting that is actually in play, read off the resolver's
        # own record of which source won (`url_source`) rather than inferred
        # from `target_name`. A matched target does not mean the target
        # supplied the URL: `WITAN_REMOTE_URL` overrides it while leaving
        # `target_name` set, and a global `remote_url` supplies it with no
        # target at all. Inferring gets both of those backwards, and a user
        # who unsets what they were told stays routed at the dead endpoint.
        setting = self._url_source or "the configured remote URL"
        return (
            "witan does not fall back to your local store — falling back "
            "silently would split your memory across two graphs with no signal "
            "that it happened, leaving a merge nobody knew to run. Check the "
            "endpoint is reachable and that your session is still valid "
            f"(`witan whoami`, then `witan login`), or unset {setting} to work "
            "against your local store on purpose."
        )

    def _admin_error(self, name: str) -> str:
        return (
            f"`{name}` is an in-cluster admin operation, not available over the "
            "remote CLI. Run it inside the cluster as svc-witan-admin (ADR-0005 "
            "path b) — e.g. via a maintenance Job or `kubectl exec`."
        )

    def _unknown_tool_error(self, name: str) -> str:
        return (
            f"The deployed witan service exposes no `{name}` tool. "
            "(Admin/migration commands run in-cluster — see ADR-0005.)"
        )

    def merge_store(
        self,
        source: str,
        *,
        target: str | None = None,
        dry_run: bool = False,
        source_author: str | None = None,
        since: dict | None = None,
        source_s3: S3Credentials | None = None,
        target_s3: S3Credentials | None = None,
    ) -> dict:
        """Merge a local store into the deployment, as the logged-in user.

        The client half of ADR-0007 D5, and an explicit method rather than a
        ``__getattr__`` dispatch because it is not one tool call: the source
        has to be exported *here* (the deployment shares no filesystem with the
        caller) and shipped in batches. The CLI call site is identical to the
        in-process one, so ``witan migrate merge`` reads the same either way.

        ``target`` is not accepted. In-process the target is a URI the caller
        chooses; over a deployment it is that deployment's own graph, and the
        server resolves it from its own configuration — a client never names a
        store address, the same rule ADR-0005 (c) applies to witan-code's
        writes. Passing one is refused rather than ignored. ``target_s3`` is
        refused with it: credentials for a store this caller does not name are
        meaningless, and the deployment holds its data tier's own.

        ``source_s3`` *is* used — the source is exported here, on this machine,
        so an ``s3://`` source needs its profile exactly as the in-process path
        does.

        ``since`` is the previous merge's watermark for this pair of stores; it
        goes out unchanged on every batch, and the running mark the batches
        return comes back as ``watermark`` for the caller to record. The client
        never compares an exported timestamp itself — the server folds each
        batch into the running value, which is what makes the returned mark
        cover the whole merge rather than its last batch.

        Also returns the accounting :mod:`witan.merge_report` checks — the
        source's own row count, and the per-batch buckets summed across the
        merge — because this caller cannot export the deployed graph to check
        by hand. A merge that stops part-way leaves those totals on the raised
        exception instead of losing them, so an incomplete merge reports as
        incomplete rather than only as failed.
        """
        if target is not None or target_s3 is not None:
            raise RemoteToolUnavailable(
                "`--target` is not accepted against a deployed witan: the "
                "target is that deployment's own graph, resolved server-side. "
                "Unset WITAN_REMOTE_URL to merge between stores you address "
                "yourself."
            )

        decisions: list[dict] = []
        totals = {
            "added": 0,
            "updated": 0,
            "kept_target": 0,
            "diverged": 0,
            "rows_loaded": 0,
            # Summed from the server's per-batch reports rather than counted
            # here, even though this side holds the rows: `passthrough` and
            # `duplicate_slugs` are what the server's classifier DID with the
            # batch. The one exception is duplicate edges collapsed before
            # batching, added below from the same `normalize_export` the
            # server runs rather than from a second copy of the rule.
            "passthrough": 0,
            "duplicate_slugs": 0,
        }
        # Keyed by URL: a later batch can name the same item again.
        doubled: dict[str, dict] = {}
        # Threaded batch to batch rather than reduced at the end: the source is
        # split across batches, so no single result covers it, and folding the
        # running value in server-side keeps every timestamp comparison on the
        # side that knows how an export spells a timestamp.
        watermark: dict | None = None
        # `None` once any batch answers without the accounting fields — an
        # older deployment. Same rule as `watermark` below: an unusable total
        # is reported as "cannot tell" rather than as a shortfall, which is
        # what defaulting the missing counts to zero would have looked like.
        accounted = True
        with _source_export(source, source_s3) as export:
            rows = _read_export(export)
            # Counted on THIS side and before the first batch is sent, which is
            # the only place it can be counted: the number exists to be
            # compared against what the batches report back, and a merge that
            # dies half way reports nothing for the batches it never sent.
            # Totalling the server's own per-batch counts instead would make it
            # agree with itself by construction.
            source_rows = len(rows)
            # Collapsed HERE, before chunking, because the server can only
            # collapse duplicates within one batch: an edge pair split across
            # two batches would reach a keyed graph twice.
            rows, collapsed = normalize_export(rows)
            totals["duplicate_slugs"] += collapsed
            # Batches commit on their own, so a merge that stops between two
            # must not leave a record naming a reference still to come.
            rows.sort(key=lambda row: row.get("type") != "ExternalRef")
            # MCP_LOAD_MAX_BYTES, not the default: these rows ride as a JSON
            # tool parameter, so the binding ceiling is the MCP session's 4 MiB
            # body cap, not omnigraph's much larger buffered-body one.
            #
            # Then no more Task rows in a call than the server writes in one
            # fenced commit, which it refuses to exceed so a call stays inside
            # the gateway's budget (`witan.merge_bounds`).
            batches = [
                part
                for batch in chunk_records(rows, MCP_LOAD_MAX_BYTES)
                for part in merge_bounds.split_by_task_budget(
                    batch, merge_bounds.CLIENT_TASK_BYTES_PER_CALL
                )
            ]
            # The identity the SOURCE store wrote under, supplied by the
            # caller because only it knows which store this is: `--from <name>`
            # merges a target the ambient configuration is not pointed at, and
            # that block can carry its own `author`. Re-resolving ambient
            # config here would send the wrong name, and since the server
            # restamps only rows matching it, the failure is silent — nothing
            # claimed, #267 still reproducible.
            #
            # The deployment cannot derive this itself, for the same reason it
            # cannot derive `repo`: no access to this machine's config.
            claim_from = source_author or self._resolve_local_author()
            # Counted rather than taken from `enumerate`'s last value: an empty
            # source yields no batches at all and would leave that unbound.
            applied = 0
            for index, batch in enumerate(batches):
                # Nested rather than one flat `try`: the two handlers below
                # replace the exception with a better-worded one, and the outer
                # handler has to see THAT — plus an interrupt, a transport
                # failure, or anything else — so the totals ride out on
                # whatever actually reaches the caller.
                try:
                    try:
                        result = self.store_merge(
                            rows=batch,
                            dry_run=dry_run,
                            claim_from_author=claim_from,
                            since=since,
                            watermark=watermark,
                        )
                    except RemotePayloadTooLarge as exc:
                        # Only here is the caller known to be mid-batch, so
                        # only here can the budget and the partial-write state
                        # be stated as fact rather than assumed for every tool
                        # call.
                        raise RemotePayloadTooLarge(
                            _merge_batch_refusal(
                                exc,
                                batch=index,
                                budget=MCP_LOAD_MAX_BYTES,
                                dry_run=dry_run,
                            )
                        ) from exc
                    except RemoteWriteIndeterminate as exc:
                        # Same reasoning as the 413 above, opposite conclusion:
                        # the generic advice ("re-read before retrying") is
                        # wrong for a merge, which is idempotent by
                        # construction and whose remedy is simply to run it
                        # again.
                        raise RemoteWriteIndeterminate(
                            _merge_batch_indeterminate(
                                exc, batch=index, dry_run=dry_run
                            )
                        ) from exc
                except BaseException as exc:
                    # The totals are the state as of the last COMPLETED batch.
                    # This one returned nothing, but that does not mean it
                    # wrote nothing: one call is a load and then a fenced task
                    # write, and a failure in the second (WriteContention)
                    # leaves the first applied. Its rows are counted in
                    # `source_rows` and sit in no bucket, so the report shows
                    # them as unaccounted for, which is what they are: some
                    # may have landed, and re-running the merge settles which.
                    merge_report.attach_partial(
                        exc,
                        {
                            "dry_run": dry_run,
                            "target": self._url,
                            "batches_applied": applied,
                            # An interrupt is the one failure on this path
                            # carrying no message of its own, so the reporter
                            # has to supply what the others state for
                            # themselves — above all that the batch in flight
                            # may still have committed.
                            "interrupted": isinstance(exc, KeyboardInterrupt),
                            "source_rows": source_rows if accounted else None,
                            **totals,
                        },
                    )
                    raise
                applied += 1
                decisions.extend(result.get("decisions") or [])
                for key in totals:
                    totals[key] += result.get(key, 0)
                doubled.update({d["url"]: d for d in result.get("doubled") or []})
                # Same rule as the watermark below, and the same reason: a
                # deployment that does not report these leaves the merge
                # unverifiable, and a total summed over the batches that DID
                # report would understate the source and read as a shortfall.
                if not isinstance(result.get("source_rows"), int):
                    accounted = False
                # An older deployment returns no watermark at all. Keeping the
                # last one we did get would mark a fraction of the merge as the
                # whole of it, which is worse than having none: the next run
                # would compare against it and report nothing.
                batch_watermark = result.get("watermark")
                watermark = (
                    batch_watermark if isinstance(batch_watermark, dict) else None
                )

        return {
            "dry_run": dry_run,
            "merged": not dry_run,
            "target": self._url,
            "decisions": decisions,
            "watermark": watermark,
            # Counted client-side, deliberately — see where it is assigned.
            "source_rows": source_rows if accounted else None,
            "batches": applied,
            "batches_applied": applied,
            "doubled": list(doubled.values()),
            **totals,
        }

    def _resolve_repo(self) -> str | None:
        return repo_module.detect()

    def _resolve_local_author(self) -> str | None:
        """The author string this machine's *local* store writes.

        `WITAN_AUTHOR` / git `user.name` / `$USER`, via the ordinary config
        load. Only `merge_store` uses it, to tell the deployment which incoming
        rows are the caller's own — see `store_merge(claim_from_author=…)`.

        Read at call time rather than in `__init__` so it tracks a target
        switch, and imported here rather than at module scope because
        `witan.config` pulls in the server-side config surface that the CLI's
        local-dispatch guard defers on purpose.
        """
        from .. import config as cfg_module

        return cfg_module.load().author

    def _resolve_branch(self) -> str | None:
        # Only meaningful for the tools in `_BRANCH_IS_CHECKOUT`; the base class
        # will not call this for anything else. Returns None outside a repo or on
        # a detached HEAD, which drops the argument and leaves the tool's own
        # default — the same "no checkout to describe" answer the server used to
        # reach on its own, now reached for the right reason.
        return repo_module.current_branch()

    def _resolve_session_slug(self) -> str | None:
        # The handle `witan session start` (or the local stdio server) parked
        # under the agent session id (the harness id, else $WITAN_SESSION_ID —
        # see session_state.current_session_id). Sending it makes memories written through the
        # deployment carry SessionProduced provenance, which the server cannot
        # derive on its own — it shares neither the filesystem nor the session id.
        handle = session_state.read_handle(session_state.current_session_id())
        return (handle or {}).get("session_slug") or None

    def _elicitation_handler(self) -> Callable | None:
        return super()._elicitation_handler() if prompts.prompts_allowed() else None

    def _resolve_session_id(self) -> str | None:
        # The agent session itself, for `task_claim`/`task_release`'s holder
        # qualifier. Unlike the handle above this needs no `witan session start`
        # to have run — the claim has to tell two of one person's concurrent
        # sessions apart whether or not either is attached to a project, so a
        # runner's per-slot id outranks the harness id here.
        return session_state.claim_session_id() or None
