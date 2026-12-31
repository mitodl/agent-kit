"""Pooled HTTP transport for a deployed omnigraph-server.

``OmnigraphClient`` drives the ``omnigraph`` CLI as a subprocess for every call.
Locally a subprocess has to run anyway — it is the thing that opens the Lance
directory. Against a remote ``omnigraph-server`` it is pure overhead on top of an
HTTP roundtrip, and the spike measured it as **77-81% of every read** on a
compacted store (25.9ms via the CLI vs 5.1ms over a keep-alive connection at one
worker; 45.8 vs 10.7 at eight). The bare fork/exec floor is only 6.7-14.7ms, so
the subprocess costs 2-3x the raw spawn — the rest is per-invocation CLI work
(config resolution, ``.gq`` parse, client construction, a fresh TCP connection
every time). See docs/internals/design/omnigraph-remote-call-overhead-spike.md.

This module is that connection. It is deliberately NOT a second
``OmnigraphClient``: when it was written, omnigraph-server 0.8.1 exposed only
``query``, ``mutate`` and ``graphs`` over HTTP, while the client's surface also
includes ``branch``, ``commit``, ``optimize``, ``cleanup``, ``schema apply`` and
``repair``. A second client class would have to either drop those or shell out
for them anyway. So this is a transport for the verbs that have an HTTP
equivalent, and everything else stays on the CLI. ``load``, ``export`` and
``commit list`` joined that set later (see :meth:`PooledTransport.load_ndjson`,
:meth:`PooledTransport.export` and :meth:`PooledTransport.commits`), because
the 0.14 CLI refuses a plain-http server target and the deployed data tier is
one.

WHY IT RETURNS AN OUTCOME RATHER THAN RAISING

``OmnigraphClient._execute`` already carries a carefully-tuned policy loop:
connect-failure retries budgeted against a measured server restart, per-actor
admission-cap backoff, optimistic-concurrency retry, and
``surface_conflict`` for CAS callers. That policy must NOT be duplicated here —
two copies would drift, and the drift would show up as the two transports
behaving differently under load, which is close to undebuggable.

Instead every call returns an :class:`Outcome` carrying an explicit ``kind``,
and ``_execute`` runs the same loop over it that it runs over a subprocess
result. The subprocess path keeps classifying from stderr text exactly as
before; this path classifies from HTTP status and exception type, which is
strictly better information. One policy, two ways of reaching it.

STDLIB ONLY — ``witan_core``'s base modules take no dependencies (see the
package's pyproject), and ``http.client`` is also precisely what the spike
measured, so these numbers describe this code rather than a different client.
"""

from __future__ import annotations

import http.client
import json
import logging
import socket
import ssl
import threading
import time
import urllib.parse
from typing import BinaryIO, NamedTuple

from witan_core.bearer import bearer_token

_log = logging.getLogger(__name__)

# Classification vocabulary shared with the subprocess path. `_execute` maps a
# subprocess's stderr onto these same names, so a condition is handled
# identically no matter which transport reported it.
UNAVAILABLE = "unavailable"
ADMISSION_CAP = "admission_cap"
RETRYABLE = "retryable"
NEEDS_REPAIR = "needs_repair"
FATAL = "fatal"
OK = "ok"

#: A conditional write whose stated precondition was false — omnigraph's
#: ``/mutate/if-graph-commit`` answering 412, or the CLI's ``--if-commit``
#: exiting 4 (upstream #470).
#:
#: ★ TERMINAL, AND DELIBERATELY NOT :data:`RETRYABLE`, WHICH IS THE WHOLE POINT
#: OF GIVING IT ITS OWN NAME. 409 and 412 look like the same family and mean
#: opposite things:
#:
#:     409  the branch head moved under you. Nothing was written. Try again —
#:          the same write is still what you want.
#:     412  the precondition YOU STATED is false. Nothing was written. Do NOT
#:          re-send this write; re-read and decide what you now want.
#:
#: Retrying a 412 re-applies a claim over whoever won the race, which is the
#: exact failure ``surface_conflict`` exists to prevent. Upstream is explicit
#: that it "is never replayed by the insert-only reprepare loop", and this
#: classification is what makes that true on our side too.
PRECONDITION_FAILED = "precondition_failed"

#: The request's credential resolves to another actor than its
#: :data:`IF_ACTOR_HEADER` names: omnigraph 0.14's ``412 actor_mismatch``,
#: refused before graph lookup or any effect.
#:
#: ★ ITS OWN KIND BECAUSE IT SHARES 412 WITH :data:`PRECONDITION_FAILED` AND
#: MEANS SOMETHING ELSE. A failed precondition says the graph moved, so the
#: caller re-reads and decides again (and a compare-and-swap caller loses
#: the race). This says witan holds the wrong token for the actor it is
#: serving, which no re-read fixes and which must never read as a lost race.
#: Terminal, and nothing was written.
ACTOR_MISMATCH = "actor_mismatch"

#: A full-text index whose analyzer generation cannot be proven compatible with
#: the running engine — omnigraph 0.10.0's ``FullTextIndexRebuildRequired``,
#: answered as HTTP 409 with a ``full_text_index_rebuild_required`` detail
#: object (upstream #581).
#:
#: ★ TERMINAL, AND IT HAS TO BE NAMED BECAUSE 409 ALREADY MEANS "RETRY ME".
#: :func:`classify_status` treats a bare 409 as :data:`RETRYABLE` on the status
#: alone — deliberately, see the comment there — so without this check first,
#: every BM25/``search()`` request against a pre-upgrade index would be retried
#: the full budget and then surface as a generic retry-exhausted error, hiding
#: the one sentence that says what to do. Upstream is explicit that it "is not
#: cleared by retrying".
#:
#: ★ IT IS NOT A BROKEN GRAPH, and specifically not :data:`NEEDS_REPAIR`.
#: Upstream's own doc comment on the variant: "Ordinary reads remain available;
#: do not return a partial indexed result." Only full-text queries are refused,
#: and the fix is one explicit command per branch:
#:
#:     omnigraph index rebuild --kind full-text --target <target> --branch <branch>
#:
#: (``rebuild-full-text-indexes <URI> --branch <branch>`` before 0.15, which
#: deprecated that name in upstream #1150.)
#:
#: Running ``omnigraph repair`` here would be a much heavier hammer aimed at
#: the wrong thing.
FULL_TEXT_REBUILD_REQUIRED = "full_text_rebuild_required"

