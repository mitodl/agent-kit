"""Write-path enforcement (ADR 0001 §D1/§D3).

A :class:`WriteGuard` is the callable wired into ``OmnigraphClient.change()``.
For a mutation it knows about, it scans the free-text params, then applies the
configured action: **block** (raise, rejecting the write), **redact** (rewrite
the param in place), or **warn** (log and pass through). It is the single point
that turns detector findings into policy, for every node type.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from witan_core.observability import get_logger
from witan_core.refusal import Refusal

from ..config import ScanAction, ScanConfig
from . import audit, notice
from .allowlist import compile_allowlist, suppression_reason
from .models import Finding, ScannerError
from .redact import flag_redacted, redact_spans
from .registry import ScannerRegistry

logger = get_logger("witan.scan")

# query_name → (node_type, free-text params to scan). A string param is scanned
# as one value; a list param named here is scanned element by element, for the
# prose lists (the autonomy envelope) that are injected into agent context.
# A memory's ``tags`` are scanned the same way, because each tag also becomes a
# Topic whose slug is built from it (``server._topic_slug``), so a tag left raw
# here survived in the memory beside a redacted Topic name. Other identifier
# lists (a task's or project's tags, symbol_refs, files_changed, …) and
# structured/enum params are intentionally out of scope for now. Branch names
# (insert_code_branch) are deliberately excluded — witan never sanitises them.
# A fan-out session's ``event_log`` is scanned because it may be a URI, and a
# presigned one carries a token; its ``runner``, ``harness``, ``host``, ``cwd``
# and ``harness_session_ref`` are identifiers a resume matches on exactly, so
# they stay out like branch names.
# Keep this aligned with queries/mutations.gq when free-text fields are added.
#
# The ``link_*`` entries are EDGE types, not nodes — the second slot is only a
# label handed to the detectors, so an edge fits the same map. Their ``role``
# is caller-supplied prose reaching the store the same way a memory's
# ``content`` does; leaving it out would make "put the secret in the role"
# the one write path that skips the scanner. The other three edge properties
# are machine-set (an enum, the resolved author, a timestamp) and are out of
# scope for the same reason every other structured param is.
FIELD_MAP: dict[str, tuple[str, tuple[str, ...]]] = {
    "insert_memory": ("Memory", ("title", "content", "tags")),
    "update_memory": ("Memory", ("title", "content", "tags")),
    "insert_topic": ("Topic", ("name",)),
    "link_supersedes": ("Supersedes", ("role",)),
    "link_applies_to": ("AppliesTo", ("role",)),
    "link_refines": ("Refines", ("role",)),
    "link_contradicts": ("Contradicts", ("role",)),
    "link_related_to": ("RelatedTo", ("role",)),
    "link_tagged": ("Tagged", ("role",)),
    "insert_workflow_project": (
        "WorkflowProject",
        ("title", "description", "preauthorized", "reserved_decisions"),
    ),
    "update_workflow_project_fields": ("WorkflowProject", ("title", "description")),
    "update_workflow_project_preauthorized": ("WorkflowProject", ("preauthorized",)),
    "update_workflow_project_reserved_decisions": (
        "WorkflowProject",
        ("reserved_decisions",),
    ),
    "update_workflow_project_description": ("WorkflowProject", ("description",)),
    "insert_workflow_session": ("WorkflowSession", ("summary", "event_log")),
    "update_workflow_session_end": ("WorkflowSession", ("summary",)),
    "update_workflow_session_event_log": ("WorkflowSession", ("event_log",)),
    "insert_workflow_trace": ("WorkflowTrace", ("title", "description", "outcome")),
    "insert_task": ("Task", ("title", "description", "external_uri")),
    # A worker's question, reason and acceptance-check output are free text it
    # writes unreviewed, and check output is where an env dump would land.
    "update_task": (
        "Task",
        (
            "title",
            "description",
            "resolution",
            "external_uri",
            "outcome_detail",
            "outcome_check",
        ),
    ),
    "insert_task_comment": ("TaskComment", ("body",)),
    # A web reference's slug and item are built from the URL, so the caller
    # also refuses a blocked one before deriving them (`server._ref_from_url`).
    "insert_external_ref": ("ExternalRef", ("url", "item")),
}


#: ``(field, index, label, value, resolved)`` for one scanned value: ``index`` is
#: its position when ``field`` is a list, ``label`` is what the audit trail, a
#: redaction notice and a block message name, and each resolved entry is
#: ``(finding, action, suppressed_by)``.
_FieldFindings = tuple[
    str, int | None, str, str, list[tuple[Finding, ScanAction, str | None]]
]


#: Writes of a node no single repo owns. A Topic is shared by every repo's
#: memories and an ExternalRef by every record naming its item, and each is
#: keyed on the text written, so its scan takes the strictest policy across the
#: base config and every ``[scan.overlay]`` (``ScanConfig.strictest``) rather
#: than the base one a write with no ``repo`` would otherwise get.
CROSS_REPO_QUERIES = frozenset({"insert_topic", "insert_external_ref"})


#: What :meth:`WriteGuard.stored_text` returns for a value it could not scan.
#: A slug built from it reads ``tk-unscanned-<id>``; ``_make_slug``'s random
#: suffix keeps it unique.
UNSCANNED = "unscanned"


#: NOTE: a ``RuntimeError`` subclass, so anything catching ``RuntimeError``
#: broadly on the write path has to be sure it is not swallowing a refusal —
#: see ``server._edge_property_errors``, which matches the engine's typecheck
#: prefix rather than a loose substring for exactly this reason.
class WriteBlocked(RuntimeError, Refusal):
    """Raised to reject a write whose content a scanner flagged for blocking.

    The message is **secret-free** — field name, detector id, and a masked
    preview only. The raw matched value never appears here or in any log line.
    """

    # Opted in: a field name, a detector id and `Finding.preview`. The
    # masking lives in the DETECTORS (`detectors.py` builds every preview with
    # `masked_preview`), not in `Finding`, whose `preview` is a plain `str`.
    # A third-party scanner plugged in through the registry could put the raw
    # match there, which would make this opt-in wrong -- so that is the thing
    # to re-check before widening the detector set.
    log_safe_message = True

    def __init__(self, query_name: str, findings: list[tuple[str, Finding]]) -> None:
        self.query_name = query_name
        self.findings = findings
        detail = "; ".join(
            f"{field}: {f.detector} {f.preview}" for field, f in findings
        )
        super().__init__(
            f"witan refused a {query_name} write — sensitive content detected "
            f"({detail}). Remove it and retry."
        )


def _scannable(
    params: dict, fields: tuple[str, ...]
) -> Iterator[tuple[str, int | None, str]]:
    """``(field, index, value)`` for every non-empty string to scan.

    A string param yields itself with ``index`` ``None``; a list param yields
    each string element with its position, so a redaction can rewrite that
    element alone."""
    for field in fields:
        value = params.get(field)
        if isinstance(value, str):
            if value:
                yield field, None, value
        elif isinstance(value, list):
            for index, item in enumerate(value):
                if isinstance(item, str) and item:
                    yield field, index, item


def _repo_of(params: dict) -> str | None:
    """The repo a write's overlay policy (``ScanConfig.for_repo``) keys on.

    ``repo`` (a single value) covers most mutations; ``repos`` (a list, e.g.
    ``insert_workflow_project``) uses the first entry — a project spanning
    several repos gets one policy, not a per-field split that would need a
    v2 overlay shape to express.

    ``repo`` need not be a field of the node being written: ``insert_task_comment``
    passes its task's repo purely so this resolves, since a ``TaskComment`` has
    no repo of its own but is still governed by its task's overlay."""
    repo = params.get("repo")
    if isinstance(repo, str) and repo:
        return repo
    repos = params.get("repos")
    if isinstance(repos, list) and repos and isinstance(repos[0], str):
        return repos[0]
    return None