#: The branch-wide write barrier: "recovery required for operation …: pending
#: Load recovery operation blocks writes on branch 'main'".
#:
#: ★ ONE SIGNAL, TWO CONDITIONS, AND THE CLIENT CANNOT TELL THEM APART. That
#: ambiguity is the whole reason this has its own name, and it is why a WRITE
#: carrying it is terminal rather than retried:
#:
#:   * an effect-free BYSTANDER BARRIER — reproduced locally in ~20s with six
#:     concurrent single-row appends to DISTINCT keys, where five losers got
#:     this and a write issued immediately afterwards succeeded with no
#:     ``omnigraph repair`` and no intervention; and
#:   * a request whose TABLE EFFECTS MAY ALREADY HAVE LANDED — upstream #470 is
#:     explicit that a foreign writer winning after local arbitration returns
#:     this, "not a false 412", with recovery outstanding.
#:
#: A shorter retry budget does not make the second case safe. It only narrows
#: the window in which a duplicate mutation is created once recovery rolls the
#: original operation forward. So ``_retry_loop`` raises
#: :class:`~witan_core.omnigraph.WriteIndeterminate` for a write and lets the
#: caller re-read, and retries only READS, which cannot duplicate anything.
#:
#: ★ NOT :data:`NEEDS_REPAIR`, which is terminal and sends an operator to
#: ``omnigraph repair`` for a store that merely had a concurrent writer; the
#: repro showed nothing needed repairing.
#:
#: ★ AND NOT SOMETHING ``surface_conflict`` MAY SWALLOW. A CAS caller must lose
#: a GENUINE race rather than treat a bystander barrier as a lost race — the
#: barrier fires for writers contending with nobody, so reporting ``lost_race``
#: there would be a confident wrong answer.
RECOVERY_REQUIRED = "recovery_required"

#: A fork, merge or branch start named a graph commit that a completed
#: ``cleanup`` released: omnigraph 0.18's HTTP 410 ``snapshot_released``
#: ("cleanup released graph commit <id>; select a retained snapshot"),
#: disposition ``effects: none, action: fix``. Measured on the 0.18.0 binary
#: with ``POST /graphs/<id>/branches`` naming ``from_commit`` after
#: ``cleanup --keep 1``.
#:
#: Its own kind rather than :data:`FATAL` so the client can say what to do
#: instead: the commit is gone for good, so only a retained commit or a branch
#: head will serve. Terminal on the first attempt, and nothing was written.
#: witan forks every view from a branch head, so only an explicit old commit
#: or a merge whose base was released can meet it.
SNAPSHOT_RELEASED = "snapshot_released"

#: The error code of :data:`SNAPSHOT_RELEASED`.
SNAPSHOT_RELEASED_CODE = "snapshot_released"

#: omnigraph 0.18's HTTP 409 for a write whose staged files a ``cleanup``
#: collected (or could collect) before it published. Disposition ``effects:
#: none, action: retry``: the write was refused, nothing was published, and
#: sending it again stages fresh files (``ErrorCode::action`` and the
#: ``StagedObjectExpired`` doc comment, crates/omnigraph-api-types/src/lib.rs
#: at v0.18.0). :func:`classify_disposition` reads it as :data:`RETRYABLE`,
#: not as the admission cap its ``retry`` action would otherwise select,
#: because nothing is busy: the remedy is the resend itself.
STAGED_OBJECT_EXPIRED_CODE = "staged_object_expired"

#: The response did not carry the server's HTTP contract stamp, or carried
#: another contract's (see :func:`contract_violation`). Never retried. Its own
#: kind, not FATAL, so the policy loop can raise ``WriteIndeterminate`` for a
#: write: nothing in such a response says whether the write was applied.
CONTRACT_VIOLATION = "contract_violation"

#: The command's effects are partial or unknown, so a write may have landed:
#: the omnigraph 0.14 CLI exited 2, or a write's error body carried a
#: disposition in :data:`INDETERMINATE_EFFECTS`. Never retried, and a write
#: raises ``WriteIndeterminate``, as for :data:`CONTRACT_VIOLATION`.
OUTCOME_UNKNOWN = "outcome_unknown"

#: The 0.14 ``disposition.effects`` values that say a refused request may
#: still have changed the graph. Upstream answers a ``/load`` whose fork
#: published before its rows were refused with HTTP 409 and ``partial``
#: (crates/omnigraph-server/tests/integration/data_routes.rs at v0.14.0), and
#: the 409 rule in :func:`classify_status` would otherwise replay it.
INDETERMINATE_EFFECTS = frozenset({"partial", "unknown"})

#: The 0.14 code for a write the server could not settle. The server answers
#: it (HTTP 500) in place of the failing step's own code whenever it marked
#: the failure completion-uncertain (``ApiError::answered_code``,
#: crates/omnigraph-server/src/lib.rs at v0.14.0), so a DataFusion error
#: inside a write, which 0.13 sent as a plain 400, arrives as this.
OUTCOME_UNKNOWN_CODE = "outcome_unknown"

#: The 0.14 code for a refused :data:`IF_ACTOR_HEADER` assertion.
ACTOR_MISMATCH_CODE = "actor_mismatch"

#: The kinds the policy loop retries for a write, which a disposition in
#: :data:`INDETERMINATE_EFFECTS` turns into :data:`OUTCOME_UNKNOWN`.
_REPLAYED_KINDS = frozenset({RETRYABLE, UNAVAILABLE, ADMISSION_CAP})

#: The conditional-write precondition header (upstream #470). Sent raw and
#: exactly once, and ONLY to the dedicated routes below — the ordinary
#: ``/mutate`` rejects it outright rather than ignoring an unknown header,
#: which is what stops a precondition from being silently dropped.
IF_GRAPH_COMMIT_HEADER = "Omnigraph-If-Graph-Commit"

#: Path suffix selecting the conditional variant of a write route.
IF_GRAPH_COMMIT_SUFFIX = "/if-graph-commit"

#: HTTP contract 0.14's actor assertion: the actor the caller expects its
#: bearer token to resolve to. A 0.14 server refuses a request whose
#: credential resolves to anyone else with ``412 actor_mismatch``, after
#: authentication and before graph lookup or any effect
#: (``require_expected_actor``, crates/omnigraph-server/src/handlers.rs at
#: v0.14.0). A 0.13 server ignores it (sent locally to 0.13.0: the request
#: ran as if it were absent), so it is sent whatever contract the transport
#: speaks, and asserts nothing there. An unauthenticated server resolves no
#: actor and refuses every request that carries it.
IF_ACTOR_HEADER = "Omnigraph-If-Actor"

#: The HTTP contract discriminator omnigraph-server 0.12 introduced. Every
#: protected route (everything this module calls; ``/healthz`` and ``/readyz``
#: are public) answers ``400 api_contract_mismatch`` unless the request
#: carries exactly one of these with exactly the server's value, and the
#: server stamps the same header on every response, errors included.
HTTP_API_CONTRACT_HEADER = "Omnigraph-Http-Api"

#: The contract of the pinned omnigraph release. Upstream keeps it separate
#: from the package version (``omnigraph-api-types``: "independent of the
#: package version and graph-storage stamp"), so it is its own constant and
#: not derived from ``_OMNIGRAPH_VERSION``. 0.12.0 required ``0.12``, 0.13.0
#: ``0.13`` and 0.14.0 requires ``0.14``. ``bin/check_omnigraph_format.py``
#: asserts it against the pinned binary.
HTTP_API_CONTRACT = "0.14"

#: Every contract this client can speak, the pinned one first. A transport
#: speaks whichever of these its server stamps (see
#: :meth:`PooledTransport.contract`), so a running witan survives the data tier
#: moving between any two of these. That needs this witan deployed first: one
#: deployed before the list gained the new contract fails every call against
#: the new server (Production, 2026-11-04). The witan image labels this list
#: (``WITAN_HTTP_API_CONTRACTS`` in docker/witan.Dockerfile, held to it by
#: ``just check-omnigraph-pins``), and ol-infrastructure's omnigraph preview
#: refuses a server image whose contract the deployed witan image doesn't
#: label. The wire difference from 0.13 to 0.14
#: on every route this module calls is additive in both directions, and a 0.13
#: error carries no ``disposition``, which :func:`error_disposition` reads as
#: absent, so :func:`classify_status` uses its status fallback for it.
SUPPORTED_HTTP_API_CONTRACTS = (HTTP_API_CONTRACT, "0.13")

#: The public route the contract is discovered from. Both supported servers
#: stamp it, unauthenticated, and upstream's own CLI asks it before every data
#: request for the same reason.
HEALTHZ_PATH = "/healthz"

#: The probe's own timeout, well under :data:`DEFAULT_TIMEOUT_SECONDS`. The
#: probe is a ``HEAD`` with no work behind it, so a server slower than this to
#: answer it is not one the request should wait on twice.
PROBE_TIMEOUT_SECONDS = 5.0

#: The error code both supported servers give for a missing, repeated or
#: wrong contract header. The refusal runs before graph resolution and body
#: work, so nothing was applied and a write may be resent once.
CONTRACT_MISMATCH_CODE = "api_contract_mismatch"

# A pooled connection idle longer than this is closed and reopened rather than
# reused. It is not a performance knob — it is what keeps the connect-failure
# classification honest.
#
# A server that closed an idle keep-alive connection fails the NEXT request at
# send time, and at that point we cannot prove whether the request reached it.
# For a read that ambiguity is harmless (retry); for a mutate it is not (the
# write may have committed, and re-applying it is exactly what `surface_conflict`
# exists to prevent). Reopening after a short idle makes almost every such
# failure happen during `connect()` instead — where it is provably pre-send and
# can be retried safely for reads and writes alike.
#
# Deliberately well below any plausible server idle timeout: the cost of being
# wrong in this direction is one extra TCP handshake on a cold call, against a
# spurious hard error on a write in the other.
IDLE_REUSE_MAX_SECONDS = 5.0

# No timeout at all is what the subprocess path had (`subprocess.run` with no
# `timeout=`), so anything finite is a tightening. Set well above the worst
# measured write — p50 hit 1.65s at 8 concurrent writers, and that was a
# server-side serialization limit that grows with load — so this only fires on a
# genuinely wedged server rather than on a slow-but-working one.
DEFAULT_TIMEOUT_SECONDS = 120.0

JSON_CONTENT_TYPE = "application/json"
NDJSON_CONTENT_TYPE = "application/x-ndjson"

#: How much of a streamed export body is read per ``read()``. Only bounds the
#: memory one chunk holds; the socket timeout still applies per read, so a
#: large export that keeps producing never trips it.
EXPORT_CHUNK_BYTES = 1 << 20


class Disposition(NamedTuple):
    """What an omnigraph 0.14 error says the request did and asks for next.

    ``effects`` is ``none``, ``partial`` or ``unknown``; ``action`` is
    ``fix``, ``refresh``, ``retry``, ``recover`` or ``reconcile``
    (``DispositionEffects``/``DispositionAction`` in omnigraph-api-types at
    v0.14.0). ``code`` is the error's own code, which the server derives the
    action from (``ErrorCode::action``).
    """

    code: str | None
    effects: str
    action: str


class Outcome(NamedTuple):
    """The result of one HTTP attempt, in the shape ``_execute``'s loop wants.

    ``kind`` is one of the module-level classification constants. ``body`` is the
    response body verbatim — the same JSON text the CLI would have printed on
    stdout, so callers parse one format regardless of transport, with no
    re-serialization on the hot path. ``error`` is the human-readable message for
    a failure, and is what ends up in the ``RuntimeError`` the client raises.

    ``retry_after`` is the server's own ``Retry-After``, in seconds, when it sent
    one. The CLI path cannot have it — omnigraph's error path prints the JSON
    body's message and discards the response headers — so this is a signal only
    the HTTP transport can carry, and the policy loop treats its absence as
    "no hint" rather than as "retry immediately".

    ``disposition`` is the error body's, when the server sent one (0.14).
    """

    kind: str
    body: str = ""
    error: str = ""
    status: int | None = None
    retry_after: float | None = None
    disposition: Disposition | None = None


def parse_retry_after(value: str | None) -> float | None:
    """Seconds from a ``Retry-After`` header value, or None if there is no usable one.

    Only the delta-seconds form is read. RFC 9110 also allows an HTTP-date, but
    omnigraph-server sends delta-seconds (``Retry-After: 60``), and honouring a
    date would mean trusting the caller's clock against the server's — a wrong
    answer in the one direction that matters, since a skewed clock turns "wait a
    minute" into "wait an hour" or into no wait at all. Anything unparseable is
    None, which the policy loop reads as "the server gave no hint" and falls
    back to its own schedule.

    Negative values are dropped for the same reason a missing header is: a
    sleep of a negative duration is not what the server asked for, and treating
    it as zero would silently turn a malformed header into a hot retry.
    """
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except (ValueError, AttributeError):
        return None
    return seconds if seconds >= 0 else None


def _statement_payload(source: str, params: dict | None, branch: str | None) -> dict:
    """The JSON body for a query/mutate: ``params`` and ``branch`` present only
    when there is one.

    Separate from the two call sites so read and write cannot drift on the one
    thing 0.11 distinguishes — see :meth:`PooledTransport.query`. An absent
    ``branch`` is ``main`` server-side, and a branch statement refuses the key.
    """
    payload: dict = {"query": source}
    if params is not None:
        payload["params"] = params
    if branch is not None:
        payload["branch"] = branch
    return payload


#: The 503 ``graph_unavailable`` a 0.13 server gives for a graph that failed
#: to open at startup. Verbatim on 0.13.0: "graph is unavailable; an operator
#: must apply an explicit correction or restart after fixing startup
#: configuration". The server does not retry a blocked graph until its next
#: restart, so waiting out the restart budget on every call only delays this
#: message. A loading graph and one mid-transition answer with the same status
#: and code and different prose, and those do clear, so the prose is the only
#: discriminator there is.
GRAPH_BLOCKED_MARKER = "graph is unavailable; an operator must"


def is_graph_blocked(message: str) -> bool:
    return GRAPH_BLOCKED_MARKER in message.lower()