class WriteGuard:
    """Scans and enforces on the free-text params of a single mutation.

    The detector set (:class:`~.registry.ScannerRegistry`) is fixed at
    construction — rebuilding it per write (replugging entry points,
    dotted-path imports) is out of scope for the v1 per-repo overlay.
    Enforcement policy (actions, allowlists, ``on_scanner_error``) is *not*
    fixed: it's resolved fresh per write via ``config.for_repo(repo)`` (ADR
    0001 amendment, 2026-07-09), so an ``[scan.overlay]`` table takes effect
    without rebuilding anything expensive. A :data:`CROSS_REPO_QUERIES` write
    gets ``config.strictest()`` instead, whatever its params say.
    """

    def __init__(self, config: ScanConfig, registry: ScannerRegistry) -> None:
        self._config = config
        self._registry = registry
        self._allowlist = compile_allowlist(config.allowlist)
        strictest = config.strictest()
        self._cross_repo = (strictest, compile_allowlist(strictest.allowlist))

    def __call__(self, query_name: str, params: dict) -> dict:
        if query_name not in FIELD_MAP:
            return params
        slug = params.get("slug")
        node_type, per_field, blocked = self._resolve_write(query_name, params)

        write_blocked = bool(blocked)
        self._audit(query_name, node_type, slug, per_field, write_blocked)
        if write_blocked:
            raise WriteBlocked(query_name, blocked)

        redactions: dict[str, str | list[str]] = {}
        for field, index, label, value, resolved in per_field:
            to_redact = [f for f, a, _ in resolved if a == "redact"]
            if to_redact:
                rewritten = redact_spans(value, to_redact)
                if index is None:
                    redactions[field] = rewritten
                else:
                    items = redactions.setdefault(field, list(params[field]))
                    items[index] = rewritten
                # Recorded HERE, next to the rewrite, rather than left to
                # the audit log: the audit trail tells an operator what the
                # detectors did, and tells the caller nothing. A redaction
                # the caller never hears about is an unrecoverable edit to
                # their data reported as a clean success — see notice.py.
                notice.record(query_name, slug, label, to_redact)

        if redactions:
            return flag_redacted({**params, **redactions})
        return params

    def refuse_blocked(self, query_name: str, params: dict) -> None:
        """Raise :class:`WriteBlocked` if the ``query_name`` write of ``params`` would.

        For a caller that reuses an existing node instead of writing it, e.g. a
        Topic whose slug already exists: the reuse stands in for the write, so
        it has to be refused the same way. A refusal is audited as the write's
        would be. Otherwise nothing is recorded, because nothing is stored.
        """
        node_type, per_field, blocked = self._resolve_write(query_name, params)
        if blocked:
            self._audit(query_name, node_type, params.get("slug"), per_field, True)
            raise WriteBlocked(query_name, blocked)

    def _resolve_write(
        self, query_name: str, params: dict
    ) -> tuple[str, list[_FieldFindings], list[tuple[str, Finding]]]:
        node_type, fields = FIELD_MAP[query_name]
        config, allowlist = self._policy(query_name, _repo_of(params))

        # Resolve every field's findings to an action first, without emitting
        # audit events or mutating anything, so the write's fate (blocked or
        # not) is known before it's recorded — otherwise a block in field B
        # would leave field A's redact/warn findings audited as having
        # happened, when in fact nothing about this write was ever persisted.
        # A suppressed finding's action is downgraded to "warn" up front, so
        # it can never contribute to `blocked` or `redactions` below —
        # allowlisting always wins over the category/per-finding policy.
        per_field: list[_FieldFindings] = []
        blocked: list[tuple[str, Finding]] = []
        for field, index, value in _scannable(params, fields):
            label = field if index is None else f"{field}[{index}]"
            resolved = self._resolve(value, field, node_type, config, allowlist)
            if not resolved:
                continue
            per_field.append((field, index, label, value, resolved))
            blocked.extend((label, f) for f, a, _ in resolved if a == "block")
        return node_type, per_field, blocked

    @staticmethod
    def _audit(
        query_name: str,
        node_type: str,
        slug: str | None,
        per_field: list[_FieldFindings],
        write_blocked: bool,
    ) -> None:
        for _, _, label, _, resolved in per_field:
            for finding, action, reason in resolved:
                audit.emit(
                    query_name=query_name,
                    node_type=node_type,
                    field=label,
                    slug=slug,
                    finding=finding,
                    action=action,
                    write_blocked=write_blocked,
                    suppressed_by=reason,
                )

    def stored_text(
        self, query_name: str, field: str, value: str, repo: str | None
    ) -> str:
        """``value`` with every span a ``query_name`` write would not store as-is.

        For a caller that derives something permanent from a field before the
        write that scans it, e.g. a slug built from a title. The slug is the
        node's ``@key`` and is never scanned, so a span redacted out of the
        title would otherwise live on in it.

        A span the write would block is replaced too, though that write will
        fail anyway. Only ``warn`` (including an allowlisted finding) keeps it,
        matching what the write stores. Emits no audit event and records no
        notice: the write that follows does both, for the field itself.

        Fails closed: when ``value`` cannot be scanned (a scanner raises, under
        either ``on_scanner_error`` setting, or ``query_name`` has no
        ``FIELD_MAP`` entry) this returns :data:`UNSCANNED` instead of
        ``value``. The write scans the field again on its own, so a scanner
        that fails here and succeeds there would otherwise leave the stored
        field redacted and the permanent slug carrying the raw text.
        """
        entry = FIELD_MAP.get(query_name)
        if entry is None:
            logger.warning(
                "witan.scan.slug_unscanned",
                query_name=query_name,
                field=field,
                reason="unmapped_query",
            )
            return UNSCANNED
        node_type, _ = entry
        config, allowlist = self._policy(query_name, repo)
        try:
            findings = self._registry.scan(value, field, node_type)
        except ScannerError as exc:
            logger.warning(
                "witan.scan.slug_unscanned",
                query_name=query_name,
                field=field,
                reason="scanner_failed",
                scanner=exc.scanner,
                exc_info=True,
            )
            return UNSCANNED
        dropped = [
            f
            for f, action, _ in self._classify(findings, value, config, allowlist)
            if action != "warn"
        ]
        return redact_spans(value, dropped) if dropped else value

    def _policy(
        self, query_name: str, repo: str | None
    ) -> tuple[ScanConfig, list[re.Pattern[str]]]:
        if query_name in CROSS_REPO_QUERIES:
            return self._cross_repo
        config = self._config.for_repo(repo)
        # Compare values, not identity: an overlay that matched but didn't
        # touch `allowlist` (e.g. it only overrides secret_action) still
        # returns a *new* ScanConfig from for_repo(), and recompiling the
        # same patterns on every such write would be pure waste.
        allowlist = (
            self._allowlist
            if config.allowlist == self._config.allowlist
            else compile_allowlist(config.allowlist)
        )
        return config, allowlist

    def _resolve(
        self,
        value: str,
        field: str,
        node_type: str,
        config: ScanConfig,
        allowlist: list[re.Pattern[str]],
    ) -> list[tuple[Finding, ScanAction, str | None]]:
        return self._classify(
            self._scan(value, field, node_type, config), value, config, allowlist
        )

    def _classify(
        self,
        findings: list[Finding],
        value: str,
        config: ScanConfig,
        allowlist: list[re.Pattern[str]],
    ) -> list[tuple[Finding, ScanAction, str | None]]:
        resolved: list[tuple[Finding, ScanAction, str | None]] = []
        for f in findings:
            reason = suppression_reason(f, value, config, allowlist)
            action = (
                "warn" if reason else f.action or self._action_for(f.category, config)
            )
            resolved.append((f, action, reason))
        return resolved

    def _scan(
        self, value: str, field: str, node_type: str, config: ScanConfig
    ) -> list[Finding]:
        try:
            return self._registry.scan(value, field, node_type)
        except ScannerError as exc:
            if config.on_scanner_error == "warn":
                # Keyed rather than interpolated, matching the audit event: a
                # scanner failing open is the one condition an operator needs
                # to alert on per-scanner, and `sum by (scanner)` beats a
                # regex over a sentence.
                logger.warning(
                    "witan.scan.scanner_failed",
                    scanner=exc.scanner,
                    node_type=node_type,
                    field=field,
                    on_scanner_error="warn",
                    exc_info=True,
                )
                return []
            raise  # fail-closed: the ScannerError aborts the write

    def _action_for(self, category: str, config: ScanConfig) -> ScanAction:
        return config.pii_action if category == "pii" else config.secret_action


def write_guard_from_config(config: ScanConfig) -> WriteGuard | None:
    """Build the guard, or None when scanning is disabled.

    Returning None keeps the write path completely untouched (and skips
    loading any plugins) when scanning is explicitly turned off — it's on by
    default.
    """
    if not config.enabled:
        return None
    return WriteGuard(config, ScannerRegistry.from_config(config))