#: Wording of a dataset whose Lance HEAD moved past the published version. No
#: 0.14 code names this (the optimize path says "published dataset/Lance HEAD
#: drift — run omnigraph repair", crates/omnigraph/src/db/omnigraph/optimize.rs
#: at v0.14.0), so prose stays its only signal on both paths.
_NEEDS_REPAIR_MARKERS = ("ahead of manifest", "omnigraph repair")

#: The 0.14 codes whose disposition action is ``retry`` because the server or
#: graph is not serving yet, as opposed to a busy actor or a request that ran
#: out of time. They get the restart-length wait.
_UNSERVED_CODES = frozenset({"service_unavailable", "graph_unavailable"})


def classify_disposition(disposition: Disposition, message: str) -> str:
    """Map a 0.14 error's code and disposition onto the shared classification
    names.

    The disposition is the server's own statement of what the request did
    (``effects``) and what it asks for next (``action``), so it replaces the
    status and message markers :func:`classify_status` falls back to. Two
    conditions still need the message, because no code separates them:
    a graph that failed to open (``graph_unavailable`` like a loading one,
    see :data:`GRAPH_BLOCKED_MARKER`) and a drifted dataset
    (:data:`_NEEDS_REPAIR_MARKERS`).

    A write whose effects are partial, or unknown under a code that would
    otherwise be replayed (a ``conflict``, a ``retry``), is
    :data:`OUTCOME_UNKNOWN`: replaying it could apply it twice. A read never
    carries either, since the server reports effects only for a request that
    submitted a write. An ``unknown`` under a terminal code such as
    ``bad_request`` stays :data:`FATAL`. Nothing retries it, and 0.14 reports
    ``unknown`` for every refusal inside a write that the engine did not tag,
    a missing edge endpoint included.
    """
    code, effects, action = disposition
    if code == OUTCOME_UNKNOWN_CODE or effects == "partial":
        return OUTCOME_UNKNOWN
    if code == ACTOR_MISMATCH_CODE:
        return ACTOR_MISMATCH
    if action == "recover":
        # `recover` is what the server sends for a detail that must be
        # resolved or rebuilt first: a recovery intent, or a full-text index
        # to rebuild or build. Both are terminal for a write and neither
        # clears by retrying the same request.
        return (
            RECOVERY_REQUIRED
            if code == "recovery_required"
            else FULL_TEXT_REBUILD_REQUIRED
        )
    if code == SNAPSHOT_RELEASED_CODE:
        return SNAPSHOT_RELEASED
    # The code, not the action, names the failing step from here on: the
    # server replaces the step's action with `reconcile` when effects are
    # unknown, and the step is what decides whether this would be replayed.
    if code == "precondition_failed":
        kind = PRECONDITION_FAILED
    elif code in _UNSERVED_CODES:
        kind = FATAL if is_graph_blocked(message) else UNAVAILABLE
    elif code == STAGED_OBJECT_EXPIRED_CODE:
        kind = RETRYABLE
    elif code == "too_many_requests" or action == "retry":
        # A busy actor (429) or a request the server dropped before starting
        # it (a request timeout): the admission cap's short budget, honouring
        # Retry-After.
        kind = ADMISSION_CAP
    elif any(marker in message.lower() for marker in _NEEDS_REPAIR_MARKERS):
        kind = NEEDS_REPAIR
    elif code == "conflict":
        # `refresh`: the branch moved under the request. The same write is
        # still what the caller wants, so it is retried, as a 409 always was.
        kind = RETRYABLE
    else:
        kind = FATAL
    if kind in _REPLAYED_KINDS and effects in INDETERMINATE_EFFECTS:
        return OUTCOME_UNKNOWN
    return kind


def classify_status(
    status: int, message: str, disposition: Disposition | None = None
) -> str:
    """Map an HTTP status + error message onto the shared classification names.

    An error body with a disposition (0.14) is classified from it, by
    :func:`classify_disposition`. The rest of this function is the fallback
    for a body without one: a 0.13 server, or a proxy answering in the
    server's place.

    There, the status is the primary signal and is strictly better than what
    the CLI path had: a 429 is unambiguously the per-actor admission cap,
    where the CLI could only match the message text. The message is still
    consulted for the conflict/repair conditions, which the server reports as
    a 4xx/5xx with the same wording the CLI surfaced — so the markers those
    were tuned against remain the right discriminator.
    """
    if disposition is not None:
        return classify_disposition(disposition, message)
    if status == 429:
        return ADMISSION_CAP
    lowered = message.lower()
    if status == 412 or "precondition_failure" in lowered:
        # See PRECONDITION_FAILED: terminal, and the inverse of the 409 rule
        # further down. Checked BEFORE the message markers because a
        # precondition failure is not up for reinterpretation by prose — the
        # server has told us our stated condition was false, and no wording
        # makes that retryable.
        return PRECONDITION_FAILED
    if status == 503:
        # ★ NOT EVERY 503 IS "WAIT FOR THE SERVER". The blanket rule below rests
        # on a premise this one breaks: that a 503 proves the request was
        # rejected rather than applied. `recovery_required` carries the
        # opposite warning — upstream #470 says "table effects may already
        # require recovery" — so retrying it could re-apply a write whose
        # effects are partly present. That is the indeterminate write this
        # project spent four defects removing, arriving through the status code
        # we trust most.
        #
        # It gets its own kind so `_retry_loop` can act on that distinction:
        # terminal for a write, retried for a read. See RECOVERY_REQUIRED.
        if "recovery required" in lowered or "recovery_required" in lowered:
            return RECOVERY_REQUIRED
        # A blocked graph stays blocked until an operator acts. See
        # GRAPH_BLOCKED_MARKER.
        if is_graph_blocked(lowered):
            return FATAL
        # The server is up enough to answer but not to serve. Same remedy as an
        # unreachable server (wait for it), and the response proves the request
        # was rejected rather than applied, so it is safe for writes too.
        return UNAVAILABLE
    if any(marker in lowered for marker in _NEEDS_REPAIR_MARKERS):
        return NEEDS_REPAIR
    if any(
        marker in lowered
        for marker in ("stale view", "manifest table version", "refresh and retry")
    ):
        return RETRYABLE
    # BEFORE the 409 catch-all below, which would otherwise retry this to
    # exhaustion — see FULL_TEXT_REBUILD_REQUIRED. The structured detail key is
    # the primary signal because it is a wire contract; the prose is checked too
    # so the CLI path and any non-JSON relay reach the same answer.
    if any(
        marker in lowered
        for marker in (
            "full_text_index_rebuild_required",
            "rebuild-full-text-indexes",
            "index rebuild --kind full-text",
        )
    ):
        return FULL_TEXT_REBUILD_REQUIRED
    if status == 409:
        # ★ A CONFLICT IS THE ONE STATUS THAT MEANS "RETRY ME" MOST LITERALLY,
        # and it was falling through to FATAL because this function only ever
        # recognised a conflict by its PROSE. The markers above were tuned
        # against the wordings omnigraph used when they were written; 0.10.0
        # rejects a racing writer with a sentence none of them match:
        #
        #   write authority 'graph_head:main' changed during preparation
        #   (expected 01M08E24Y…, current 01M08E27K…) — reprepare from the
        #   current branch state (HTTP 409, conflict)
        #
        # Classifying on the STATUS fixes that permanently: the server can
        # reword the precondition — and it has, twice — without silently
        # turning a losable race back into a hard failure. Message markers stay
        # first so a 409 that also names drift is still reported as drift.
        #
        # SAFE FOR WRITES, which is why it may sit alongside 429/503 rather
        # than only being retried for idempotent calls: the server rejected
        # this at PREPARE, before the commit, so the response proves nothing
        # was written. That is the same guarantee that makes 503 safe here.
        #
        # ★ AND IT IS WHAT MAKES A COMPARE-AND-SWAP LOSER LEGIBLE. `_retry_loop`
        # turns RETRYABLE into `OmnigraphConflict` for a `surface_conflict`
        # caller, which `task_claim` catches to re-read and return a structured
        # `{"claimed": false, "reason": "lost_race"}`. Left FATAL, that whole
        # path is unreachable and 6 of 8 racers got an opaque RuntimeError
        # instead of an answer they could act on.
        return RETRYABLE
    return FATAL


def error_disposition(body: str) -> Disposition | None:
    """The code and disposition of a 0.14 error body, or ``None`` without one.

    The omnigraph 0.14 CLI prints the same object (plus ``http_status``) for a
    failed command, so this reads its JSON output too.
    """
    try:
        parsed = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict):
        return None
    disposition = parsed.get("disposition")
    if not isinstance(disposition, dict):
        return None
    effects = disposition.get("effects")
    action = disposition.get("action")
    if not isinstance(effects, str) or not isinstance(action, str):
        return None
    code = parsed.get("code")
    return Disposition(code if isinstance(code, str) else None, effects, action)


def error_message(status: int, body: str) -> str:
    """Pull the server's own message out of an error response.

    omnigraph-server answers with ``{"error": …, "code": …}``; anything else
    (an HTML 502 from an ingress, an empty body) is passed through verbatim
    rather than swallowed, because a proxy failing in front of the server is a
    real and confusing case and hiding its response would make it unreadable.
    """
    try:
        parsed = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        parsed = None
    if isinstance(parsed, dict):
        detail = parsed.get("error") or parsed.get("message")
        if isinstance(detail, str) and detail:
            code = parsed.get("code")
            return f"{detail} (HTTP {status}{f', {code}' if code else ''})"
    stripped = (body or "").strip()
    return f"HTTP {status}{f': {stripped}' if stripped else ''}"


def error_code(body: str) -> str | None:
    """The ``code`` of an omnigraph error body, or ``None`` without one."""
    try:
        parsed = json.loads(body)
    except (json.JSONDecodeError, TypeError):
        return None
    code = parsed.get("code") if isinstance(parsed, dict) else None
    return code if isinstance(code, str) else None


def contract_violation(values: list[str], sent: str) -> str | None:
    """Why a response's contract header is unacceptable, or None if it is fine.

    Upstream's rule (``docs/user/operations/server.md`` § HTTP contract): check
    the header before decoding the body, and a missing or incompatible one
    "means unknown effects, never permission to replay". A response without it
    came from something other than the omnigraph-server we speak to: a proxy
    answering in its place, or a server on another contract.

    :param values: Every :data:`HTTP_API_CONTRACT_HEADER` value on the response.
    :param sent: The contract the request carried.
    :returns: A message naming the violation, or ``None``.
    :rtype: str | None
    """
    if values == [sent]:
        return None
    found = ", ".join(repr(value) for value in values) if values else "none"
    return (
        f"response did not carry exactly one {HTTP_API_CONTRACT_HEADER}: "
        f"{sent} header (found {found})"
    )


class PooledTransport:
    """Keep-alive connections to one omnigraph-server, one per calling thread.

    Both MCP servers dispatch tool calls on a thread pool, so the pool is keyed
    by thread rather than guarded by a mutex: ``http.client`` connections are not
    thread-safe, and sharing one behind a lock would serialize precisely the
    concurrent reads the spike showed the server handles well (p50 degrades only
    5.1 → 10.7ms from 1 to 8 workers while throughput rises ~4x).

    A per-thread connection is also why no cleanup is needed: threads in a pool
    are long-lived, and a connection dies with its thread.

    The HTTP contract, unlike the connections, is one per transport: it is a
    property of the server, and every thread must send the same one.
    """

    def __init__(self, server_url: str, timeout: float = DEFAULT_TIMEOUT_SECONDS):
        parts = urllib.parse.urlsplit(server_url)
        if parts.scheme not in ("http", "https"):
            raise ValueError(
                f"pooled transport needs an http(s) server url, got {server_url!r}"
            )
        self.server_url = server_url
        self._scheme = parts.scheme
        self._host = parts.hostname or ""
        self._port = parts.port
        self._timeout = timeout
        self._local = threading.local()
        self._contract: str | None = None
        self._contract_lock = threading.Lock()

    # ── the HTTP contract ─────────────────────────────────────────

    @property
    def negotiated_contract(self) -> str | None:
        """The contract a probe or a refusal has settled on, or ``None`` before
        one has. Unlike :meth:`contract`, never probes."""
        with self._contract_lock:
            return self._contract

    def contract(self) -> str:
        """The contract to send this server, discovered on first use.

        A server that has not answered a probe yet gets the pinned contract and
        is probed again on the next call, so a down server reads as
        ``UNAVAILABLE`` from the request itself rather than from the probe.
        Probing before the first request, instead of learning from its refusal,
        matters for ``load/ndjson``: the server refuses a wrong contract at the
        middleware without reading the body, so a large upload can be cut
        mid-send and come back with no stamp to learn from.

        The probe runs outside the lock, under :data:`PROBE_TIMEOUT_SECONDS`,
        so a server that accepts connections and never answers costs each
        caller that much once, in parallel, rather than queueing every thread
        behind one probe at the full request timeout. Threads that probe at
        once all learn the same stamp. A server that answers without a single
        supported stamp is probed again on every call, at one ``HEAD`` each.
        """
        with self._contract_lock:
            if self._contract is not None:
                return self._contract
        stamp = self._probe_contract()
        with self._contract_lock:
            if self._contract is None and stamp in SUPPORTED_HTTP_API_CONTRACTS:
                self._adopt(stamp)
            return self._contract or HTTP_API_CONTRACT

    def refresh_contract(self) -> str:
        """Probe again, adopt a changed stamp, and return the contract to send.

        For a request that cannot learn from its own refusal: a large body sent
        with the wrong contract is cut at send, before any stamped answer, so
        a transport that cached the old contract would fail every such request
        after the data tier changed contract. A failed probe keeps what the
        transport has, and so does one that another thread overtook: if the
        contract changed while this probe was in flight, that change is newer
        than what this probe saw.
        """
        with self._contract_lock:
            before = self._contract
        stamp = self._probe_contract()
        with self._contract_lock:
            if (
                stamp in SUPPORTED_HTTP_API_CONTRACTS
                and self._contract == before
                and stamp != before
            ):
                self._adopt(stamp)
            return self._contract or HTTP_API_CONTRACT

    def _probe_contract(self) -> str | None:
        """``HEAD /healthz``'s contract stamp, or ``None`` if there is no single one."""
        conn = self._new_connection(min(self._timeout, PROBE_TIMEOUT_SECONDS))
        try:
            conn.request("HEAD", HEALTHZ_PATH)
            response = conn.getresponse()
            response.read()
        except (http.client.HTTPException, OSError):
            return None
        finally:
            conn.close()
        values = response.headers.get_all(HTTP_API_CONTRACT_HEADER) or []
        return values[0] if len(values) == 1 else None

    def _adopt(self, contract: str) -> None:
        """Speak ``contract`` from now on. Called with the contract lock held."""
        if contract != HTTP_API_CONTRACT and contract != self._contract:
            _log.warning(
                "%s speaks omnigraph HTTP contract %s, not the pinned %s; "
                "sending %s until it changes",
                self.server_url,
                contract,
                HTTP_API_CONTRACT,
                contract,
            )
        self._contract = contract

    def _switch_contract(self, sent: str, stamp: str) -> None:
        """Adopt the server's ``stamp`` after it refused ``sent``.

        Unless another thread already moved the transport on, in which case
        its contract stands. The refused call resends with ``stamp`` either
        way, since that is what the server that refused it speaks.
        """
        with self._contract_lock:
            if self._contract in (None, sent):
                self._adopt(stamp)

    # ── connection management ─────────────────────────────────────

    def _new_connection(
        self, timeout: float | None = None
    ) -> http.client.HTTPConnection:
        timeout = self._timeout if timeout is None else timeout
        if self._scheme == "https":
            return http.client.HTTPSConnection(
                self._host,
                self._port,
                timeout=timeout,
                context=ssl.create_default_context(),
            )
        return http.client.HTTPConnection(self._host, self._port, timeout=timeout)

    def _checkout(self) -> tuple[http.client.HTTPConnection, bool]:
        """This thread's connection and whether it is being reused.

        The reuse flag is what lets the caller tell a provably-pre-send failure
        from an ambiguous one — see :data:`IDLE_REUSE_MAX_SECONDS`.
        """
        conn = getattr(self._local, "conn", None)
        last_used = getattr(self._local, "last_used", 0.0)
        if conn is not None and time.monotonic() - last_used > IDLE_REUSE_MAX_SECONDS:
            self._discard()
            conn = None
        if conn is None:
            conn = self._new_connection()
            self._local.conn = conn
            return conn, False
        return conn, True

    def _discard(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                # Closing a socket that is already gone is not a failure worth
                # propagating — we are discarding it either way.
                pass
        self._local.conn = None

    def _describe(self, exc: BaseException, started: float) -> str:
        """``str(exc)``, plus the timeout budget when that is what expired.

        A socket timeout stringifies to bare ``"timed out"`` — no budget, no
        elapsed, no indication of which of the several deadlines in the stack
        fired. That is the entire operator-facing text of a failed CI index,
        and it is why one took five days to attribute: "timed out" is equally
        consistent with a TCP connect, a server-side deadline, and this
        client's own budget, and only the last one is true here.
        """
        elapsed = time.monotonic() - started
        # `socket.timeout` has been an alias of `TimeoutError` since 3.10, so
        # the builtin covers both spellings.
        if isinstance(exc, TimeoutError):
            # Name the constant ONLY when it is the one that supplied the
            # budget. A transport built with an explicit timeout gets the bare
            # number: pointing a reader at DEFAULT_TIMEOUT_SECONDS when that is
            # 120 and the budget that fired was 7.5 sends them to the wrong
            # setting, which is the same failure this whole message exists to
            # fix, one level up.
            source = (
                " — witan_core.omnigraph_http.DEFAULT_TIMEOUT_SECONDS"
                if self._timeout == DEFAULT_TIMEOUT_SECONDS
                else ""
            )
            return (
                f"timed out after {elapsed:.1f}s "
                f"(client timeout budget {self._timeout:g}s{source})"
            )
        return f"{exc} (after {elapsed:.1f}s)"

    # ── the call ──────────────────────────────────────────────────

    def post(
        self,
        path: str,
        payload: dict,
        token: str | None,
        *,
        idempotent: bool,
        if_graph_commit: str | None = None,
        sink: BinaryIO | None = None,
        actor: str | None = None,
    ) -> Outcome:
        """POST ``payload`` as JSON to ``path`` and classify the result.

        With ``sink``, a successful body is streamed into it rather than
        returned, and the outcome's ``body`` is empty. See :meth:`export`.
        """
        return self._send(
            "POST",
            path,
            json.dumps(payload),
            token,
            idempotent,
            if_graph_commit=if_graph_commit,
            sink=sink,
            actor=actor,
        )

    def get(self, path: str, token: str | None, *, actor: str | None = None) -> Outcome:
        """GET ``path``. A read, so always safe to repeat."""
        return self._send("GET", path, None, token, True, actor=actor)

    def _send(
        self,
        method: str,
        path: str,
        body: str | None,
        token: str | None,
        idempotent: bool,  # positional from private callers
        *,
        if_graph_commit: str | None = None,
        content_type: str = JSON_CONTENT_TYPE,
        sink: BinaryIO | None = None,
        actor: str | None = None,
    ) -> Outcome:
        """Send one request and classify the result.

        ``idempotent`` says whether re-sending is safe, and it is what decides
        every ambiguous case:

        - A failure during ``connect()`` is pre-send no matter what the caller
          is doing, so it is ``UNAVAILABLE`` (retryable) for reads and writes
          alike. This is the only failure that can be classified without
          consulting ``idempotent``.
        - A failure once the request is in flight — ``request()``,
          ``getresponse()`` or ``read()`` — is ``UNAVAILABLE`` only when
          idempotent, and ``FATAL`` otherwise. Being the connection's opener
          proves nothing here: ``connect()`` returning means the TCP handshake
          completed, not that the request was never written, and by
          ``getresponse()`` it definitely was.
        - A *reused* connection dying before any response byte additionally
          gets one immediate retry on a fresh connection when idempotent. That
          is the stale-keep-alive case, and it is a fast path, not a different
          safety rule.

        ``sink`` streams a successful body into a binary file instead of
        buffering it, see :meth:`_stream`. An error body is still read whole,
        since it is the server's short JSON envelope.

        ``actor`` is sent as :data:`IF_ACTOR_HEADER`, so a token that resolves
        to someone else is refused rather than attributed to them.
        """
        sent = self.contract()
        headers = {
            "Accept": NDJSON_CONTENT_TYPE if sink is not None else JSON_CONTENT_TYPE,
            HTTP_API_CONTRACT_HEADER: sent,
        }
        # Encoded here rather than by http.client, which encodes a str body as
        # ISO-8859-1 and so raises on any character outside it.
        payload = None if body is None else body.encode("utf-8")
        if payload is not None:
            headers["Content-Type"] = content_type
            headers["Content-Length"] = str(len(payload))
        if token:
            try:
                headers["Authorization"] = f"Bearer {bearer_token(token)}"
            except ValueError as exc:
                return Outcome(
                    kind=FATAL,
                    error=f"no request sent to {self.server_url}: the token {exc}",
                )
        if actor is not None:
            headers[IF_ACTOR_HEADER] = actor
        if if_graph_commit is not None:
            # Upstream #470 requires EXACTLY ONE of these, sent raw, and only to
            # the dedicated `/…/if-graph-commit` routes — the ordinary routes
            # reject the header rather than ignoring it. That fail-closed design
            # is deliberate and worth preserving on this side: an old server
            # 404s the conditional route before executing anything, instead of
            # silently dropping the precondition and mutating unconditionally.
            headers[IF_GRAPH_COMMIT_HEADER] = if_graph_commit

        stale_retried = False
        contract_resent = False
        while True:
            conn, reused = self._checkout()
            started = time.monotonic()
            try:
                if not reused:
                    # Connect explicitly so an unreachable server fails HERE,
                    # where nothing can have been sent. That is the whole basis
                    # for retrying a connect failure on a write — the same
                    # reasoning the subprocess path applies to the CLI's
                    # "tcp connect error".
                    conn.connect()
            except (socket.gaierror, OSError) as exc:
                self._discard()
                return Outcome(
                    kind=UNAVAILABLE,
                    error=(
                        f"could not connect to {self.server_url}: "
                        f"{self._describe(exc, started)}"
                    ),
                )

            try:
                conn.request(method, path, body=payload, headers=headers)
                response = conn.getresponse()
                streaming = sink is not None and 200 <= response.status < 300
                raw = b"" if streaming else response.read()
            except (http.client.HTTPException, OSError) as exc:
                self._discard()
                if reused and idempotent and not stale_retried:
                    stale_retried = True
                    # Stale keep-alive: the server closed an idle connection and
                    # we found out by trying to use it. Safe to repeat because
                    # the caller said so; a fresh connection is what the retry
                    # gets, since _discard cleared the pooled one.
                    continue
                # MID-FLIGHT. Everything in the `try` above is past the point of
                # no return: `request()` writes to the socket, `getresponse()`
                # means it was written, and `read()` means the server already
                # answered. So the write may have committed, and `UNAVAILABLE`
                # would hand it to a retry loop that re-sends it.
                #
                # Whether THIS call opened the connection is irrelevant here —
                # `connect()` succeeding says the handshake completed, not that
                # nothing was sent. Keying on that (rather than on `idempotent`)
                # was a real bug: it let a fresh-connection mutate be silently
                # re-applied, which is the exact thing `surface_conflict` exists
                # to prevent, one layer lower where no caller can opt out.
                return Outcome(
                    kind=UNAVAILABLE if idempotent else FATAL,
                    error=(
                        f"request to {self.server_url}{path} failed: "
                        f"{self._describe(exc, started)}"
                    ),
                )

            if not streaming:
                self._local.last_used = time.monotonic()
                if response.will_close:
                    self._discard()

            succeeded = 200 <= response.status < 300
            contract_values = response.headers.get_all(HTTP_API_CONTRACT_HEADER) or []
            if (
                not contract_resent
                and response.status == 400
                and len(contract_values) == 1
                and contract_values[0] in SUPPORTED_HTTP_API_CONTRACTS
                and contract_values[0] != sent
                and error_code(raw.decode("utf-8", errors="replace"))
                == CONTRACT_MISMATCH_CODE
            ):
                # The server changed contract under a live process (the data
                # tier was upgraded or rolled back). The refusal runs before
                # anything is applied, so a write is resent too, once. A
                # second mismatch on this call is a violation like any other.
                #
                # On a fresh connection: the server answers a mismatch without
                # reading the body, and a connection whose request body was
                # left unread may be closed without a `Connection: close`. A
                # reused connection failing mid-flight would make the resend
                # of a write FATAL, while a fresh one fails at connect, where
                # nothing was sent.
                sent = contract_values[0]
                self._switch_contract(headers[HTTP_API_CONTRACT_HEADER], sent)
                headers[HTTP_API_CONTRACT_HEADER] = sent
                self._discard()
                contract_resent = True
                continue
            violation = contract_violation(contract_values, sent)
            if violation is not None and (
                succeeded or not idempotent or contract_values
            ):
                if streaming:
                    # The body was never read, so this connection cannot carry
                    # another request.
                    self._discard()
                # Checked before the body is decoded or the status classified.
                # Without the server's stamp, a 2xx body is not a result and a
                # 429/503/409 is not the server saying "nothing was applied",
                # which is the premise every retryable classification rests on.
                # So a write is terminal here whatever the status. A read that
                # failed with no stamp at all falls through to the ordinary
                # classification below, since repeating a read is safe (a
                # proxy's 503 while the server restarts). A stamp naming
                # another contract is terminal for a read too: waiting does not
                # change which server answers.
                return Outcome(
                    kind=CONTRACT_VIOLATION,
                    error=(
                        f"{violation}; this request's effects are unknown and "
                        f"it was not retried (HTTP {response.status})"
                    ),
                    status=response.status,
                )
            if streaming:
                failed = self._stream(response, sink, path, idempotent, started)
                if failed is not None:
                    return failed
                self._local.last_used = time.monotonic()
                if response.will_close:
                    self._discard()
                return Outcome(kind=OK, status=response.status)
            text = raw.decode("utf-8", errors="replace")
            if succeeded:
                return Outcome(kind=OK, body=text, status=response.status)
            message = error_message(response.status, text)
            disposition = error_disposition(text)
            return Outcome(
                kind=classify_status(response.status, message, disposition),
                error=message,
                status=response.status,
                retry_after=parse_retry_after(response.getheader("Retry-After")),
                disposition=disposition,
            )

    def _stream(
        self,
        response: http.client.HTTPResponse,
        sink: BinaryIO,
        path: str,
        idempotent: bool,
        started: float,
    ) -> Outcome | None:
        """Copy a successful body into ``sink``. ``None`` once it is all there.

        A read failure part-way is classified exactly as a mid-flight failure
        in :meth:`_send`, because it is one: the server stopped answering, or
        aborted the chunked body (omnigraph ends an export it could not finish
        by dropping the stream rather than with a status, since the 200 is
        already sent). A failure to WRITE ``sink`` is not the server's and is
        raised as the ``OSError`` it is, so a full disk is not retried as a
        restarting server.
        """
        while True:
            try:
                chunk = response.read(EXPORT_CHUNK_BYTES)
                if not chunk and response.length:
                    # A Content-Length body cut short reads as b"" with bytes
                    # still owed: http.client's read(amt) does not raise there.
                    raise http.client.IncompleteRead(b"", response.length)
            except (http.client.HTTPException, OSError) as exc:
                self._discard()
                return Outcome(
                    kind=UNAVAILABLE if idempotent else FATAL,
                    error=(
                        f"request to {self.server_url}{path} failed while "
                        f"reading its body: {self._describe(exc, started)}"
                    ),
                )
            if not chunk:
                return None
            try:
                sink.write(chunk)
            except OSError:
                # The rest of the body is unread, so this connection cannot
                # carry another request on this thread.
                self._discard()
                raise

    def query(
        self,
        graph_id: str,
        source: str,
        params: dict | None,
        token: str | None,
        *,
        branch: str | None = None,
        actor: str | None = None,
    ):
        """``POST /graphs/<id>/query`` — a read. Always safe to repeat.

        ``branch`` reads that branch rather than ``main``. A branch that does
        not exist is a 404 ``not_found`` on 0.13.0 and 0.14.0 alike, which
        :func:`classify_status` leaves terminal.

        ★ ``params=None`` OMITS THE KEY, WHICH IS NOT THE SAME AS ``{}``.
        omnigraph 0.11's ``branch list`` statement refuses a request carrying
        the key at all. Verified against the 0.11.0 server: ``{"query":
        "branch list", "params": {}}`` answers 400 ``{"error": "a branch
        statement takes no name and no parameters", "code": "bad_request"}``,
        and the identical body without the key succeeds. Named queries keep
        sending their params dict, empty or not, so only the statement path
        (:meth:`~witan_core.omnigraph.OmnigraphClient.statement`) passes None.
        """
        return self.post(
            f"/graphs/{graph_id}/query",
            _statement_payload(source, params, branch),
            token,
            idempotent=True,
            actor=actor,
        )

    def mutate(
        self,
        graph_id: str,
        source: str,
        params: dict | None,
        token: str | None,
        if_graph_commit: str | None = None,
        *,
        branch: str | None = None,
        actor: str | None = None,
    ):
        """``POST /graphs/<id>/mutate`` — a write. Never repeated implicitly.

        With ``if_graph_commit`` this becomes ``…/mutate/if-graph-commit``,
        applying only while that branch head is still current. A stale token is
        a terminal 412 (:data:`PRECONDITION_FAILED`), never a silent
        unconditional write — the route and the header move together precisely
        so there is no way to ask for a precondition and not get one.

        ``params=None`` omits the key — see :meth:`query` for why a branch
        statement needs that and nothing else does. ``branch`` writes to that
        branch, as it reads one for :meth:`query`.
        """
        path = f"/graphs/{graph_id}/mutate"
        if if_graph_commit is not None:
            path += IF_GRAPH_COMMIT_SUFFIX
        return self.post(
            path,
            _statement_payload(source, params, branch),
            token,
            idempotent=False,
            if_graph_commit=if_graph_commit,
            actor=actor,
        )

    def load_ndjson(
        self,
        graph_id: str,
        data: str,
        token: str | None,
        *,
        mode: str,
        branch: str | None = None,
        from_branch: str | None = None,
        actor: str | None = None,
    ) -> Outcome:
        """``POST /graphs/<id>/load/ndjson`` — one bulk load. A write.

        The route the omnigraph CLI's own remote ``load`` posts to (0.13.0 and
        0.14.0 alike): ``data`` is the raw NDJSON as the body and the target is
        query parameters, so the server reads the same bytes it would have read
        from ``omnigraph load --data <file>``. ``branch`` defaults to ``main``
        server-side and must already exist unless ``from_branch`` names the
        branch to fork it from.

        ``idempotent=False``: a lost response may follow a committed load, which
        is no safer to replay blind than a mutate. A 409 still comes back
        RETRYABLE, which is safe here for the reason it is safe for a mutate:
        the server documents it as "prepared load authority changed before
        effects".
        """
        query = {"mode": mode}
        if branch is not None:
            query["branch"] = branch
        if from_branch is not None:
            query["from"] = from_branch
        # Every load, not only the first: see refresh_contract. Then a fresh
        # connection, so an upload never rides a pooled socket to a server
        # that has since been replaced: a dead peer then fails at connect,
        # before anything was sent, rather than mid-upload, where a write is
        # FATAL. One handshake per load.
        self.refresh_contract()
        self._discard()
        return self._send(
            "POST",
            f"/graphs/{graph_id}/load/ndjson?{urllib.parse.urlencode(query)}",
            data,
            token,
            False,
            content_type=NDJSON_CONTENT_TYPE,
            actor=actor,
        )

    def export(
        self,
        graph_id: str,
        sink: BinaryIO,
        token: str | None,
        *,
        actor: str | None = None,
    ) -> Outcome:
        """``POST /graphs/<id>/export`` — all of ``main``, streamed into ``sink``.

        POST with a JSON body (``branch``, ``type_names``), not a GET, on both
        0.13.0 and 0.14.0. An empty ``type_names`` exports every type and an
        absent ``branch`` is ``main``, which is what ``omnigraph export``
        without flags asks for. A read, so safe to repeat; a caller retrying
        must truncate ``sink`` first, since a failed attempt may have written a
        prefix.
        """
        return self.post(
            f"/graphs/{graph_id}/export",
            {"type_names": []},
            token,
            idempotent=True,
            sink=sink,
            actor=actor,
        )

    def commits(
        self,
        graph_id: str,
        token: str | None,
        *,
        branch: str,
        actor: str | None = None,
    ) -> Outcome:
        """``GET /graphs/<id>/commits?branch=…`` — the history reachable from
        ``branch``'s head, newest first, as ``{"commits": [...]}``.

        What ``omnigraph commit list --branch … --json`` prints, on 0.13.0 and
        0.14.0 alike. Unpaged, so the whole history is one answer. A read.
        """
        query = urllib.parse.urlencode({"branch": branch})
        return self.get(f"/graphs/{graph_id}/commits?{query}", token, actor=actor)

    def graphs(self, token: str | None):
        """``GET /graphs`` — the server's graph registry.

        The one server-scoped question witan asks. It exists here rather than as
        a caller's own socket because the CLI cannot answer it at all: on 0.8.1
        ``omnigraph graphs list --server <url>`` fetches the listing and then
        refuses to print it against any multi-graph server, demanding a
        ``--graph <id>`` that makes no sense for a listing. The data was never
        the problem — the error text carries the full list — so the fix is to
        ask the server directly rather than to wait for the CLI.
        """
        return self.get("/graphs", token)
