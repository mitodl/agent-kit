import asyncio
import contextvars
import functools
import hashlib
import importlib.metadata
import inspect
import json
import math
import os
import random
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal, NamedTuple, TypeVar

import anyio.to_thread
from fastmcp import Context, FastMCP
from fastmcp.server.auth import RemoteAuthProvider
from fastmcp.server.auth.providers.jwt import JWTVerifier
from fastmcp.server.dependencies import get_access_token, get_http_headers
from fastmcp.server.middleware import AuthMiddleware
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl, StrictInt
from starlette.requests import Request
from starlette.responses import JSONResponse

from witan_core import caching, chunking, normalise, now_iso, omnigraph_install
from witan_core.client_instance import CLIENT_INSTANCE_HEADER
from witan_core.client_instance import client_instance as _process_client_instance
from witan_core.export_rows import (
    edge_key,
    edge_rank,
    is_edge,
    normalize_export,
    parse_export_ts,
)
from witan_core.observability import get_logger
from witan_core.observability.middleware import ObservabilityMiddleware
from witan_core.omnigraph import (
    WriteContention,
    WriteIndeterminate,
    acquire_store_flock,
    init_cli_args,
    release_store_flock,
    schema_apply,
    schema_apply_if_changed,
    store_address,
    store_cli_args,
)
from witan_core.refusal import Refusal
from witan_core.store_indexes import check_store_indexes, rebuild_full_text
from witan_core.timeutil import parse_timestamp

from . import config as cfg_module
from . import (
    elicit,
    fanout,
    live_pr,
    merge_bounds,
    merge_report,
    provenance,
    readiness,
    refs,
    scan,
    screen,
    session_state,
    session_summary,
    ui_access,
    ui_routes,
    ui_widgets,
)
from . import outcome as task_outcome
from . import repo as repo_module
from .cli_only import CliOnlyToolsMiddleware
from .fanout import Harness
from .graph import (
    OmnigraphClient,
    OmnigraphConflict,
    StoreUnavailable,
    _is_storage_version_mismatch,
)
from .identity import ActorTokenResolver, derive_actor_id
from .instructions import INSTRUCTIONS

# ── Startup ───────────────────────────────────────────────────────

logger = get_logger("witan.server")

# Reported by `/health`, so "which image is actually serving?" is answerable
# with a curl instead of an exec into the pod — the question every rollout of
# this workload asks first. Resolved once at import: the answer cannot change
# while the process lives, and a probe endpoint should not do work per request.
# Falls back rather than raising, because a missing distribution must not be
# what makes a healthy process report itself unhealthy.
# The DISTRIBUTION name, which is `witan-council` — the import package is
# `witan`, and asking for that returns "unknown" without raising, so getting
# this wrong is silent.
try:
    _VERSION = importlib.metadata.version("witan-council")
except importlib.metadata.PackageNotFoundError:  # pragma: no cover - installed in situ
    _VERSION = "unknown"

_SCHEMA_FILE = Path(__file__).parent.parent / "schema" / "schema.pg"


def _ensure_graph(graph_uri: str) -> None:
    """Initialise the local graph, and keep its schema current.

    No-op for remote (http/s3) URIs — those are assumed to be managed
    externally. A deployment's schema is applied by provisioning, and against a
    server ``schema apply`` takes the ``--server <url> --graph <id>`` form
    rather than the local positional one, so there is nothing correct to do here.

    Local stores are created and schema-applied automatically so `witan serve`
    and `witan <cmd>` work on a fresh machine without a separate install step.
    An EXISTING store is re-applied when ``schema.pg`` has changed since the
    last apply, which is what picks up additive changes (new node types, new
    fields) after a version bump — previously that only happened if the user
    knew to run `witan migrate`, the `apply_schema` admin tool, or `install.sh`,
    and until they did, queries against the newer schema erred or silently
    returned nothing.

    The re-apply deliberately cannot raise: this runs at import time
    (``_ensure_graph(cfg.graph_uri)`` below), so a failure would take down
    `witan serve` at startup. A failed apply leaves the stamp unwritten and is
    retried next time. That includes locating the binary — ``_find_binary``
    raises when omnigraph is not on PATH, so for an EXISTING store a missing
    binary degrades to "skip the re-apply" rather than propagating. (Import
    still fails a few lines below, where the ``OmnigraphClient`` constructor
    resolves the same binary — so this changes which error a user sees, not
    whether witan works without omnigraph installed. It keeps this function's
    contract honest, and keeps the other caller, ``merge_store``, from
    inheriting a raise it does not expect.)

    Creation keeps ``check=True``, and lets a missing binary raise — a store
    that does not exist yet has nothing to degrade to.

    ★ SO ``import witan.server`` REQUIRES THE OMNIGRAPH BINARY ON A FRESH
    INSTALL, and that is a decision rather than an oversight. It means a
    caller that only wants the module object — a plugin loader, a docs
    generator, ``pkgutil.walk_packages``, ``bin/check_core_floor.py`` — gets a
    ``RuntimeError`` about a missing binary when it asked about nothing of the
    kind. The alternative, deferring the bootstrap to first use, was weighed
    and declined:

    Importing this module IS a write, and the CLI depends on that being true.
    ``witan.cli._common._srv`` diagnoses local-vs-deployed routing BEFORE
    importing, and hands ``local_dispatch.local_server`` the import as an
    unevaluated callable, so a refused write never reaches the store it is
    refusing to touch. That ordering is the agent-kit#261 fix — a ``witan task
    close`` that printed success, exited 0, and wrote to a local store while
    the deployed graph still showed the task open nine days later. The
    invariant is checkable in one line (``"witan.server" not in sys.modules``,
    asserted in ``test_local_dispatch.py``); "the store is touched on first
    use" would not be, because several legitimate paths reach the client
    without passing the guard. A bright line around a failure mode that hid
    for nine days is worth more than the import ergonomics it costs.

    ``bin/check_core_floor.py`` reports this case as EXPECTED, naming this
    function, so its output does not re-ask a settled question on every run.
    """
    if graph_uri.startswith(("http://", "https://", "s3://")):
        return
    store = Path(graph_uri).expanduser()
    if store.exists():
        try:
            binary = OmnigraphClient._find_binary()
        except RuntimeError:
            return
        schema_apply_if_changed(binary, _SCHEMA_FILE, store)
        return
    binary = OmnigraphClient._find_binary()
    store.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            binary,
            "init",
            *init_cli_args(binary),
            "--schema",
            str(_SCHEMA_FILE),
            str(store),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    schema_apply(binary, _SCHEMA_FILE, store)


cfg = cfg_module.load()
rank_cfg = cfg_module.load_rank_config()
scan_cfg = cfg_module.load_scan_config()
tracker_cfg = cfg_module.load_tracker_configs()
identity_cfg = cfg_module.load_identity_config()
# Resolved here so a bad lease length fails the server's start, not its first
# claim or readiness read.
readiness.claim_lease_seconds()
_ensure_graph(cfg.graph_uri)
# Scanning first, so the screen classifies the text that is stored after any
# redaction.
_write_guard = screen.compose_guards(
    scan.write_guard_from_config(scan_cfg),
    screen.screener_from_config(cfg_module.load_screen_config()),
)
_default_client = OmnigraphClient(
    cfg.graph_uri,
    cfg.queries_dir,
    cfg.graph_token,
    guard=_write_guard,
    graph_id=cfg.graph_name,
    s3_profile=cfg.s3_profile,
    s3_region=cfg.s3_region,
)

# Per-user actor/token mapping for the deployed streamable-http service (ADR
# 0004). None in local stdio use, where identity_cfg.oidc_issuer is unset.
actor_token_resolver = (
    ActorTokenResolver(identity_cfg.actor_tokens_file)
    if identity_cfg.actor_tokens_file
    else None
)
# RemoteAuthProvider wraps the JWTVerifier with witan's own base URL and
# Keycloak's issuer so FastMCP serves RFC 9728 protected-resource metadata
# (.well-known/oauth-protected-resource) and a WWW-Authenticate header on a
# 401 pointing at it. Without this, witan is a pure token verifier with no
# discovery surface: an MCP client has nothing to learn oidc_issuer's real
# authorization endpoint from, and some clients fall back to guessing
# "<witan's own origin>/authorize" — a route witan has never served, which
# 404s (ADR 0004 addendum, 2026-09-10).
_auth = (
    RemoteAuthProvider(
        token_verifier=JWTVerifier(
            jwks_uri=f"{identity_cfg.oidc_issuer.rstrip('/')}/protocol/openid-connect/certs",
            issuer=identity_cfg.oidc_issuer,
            audience=identity_cfg.oidc_audience,
        ),
        authorization_servers=[AnyHttpUrl(identity_cfg.oidc_issuer)],
        base_url=identity_cfg.oidc_resource_url,
    )
    if identity_cfg.oidc_issuer
    else None
)

_actor_clients: dict[str, OmnigraphClient] = {}
_actor_clients_lock = threading.Lock()


def _resolve_client() -> OmnigraphClient:
    """Return the ``OmnigraphClient`` for the current MCP request's actor.

    Local stdio use (``identity_cfg.oidc_issuer`` unset) always returns the
    single process-lifetime ``_default_client`` — byte-identical to
    pre-ADR-0004 behavior.

    In deployed streamable-http mode, a validated JWT is required to reach
    any tool handler (FastMCP itself rejects unauthenticated requests via
    ``_auth``), so ``get_access_token()`` returning ``None`` here
    means this call is *not* a tool request, and there is no caller to
    authenticate as. It refuses rather than borrowing ``_default_client``.

    ★ THAT REFUSAL REPLACES A FALLBACK THAT COULD ONLY EVER 403. ADR-0004
    justified the fallback by the admin/migration CLI (``apply-schema``,
    ``migrate-topics``) "invoked directly inside the deployed container".
    That path does not exist in the deployed topology: ol-infrastructure
    sets ``WITAN_OIDC_ISSUER`` only on the MCP tier's own Deployment
    (``applications/witan/deployment.py``), while the migration Job and the
    break-glass pod (``migrations.py``, ``break_glass.py``) each run in
    their own pod without it — so they take the branch above and are
    untouched by this. The one pod that does reach here has
    ``WITAN_MEMORY_TOKEN`` bound to ``svc-witan-ci``, which the memory Cedar
    bundle has no group for at all: every call through the fallback came
    back ``policy denied ... unknown actor 'svc-witan-ci'``. Worse, that is
    the same message a genuinely missing actor-token entry produces, so the
    guaranteed denial masked a signal that means something. Failing closed
    here says which of the two it was, and says it before the HTTP call.

    Sibling of ``witan_code.ingest._client``, which already refuses on this
    same condition and for the same reason.

    Otherwise, the JWT's ``sub`` claim is mapped to an actor id and its
    pre-provisioned omnigraph bearer token is looked up, and a client for
    that actor is constructed once and cached — ``OmnigraphClient`` shells
    out to a subprocess per call, so reusing one across a user's requests
    (rather than rebuilding it every call) is worth the cache.
    """
    if not identity_cfg.oidc_issuer:
        return _default_client
    token = get_access_token()
    if token is None:
        raise RuntimeError(
            "No authenticated actor for this request. This deployment resolves "
            "the omnigraph identity from the caller's token, and this request "
            "carries none. Admin and migration commands are served by the "
            "break-glass pod and the migration Job, which authenticate as their "
            "own service principal; they are not run inside the MCP tier."
        )
    actor_id = derive_actor_id(token.claims.get("sub", ""))
    if actor_id in _actor_clients:
        return _actor_clients[actor_id]
    with _actor_clients_lock:
        if actor_id not in _actor_clients:
            assert actor_token_resolver is not None  # implied by oidc_issuer being set
            bearer = actor_token_resolver.resolve(actor_id)
            _actor_clients[actor_id] = OmnigraphClient(
                cfg.graph_uri,
                cfg.queries_dir,
                bearer,
                guard=_write_guard,
                graph_id=cfg.graph_name,
                s3_profile=cfg.s3_profile,
                s3_region=cfg.s3_region,
                actor=actor_id,
            )
    return _actor_clients[actor_id]


def _current_author() -> str:
    """The identity to attribute this request's writes to.

    Sibling of :func:`_resolve_client`, which routes a write to the caller's
    omnigraph client but never touches the ``author`` *value*. Without this,
    every node a deployment writes carries the server container's configured
    author, so ``workflow_trace_list(author=…)`` filters on a field with one
    value deployment-wide and mined traces carry no usable provenance.

    Local stdio use keeps ``cfg.author`` (``WITAN_AUTHOR`` / git config /
    ``$USER``), which is already the right answer there. Same discriminator as
    ``_resolve_client`` / ``_is_local_stdio``; ``get_access_token()`` returning
    ``None`` under a deployment means this is not a tool request and there is
    no caller identity to attribute. ``_resolve_client`` refuses that case
    outright, so nothing reaches the store under the configured author — but
    this function has no store call to fail closed on, and answering with the
    configured author is the honest answer to a question asked out of band.

    Prefers ``preferred_username`` so the value stays human-readable for author
    filters and the ranking author-trust config, falling back to ``email`` and
    then to the derived ``act-<sub>`` — the same id the token-mapping layer
    uses, so attribution degrades to opaque-but-correct rather than to the
    wrong user.
    """
    if _is_local_stdio():
        return cfg.author
    token = get_access_token()
    if token is None:
        return cfg.author
    claims = token.claims
    for claim in ("preferred_username", "email"):
        value = claims.get(claim)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return derive_actor_id(claims.get("sub", ""))


class _ActorScopedClient:
    """Proxy that delegates every attribute access to ``_resolve_client()``.

    Bound to the module-level name ``client`` so none of the ~30 tool
    handlers (and the helpers they call) need to change: each ``client.foo``
    reference already re-resolves to the current request's actor client on
    every access, rather than closing over one process-lifetime client.
    """

    def __getattr__(self, name: str):
        return getattr(_resolve_client(), name)


client = _ActorScopedClient()

# One named mutation and its parameters: ``(query_file, query_name, params)``,
# the triple both ``client.change`` and ``client.change_many`` take. Named so a
# helper can hand its caller a mutation to commit *with* the caller's own —
# several rows in one Lance commit instead of one commit each.
_Step = tuple[str, str, dict]


def apply_schema() -> dict:
    """Apply the bundled ``schema.pg`` to the configured store (idempotent).

    Reconciles an EXISTING store with the current schema. ``_ensure_graph`` now
    does this automatically when ``schema.pg``'s mtime changes, so this is the
    explicit escape hatch for the cases the mtime stamp cannot see: a store
    whose stamp is current but whose schema is not (a restored backup, a
    hand-edited stamp), or a re-apply forced without touching the file.

    Routes through ``OmnigraphClient`` so it holds the same per-store write lock +
    retry/repair as any other write. Returns ``{"store", "output"}``; raises
    ``RuntimeError`` on a failed apply.
    """
    output = client.apply_schema(_SCHEMA_FILE)
    return {"store": client.graph_uri, "output": output.strip()}


def _topic_schema_present() -> bool:
    """True if the store knows the ``Topic`` type (i.e. schema has been applied).

    Probes with a harmless lookup; a store on the pre-graph schema raises an
    ``unknown type`` error, which lets ``migrate topics`` fail fast with guidance
    instead of an opaque engine error mid-backfill.
    """
    try:
        client.read("read.gq", "get_topic", {"slug": "tp-__schema_probe__"})
    except RuntimeError as exc:
        # The pre-graph schema raises exactly: "unknown node type `Topic`".
        # Match that specifically so connection/other errors propagate.
        msg = str(exc).lower()
        if "unknown node type" in msg and "topic" in msg:
            return False
        raise
    return True


mcp = FastMCP(
    "witan",
    auth=_auth,
    instructions=INSTRUCTIONS,
    # Let clients cache this server's ~37-tool list instead of re-listing it
    # every session. Scope stays private: memory reads are per-actor.
    **caching.hint_kwargs(),
)

# Registered FIRST so it ends up OUTERMOST — fastmcp composes its chain with
# `reversed(self.middleware)`. It has to sit outside MRTR below, which turns a
# raised InputRequired into a *successful* result: from inside, every ordinary
# elicitation would be recorded as a failed tool call.
mcp.add_middleware(ObservabilityMiddleware())

# The web UI's token may call only the UI's bound reads (`ui_access`). Inside
# Observability so a refusal is recorded against the caller it refused.
mcp.add_middleware(
    AuthMiddleware(auth=ui_access.reads_only_for(cfg_module.ui_oidc_client_id()))
)

# Carries `elicit.confirm`/`elicit.text` asks over MCP 2026-07-28, which has no
# server→client back-channel to run them on. Inert on the handshake eras.
mcp.add_middleware(elicit.MRTRElicitationMiddleware())

# Admin and corpus-mining tools stay callable but are listed only to witan's
# own CLI, which reaches a deployment through them (`witan.cli_only`).
mcp.add_middleware(CliOnlyToolsMiddleware())


@mcp.custom_route("/health", methods=["GET"])
async def health(_request: Request) -> JSONResponse:
    """Liveness/readiness for a deployed witan. Deliberately shallow.

    ★ THIS MUST NEVER TOUCH THE GRAPH, and that is the whole design. The
    handler answers from process state alone: if the event loop can run this
    coroutine, the process is alive, and that is the only question a kubelet
    probe is entitled to ask.

    A probe that checks the data tier looks more truthful and is strictly
    worse. It is the exact failure that took the deployed service down on
    2026-08-12: ToolHive's proxy `/health` synchronously pinged its backend
    (upstream `pkg/healthcheck/healthcheck.go:CheckHealth`), a burst of
    concurrent writes saturated that backend, the ping stopped answering, and
    the kubelet's 5s liveness probe killed a container that was working
    perfectly — turning a slow write queue into ~60s of total outage for
    readers too. Depth converts backend SLOWNESS into frontend DEATH, and
    under load it fires precisely when killing the pod is most harmful.

    witan cannot serve a tool call without omnigraph, so a graph outage is
    real — but the signal for it belongs in alerting on the spans and metrics
    witan already emits, where it degrades a dashboard instead of a pod.

    Unauthenticated, unlike every MCP tool: FastMCP applies `auth=` to the
    protocol endpoint only, so a `custom_route` is reachable without a bearer
    token — which is required here, since the kubelet carries none. Verified
    against fastmcp 4.0.0b2 rather than assumed: a JWT-guarded server answers
    GET /health 200 and POST /mcp 401. Nothing here is worth authenticating;
    the response carries no graph data and no per-actor state.
    """
    return JSONResponse({"status": "ok", "service": "witan", "version": _VERSION})


# Registered here rather than in `witan ui`, so the deployment gets the page
# too: it runs plain `witan serve`, and a route the CLI added would exist only
# on a laptop. Returns False and registers nothing when no bundle was built,
# which is every source install that skipped the frontend build.
ui_routes.register(mcp)
# The resources the four bound tools' `_meta.ui.resourceUri` name. Same rule:
# nothing registers, and no tool is bound, when the widgets were not built.
ui_widgets.register(mcp)


async def _offload(fn, /, *args, **kwargs):
    """Run blocking store work off the event loop.

    ★ EVERY OMNIGRAPH CALL SHELLS OUT TO A SUBPROCESS, AND AN ``async def`` TOOL
    RUNS ON THE EVENT LOOP. FastMCP dispatches SYNC tool functions through a
    threadpool, so they can block all they like; the handful of tools that are
    ``async`` — only so they can ``await`` an elicitation helper — run on the
    loop itself. A synchronous ``client.read``/``change``/``change_many`` inside
    one of those stops the loop dead for the length of the subprocess, and
    nothing else gets scheduled: not another request, not ``/health``.

    ★ THAT IS NOT A CAPACITY PROBLEM, WHICH IS WHY IT LOOKED SO STRANGE.
    Measured in QA on 2026-08-17 at 16 concurrent writers: the pod used **0.011
    cores** — 1.1% of one CPU, with no limit set — while ``/health`` failed
    probes at 5s AND at 10s, readiness ejected the only replica, and APISIX
    answered every caller with 503 while all 16 writes committed. A loop that is
    merely BUSY burns CPU; a loop that cannot schedule a trivial coroutine for
    ten seconds at 1% CPU is BLOCKED, waiting on I/O it never yielded from.

    Wrapping each store call rather than the whole handler is deliberate: the
    loop is released between calls too, so a tool making several of them lets
    other coroutines interleave instead of holding a thread for the whole body.

    ``functools.partial`` because ``anyio.to_thread.run_sync`` takes positional
    arguments only — keywords are what most of these calls use.

    ★ THE CONTEXT DANCE IS NOT CEREMONY — WITHOUT IT THIS SILENTLY LOSES
    REDACTION NOTICES. ``witan.scan.notice`` records them in a ``ContextVar``,
    which is COPIED into a worker thread rather than shared, so a ``.set()``
    made in there is invisible to the caller. ``scan.notice``'s own comment
    states the invariant this breaks: "``record`` and ``annotate`` must run in
    the SAME context". The first version of this helper ignored that, and three
    tools began rewriting content while telling the caller nothing — the exact
    data-loss path that module exists to close.

    So the call runs inside a ``Context`` this function owns. Mutations under
    ``Context.run`` persist on that object, so ``notice.adopt`` can merge them
    back into the caller's context afterwards. Caught by the existing
    ``test_scan_notice`` tests, which is why they are worth having.
    """
    ctx = contextvars.copy_context()
    try:
        return await anyio.to_thread.run_sync(
            functools.partial(ctx.run, functools.partial(fn, *args, **kwargs))
        )
    finally:
        # ★ IN A `finally` BECAUSE THE GUARD RECORDS BEFORE THE WRITE IS ISSUED.
        # `scan.enforce` notes the redaction and then hands the rewritten params
        # to the mutation, so a call that redacts and *then* raises — an
        # `WriteContention` from `_update_task`'s fenced retry, say —
        # has already produced a notice. Adopting only on success would discard
        # it, which is the silent-rewrite failure this module exists to prevent,
        # just narrowed to the error path.
        scan.notice.adopt(ctx)


#: MCP tool annotations. ``_tool`` takes one positionally and has no default,
#: so a tool cannot be registered without saying what it does to the graph.
#: ``DESTRUCTIVE`` is for a call that can overwrite or remove what someone
#: stored: field replacement (including a re-written memory link or session
#: summary, and a phase advance, which can move backwards and replace the
#: project's PR), deletes, closes, merges, link removal. ``WRITE`` covers
#: creates, comments and new edges. ``task_claim`` is ``WRITE`` though
#: ``force`` steals a live claim: it is the most frequent write, the result
#: reports ``stole``, and the holder can reclaim. ``idempotentHint`` is
#: set only where a repeat with the same arguments is documented to change
#: nothing more.
READ = ToolAnnotations(read_only_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False)
WRITE_IDEMPOTENT = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True
)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True)
DESTRUCTIVE_IDEMPOTENT = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True
)


def _tool(annotations: ToolAnnotations, *, app=None):
    """Register an MCP tool, reporting any content its writes rewrote.

    ``annotations`` is one of :data:`READ`, :data:`WRITE`, :data:`DESTRUCTIVE`
    and their idempotent variants. ``app`` binds the tool to an MCP Apps
    widget (``ui_widgets.app_for``); ``app=None`` registers an unbound tool,
    which is how a bound tool stays unbound on an install with no widget built.

    ★ EVERY TOOL, AND AT THE OUTERMOST BOUNDARY — both halves are load-bearing,
    and the first attempt at this got both wrong by calling ``scan.annotate``
    inside the write helpers (``_store_memory``, ``_update_memory``,
    ``_update_task``). Reading a notice CONSUMES it, so a helper that reports
    early both misses later writes and destroys the evidence for its caller:

    * ``memory_update`` writes its tag→Topic batch AFTER ``_update_memory``
      returns, so a redacted Topic name was recorded past the point anything
      looked, and the already-built result went back clean.
    * ``workflow_trace_mine`` keeps only ``_store_memory(...)["slug"]`` and
      ``task_claim``/``task_release`` build their own responses from
      ``_update_task``, so the annotated dict — and with it the only record of
      the redaction — was dropped on the floor.
    * ``memory_link`` and ``migrate_topics`` issue guarded ``insert_topic``
      mutations and were never wired up at all.

    Wrapping the tool function is what makes those unrepresentable rather than
    merely fixed: the wrapper cannot run before the tool's last write, and there
    is no caller between it and the client to discard what it returns. A new
    write tool is covered by construction — which the enumerate-the-write-paths
    approach could never promise, and had already failed to deliver four times.

    Read tools pay one ``take_redactions()`` on an empty contextvar.

    ``_edge_property_errors`` rides along here for the same reason and with the
    same argument: a store that has not applied the current ``schema.pg`` can
    fail on an edge property from any tool that reads or writes one, and the
    number of those only grows. Naming them individually is the
    enumerate-the-paths approach this docstring already records failing four
    times.

    ``_missing_endpoint_errors`` is the same argument again: every tool that
    writes an edge to a caller-supplied slug can be handed one that does not
    exist.

    ``functools.wraps`` copies ``__wrapped__``, so ``inspect.signature`` — and
    therefore FastMCP's schema generation — still sees the real parameters.
    """

    def register(fn):
        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def wrapper(*args, **kwargs):
                with _edge_property_errors(), _missing_endpoint_errors(fn.__name__):
                    return scan.annotate(await fn(*args, **kwargs))
        else:

            @functools.wraps(fn)
            def wrapper(*args, **kwargs):
                with _edge_property_errors(), _missing_endpoint_errors(fn.__name__):
                    return scan.annotate(fn(*args, **kwargs))

        return mcp.tool(wrapper, app=app, annotations=annotations)

    return register


# ── Helpers ───────────────────────────────────────────────────────

MemoryKind = Literal["pattern", "project_fact", "lesson", "agent_context"]

MemoryLinkKind = Literal[
    "supersedes", "refines", "applies_to", "contradicts", "related_to", "tagged"
]

TopicKind = Literal["topic", "contract", "symbol", "entity"]

# Edge kind → mutation query that writes it. ``tagged`` (Memory → Topic) is
# handled separately in memory_link since its target is a Topic, not a Memory.
_MEMORY_LINK_MUTATIONS = {
    "supersedes": "link_supersedes",
    "refines": "link_refines",
    "applies_to": "link_applies_to",
    "contradicts": "link_contradicts",
    "related_to": "link_related_to",
}

#: How a link came to exist — schema.pg § Memory edge properties.
#: ``asserted`` is a caller naming both endpoints through ``memory_link``;
#: ``inferred`` is witan deriving the edge, which today means the ``Tagged``
#: edge auto-created from a memory's free-string ``tags``.
EdgeConfidence = Literal["asserted", "inferred"]

#: What an edge property means when it is NULL: an edge written before
#: 2026-09, when these properties did not exist. ``witan migrate topics``
#: (:func:`migrate_topics`) stamps the Tagged ones a memory's tag explains as
#: ``inferred``. It leaves two kinds null: a Tagged edge no tag explains (an
#: old ``memory_link(kind="tagged")``), and every memory-to-memory edge.
#:
#: ★ NULL SCORES AS ``asserted``, WHICH IS THE CONSERVATIVE CHOICE AND NOT THE
#: OBVIOUS ONE. Most null Tagged edges genuinely are tag-derived and would be
#: `inferred` had they been written today, so reading null as `inferred` looks
#: more accurate. It is also how you re-rank an entire existing graph on the
#: day this ships, silently, for every caller of `recall` — a behaviour change
#: nobody asked for, dressed as a bug fix. So an unstamped edge keeps exactly
#: the weight it had before the properties existed, and the weighting takes
#: hold on a store only when an operator runs the backfill, which is then a
#: deliberate re-rank rather than a side effect of upgrading.
_EDGE_CONFIDENCE_DEFAULT: EdgeConfidence = "asserted"


def _edge_props(
    confidence: EdgeConfidence = "asserted",
    role: str | None = None,
) -> dict:
    """The four edge properties every ``link_*`` mutation declares.

    All four are supplied on every call — the client raises on a declared
    param that is not passed, so a null ``role`` is passed explicitly rather
    than omitted. ``author``/``created_at`` describe the EDGE, and neither is
    derivable from its endpoints: a memory written last year can be linked
    today, by someone who did not write either end.
    """
    return {
        "confidence": confidence,
        "role": role,
        "author": _current_author(),
        "created_at": now_iso(),
    }


def _reported_edge(props: dict) -> dict:
    """What ``memory_link`` may honestly say it wrote — everything but ``role``.

    ★ THE OMISSION IS THE POINT. ``role`` is the one caller-supplied string
    here, so it is the one the write guard can rewrite: with the default
    ``pii_action="redact"`` the guard returns a REWRITTEN params dict and the
    store gets the redacted text, while this dict still holds the original.
    Reporting it back would state, as fact, a value that is not in the graph —
    and would echo the very content that was redacted for containing PII.

    Not solved by reading the edge back either: edges have no key, so there is
    no "fetch exactly this edge" to read. The other three properties are
    machine-set and never scanned, so they are safe to report. This mirrors
    ``_store_memory``, which returns slug/kind/repo and never echoes the title
    or content it was given.
    """
    return {k: v for k, v in props.items() if k != "role"}


#: What a store says when it has never heard of the edge properties:
#: "type error: T6: edge `RelatedTo` has no property `confidence`" on a read,
#: T11 on a write.
#:
#: ★ ANCHORED ON THE ``type error: T<n>:`` PREFIX, not just the phrase. The
#: matching happens inside an ``except RuntimeError``, and ``scan.WriteBlocked``
#: — a deliberate refusal — is a RuntimeError subclass. A loose substring match
#: would rewrite one of those into a plain RuntimeError and lose its type on the
#: way out. The engine's prefix is something only the engine emits.
_NO_EDGE_PROPS = re.compile(
    r"type error: T\d+:.*\bhas no property `(?:confidence|role|author|created_at)`"
)

_EDGE_PROPS_HINT = (
    "this store's edges have no properties yet — run `witan migrate schema` "
    "(an additive migration: no rebuild, no format change, existing edges keep "
    "their rows with the new properties null)"
)

#: What a deployment says instead of a local fix. ``witan migrate schema``
#: calls ``apply_schema``, which the remote CLI refuses (it is admin-only and
#: off the MCP tool surface), so naming it here sends the user to a command
#: that raises ``RemoteToolUnavailable``. A deployed graph's schema ships in
#: the omnigraph-server image and is applied by that deploy.
_DEPLOYED_SCHEMA_HINT = (
    "this deployment's graph is behind the schema this witan release expects. "
    "A client cannot apply it (`witan migrate schema` is refused against a "
    "deployed target): the schema ships in the omnigraph-server image and is "
    "applied when that image is deployed. Report it to whoever operates this "
    "deployment"
)


def _schema_hint(local_hint: str) -> str:
    """``local_hint`` for the user's own store, the deployment hint otherwise."""
    return local_hint if _is_local_stdio() else _DEPLOYED_SCHEMA_HINT


@contextmanager
def _edge_property_errors() -> Iterator[None]:
    """Re-raise a missing-edge-property failure with the one-command fix.

    DELIBERATELY NOT A FALLBACK. The alternative — keeping the old unbound
    queries alongside the bound ones and switching on the error — is the
    `_title`-twin hazard read.gq already warns about, two query sets that must
    be kept in step forever, to paper over a state one command fixes. And it
    would degrade `recall` SILENTLY: expansion would keep working, just worse,
    which is the failure nobody notices.

    A local store never gets here — ``_ensure_graph`` re-applies ``schema.pg``
    when its mtime moves. A deployed graph does, if the release lands before
    provisioning applies the schema.
    """
    try:
        yield
    except RuntimeError as exc:
        if not _NO_EDGE_PROPS.search(str(exc)):
            raise
        raise RuntimeError(f"{exc}\n\n{_schema_hint(_EDGE_PROPS_HINT)}") from exc


#: The engine refusing an edge whose endpoint does not exist. Over HTTP:
#: "src 'tk-x' not found in Task (HTTP 400, bad_request)"; from the local CLI,
#: ANSI-coloured and with a ``__`` prefix: "__dst 'wp-x' not found in
#: WorkflowProject".
_MISSING_ENDPOINT = re.compile(r"\b_*(?:src|dst) '([^']+)' not found in ([A-Z]\w*)")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")


class MissingReference(LookupError, Refusal):
    """A write named a slug that is not in the graph."""

    # A tool name, a node type and the slug the caller asked for.
    log_safe_message = True

    def __init__(self, tool: str, node_type: str, slug: str) -> None:
        self.node_type = node_type
        self.slug = slug
        super().__init__(f"{tool}: no {node_type} with slug '{slug}'")


@contextmanager
def _missing_endpoint_errors(tool: str) -> Iterator[None]:
    """Re-raise the engine's missing-endpoint failure as a ``MissingReference``.

    Callers pass template placeholders and typo'd slugs (WITAN-6, WITAN-V), and
    they got back "omnigraph mutate failed" with a Rust error report, logged as
    an error and filed in Sentry. It is a bad argument, so it is a refusal.

    Translated after the fact rather than checked up front: the check would be
    a read per referenced slug on ``task_create`` and ``workflow_session_start``,
    the hottest write paths, to catch a mistake the engine already catches.
    Nothing is lost by waiting for it, since each ``change`` or ``change_many``
    commits whole, so the failed batch left no node without its edges.

    Only an error the store client raised is searched, following ``__cause__``
    through the ``change_many`` chunk wrapper. Other errors quote caller input
    (``store_merge`` puts a malformed row in its message, ``WriteBlocked`` a
    preview of flagged content), and that input could contain the pattern.
    """
    try:
        yield
    except RuntimeError as exc:
        cause: BaseException | None = exc
        while cause is not None:
            text = _ANSI.sub("", str(cause))
            if text.startswith("omnigraph ") and (
                match := _MISSING_ENDPOINT.search(text)
            ):
                slug, node_type = match.groups()
                raise MissingReference(tool, node_type, slug) from exc
            cause = cause.__cause__
        raise


def _edge_meta(row: dict) -> dict:
    """Pull the ``edge_*`` columns out of a bound-traversal row.

    The ``as edge_*`` aliases in read.gq exist because the client strips a
    column's alias prefix at the first dot, so an unaliased ``$w.created_at``
    would land on the same key as the node's ``created_at``. Unpacking them
    back into a nested ``edge`` dict is the other half of that: it gives the
    caller ``{"created_at": <node>, "edge": {"created_at": <edge>}}`` instead
    of two flat keys that differ only by prefix.
    """
    return {
        "confidence": row.pop("edge_confidence", None),
        "role": row.pop("edge_role", None),
        "author": row.pop("edge_author", None),
        "created_at": row.pop("edge_created_at", None),
    }


# Edge kind → read queries whose union gives a memory's neighbours along it.
# Symmetric kinds (contradicts, related_to) are stored one direction and unioned
# from both at read time.
_MEMORY_NEIGHBOR_QUERIES = {
    "supersedes": ["supersedes_targets"],
    "superseded_by": ["superseded_by_sources"],
    "refines": ["refines_targets"],
    "applies_to": ["applies_to_targets"],
    "contradicts": ["contradicts_out", "contradicts_in"],
    "related_to": ["related_out", "related_in"],
}

_KIND_PREFIX = {
    "pattern": "pat",
    "project_fact": "pf",
    "lesson": "les",
    "agent_context": "ctx",
    "workflow_project": "wp",
    "workflow_session": "ws",
    "workflow_trace": "wt",
    "task": "tk",
    "task_comment": "tc",
}


# Advisory-claim lease lives in ``readiness`` (shared with the context hook so
# the injected "Ready Tasks" list and ``task_ready`` agree). Re-exported under
# the historical name for the in-module call sites.
_lease_expired = readiness.lease_expired

# A task can be held (in_progress, lease not expired) with no assignee on
# record — e.g. moved to in_progress via task_update rather than task_claim.
# ``held_by: None`` in that case is ambiguous to API consumers (does it mean
# "not held" or "held, holder unknown"?), so every held_by response field uses
# this stable placeholder instead of the raw (possibly-None) holder.
_UNKNOWN_HOLDER = "unknown (no assignee on record)"

# ``task_list(assignee=…)`` sentinel for "whoever is calling". A client cannot
# spell its own holder itself against a deployment: the identity there comes
# from the JWT (``preferred_username``), which need not match the local
# ``cfg.author`` a CLI-side caller knows — that mismatch is the whole subject of
# ``claim_authorship``. Resolving it server-side is the only way the context
# hook can ask "which tasks do I hold?" on both transports.
_ME = "@me"

# The holder-string spelling lives in ``readiness`` alongside the claim lease,
# shared with the context hook (which decides "is this a task I hold?" before
# surfacing comments on it) — re-exported here under the historical names, the
# same way ``_lease_expired`` is above.
_SESSION_SUFFIX_RE = readiness.SESSION_SUFFIX_RE
_holder_identity = readiness.holder_identity
_session_suffix = readiness.session_suffix


def _claim_holder(assignee: str | None = None, session_id: str | None = None) -> str:
    """The identity a claim is recorded under.

    An explicit ``assignee`` always wins — callers that already have a better
    id (a worker name, a CI job) keep passing it.

    Otherwise the caller's identity is qualified with the agent session it came
    from, because the bare identity CANNOT TELL TWO OF ONE PERSON'S PARALLEL
    SESSIONS APART, and that is not a near-miss — it defeats the check
    entirely. With both sessions claiming as ``"Tobias Macey"``,
    ``task_claim``'s ``current_holder != holder`` test is False, so the
    contention branch never runs: the second session skips straight to the
    write, *renews the first session's lease*, and is told ``claimed: True``.
    Two agents then work the same task, each believing it holds an exclusive
    claim, and neither side ever sees a signal. Session-qualifying the holder
    turns that silent double-claim into an ordinary "held by someone else",
    which the elicit/force path already handles.

    ★ THE ID MUST COME FROM THE CALLER, NOT THIS PROCESS'S ENVIRONMENT. Reading
    ``$CLAUDE_SESSION_ID`` here works only under local stdio, where the server
    is a child of the agent and inherits it. A deployed pod has no such
    variable (its env is ``WITAN_*``/``KUBERNETES_*`` and nothing else), so
    every remote caller would fall back to the bare ``preferred_username`` and
    keep colliding — in the one topology where concurrent users are the whole
    point. ``witan_core.remote.proxy._map_args`` injects the client's id for
    tools declaring ``session_id``, the same way it already does for ``repo``
    and ``session_slug``; an agent calling a *deployed* witan directly (not
    through the CLI proxy) has to pass its own.

    The environment is still consulted as the local-stdio fallback, via
    ``session_state.claim_session_id`` (``$WITAN_SESSION_ID``, which a
    runner sets per worker slot, else ``$CLAUDE_SESSION_ID``, else
    ``$PI_SESSION_ID``, else ``$CODEX_SESSION_ID``; Pi and Codex export theirs
    only to the commands their shell tools run, not to the MCP servers they
    launch, so under either the explicit argument is the path that works). The id is
    condensed to 8 hex chars by ``readiness.session_suffix`` — short because
    the holder string is read by humans in refusal messages and task listings,
    and a digest rather than a prefix because the id's shape varies by caller
    (see that function).

    With no session id from either source there is only one session to be, so
    the bare identity is both correct and byte-identical to what older stores
    already hold.
    """
    if assignee:
        return assignee
    identity = _current_author()
    session = session_state.claim_session_id(session_id)
    suffix = _session_suffix(session)
    return f"{identity}#{suffix}" if suffix else identity


def _is_qualified(holder: str | None) -> bool:
    """Whether a holder string names a session as well as a person."""
    return bool(holder) and _SESSION_SUFFIX_RE.search(holder) is not None


def _holder_matches(recorded: str | None, wanted: str | None) -> bool:
    """Whether a row's holder satisfies an ``assignee`` *filter*.

    The filter's own precision decides the scope, which is the only reading
    that lets one parameter answer both questions people actually ask:

      ``"Tobias Macey"``           → every session of that person
      ``"Tobias Macey#5e313f6d"``  → that one session, and no other

    Stripping the qualifier off *both* sides — the obvious implementation, and
    the first one here — collapses the second case into the first: filtering
    for ``alice#aaaaaaaa`` would also return rows held by ``alice#bbbbbbbb``,
    so a qualified selector silently meant something wider than it says. Only
    an unqualified filter is widened to the person.
    """
    if wanted is None:
        return True
    if recorded == wanted:
        return True
    if _is_qualified(wanted):
        return False
    return _holder_identity(recorded) == wanted


def _same_person(a: str | None, b: str | None) -> bool:
    """Whether two holder strings name the same person, whatever the session.

    Deliberately *not* ``_holder_matches``: this asks about two holders rather
    than matching a row against a filter, and the answer must ignore the
    qualifier on both sides. ``task_release`` is the caller — releasing a claim
    that another of your own sessions took is a handover, not a steal, so it
    should not need ``force``, while another person's still should.
    """
    return _holder_identity(a) == _holder_identity(b)


def _own_claim(current: str | None, holder: str, identity: str | None) -> bool:
    """Whether a claim recorded as ``current`` is ``holder``'s to renew.

    Either the same holder string, or ``current`` is ``identity``: the caller's
    own bare identity, which ``task_claim`` passes only when it defaulted the
    holder from it. A claim with no session on it was made without a session
    id, most often by ``witan task run`` before it launched the agent that
    works the task. That agent renews with its own session id, as the
    witan-task skill tells it to, and used to be refused as if the claim were
    someone else's. Accepting it exposes nothing new: any of the person's
    sessions that omit the id already renew the bare claim unseen. The renewal
    records the qualified holder, so from then on the claim is told apart like
    any other.

    The identity is the caller's, not one recovered by stripping ``holder``'s
    qualifier, because an identity can itself end in ``#...`` (see
    ``context._is_holder``): stripping would let ``alice#ops`` renew a claim
    held by ``alice``. An explicit ``assignee`` passes ``None`` and stays an
    exact match.
    """
    return current == holder or (bool(current) and current == identity)


def _lease_expiry(lease_started_at: str | None) -> str | None:
    """When an advisory lease lapses, ISO-8601, or ``None`` if unknowable."""
    if not lease_started_at:
        return None
    try:
        started = parse_timestamp(lease_started_at)
    except (ValueError, TypeError):
        return None
    return (started + timedelta(seconds=readiness.claim_lease_seconds())).isoformat()


def _claim_remedy(slug: str, held_by: str, lease_started_at: str | None) -> str:
    """What to actually *do* about a refused claim.

    A refusal that only names the holder is a dead end for the two cases that
    matter most: nobody is on record as the holder (the task was moved to
    ``in_progress`` by ``task_update``, so there is no person to go and ask),
    and the holder is a session of your own that has since gone away. Both are
    recoverable — ``force`` steals, ``task_release --force`` clears, and the
    lease lapses on its own — but none of that is discoverable from
    ``{"claimed": false, "reason": "held"}``, so callers conclude the task is
    simply stuck. Say the way out in the response, next to the refusal.
    """
    expiry = _lease_expiry(lease_started_at)
    when = f" Its lease lapses at {expiry}." if expiry else ""
    if held_by == _UNKNOWN_HOLDER:
        return (
            f"No holder is on record — {slug} was moved to in_progress without a "
            f"claim, so there is nobody to hand it over.{when} Take it with "
            f"`witan task claim {slug} --force`, or clear it with "
            f"`witan task release {slug} --force`."
        )
    return (
        f"{slug} is held by {held_by}.{when} Take it over with "
        f"`witan task claim {slug} --force` if that holder is gone."
    )


class _TaskWriteRefused(Exception):
    """The row a task write was about to be fenced on fails the caller's check.

    Raised from a ``require`` callback inside ``_update_task``, so the refusal
    is decided on the same snapshot the write would have stated as its
    precondition, and nothing is written. ``result`` is the tool's answer.
    """

    def __init__(self, result: dict) -> None:
        super().__init__(result.get("reason", "refused"))
        self.result = result


def _claim_contention(slug: str, holder: str, what: str) -> dict:
    """``task_claim``'s answer when its fenced writes ran out of attempts.

    ``what`` says which writes, after the attempt count. A retryable answer
    rather than the raw conflict text
    (tk-task-claim-exhausts-its-3-attempt-no-backoff-cas-674414).
    """
    logger.warning(
        "witan.task_claim.contention_exhausted",
        task_slug=slug,
        holder=holder,
        attempts=_TASK_WRITE_MAX_ATTEMPTS,
    )
    return {
        "slug": slug,
        "claimed": False,
        "reason": "contention",
        "remedy": f"{_TASK_WRITE_MAX_ATTEMPTS} {what}. Retry task_claim.",
    }


def _claim_refusal(
    slug: str, row: dict, holder: str, identity: str | None, force: bool
) -> dict | None:
    """``task_claim``'s refusal for ``row``, or ``None`` if ``holder`` may take it.

    A rival is reported as ``lost_race`` rather than ``held``: ``task_claim``
    already refused (or offered a steal of) a live claim it saw on its first
    read, so one found here was taken after that read.
    """
    status = row.get("status")
    if status in ("closed", "blocked"):
        return {"slug": slug, "claimed": False, "reason": status}
    # A recorded outcome is waiting on a person, and a claim would clear it
    # (`_update_task_once`), so a question or a branch under review would be
    # lost to whoever claimed first. Requeueing is the explicit way back.
    if row.get("outcome") and not force:
        return {
            "slug": slug,
            "claimed": False,
            "reason": "outcome",
            "outcome": row["outcome"],
            "outcome_set_by": row.get("outcome_set_by"),
            "remedy": (
                f"{slug} is waiting on a person: {row.get('outcome_set_by')} "
                f"recorded {row['outcome']}. Requeue it with `witan task release "
                f"{slug}`, which clears the outcome, or claim it anyway with "
                f"`witan task claim {slug} --force`."
            ),
        }
    rival = row.get("assignee")
    lease_started_at = row.get("claimed_at") or row.get("updated_at")
    if (
        status == "in_progress"
        and not _own_claim(rival, holder, identity)
        and not _lease_expired(lease_started_at)
        and not force
    ):
        held_by = rival or _UNKNOWN_HOLDER
        return {
            "slug": slug,
            "claimed": False,
            "reason": "lost_race",
            "held_by": held_by,
            "claimed_at": row.get("claimed_at"),
            "remedy": _claim_remedy(slug, held_by, lease_started_at),
        }
    return None


def _close_refusal(
    slug: str, row: dict, closer: str, force: bool, override: str
) -> dict | None:
    """The refusal for closing ``row`` as ``closer``, or ``None`` if it may close.

    Only a live claim by another person refuses. A worker whose lease lapsed
    and whose task someone else then claimed would otherwise finish late and
    close the new holder's work, unblocking its dependents with it; runners
    make that an ordinary sequence, not a rare one. Everything else closes:

    - another session of the closer's own identity, which is a handover
      (``_same_person``, as ``task_release`` decides it), and is what the
      witan-project-tracker reconcile step does when it closes tasks its
      earlier sessions held;
    - an expired lease, which nobody is working;
    - a row that is not ``in_progress``, including one already closed, so a
      retry of a close that landed still answers with the task;
    - an ``in_progress`` row naming no holder. ``task_claim`` refuses that as
      held by someone unknown, but a close has to be refused *as* someone,
      and there is nobody to name or ask.

    ``override`` is the command that closes it anyway, quoted in ``remedy``.
    """
    if force or row.get("status") != "in_progress":
        return None
    holder = row.get("assignee")
    lease_started_at = row.get("claimed_at") or row.get("updated_at")
    if not holder or _same_person(holder, closer) or _lease_expired(lease_started_at):
        return None
    expiry = _lease_expiry(lease_started_at)
    when = f" Its lease lapses at {expiry}." if expiry else ""
    return {
        "slug": slug,
        "closed": False,
        "reason": "held",
        "held_by": holder,
        "claimed_at": row.get("claimed_at"),
        "remedy": (
            f"{slug} is held by {holder}, not {closer}.{when} Leave it to that "
            f"holder, or if their work is done or abandoned close it anyway "
            f"with `{override}`."
        ),
    }


def _refuse_outcome_since(
    slug: str, since: str | None, current: dict, flag: str
) -> None:
    """Refuse a write fenced on ``if_no_outcome_since`` if an outcome landed since.

    ``flag`` is the tool's own success key (``released``, ``updated``), set
    false in the refusal the way the tool's other refusals set it.

    Journal replay reads a task, then sends the queued write. An outcome
    recorded in between ends the claim, so the holder check passes and a
    release or an update to ``in_progress`` would clear a question nobody
    saw. Checked on the row the write is fenced on, so nothing lands between.
    A tie counts as since, the same rule replay applies to its own read.
    """
    set_at = current.get("outcome_set_at")
    if since is None or not set_at:
        return
    if parse_timestamp(set_at) < parse_timestamp(since):
        return
    set_by = current.get("outcome_set_by")
    raise _TaskWriteRefused(
        {
            "slug": slug,
            flag: False,
            "reason": "outcome_recorded",
            "outcome": current.get("outcome"),
            "outcome_set_by": set_by,
            "outcome_set_at": set_at,
            "remedy": (
                f"{set_by} recorded {current.get('outcome')} on {slug} at "
                f"{set_at}, after {since}, so it is left as it is. Read it with "
                f"`witan task show {slug}` before writing again."
            ),
        }
    )


def _require_closable(
    slug: str, closer: str, force: bool, override: str
) -> Callable[[dict], None]:
    """An ``_update_task`` ``require`` that raises :func:`_close_refusal`'s answer."""

    def require(current: dict) -> None:
        if (
            refusal := _close_refusal(slug, current, closer, force, override)
        ) is not None:
            raise _TaskWriteRefused(refusal)

    return require


# Bounded re-tries for a fenced task write (`_update_task`): on each refused
# precondition (a 412) or write conflict (a 409 from a writer that moved the
# branch head during prepare) it backs off, re-reads and merges again. The
# precondition is the whole branch head, so ANY concurrent write to the graph
# refuses it, not only one to this task. Was 3 with no backoff between
# attempts (for the claim, which had this loop first) — three back-to-back
# immediate re-attempts have no chance against the contention windows
# tk-the-write-gate-is-sized-against-a-3-45s-solo-wri-73fc2b measured
# (loaded writes taking 17-44s), so an unrelated conflict on a hot table (e.g.
# node:Task, written by every claim/update/close across every session) would
# exhaust this budget and escape as a raw OmnigraphConflict — see
# tk-task-claim-exhausts-its-3-attempt-no-backoff-cas-674414. Widened and
# paired with a short jittered backoff below; still deliberately short next to
# the 30s call deadline, since a real fix for multi-second contention is the
# write-gate/batching work, not a longer spin here.
_TASK_WRITE_MAX_ATTEMPTS = 5
_TASK_WRITE_BACKOFF_BASE = 0.25
_TASK_WRITE_BACKOFF_CAP = 3.0


def _task_write_backoff(attempt: int) -> float:
    """Jittered exponential backoff between fenced task-write attempts.

    Jitter matters here specifically because the trigger case is a burst of
    concurrent claimers on the same task/table — lockstep exponential backoff
    would just have them collide again on the next attempt.
    """
    delay = _TASK_WRITE_BACKOFF_BASE * (2 ** (attempt - 1))
    jitter = random.uniform(0, 0.1 * delay)
    return min(delay + jitter, _TASK_WRITE_BACKOFF_CAP)


def _task_write_pause(attempt: int) -> None:
    """Sleep before re-attempt ``attempt + 1``. Its own name so tests can
    observe the backoff without patching ``time.sleep`` for the whole process."""
    time.sleep(_task_write_backoff(attempt))


_T = TypeVar("_T")


def _fence_on(read_commit: str | None, what: str) -> str:
    """The precondition a fenced write states: its read's ``graph_commit_id``.

    Both transports report one on omnigraph 0.13. ``if_commit=None`` would send
    the write unconditionally, so a read without one raises instead.
    """
    if read_commit is None:
        msg = (
            f"the read of {what} reported no graph_commit_id, so there is no "
            "precondition to state; refusing to write it unconditionally"
        )
        raise RuntimeError(msg)
    return read_commit


def _retry_fenced(attempt_once: Callable[[], _T], exhausted: str) -> _T:
    """Run one fenced read-decide-write until the store accepts it.

    ``attempt_once`` reads with :meth:`~witan.graph.OmnigraphClient.read_with_commit`,
    decides on that read, and writes with ``if_commit`` set to its commit and
    ``surface_conflict=True``, so a head that moved in between arrives here as
    an ``OmnigraphConflict`` with nothing written. Each refusal backs off and
    runs the whole attempt again, so the decision is remade on a fresh read.
    After ``_TASK_WRITE_MAX_ATTEMPTS`` refusals it raises
    :class:`~witan_core.omnigraph.WriteContention` carrying ``exhausted``.
    """
    for attempt in range(1, _TASK_WRITE_MAX_ATTEMPTS + 1):
        try:
            return attempt_once()
        except OmnigraphConflict as exc:
            if attempt == _TASK_WRITE_MAX_ATTEMPTS:
                raise WriteContention(exhausted) from exc
            _task_write_pause(attempt)
    raise AssertionError("unreachable: the loop returns or raises")


class AlreadyLinked(ValueError, Refusal):
    """A write would give one tracker item a second record."""

    def __init__(self, ref: refs.Ref, record: str) -> None:
        super().__init__(
            f"{ref.url} is already linked to {record}, and one issue links to one "
            "record. Nothing was written."
        )


def _ref_from_url(url: str) -> refs.Ref:
    """The reference a caller's ``url`` names, scanned as ``insert_external_ref``
    stores it.

    Refused before anything is derived from it: the slug and ``tracker_ref``
    are built from the URL and are not scanned themselves. Refused too when
    scanning fails, or redacts part of what the URL names, since what is left
    would link something else or nothing.
    """
    url = url.strip()
    if client.guard is not None:
        client.guard.refuse_blocked("insert_external_ref", {"url": url})
    stored = _slug_text("insert_external_ref", "url", url, None)
    if not refs.is_url(url):
        raise ValueError(
            f"{stored!r} is not a single http(s) URL, and only one can be linked. "
            "Include the https:// prefix. Nothing was written."
        )
    # `ref.url` is scanned as well: parsing decodes `%41`, which hides a secret
    # from the first scan. So is `ref.item`, which the insert scans on its own.
    if (
        not refs.is_url(stored)
        or (ref := refs.parse_ref(stored)).slug != refs.parse_ref(url).slug
        or _slug_text("insert_external_ref", "url", ref.url, None) != ref.url
        or _slug_text("insert_external_ref", "item", ref.item, None) != ref.item
    ):
        # The URL is not echoed: it is what the scanner objected to.
        raise ValueError(
            "The URL could not be linked: it could not be scanned, or redaction "
            "would change what it names. Nothing was written."
        )
    return ref


def _change_refs_from_urls(urls: list[str]) -> list[refs.Ref]:
    found = {}
    for url in urls:
        ref = _ref_from_url(url)
        if ref.kind == "issue":
            raise ValueError(
                f"change_urls takes pull requests, and {ref.url} is an issue; "
                "pass it as tracker_url"
            )
        found[ref.slug] = ref
    return list(found.values())


def _records_linked_to(
    ref_slug: str, store: OmnigraphClient | None = None
) -> list[str]:
    """The tasks and projects whose ``tracker_ref`` is ``ref_slug``."""
    params = {"tracker_ref": ref_slug}
    return [
        row["slug"]
        for query in ("tasks_by_tracker_ref", "projects_by_tracker_ref")
        for row in (store or client).read("read.gq", query, params)
    ]


def _refuse_if_linked(ref: refs.Ref, record: str) -> None:
    # Nothing syncs to a web link, so any number of records may name one.
    if ref.provider == "web":
        return
    if others := [s for s in _records_linked_to(ref.slug) if s != record]:
        raise AlreadyLinked(ref, others[0])


def _link_fields(tracker: str | None, now: str) -> dict:
    """The sync state a new link gives its node: events from ``now`` on."""
    return {
        "tracker": tracker,
        "synced": tracker is not None,
        "trigger_at": now,
        "close_handled_at": now,
        "inbound_cursor": now,
    }


def _ref_steps(
    record: str,
    tracker: refs.Ref | None,
    changes: list[refs.Ref],
    *,
    linked_ref: str | None,
    trackers: list[cfg_module.TrackerConfig],
    insert: str = "insert_external_ref",
    clear: bool = False,
    old_value: str | None = None,
) -> list[_Step]:
    """The writes that go with ``record`` naming these items, or none.

    Call inside a fenced attempt, after the read whose commit fences it, and
    commit the steps with the record's own: the check that no other record
    holds ``tracker``, and that an item has no row yet, are only true of that
    head. ``linked_ref`` is the ``tracker_ref`` the record already has, and
    naming it again is not a new link.

    Re-pointing the link, or removing it with ``clear``, stops the old item
    syncing, unless another record still holds it, and keeps the rest of its
    sync state. ``old_value`` is the record's ``external_uri``/``github_issue``.
    When it names the item dropped it takes the new URL, or is emptied by
    ``clear``, or ``migrate external-refs`` would link that item again.
    """
    wanted = {r.slug: r for r in [*changes, *([tracker] if tracker else [])]}
    now = now_iso()
    steps: list[_Step] = []
    dropped = linked_ref and (clear or (tracker and tracker.slug != linked_ref))
    # A web node is shared and never synced, so there is nothing to stop.
    # Another record still on the item keeps its sync.
    if (
        dropped
        and not linked_ref.startswith("web:")
        and not [s for s in _records_linked_to(linked_ref) if s != record]
    ):
        steps.append(
            (
                "mutations.gq",
                "unlink_external_ref",
                {"slug": linked_ref, "updated_at": now},
            )
        )
    old = (old_value or "").strip()
    # The old field follows the link away from the item it named, to nothing or
    # to the new URL, so a reader of it sees the current link and
    # `migrate external-refs` cannot bring the replaced one back.
    if dropped and old and refs.parse_ref(old).slug == linked_ref:
        query, field = (
            ("set_task_external_uri", "external_uri")
            if record.startswith("tk-")
            else ("set_project_github_issue", "github_issue")
        )
        value = tracker.url if tracker else None
        steps.append(("mutations.gq", query, {"slug": record, field: value}))
    if not wanted:
        return steps
    existing = {
        row["slug"]
        for row in client.read("read.gq", "external_refs", {"slugs": list(wanted)})
    }
    unlinked = {
        "tracker": None,
        "synced": False,
        "trigger_at": None,
        "close_handled_at": None,
        "inbound_cursor": None,
    }
    link: dict = {}
    # A web link gets no link state: its node is shared, and nothing reads it.
    if tracker and tracker.provider != "web" and tracker.slug != linked_ref:
        _refuse_if_linked(tracker, record)
        link = _link_fields(refs.tracker_for(trackers, tracker), now)
        if tracker.slug in existing:
            steps.append(
                ("mutations.gq", "link_external_ref", {"slug": tracker.slug, **link})
            )
    for slug, ref in wanted.items():
        if slug in existing:
            continue
        steps.append(
            (
                "mutations.gq",
                insert,
                {
                    "slug": slug,
                    "provider": ref.provider,
                    "item": ref.item,
                    "url": ref.url,
                    **(link if tracker and slug == tracker.slug and link else unlinked),
                    "created_at": now,
                    "updated_at": now,
                },
            )
        )
    return steps


def _write_linked(
    steps: list[_Step],
    record: str,
    tracker: refs.Ref | None,
    changes: list[refs.Ref] | None = None,
    *,
    clear: bool = False,
    drop_old_value: bool = True,
) -> None:
    """Commit ``steps`` and the references ``record`` names, together or not at all."""

    def attempt() -> None:
        # Also reads the head for a record that is a task, or is new: the row
        # matters only to a project being re-linked.
        rows, read_commit = client.read_with_commit(
            "read.gq", "get_workflow_project", {"slug": record}
        )
        read_commit = _fence_on(read_commit, record)
        ref_steps = _ref_steps(
            record,
            tracker,
            changes or [],
            linked_ref=rows[0].get("tracker_ref") if rows else None,
            trackers=tracker_cfg,
            clear=clear,
            old_value=rows[0].get("github_issue") if rows and drop_old_value else None,
        )
        client.change_many(
            [*steps, *ref_steps], surface_conflict=True, if_commit=read_commit
        )

    _retry_fenced(
        attempt,
        f"{record} was not written: {_TASK_WRITE_MAX_ATTEMPTS} attempts each "
        "found the graph changed since it was read. Retry once the other "
        "writers are done.",
    )


def _with_ref_urls(row: dict) -> dict:
    """``row`` with ``tracker_url`` and ``change_urls`` for the references it names."""
    tracker, changes = row.get("tracker_ref"), row.get("change_refs") or []
    slugs = [*([tracker] if tracker else []), *changes]
    if not slugs:
        return row
    found = client.read("read.gq", "external_refs", {"slugs": slugs})
    return refs.with_urls(row, {r["slug"]: r["url"] for r in found})


def _project_repos(row: dict) -> list[str]:
    """The repo set of a project/trace row (empty list when floating)."""
    return list(row.get("repos") or [])


def _envelope_list(items: list[str] | None) -> list[str] | None:
    """An autonomy-envelope list as stored: whitespace collapsed, blanks
    dropped, and ``None`` rather than ``[]`` when nothing is left, matching
    ``tags``. Collapsing keeps an item on its one line of the injected context,
    where an embedded newline could otherwise start a heading of its own."""
    return [" ".join(i.split()) for i in items or [] if i.strip()] or None


def _envelope_write(key: str, items: list[str] | None, actor: str) -> dict:
    """One envelope list and its ``<key>_set_by`` as a mutation writes them.

    The whole list is attributed to ``actor``, the server-resolved caller,
    including items it carries over from an earlier version: a list is only
    ever replaced whole, and inheriting an earlier setter from a read could
    credit the project author with an item they had since removed. Crediting
    the caller can only ever downgrade an owner's grant to a suggestion, never
    the reverse. A cleared list has no setter."""
    stored = _envelope_list(items)
    return {key: stored, f"{key}_set_by": actor if stored else None}


def _merge_repos(*sources: list[str] | str | None) -> list[str]:
    """Union repo URIs from any mix of lists/scalars, dropping blanks/dupes,
    preserving first-seen order."""
    out: list[str] = []
    for src in sources:
        if not src:
            continue
        for repo in [src] if isinstance(src, str) else src:
            if repo and repo not in out:
                out.append(repo)
    return out


def _make_slug(kind: str, title: str) -> str:
    """Generate a stable, human-readable slug from kind and title."""
    prefix = _KIND_PREFIX.get(kind, "mem")
    sanitised = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:48]
    short_id = uuid.uuid4().hex[:6]
    return f"{prefix}-{sanitised}-{short_id}"


def _slug_text(query_name: str, field: str, text: str, repo: str | None) -> str:
    """``text`` as the ``query_name`` write will store it in ``field``.

    What a slug is built from, because the slug is the node's permanent
    ``@key`` and the guard never scans it. Slugging the raw title kept an
    email the guard had redacted out of the stored title. ``repo`` selects the
    same ``[scan.overlay]`` policy the write itself will get.
    """
    guard = client.guard
    if guard is None:
        return text
    return guard.stored_text(query_name, field, text, repo)


_SLIM_KEYS = ("slug", "kind", "title", "tags")


def _slim_memory(m: dict) -> dict:
    """Return slug/kind/title/tags — enough to decide whether to fetch.

    Used when returning unscoped memories to an agent that hasn't opted into
    a full listing: the agent can scan slugs and call memory_get on the ones
    it actually needs rather than absorbing every word of every memory.
    """
    return {k: m[k] for k in _SLIM_KEYS if k in m}


def _topic_slug(kind: str, name: str) -> str | None:
    """Deterministic, idempotent slug for a Topic: ``tp-<kind>-<slug(name)>``.

    No random suffix — two stores of the same (kind, name) collide on the ``@key``
    and the second is a no-op, so a topic is created at most once. When the name
    has no ``[a-z0-9]`` characters to slugify (e.g. punctuation-only, or a
    non-Latin script like ``日本語``), fall back to a short content hash so
    distinct names don't all collapse to ``tp-<kind>-``.

    Built from the name as ``insert_topic`` will store it, because the slug is
    the topic's ``@key`` and is never scanned: slugging the raw name kept an
    email the guard had redacted out of the stored name. Every write and every
    lookup derives the slug here, so a read keys on what the write keyed on.
    Names that redact to the same text share one topic (two email tags are
    both ``tp-topic-redacted-email``).

    ``None`` when the name's scan failed, and the caller then writes or finds
    no Topic. Unlike a memory's slug, a Topic's has no random suffix, so keying
    on the ``unscanned`` placeholder would join every such name into one Topic.
    """
    stored = _topic_name(name)
    return None if stored is None else _stored_topic_slug(kind, stored)


def _topic_name(name: str) -> str | None:
    """``name`` as ``insert_topic`` will store it, or ``None`` if its scan failed."""
    stored = _slug_text("insert_topic", "name", name, None)
    return None if stored == scan.enforce.UNSCANNED != name else stored


def _stored_topic_slug(kind: str, stored: str) -> str:
    """The :func:`_topic_slug` of a name already returned by :func:`_topic_name`."""
    sanitised = re.sub(r"[^a-z0-9]+", "-", stored.lower()).strip("-")[:64]
    if not sanitised:
        sanitised = hashlib.sha1(stored.encode("utf-8")).hexdigest()[:12]
    return f"tp-{kind}-{sanitised}"


def _upsert_topic_steps(
    name: str, kind: str
) -> tuple[str | None, list[tuple[str, str, dict]]]:
    """Return the Topic slug for (name, kind) and the steps that create it.

    The steps are empty when the Topic already exists. The existence read
    happens here; only the write is deferred, so the caller can commit it
    alongside whatever else it is writing. The slug is ``None``, with no steps,
    when :func:`_topic_slug` could not scan the name.
    """
    slug = _topic_slug(kind, name)
    if slug is None:
        return None, []
    return slug, _create_topic_steps(slug, name, kind)


def _create_topic_steps(slug: str, name: str, kind: str) -> list[tuple[str, str, dict]]:
    """The step creating Topic ``slug``, or none when it already exists.

    Takes the slug :func:`_topic_slug` already built, so a caller that keyed on
    it does not scan the name a second time and risk a different answer.

    Reusing an existing Topic stands in for the insert, so the name still has
    to pass the insert's scan: a slug keyed on a placeholder from when that
    detector redacted would otherwise accept a name the policy now blocks.
    """
    params = {"slug": slug, "name": name, "kind": kind, "created_at": now_iso()}
    if client.read("read.gq", "get_topic", {"slug": slug}):
        if client.guard is not None:
            client.guard.refuse_blocked("insert_topic", params)
        return []
    return [("mutations.gq", "insert_topic", params)]


def _resolve_topic_steps(ref: str) -> tuple[str | None, list[tuple[str, str, dict]]]:
    """Resolve a topic reference to a slug, with the steps to create it if needed.

    ``ref`` is either an existing Topic slug (``tp-...``) or a ``name:kind`` spec
    (e.g. ``cryptography:topic`` or ``GET /api/v1/courses/:contract``). The slug is
    ``None`` when ``ref`` is a slug that does not resolve to a Topic, or a spec
    whose name could not be scanned.
    """
    # Only a tp- slug can resolve directly; skip the read for a name:kind spec.
    if ref.startswith("tp-") and client.read("read.gq", "get_topic", {"slug": ref}):
        return ref, []
    name, sep, kind = ref.rpartition(":")
    if sep and kind in ("topic", "contract", "symbol", "entity") and name:
        return _upsert_topic_steps(name, kind)
    return None, []


def _resolve_topic(topic: str) -> dict | None:
    """The Topic a ref (``tp-`` slug or ``name:kind`` spec) names, WITHOUT creating it.

    A spec resolves through the same deterministic ``_topic_slug`` used on
    write, so a tag stored as ``UV`` is found by ``uv:topic``, and falls back to
    an exact match on the name as stored and the kind.
    """
    # A spec's name can start with tp- too (``tp-client:contract``), so a miss
    # here falls through to parsing, as the write path does.
    if topic.startswith("tp-"):
        rows = client.read("read.gq", "get_topic", {"slug": topic})
        if rows:
            return rows[0]
    name, sep, kind = topic.rpartition(":")
    if not (sep and kind in ("topic", "contract", "symbol", "entity") and name):
        return None
    # Scanned once for both reads: a second scan that failed would query the
    # name fallback with the `unscanned` placeholder and find a Topic named that.
    stored = _topic_name(name)
    if stored is None:
        return None
    rows = client.read(
        "read.gq", "get_topic", {"slug": _stored_topic_slug(kind, stored)}
    )
    if rows:
        return rows[0]
    named = client.read(
        "read.gq",
        "topic_by_name_kind",
        {"name": stored, "kind": kind},
    )
    if not named:
        return None
    rows = client.read("read.gq", "get_topic", {"slug": named[0]["slug"]})
    return rows[0] if rows else None


def _tag_memory_steps(
    memory_slug: str, tags: Iterable[str] | None, linked: Iterable[str] = ()
) -> list[tuple[str, str, dict]]:
    """Upsert a Topic per tag and link ``memory_slug`` to it, as batchable steps.

    Topics already in ``linked`` are skipped, as are blank tags and tags whose
    scan failed (the tag stays on the memory, and ``migrate_topics`` promotes
    it later). Tags are deduplicated by topic slug rather than by text: ``UV``
    and ``uv``, or two email addresses that redact alike, are one Topic.

    The edge is stamped ``inferred``: nobody named this Topic, it was promoted
    from a free string in the memory's ``tags``. That is the whole asserted-vs-
    inferred distinction doing its job — a shared tag is weak evidence that two
    memories belong together, and ``recall``'s topic-sibling hop is its widest,
    so this is where the weighting has something to bite on.
    """
    seen = set(linked)
    steps: list[tuple[str, str, dict]] = []
    for tag in tags or ():
        if not tag.strip():
            continue
        topic_slug = _topic_slug("topic", tag)
        if topic_slug is None or topic_slug in seen:
            continue
        seen.add(topic_slug)
        steps += _create_topic_steps(topic_slug, tag, "topic")
        steps.append(
            (
                "mutations.gq",
                "link_tagged",
                {
                    "from": memory_slug,
                    "to": topic_slug,
                    **_edge_props("inferred", role="tag"),
                },
            )
        )
    return steps


# Statements per commit in the topic backfill. Bounds the composed GQ body,
# trading a handful of extra commits for staying well clear of the server's
# mutate body cap (about 1 MiB). The CLI transport passes it as a file since
# witan-core 0.44.1, so argv no longer limits it.
#
# A SOFT threshold, checked between memories rather than between statements: a
# chunk may overshoot by up to one memory's worth of steps. Keeping each
# memory's steps together is worth more than an exact cap, and the overshoot is
# bounded by how many tags one memory can carry.
_MIGRATE_BATCH_SIZE = 100

# Slugs per read for a query that takes a `$slugs` list. Before witan-core
# 0.44.1 the local transport passed params as ONE `--params` argument, which
# Linux refuses at 128 KiB (E2BIG); they now go as `--params-file`. The cap
# still bounds each read's request body: 200 slugs of about 60 characters is
# roughly 14 KB.
_SLUG_LIST_READ_BATCH_SIZE = 200


def _read_by_slugs(query: str, slugs: Sequence[str]) -> list[dict]:
    """Rows of the ``read.gq`` query ``query`` for ``slugs``, read in bounded chunks.

    :param query: A ``read.gq`` query taking a single ``$slugs: [String]`` param.
    :param slugs: The slugs to match. Duplicates are the caller's to remove.
    :returns: Every chunk's rows, concatenated in chunk order.
    :rtype: list[dict]
    """
    rows: list[dict] = []
    for i in range(0, len(slugs), _SLUG_LIST_READ_BATCH_SIZE):
        chunk = list(slugs[i : i + _SLUG_LIST_READ_BATCH_SIZE])
        rows.extend(client.read("read.gq", query, {"slugs": chunk}))
    return rows


def migrate_topics() -> dict:
    """One-shot, idempotent backfill: promote every memory ``tag`` to a
    ``Topic{kind:"topic"}`` + ``Tagged`` edge.

    Safe to re-run — topic upsert is keyed on slug and the existing-edge check
    skips already-linked (memory, topic) pairs. Tagged being keyed does not make
    that check redundant: re-inserting would replace an ``asserted`` link with
    this backfill's ``inferred`` row. Returns counts for reporting.

    It also stamps the Tagged edges written before edge properties existed
    (witan-council 0.33.0). Those carry a null ``confidence``, which ``recall``
    scores as ``asserted``, so the topic-sibling hop stays unweighted on every
    graph older than that release. An unstamped edge whose topic one of the
    memory's tags derives is rewritten as ``inferred`` with role ``tag`` (a
    role already set is kept), which is what the live write path would have
    written for it. Tagged is keyed, so the rewrite replaces the row in place;
    its ``author`` and ``created_at`` are carried over rather than invented,
    because they record who linked the pair and when, which nobody knows. An
    unstamped edge no tag derives was written by ``memory_link(kind="tagged")``
    and is left null, the score it already gets. Memory-to-memory edges are not
    touched: every one of them was named by a caller.

    The converse is not knowable. A pair someone linked by hand before 0.33.0
    whose memory also carries the tag is one keyed row, and it becomes
    ``inferred`` here, as a re-tag through ``memory_update`` would make it.

    Like the inserts, the rewrite is not fenced. Every edge is read once,
    before the first write, so a ``memory_link`` naming the same pair at any
    point during the run is replaced by the ``inferred`` row. The link it
    loses only re-ranks.
    """
    # Slim read: only slug + tags, not full memory content.
    rows = client.read("read.gq", "list_memory_tags", {})
    topics_created = 0
    edges_created = 0
    edges_stamped = 0
    seen_topics: set[str] = set()
    # This sweeps the WHOLE store, so writing per row is how a backfill leaves
    # behind the fragmented store the batching exists to avoid — a few hundred
    # memories is a few hundred Lance versions. Steps are flushed in bounded
    # chunks rather than one batch: the composed query is inline argv, so an
    # unbounded body would eventually exceed the command-line/payload limit.
    # Chunks commit in order and a Topic insert is always appended before the
    # edges naming it, so a topic never lands in a later chunk than its edge.
    steps: list[tuple[str, str, dict]] = []

    def flush() -> None:
        if steps:
            client.change_many(list(steps))
            steps.clear()

    tagged: dict[str, dict[str, dict]] = {}
    for edge in _read_by_slugs("topics_for_memories", [row["slug"] for row in rows]):
        tagged.setdefault(edge["memory_slug"], {})[edge["topic_slug"]] = edge

    for row in rows:
        slug = row["slug"]
        existing = tagged.get(slug, {})
        handled: set[str] = set()
        for tag in dict.fromkeys(t for t in (row.get("tags") or []) if t.strip()):
            topic_slug = _topic_slug("topic", tag)
            if topic_slug is None:
                continue
            if topic_slug not in seen_topics:
                create_steps = _create_topic_steps(topic_slug, tag, "topic")
                if create_steps:
                    topics_created += 1
                    steps += create_steps
                seen_topics.add(topic_slug)
            # Two tags can slugify to one topic ("UV" and "uv").
            if topic_slug in handled:
                continue
            handled.add(topic_slug)
            edge = existing.get(topic_slug)
            if edge is None:
                steps.append(
                    (
                        "mutations.gq",
                        "link_tagged",
                        {
                            "from": slug,
                            "to": topic_slug,
                            # Same provenance the live write path stamps — this
                            # backfill promotes tags, so its edges are inferred
                            # for exactly the same reason.
                            **_edge_props("inferred", role="tag"),
                        },
                    )
                )
                edges_created += 1
            elif edge["edge_confidence"] is None:
                steps.append(
                    (
                        "mutations.gq",
                        "link_tagged",
                        {
                            "from": slug,
                            "to": topic_slug,
                            "confidence": "inferred",
                            "role": edge["edge_role"] or "tag",
                            "author": edge["edge_author"],
                            "created_at": edge["edge_created_at"],
                        },
                    )
                )
                edges_stamped += 1
        if len(steps) >= _MIGRATE_BATCH_SIZE:
            flush()
    flush()
    return {
        "memories_scanned": len(rows),
        "topics_created": topics_created,
        "edges_created": edges_created,
        "edges_stamped": edges_stamped,
    }


_AUTOCLOSE_PREFIX = session_summary.AUTOCLOSE_PREFIX


def _has_own_summary(session: dict) -> bool:
    """True when a session carries a summary someone actually wrote.

    The Stop hook's auto-close summary is treated as no summary, whether it is
    the placeholder or one derived from recorded activity: nobody wrote it, and
    what it lists is already recorded (tasks and memories in the graph, commits
    in git), so a session carrying it holds nothing the corpus would lose.
    """
    summary = (session.get("summary") or "").strip()
    return bool(summary) and not summary.startswith(_AUTOCLOSE_PREFIX)


def _overlap_runs(sessions: list[dict]) -> list[list[dict]]:
    """Split one (project, session_id) group into runs of overlapping sessions.

    A run is a session plus every later one that started while **any** member of
    the run was still open — exactly the condition ``workflow_session_start``
    now refuses to create. A session starting after every member has ended opens
    a new run instead: it's the next working stint of the same
    ``$CLAUDE_SESSION_ID``, not a duplicate. Single-element runs are dropped;
    they have nothing to reconcile.

    Overlap is transitive, hence tracking the run's furthest end rather than
    comparing against its first session: given s1 [10:00-10:10] and a retry
    s2 [10:05-10:20], a third session starting 10:12 is still a duplicate — s1
    had ended, but s2 was open, so the fixed ``workflow_session_start`` would
    have handed back s2's handle. A member that never ended (``has_open``)
    leaves the run open indefinitely.
    """
    runs: list[list[dict]] = []
    current: list[dict] = []
    has_open = False
    max_end = ""

    for s in sorted(sessions, key=lambda r: r.get("started_at") or ""):
        overlaps = has_open or (s.get("started_at") or "") < max_end
        if current and not overlaps:
            if len(current) > 1:
                runs.append(current)
            current, has_open, max_end = [], False, ""
        current.append(s)
        end = s.get("ended_at")
        if end:
            max_end = max(max_end, end)
        else:
            has_open = True
    if len(current) > 1:
        runs.append(current)
    return runs


def migrate_dedupe_sessions(
    apply: bool = False, extra_marks: dict[str, str] | None = None
) -> dict:
    """Reconcile WorkflowSessions a pre-upsert ``workflow_session_start`` minted.

    Before that fix, every call minted a node, so a hook retry, a transport
    reconnect, or a deliberate re-call (the only way there was to widen a
    project's repo set) left extra sessions sharing one ``session_id``.
    ``workflow_project_complete`` counts every linked session into its trace,
    so those extras inflate the corpus.

    Sharing a ``session_id`` is *not* on its own evidence of duplication: one
    ``$CLAUDE_SESSION_ID`` routinely spans several working stints, each closed
    with its own summary. So this only considers sessions that **overlap in
    time** — the retry signature — and within an overlapping run only flags
    members with no summary of their own, keeping whichever member has the
    fullest summary as the survivor. A run whose members all wrote real
    summaries is left completely alone and reported for a human to judge;
    ``extra_marks`` is how that judgment gets applied.

    Nothing is deleted: a flagged session keeps its row and its edges and only
    gains ``superseded_by``, which every aggregate read then skips.

    Dry by default — pass ``apply=True`` to write. Idempotent: an
    already-flagged session is skipped, and re-running finds nothing new.

    Parameters
    ----------
    apply:
        Write the ``superseded_by`` marks. Without it, only report.
    extra_marks:
        ``{duplicate_slug: survivor_slug}`` to mark regardless of the automatic
        rule — for the ambiguous runs reported as needing review.
    """
    try:
        rows = client.read("read.gq", "list_all_sessions_key", {})
    except RuntimeError as exc:
        # A store that hasn't applied the schema since `superseded_by` was added
        # raises an opaque engine type error. Say what to run instead.
        if "superseded_by" in str(exc):
            raise RuntimeError(
                "This store predates the WorkflowSession.superseded_by field. "
                "Run `witan migrate schema` first."
            ) from None
        raise

    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        if row.get("superseded_by"):
            continue
        key = (row.get("project_slug") or "", row.get("session_id") or "")
        groups.setdefault(key, []).append(row)

    marks: dict[str, str] = {}
    needs_review: list[dict] = []
    for (project_slug, session_id), group in groups.items():
        if len(group) < 2:
            continue
        for run in _overlap_runs(group):
            with_summary = [s for s in run if _has_own_summary(s)]
            # Survivor: the fullest account of the work, else the earliest.
            survivor = (
                max(with_summary, key=lambda s: len(s.get("summary") or ""))
                if with_summary
                else run[0]
            )
            for s in run:
                if s["slug"] != survivor["slug"] and not _has_own_summary(s):
                    marks[s["slug"]] = survivor["slug"]
            if len(with_summary) > 1:
                needs_review.append(
                    {
                        "project_slug": project_slug,
                        "session_id": session_id,
                        "sessions": [
                            {
                                "slug": s["slug"],
                                "started_at": s.get("started_at"),
                                "ended_at": s.get("ended_at"),
                                "summary": (s.get("summary") or "")[:160],
                            }
                            for s in run
                            if _has_own_summary(s)
                        ],
                    }
                )

    by_slug = {r["slug"]: r for r in rows}
    for dup_slug, survivor_slug in (extra_marks or {}).items():
        if dup_slug not in by_slug:
            raise RuntimeError(f"no such session: {dup_slug}")
        if survivor_slug not in by_slug:
            raise RuntimeError(f"no such session: {survivor_slug}")
        if dup_slug == survivor_slug:
            raise RuntimeError(f"a session cannot supersede itself: {dup_slug}")
        marks[dup_slug] = survivor_slug

    # A project whose trace is already sealed can't be recounted — the trace is
    # immutable by design. Report it so the skew is at least known.
    sealed: list[str] = []
    if marks:
        affected = {by_slug[dup]["project_slug"] for dup in marks if dup in by_slug}
        for project_slug in sorted(p for p in affected if p):
            if client.read("read.gq", "get_trace", {"slug": f"wt-{project_slug}"}):
                sealed.append(project_slug)

    if apply:
        for dup_slug, survivor_slug in marks.items():
            client.change(
                "mutations.gq",
                "update_workflow_session_superseded",
                {"slug": dup_slug, "superseded_by": survivor_slug},
            )

    return {
        "sessions_scanned": len(rows),
        "marked": marks,
        "needs_review": needs_review,
        "sealed_traces": sealed,
        "applied": apply,
    }


def _fold_symbol_ref(ref: str) -> str:
    """Case-fold the repo prefix of a soft symbol ref (``repo#path::Name``)."""
    repo_part, sep, rest = ref.partition("#")
    return f"{normalise(repo_part)}{sep}{rest}" if sep else ref


def migrate_repo_keys() -> dict:
    """One-shot, idempotent repo-key case-fold migration (issue #142).

    ``normalise`` (``witan_core.repo_key``) now case-folds GitHub/GitLab
    ``repo`` keys — host always, org/repo path for those two hosts — so the
    same remote canonicalizes identically regardless of how it's spelled;
    ``repo.detect`` now routes every resolution path (override, ``WITAN_REPO``,
    git remote) through it. Rows written before that fix may still carry a
    stale, differently-cased ``repo``/``repos``/symbol-ref value that no
    longer matches what ``repo.detect`` returns for the same remote — silently
    dropping them out of every repo-scoped read (``task_ready``,
    ``memory_list``, ...). This rewrites every repo-keyed field in place,
    using ``normalise`` as the source of truth for "canonical".

    ``CodeBranch`` is the one exception: its slug embeds ``repo`` (``@key``),
    so it can't be updated in place. A canonical replacement is inserted if
    one doesn't already exist (e.g. a session may have created it via
    ``task_claim`` after the case-fold fix shipped but before this migration
    ran), its ``WorksOn``/``ForProject`` edges are merged onto that slug —
    existing-edge checks keep this dedup-safe whether the canonical branch is
    freshly inserted or pre-existing — else the "In-Flight Branch" context and
    ``task_code_branches`` silently lose the association once reads move to
    the canonical slug, and the stale row is marked ``abandoned`` rather than
    deleted (no delete mutation exists for it). Idempotency for this section
    is keyed on the stale row's own status (skip once it's ``abandoned``), not
    on whether the canonical branch exists — the latter alone would skip the
    edge-merge step on a second run against the scenario above.

    Does NOT touch the code graph (witan-code): its per-repo stores and symbol
    ids are documented as re-derivable caches, so the fix there is
    ``witan-code reindex``, not a migration — the returned ``repos_changed``
    map is which repos need it.

    Safe to re-run — every row is skipped once its key is already canonical.
    """
    now = now_iso()
    counts = {
        "tasks_updated": 0,
        "memories_updated": 0,
        "sessions_updated": 0,
        "projects_updated": 0,
        "traces_updated": 0,
        "code_branches_migrated": 0,
    }
    repos_changed: dict[str, str] = {}

    def _note(old: str | None, new: str) -> None:
        if old and old != new:
            repos_changed[old] = new

    # What the last attempt's read had left to fold: `None` when another
    # writer (or an earlier run) already folded it, so it is not counted.
    folding: dict[str, tuple[str | None, str | None] | None] = {"last": None}

    def fold_task_keys(current: dict) -> dict | None:
        # Through `_update_task`, not a write of the listed row: the listing is
        # older than any claim or edit landing while this runs, and writing it
        # back whole would revert them.
        repo = current.get("repo")
        refs = current.get("symbol_refs")
        new_repo = normalise(repo) if repo else repo
        new_refs = [_fold_symbol_ref(r) for r in refs] if refs else refs
        if new_repo == repo and new_refs == refs:
            folding["last"] = None
            return None
        folding["last"] = (repo, new_repo)
        return {"repo": new_repo, "symbol_refs": new_refs}

    for row in client.read("read.gq", "list_all_tasks_full", {}):
        repo = row.get("repo")
        refs = row.get("symbol_refs")
        new_repo = normalise(repo) if repo else repo
        new_refs = [_fold_symbol_ref(r) for r in refs] if refs else refs
        if new_repo == repo and new_refs == refs:
            continue
        folding["last"] = None
        try:
            _update_task(row["slug"], fold_task_keys)
        except WriteContention as exc:
            msg = (
                f"migrate_repo_keys stopped at task {row['slug']}: concurrent "
                f"writes refused it {_TASK_WRITE_MAX_ATTEMPTS} times. It is "
                "idempotent and safe to re-run; rows already folded are skipped. "
                f"Done so far: {counts}."
            )
            raise WriteContention(msg) from exc
        if folding["last"] is not None:
            _note(*folding["last"])
            counts["tasks_updated"] += 1

    for row in client.read("read.gq", "list_all_memories_full", {}):
        repo = row.get("repo")
        refs = row.get("symbol_refs")
        new_repo = normalise(repo) if repo else repo
        new_refs = [_fold_symbol_ref(r) for r in refs] if refs else refs
        if new_repo == repo and new_refs == refs:
            continue
        _note(repo, new_repo)
        client.change(
            "mutations.gq",
            "update_memory",
            {
                **row,
                "repo": new_repo,
                "symbol_refs": new_refs,
                "updated_at": now,
                **screen.UNSCREENED,
            },
        )
        counts["memories_updated"] += 1

    for row in client.read("read.gq", "list_all_sessions_repo", {}):
        repo = row.get("repo")
        if not repo:
            continue
        new_repo = normalise(repo)
        if new_repo == repo:
            continue
        _note(repo, new_repo)
        client.change(
            "mutations.gq",
            "update_workflow_session_repo",
            {"slug": row["slug"], "repo": new_repo},
        )
        counts["sessions_updated"] += 1

    for row in client.read("read.gq", "list_all_projects", {}):
        repos = row.get("repos") or []
        pairs = [(r, normalise(r)) for r in repos]
        folded = _merge_repos([new for _, new in pairs])
        if folded == repos:
            continue
        for old, new in pairs:
            _note(old, new)
        client.change(
            "mutations.gq",
            "update_workflow_project_repos",
            {"slug": row["slug"], "repos": folded, "updated_at": now},
        )
        counts["projects_updated"] += 1

    for row in client.read("read.gq", "list_all_traces", {}):
        repos = row.get("repos") or []
        pairs = [(r, normalise(r)) for r in repos]
        folded = _merge_repos([new for _, new in pairs])
        if folded == repos:
            continue
        for old, new in pairs:
            _note(old, new)
        client.change(
            "mutations.gq",
            "update_workflow_trace_repos",
            {"slug": row["slug"], "repos": folded},
        )
        counts["traces_updated"] += 1

    for row in client.read("read.gq", "list_all_code_branches", {}):
        repo = row["repo"]
        canonical = normalise(repo)
        # Idempotency is keyed on the STALE row's own status, not on whether
        # the canonical branch already exists — a session can legitimately
        # create the canonical branch (e.g. via task_claim) after the
        # case-fold fix shipped but before this migration runs, and that
        # branch still needs the stale row's edges merged onto it below.
        if canonical == repo or row["status"] == "abandoned":
            continue
        new_slug = _code_branch_slug(canonical, row["branch"])
        _note(repo, canonical)
        if not client.read("read.gq", "get_code_branch", {"slug": new_slug}):
            client.change(
                "mutations.gq",
                "insert_code_branch",
                {
                    "slug": new_slug,
                    "repo": canonical,
                    "branch": row["branch"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "updated_at": now,
                },
            )
        # No existence read before re-linking: WorksOn and ForProject are keyed
        # on their endpoints, so an edge the canonical branch already carries
        # upserts in place instead of gaining a parallel copy.
        for task in client.read(
            "read.gq", "code_branch_tasks", {"branch_slug": row["slug"]}
        ):
            client.change(
                "mutations.gq",
                "link_works_on",
                {"from": new_slug, "to": task["slug"]},
            )
        for project in client.read(
            "read.gq", "code_branch_projects", {"branch_slug": row["slug"]}
        ):
            client.change(
                "mutations.gq",
                "link_for_project",
                {"from": new_slug, "to": project["slug"]},
            )
        client.change(
            "mutations.gq",
            "touch_code_branch",
            {"slug": row["slug"], "status": "abandoned", "updated_at": now},
        )
        counts["code_branches_migrated"] += 1

    return {**counts, "repos_changed": repos_changed}


# ── External references migration (ADR 0014) ─────────────────────


class _Record(NamedTuple):
    node_type: Literal["Task", "WorkflowProject"]
    slug: str
    row: dict


def _external_records() -> Iterator[tuple[_Record, refs.Ref]]:
    """Each task and project with a value in ``external_uri``/``github_issue``."""
    for node_type, query, field in (
        ("Task", "task_external_fields", "external_uri"),
        ("WorkflowProject", "project_external_fields", "github_issue"),
    ):
        for row in client.read("read.gq", query, {}):
            if (value := (row.get(field) or "").strip()) != "":
                yield _Record(node_type, row["slug"], row), refs.parse_ref(value)


def _fenced_record_write(record: _Record, plan: Callable[[dict], list[_Step]]) -> None:
    """Commit the steps ``plan`` makes from a fresh read of ``record``."""
    query = "get_task" if record.node_type == "Task" else "get_workflow_project"

    def attempt() -> None:
        rows, read_commit = client.read_with_commit(
            "read.gq", query, {"slug": record.slug}
        )
        read_commit = _fence_on(read_commit, record.slug)
        if steps := plan(rows[0]):
            client.change_many(steps, surface_conflict=True, if_commit=read_commit)

    _retry_fenced(
        attempt,
        f"the migration stopped at {record.slug}: concurrent writes refused it "
        f"{_TASK_WRITE_MAX_ATTEMPTS} times. It is safe to re-run.",
    )


def _migrate_link(record: _Record, ref: refs.Ref) -> None:
    """Point ``record.tracker_ref`` at ``ref``, unless it got one meanwhile."""
    kind = "task" if record.node_type == "Task" else "project"

    def plan(current: dict) -> list[_Step]:
        if current.get("tracker_ref"):
            return []
        fields: dict = {"slug": record.slug, "tracker_ref": ref.slug}
        if kind == "task":
            fields["change_refs"] = current.get("change_refs")
        return [
            (
                "mutations.gq",
                "migrate_task_refs"
                if kind == "task"
                else f"migrate_{kind}_tracker_ref",
                fields,
            ),
            *_ref_steps(
                record.slug,
                ref,
                [],
                linked_ref=None,
                trackers=[],
                insert="migrate_external_ref",
            ),
        ]

    _fenced_record_write(record, plan)


def _migrate_change(record: _Record, ref: refs.Ref) -> None:
    def plan(current: dict) -> list[_Step]:
        have = current.get("change_refs") or []
        if ref.slug in have:
            return []
        return [
            (
                "mutations.gq",
                "migrate_task_refs",
                {
                    "slug": record.slug,
                    "tracker_ref": current.get("tracker_ref"),
                    "change_refs": [*have, ref.slug],
                },
            ),
            *_ref_steps(
                record.slug,
                None,
                [ref],
                linked_ref=None,
                trackers=[],
                insert="migrate_external_ref",
            ),
        ]

    _fenced_record_write(record, plan)


def _digest_keeping_flag(stored: dict, before: dict, after: dict) -> str | None:
    """The ``screen_digest`` that keeps a flagged task flagged once a note has
    changed its text, or ``None`` when it was not flagged.

    A verdict counts only while its digest matches, so adding the note would
    otherwise turn ``flagged`` into ``unscreened``. A clean verdict is left to
    lapse: the note is text no classifier has read.
    """
    if stored.get("screen_verdict") != "flagged":
        return None
    if stored.get("screen_digest") != screen.text_digest("Task", before):
        return None
    return screen.text_digest("Task", after)


def _set_screen_digest(slug: str, digest: str) -> _Step:
    return (
        "mutations.gq",
        "set_task_screen_digest",
        {"slug": slug, "screen_digest": digest},
    )


def _migrate_note(record: _Record, ref: refs.Ref) -> None:
    """Add the link to the record's description, where no field can hold it."""
    query = (
        "migrate_task_description"
        if record.node_type == "Task"
        else "migrate_project_description"
    )

    def plan(current: dict) -> list[_Step]:
        if refs.carried(current, ref):
            return []
        description = refs.with_note(current.get("description"), ref)
        steps: list[_Step] = [
            (
                "mutations.gq",
                query,
                {"slug": record.slug, "description": description},
            )
        ]
        if record.node_type == "Task":
            [stored] = client.read("read.gq", "task_screens", {"slugs": [record.slug]})
            after = {**current, "description": description}
            if digest := _digest_keeping_flag(stored, current, after):
                steps.append(_set_screen_digest(record.slug, digest))
        return steps

    _fenced_record_write(record, plan)


def _is_live(record: _Record) -> bool:
    """Whether a task is not closed, or a project is active."""
    if record.node_type == "Task":
        return record.row.get("status") != "closed"
    return (record.row.get("status") or "active") == "active"


def _settle(
    holders: list[str], claimants: list[_Record], keep: str | None
) -> tuple[str | None, str]:
    """``(record that gets a shared item, why)``; ``(None, "")`` when no rule
    picks one.
    """
    if keep:
        return keep, "--keep"
    if holders:
        return (holders[0], "already linked") if len(holders) == 1 else (None, "")
    for reason, matches in (
        ("the only record", claimants),
        ("the only project", [c for c in claimants if c.node_type != "Task"]),
        ("the only live record", [c for c in claimants if _is_live(c)]),
    ):
        if len(matches) == 1:
            return matches[0].slug, reason
    return None, ""


def _doubled_links() -> list[dict]:
    """Each item, web links aside, that more than one record holds."""
    holders: dict[str, list[str]] = {}
    for query in ("task_external_fields", "project_external_fields"):
        for row in client.read("read.gq", query, {}):
            ref = row.get("tracker_ref")
            if ref and not ref.startswith("web:"):
                holders.setdefault(ref, []).append(row["slug"])
    doubled = {ref: sorted(slugs) for ref, slugs in holders.items() if len(slugs) > 1}
    if not doubled:
        return []
    urls = {
        row["slug"]: row["url"]
        for row in client.read("read.gq", "external_refs", {"slugs": list(doubled)})
    }
    return [
        {"url": urls.get(ref) or refs.url_of(ref), "records": slugs}
        for ref, slugs in doubled.items()
    ]


def migrate_external_refs(
    keep: dict[str, str] | None = None, *, dry_run: bool = False
) -> dict:
    """Carry ``external_uri`` and ``github_issue`` over to the reference fields.

    A task's pull request URL goes into ``change_refs``; an issue or any other
    URL becomes ``tracker_ref``. Every reference created is ``synced: false``.
    A value that is not one URL is added to the record's description as it is,
    and no reference is made for it. The old fields are left as they are.

    Any number of records may name one web link, and each is linked to it.
    Anything else links to at most one record. Where several name one, it goes
    to the record ``keep`` (``{url: record slug}``) names, else the one already
    linked, else the only project among them, else the only task not closed or
    project active. The others get the URL added to their description. So do a
    record already linked to another item, and a project whose ``github_issue``
    is a pull request other than its ``github_pr``. An item no rule settles is
    linked to nothing and listed under ``duplicates``.

    Idempotent: a record that already carries its value (:func:`refs.carried`)
    is skipped, so a run that stopped partway is finished by the next one.

    :param dry_run: Report what would be written and write nothing.
    :returns: ``records_scanned``, ``linked``, ``changes`` and ``noted`` (lists
        of ``{"record", "url"}``), ``chosen`` (each shared item this settled:
        ``{"url", "record", "reason", "noted"}``), ``duplicates`` (``{"url",
        "records", "linked"}``), ``doubled`` (``{"url", "records"}`` for each
        item more than one record already holds, which the migration leaves
        for a person to clear) and ``dry_run``.
    :raises ValueError: when a ``keep`` entry names a web link, no such item, a
        record that does not name it, or one other than the record already
        linked to it.
    """
    doubled = _doubled_links()
    scanned = 0
    pending: list[tuple[_Record, refs.Ref]] = []
    for record, ref in _external_records():
        scanned += 1
        if not refs.carried(record.row, ref):
            pending.append((record, ref))

    changes: list[tuple[_Record, refs.Ref]] = []
    notes: list[tuple[_Record, refs.Ref]] = []
    claims: dict[str, tuple[refs.Ref, list[_Record]]] = {}
    for record, ref in pending:
        if ref.kind == "pr" and record.node_type == "Task":
            changes.append((record, ref))
        elif ref.kind in ("pr", "text") or record.row.get("tracker_ref"):
            notes.append((record, ref))
        else:
            claims.setdefault(ref.slug, (ref, []))[1].append(record)

    # Every `keep` is checked before anything is written.
    chosen: dict[str, str] = {}
    for url, slug in (keep or {}).items():
        ref = refs.parse_ref(url)
        ref_slug = ref.slug
        if ref.provider == "web":
            raise ValueError(
                f"--keep {url}={slug}: a web link is shared by every record naming it"
            )
        holders = _records_linked_to(ref_slug)
        claimants = [r.slug for r in claims.get(ref_slug, (None, []))[1]]
        if slug not in (holders or claimants):
            where = (
                f"it is already linked to {', '.join(holders)}"
                if holders
                else f"the records naming it are {', '.join(claimants) or 'none'}"
            )
            raise ValueError(f"--keep {url}={slug}: {where}")
        chosen[ref_slug] = slug

    links: list[tuple[_Record, refs.Ref]] = []
    duplicates = []
    settled = []
    for ref_slug, (ref, claimants) in claims.items():
        if ref.provider == "web":
            links.extend((record, ref) for record in claimants)
            continue
        holders = _records_linked_to(ref_slug)
        kept, reason = _settle(holders, claimants, chosen.get(ref_slug))
        if kept is None:
            names = [*holders, *(r.slug for r in claimants)]
            duplicates.append({"url": ref.url, "records": names, "linked": holders})
            continue
        losers = [r for r in claimants if r.slug != kept]
        links.extend((r, ref) for r in claimants if r.slug == kept)
        notes.extend((r, ref) for r in losers)
        if losers:
            settled.append(
                {
                    "url": ref.url,
                    "record": kept,
                    "reason": reason,
                    "noted": [r.slug for r in losers],
                }
            )

    if not dry_run:
        for write, items in (
            (_migrate_change, changes),
            (_migrate_link, links),
            (_migrate_note, notes),
        ):
            for record, ref in items:
                write(record, ref)

    def report(items: list[tuple[_Record, refs.Ref]]) -> list[dict]:
        return [{"record": r.slug, "url": ref.url} for r, ref in items]

    return {
        "records_scanned": scanned,
        "linked": report(links),
        "changes": report(changes),
        "noted": report(notes),
        "chosen": settled,
        "duplicates": duplicates,
        "doubled": doubled,
        "dry_run": dry_run,
    }


# ── Storage-format migration ────────────────────────────────────

# _is_storage_version_mismatch is imported from .graph — the same detector
# OmnigraphClient uses to turn a raw Rust panic into a friendly, actionable
# error for every read/change/apply_schema call (not just this module).


def _snapshot(binary: str, store: str) -> tuple[bool, str]:
    """Run ``<binary> snapshot`` against ``store``; returns (ok, output).

    On failure, stdout and stderr are both included — the mismatch text isn't
    guaranteed to land on stderr alone.
    """
    result = subprocess.run(
        [binary, "snapshot", *store_cli_args(store, binary=binary)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return True, result.stdout
    return False, "\n".join(s for s in (result.stdout, result.stderr) if s)


def _pre_upgrade_binary_candidates(current_binary: str) -> list[str]:
    """Binaries that might still read a store the current one refuses.

    A LIST, TRIED IN ORDER, not a single answer — because no single candidate
    is knowably the right one:

    * The installer's set-aside copies (``omnigraph-<version>``) are the best
      guesses, newest first, but only for stores in that install's lineage. A
      machine can hold stores at several formats at once: witan-code keeps one
      ``<slug>.omni`` per repository, migrated only when someone next opens
      that repo, so an untouched repo can be two releases behind.
    * A PATH hit may be an unrelated Homebrew or system install of unknown
      vintage. It cannot be preferred — but neither can it be skipped, since
      ``OmnigraphClient._find_binary`` resolves PATH *before* ``~/.local/bin``,
      so a Homebrew binary can legitimately be the current one while a stale
      set-aside copy sits unused. Returning that copy alone would abort the
      migration without ever looking at PATH.

    Ordering is preference, not correctness: the caller proves a candidate by
    opening the store with it (:func:`migrate_storage_format`), so a wrong
    guess costs one failed ``snapshot`` and moves on.

    Whatever the current binary resolves to is excluded — it is by definition
    the one that cannot read this store.
    """
    current_real = Path(current_binary).resolve()
    candidates: list[str] = []
    seen: set[Path] = {current_real}

    def offer(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if resolved in seen:
            return
        seen.add(resolved)
        candidates.append(str(path))

    for preserved in omnigraph_install.preserved_binaries():
        offer(preserved)
    for entry in os.environ.get("PATH", "").split(os.pathsep):
        if not entry:
            continue
        candidate = Path(entry) / "omnigraph"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            offer(candidate)
    return candidates


def _run_omnigraph(cmd: list[str], *, label: str, stdout=None) -> str:
    """Run an omnigraph subcommand with no retry policy. ``migrate_storage_format`` only.

    When ``stdout`` is an open file, output streams straight there (so a
    large ``export`` never sits fully buffered in memory) and ``""`` is
    returned; otherwise stdout is captured and returned as a string.

    **Bypassing ``OmnigraphClient`` here is deliberate, and it is the only place
    that is true.** The storage-format rebuild runs the *old* omnigraph binary
    against the store — a client is bound to the one binary it resolved at
    construction, so it cannot express "export this with the binary that last
    wrote it". The steps that use the new binary target a local scratch store
    that does not exist yet, which no client addresses either.

    Skipping the retry policy costs nothing here because every store involved is
    local: ``migrate_storage_format`` refuses an http(s)/s3 store outright, and
    for a local store the policy classifies a connect failure as FATAL rather
    than waiting — there is no server to come back. Every *other* call site,
    where a store may be remote and a restart is routine, goes through the
    client (see :func:`_store_client`).
    """
    result = subprocess.run(
        cmd,
        stdout=stdout if stdout is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        # Both streams: `upgrade` reports its outcome, and what to do after a
        # failed one, on stdout.
        detail = "\n".join(
            part.strip() for part in (result.stderr, result.stdout) if part
        )
        raise RuntimeError(f"omnigraph {label} failed:\n{detail}")
    return result.stdout or ""


def _acquire_store_lock(store: str):
    """Hold the same ``<store>.lock`` writers use (``OmnigraphClient``) for the
    full rebuild+swap, so a concurrent witan write can't race the migration.

    Goes through ``witan_core``'s re-entrant helper rather than its own
    ``flock``: a second ``open()`` of one lock file blocks even the thread
    already holding it, so a plain nested acquisition self-deadlocks. Nothing
    inside the rebuild takes it today (it drives the CLI directly, see
    ``_run_omnigraph``), but sharing the primitive is what keeps that true if
    something ever does.
    """
    return acquire_store_flock(store)


#: The first storage format witan wrote under the keyed-edge schema. An
#: in-place upgrade keeps the store's own schema, and an edge key can only be
#: declared when the type is created, so an older store has to be rebuilt from
#: the bundled schema however willing the binary is to convert it: 0.11's
#: ``upgrade --check`` passes on a format-6 store.
#:
#: This is the format number standing in for the schema. A format-6 store that
#: someone converted by hand with 0.11's ``omnigraph upgrade`` is at format 9
#: with unkeyed edges, and passes. An explicit ``old_binary`` forces the
#: rebuild for that case.
_KEYED_EDGE_FORMAT = 9


def _upgrade_check_passes(binary: str, store: str) -> bool:
    """Whether ``<binary> upgrade`` should convert ``store`` in place.

    ``upgrade --check`` writes nothing. omnigraph 0.13 converts a standalone
    format 8, 9 or 13 store to 14 and reports ``check_failed`` (exit 1) for
    anything older, which still has to be rebuilt by export and load.
    """
    result = subprocess.run(
        [binary, "upgrade", "--check", "--json", *store_cli_args(store, binary=binary)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        return False
    check = json.loads(result.stdout)
    return (
        check["outcome"] == "check_passed"
        and check["observed_format"] >= _KEYED_EDGE_FORMAT
    )


def _copy_aside(store_path: Path, backup_path: Path, step: str) -> str:
    """Copy the store to ``backup_path`` before ``step`` rewrites it where it
    stands, returning the sentence that says how to go back.

    :raises RuntimeError: when a copy is already there, which may be the only
        one from before an earlier attempt, or the copy fails.
    """
    if backup_path.exists():
        raise RuntimeError(
            f"Backup path {backup_path} already exists from a previous "
            f"migration attempt. If that attempt's {step} failed, it is the "
            "only copy of the store from before it: do not delete it. Rename "
            "it aside before retrying."
        )
    try:
        # Follows symlinks: a link kept as a link would leave the copy
        # sharing whatever the step is about to rewrite.
        shutil.copytree(store_path, backup_path)
    except OSError as exc:
        shutil.rmtree(backup_path, ignore_errors=True)
        raise RuntimeError(
            f"Could not copy {store_path} to {backup_path} before the "
            f"{step}, so nothing was changed: {exc}"
        ) from exc
    return (
        f"The store as it was before the {step} is at {backup_path}. Keep "
        f"it. To go back, move {store_path} aside and rename the copy to "
        f"{store_path}; a store reads its branches by that path."
    )


def _upgrade_in_place(binary: str, store: str) -> dict:
    """Convert ``store`` to ``binary``'s format with ``omnigraph upgrade``.

    The conversion rewrites the store where it stands, so the copy is taken
    first: it is the only way back if the upgrade stops part-way.
    """
    store_path = Path(store)
    backup_path = store_path.with_name(store_path.name + ".pre-migrate")
    lock_fh = _acquire_store_lock(store)
    try:
        restore = _copy_aside(store_path, backup_path, "upgrade")
        try:
            _run_omnigraph(
                [binary, "upgrade", *store_cli_args(store, binary=binary)],
                label="upgrade",
            )
        except RuntimeError as exc:
            raise RuntimeError(f"{exc}\n\n{restore}") from exc
        verify_ok, verify_out = _snapshot(binary, store)
        if not verify_ok:
            raise RuntimeError(
                f"Upgraded store failed verification:\n{verify_out.strip()}\n\n"
                f"{restore}"
            )
        # `upgrade` converts the format and leaves the indexes as they were,
        # and 0.18's analyzer refuses a full-text index an older one built.
        rebuilt = _rebuild_stale_full_text(binary, store, restore)
    finally:
        release_store_flock(store, lock_fh)

    return {
        "migrated": True,
        "method": "upgrade",
        "store": str(store_path),
        "backup": str(backup_path),
        "old_binary": None,
        "new_binary": binary,
        "edges_collapsed": 0,
        "full_text_rebuilt": rebuilt,
        "verify": verify_out.strip(),
    }


def _rebuild_stale_full_text(binary: str, store: str, restore: str) -> list[str]:
    """Rebuild the full-text indexes ``binary`` reports ``incompatible`` on
    each branch of ``store``, returning the branches it rebuilt.

    The caller holds the store lock and has taken the copy ``restore``
    describes: an older binary cannot search an index this one rebuilt.
    """
    branches = list(check_store_indexes(binary, store).full_text_rebuild)
    for branch in branches:
        try:
            rebuild_full_text(binary, store, branch)
        except RuntimeError as exc:
            raise RuntimeError(f"{exc}\n\n{restore}") from exc
    return branches


def _rebuild_full_text_in_place(binary: str, store: str) -> dict:
    """Rebuild a store's stale full-text indexes where it stands.

    For a store ``binary`` opens but cannot search: omnigraph 0.18 serves a
    format-16 to 18 store in place, but refuses every full-text index an
    older release built until ``index rebuild --kind full-text`` runs on its
    branch. The format does not move. A copy is taken first as
    ``<store>.pre-migrate``, because 0.17 cannot search an index 0.18 rebuilt.
    """
    store_path = Path(store)
    backup_path = store_path.with_name(store_path.name + ".pre-migrate")
    lock_fh = _acquire_store_lock(store)
    try:
        restore = _copy_aside(store_path, backup_path, "full-text rebuild")
        rebuilt = _rebuild_stale_full_text(binary, store, restore)
        _, verify_out = _snapshot(binary, store)
    finally:
        release_store_flock(store, lock_fh)
    return {
        "migrated": True,
        "method": "full_text_rebuild",
        "store": str(store_path),
        "backup": str(backup_path),
        "old_binary": None,
        "new_binary": binary,
        "edges_collapsed": 0,
        "full_text_rebuilt": rebuilt,
        "verify": verify_out.strip(),
    }


def _load_in_chunks(binary: str, store: str, data_file: Path) -> None:
    """Load ``data_file`` into the empty ``store`` a merge batch at a time.

    One ``load`` of the whole export stops working at 32 MiB: omnigraph 0.18
    refuses a larger JSONL source at every door, a local load included
    (``load_source_max_bytes``). So the rows go in under
    :data:`witan_core.chunking.LOAD_MAX_BYTES` and ``LOAD_MAX_ROWS``. Each batch
    is a merge, because an overwrite replaces whole tables and every batch
    would wipe the one before it; a merge into an empty store is a full load.
    """
    with open(data_file, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    batch_file = data_file.with_name(data_file.name + ".batch")
    for batch in chunking.chunk_records(rows):
        with open(batch_file, "w", encoding="utf-8") as f:
            f.writelines(json.dumps(row) + "\n" for row in batch)
        _run_omnigraph(
            [
                binary,
                "load",
                *store_cli_args(store, binary=binary),
                "--data",
                str(batch_file),
                "--mode",
                "merge",
            ],
            label="load (new binary)",
        )


def _rewrite_export_for_load(exported: Path, data_file: Path) -> int:
    """Write ``exported`` to ``data_file`` in the shape a keyed format-9 load
    accepts, returning how many duplicate edge rows were collapsed.

    Materialised rather than streamed: collapsing duplicate edges has to see
    every row of a pair before choosing one, and a local store's export fits
    in memory comfortably.
    """
    with open(exported, encoding="utf-8") as f:
        rows, collapsed = normalize_export(
            json.loads(line) for line in f if line.strip()
        )
    with open(data_file, "w", encoding="utf-8") as f:
        f.writelines(json.dumps(row) + "\n" for row in rows)
    return collapsed


def migrate_storage_format(old_binary: str | None = None) -> dict:
    """Move the configured local store onto the current omnigraph binary's
    on-disk format when that binary refuses to open it (a strict
    single-version storage bump, e.g. 0.7 → 0.8).

    When the current binary can convert the store where it stands
    (``omnigraph upgrade``, from 0.13: format 9 to 14) and the store already
    has the keyed-edge schema, that is what runs, unless ``old_binary`` is
    given. It needs no old binary and keeps commit history and branches. A copy of the
    store is taken first as ``<store>.pre-migrate``.

    When the current binary opens the store but reports a full-text index it
    cannot search (omnigraph 0.18 on anything an older release built), the
    store is copied to ``<store>.pre-migrate`` and ``index rebuild --kind
    full-text`` runs on each branch that needs it (``method`` is
    ``full_text_rebuild``). A branch it cannot open at all, one 0.17 created
    with no native ref, sends the store to the rebuild instead.

    Otherwise this replays the rebuild omnigraph's upgrade docs prescribe: ``export`` with the
    *old* binary, ``init`` + ``load --mode merge`` with the *new* one, into
    a scratch store, in batches under omnigraph 0.18's 32 MiB load limit. The
    rebuilt store is initialised from the bundled ``schema.pg``, not the old binary's ``schema show``: from format 9 every
    edge type is keyed on its endpoints, and a key can only be declared when
    a type is created, so a store rebuilt from its own old schema could never
    gain one. The export is rewritten for that schema on the way
    (:func:`witan_core.export_rows.normalize_export`), which collapses the
    duplicate edge rows an unkeyed store accumulates. Verifies the rebuilt store
    opens, then swaps it in and renames the original aside as
    ``<store>.pre-migrate`` rather than deleting it. Node/edge rows, vectors,
    and blobs survive; commit history and branches do not.

    ``method`` in the result says which ran: ``upgrade``, ``full_text_rebuild``
    or ``rebuild``.

    Returns ``{"migrated": False, "reason": ...}`` when the current binary
    already opens and searches the store fine (nothing to do). Raises
    ``RuntimeError`` for a genuinely broken store, a missing/incapable old
    binary, or any failed step of the rebuild.
    """
    store = client.graph_uri
    if store.startswith(("http://", "https://", "s3://")):
        raise RuntimeError(
            f"{store} is a remote store — rebuild it by hand with the old and "
            "new omnigraph binaries per the upgrade docs "
            "(docs/user/operations/upgrade.md); this command only handles "
            "local on-disk stores."
        )

    new_binary = client._binary
    why = "The store was written by an older, incompatible omnigraph on-disk format"
    ok, out = _snapshot(new_binary, store)
    if ok:
        check = check_store_indexes(new_binary, store)
        if check.ok:
            return {
                "migrated": False,
                "reason": "already readable by the current omnigraph binary",
            }
        # A branch with no native ref is one 0.17 created, and only the binary
        # that wrote it can export it, which is the rebuild below. Without
        # one, the indexes are all that is stale, and they rebuild in place.
        if not check.unopenable:
            return _rebuild_full_text_in_place(new_binary, store)
        why = (
            "The current omnigraph cannot open branch(es) "
            f"{', '.join(check.unopenable)}, which omnigraph 0.17 created "
            "without a native ref"
        )
    elif not _is_storage_version_mismatch(out):
        raise RuntimeError(
            f"omnigraph snapshot failed for an unrelated reason:\n{out.strip()}"
        )
    # Naming the old binary asks for the rebuild.
    elif old_binary is None and _upgrade_check_passes(new_binary, store):
        return _upgrade_in_place(new_binary, store)

    # An explicit --old-binary is taken at its word and not probed against the
    # alternatives: the caller is asserting which release wrote this store, and
    # silently falling through to a different one would hide their mistake.
    candidates = (
        [old_binary] if old_binary else _pre_upgrade_binary_candidates(new_binary)
    )
    old, old_out = None, ""
    for candidate in candidates:
        # PROVE each candidate by opening the store with it. Which binary can
        # read a given store is not decidable from names or versions — a
        # machine holds many stores at different formats (witan-code keeps one
        # per repo), so the only reliable test is the one the engine performs.
        ok, out = _snapshot(candidate, store)
        if ok:
            old = candidate
            break
        old_out = out

    if old is None:
        if not candidates:
            raise RuntimeError(
                f"{why}, and no other binary was found to export it — "
                "neither a set-aside `omnigraph-<version>` beside "
                f"{omnigraph_install.default_install_path()} nor another "
                "`omnigraph` on PATH. This happens when the store predates the "
                "upgrade that started preserving the outgoing binary. Download "
                "the release that last wrote this store from "
                "https://github.com/ModernRelay/omnigraph/releases and pass "
                "its path."
            )
        tried = ", ".join(candidates)
        raise RuntimeError(
            f"No available omnigraph binary can read this store. Tried: "
            f"{tried}. The last attempt reported:\n{old_out.strip()}\n\n"
            "If the store predates every binary still on this machine, "
            "download the release that last wrote it from "
            "https://github.com/ModernRelay/omnigraph/releases and pass its "
            "path."
        )

    store_path = Path(store)
    lock_fh = _acquire_store_lock(store)
    try:
        # Scratch dir shares the store's filesystem (not /tmp, which is often a
        # size-limited tmpfs): keeps a large export off a RAM disk and makes the
        # final swap below a same-device rename instead of a copy.
        with tempfile.TemporaryDirectory(
            dir=store_path.parent, prefix=".witan-migrate-"
        ) as tmp:
            tmp_path = Path(tmp)
            exported = tmp_path / "export.jsonl"
            data_file = tmp_path / "graph.jsonl"
            rebuilt = tmp_path / "rebuilt.omni"

            with open(exported, "w", encoding="utf-8") as f:
                _run_omnigraph(
                    [old, "export", *store_cli_args(store, binary=old)],
                    label="export (old binary)",
                    stdout=f,
                )
            edges_collapsed = _rewrite_export_for_load(exported, data_file)
            _run_omnigraph(
                [
                    new_binary,
                    "init",
                    *init_cli_args(new_binary),
                    "--schema",
                    str(_SCHEMA_FILE),
                    str(rebuilt),
                ],
                label="init (new binary)",
            )
            _load_in_chunks(new_binary, str(rebuilt), data_file)

            verify_ok, verify_out = _snapshot(new_binary, str(rebuilt))
            if not verify_ok:
                raise RuntimeError(
                    f"Rebuilt store failed verification:\n{verify_out.strip()}"
                )

            backup_path = store_path.with_name(store_path.name + ".pre-migrate")
            if backup_path.exists():
                raise RuntimeError(
                    f"Backup path {backup_path} already exists from a previous "
                    "migration attempt; remove or rename it before retrying."
                )
            store_path.rename(backup_path)
            try:
                shutil.move(str(rebuilt), str(store_path))
            except OSError:
                # Restore the original so the store path isn't left empty.
                backup_path.rename(store_path)
                raise
    finally:
        release_store_flock(store, lock_fh)

    return {
        "migrated": True,
        "method": "rebuild",
        "store": str(store_path),
        "backup": str(backup_path),
        "old_binary": old,
        "new_binary": new_binary,
        "edges_collapsed": edges_collapsed,
        "verify": verify_out.strip(),
    }


# ── Cross-store merge (docs/migration-runbook.md) ──────────────────

# `omnigraph load --mode merge` overwrites unconditionally on a slug `@key`
# collision (last-loaded-file wins) — verified empirically, see the migration
# runbook. It has no notion of "newer" data. The fields below are, per node
# type, the ones that actually change on every write — reconciliation prefers
# them, falling back down the tuple when a row predates that field or the
# type has no `updated_at` at all (WorkflowSession/WorkflowTrace/Topic).
_RECONCILE_TS_FIELDS: dict[str, tuple[str, ...]] = {
    "Memory": ("updated_at", "created_at"),
    "WorkflowProject": ("updated_at", "created_at"),
    "Task": ("updated_at", "created_at"),
    "CodeBranch": ("updated_at", "created_at"),
    "WorkflowSession": ("ended_at", "started_at"),
    "WorkflowTrace": ("created_at",),
    "Topic": ("created_at",),
    "TaskComment": ("created_at",),
    "ProjectComment": ("created_at",),
    "ExternalRef": ("updated_at", "created_at"),
}


def _reconcile_timestamp(row_type: str, data: dict) -> str | int | float | None:
    """The best available comparison timestamp for a row, or ``None`` if it has
    none of its type's candidate fields set (an in-progress WorkflowSession
    with no ``ended_at`` falls back to ``started_at``, not to nothing).

    Returned as exported, not parsed — see :func:`_parse_ts` for the two
    representations that can come back, and note that this value is also
    echoed verbatim into the merge report's ``source_ts``/``target_ts``."""
    for field in _RECONCILE_TS_FIELDS.get(row_type, ("updated_at", "created_at")):
        value = data.get(field)
        if value:
            return value
    return None


#: Kept under its old name for the many call sites below. It lives in
#: ``witan_core.export_rows`` beside the edge ranking that also compares
#: exported timestamps, so the two cannot drift apart.
_parse_ts = parse_export_ts


#: The node types carrying an ``author`` (schema.pg). Authorship repair walks
#: exactly these: a type with no such field must not acquire one, and the read
#: queries below are per-type, so the list has to be explicit rather than
#: inferred from whatever a row happens to hold.
_AUTHORED_TYPES = (
    "Memory",
    "WorkflowProject",
    "WorkflowSession",
    "WorkflowTrace",
    "Task",
    "TaskComment",
    "ProjectComment",
)


def _claim_authorship(
    nodes: dict[tuple[str, str], dict], was: str, now: str
) -> set[tuple[str, str]]:
    """Rewrite ``author`` from ``was`` to ``now``, in place. Returns the keys hit.

    Counts what this call rewrote, which is not the same as what the merge goes
    on to WRITE — a stamped row that loses reconciliation is discarded with its
    new author. ``store_merge`` intersects the result with the winners before
    reporting, so ``authorship_claimed`` describes effects rather than
    intentions; see the call there.

    The identity a local store writes (``cfg.author`` — ``WITAN_AUTHOR`` / git
    ``user.name`` / ``$USER``) and the one a deployment resolves from the JWT
    (``preferred_username``) come from different namespaces and never converge.
    So every row a user migrates keeps a name their deployed identity does not
    match, and `memory_delete`'s author check refuses them forever — the rows
    most in need of pruning being exactly the ones written before the graph was
    shared (#267).

    Matching on ``was`` rather than stamping unconditionally is what makes this
    safe to run by default. On your own store every row matches, so the repair
    is total and needs no flag anyone has to discover. On a teammate's export
    nothing matches, so merging their store through your credential cannot
    quietly reattribute their work to you — a mistake that would be invisible
    at the call site and unrecoverable afterwards, since the original name is
    not kept anywhere else.
    """
    stamped: set[tuple[str, str]] = set()
    for key, row in nodes.items():
        if row.get("type") not in _AUTHORED_TYPES:
            continue
        data = row.get("data")
        if isinstance(data, dict) and data.get("author") == was:
            data["author"] = now
            stamped.add(key)
    return stamped


def _classify_rows(
    rows: Iterable[dict], source: str
) -> tuple[
    dict[tuple[str, str], dict], dict[tuple[str, str, str], dict], list[dict], int
]:
    """Split ``omnigraph export`` records into reconcilable nodes and edges.

    An export holds two record shapes, and they do not share a discriminator:
    a node is ``{"type": <Node>, "data": {…}}`` while an edge is
    ``{"edge": <Edge>, "from": …, "to": …, "data": {…}}`` — an edge carries no
    ``"type"`` at all. Nodes are keyed ``(type, slug)`` and edges
    ``(edge, from, to)``, the identity a keyed format-9 edge has. A ``type`` row
    without a slug has nothing to reconcile on and lands in the pass-through
    list, loaded as it is.

    The rows are first rewritten for a format-9 load
    (:func:`witan_core.export_rows.normalize_export`): node ids move to the top
    level, edge ids are dropped, and duplicate edge rows for one pair collapse
    to one. Doing it here is what makes both transports get it.

    This is the single classifier for both merge transports — ``_parse_export``
    (a file, in-process) and ``store_merge`` (a batch, over the wire). They had
    diverged, and the divergence was the bug: the file path treated a missing
    ``"type"`` as corruption and raised on the first edge, so a merge sourced
    from or targeting any graph with edges failed outright. ``source`` names
    what is being classified so the surviving error still points at a file.

    The fourth element is how many rows were DISPLACED. For nodes the dict
    assignment means a later row sharing an earlier one's ``(type, slug)``
    overwrites it, so **the last such row in ``rows`` is the one kept and
    reconciled** and each earlier one is counted here — zero for a real export,
    where slug is the key, and worth knowing for a hand-assembled source. For
    edges it is every row the collapse dropped, which a graph written before
    edges were keyed really does hold. Returned rather than dropped so that such
    a source still balances against :func:`witan.merge_report.accounting`'s
    identity instead of reading as rows that went missing.
    """
    normalized, duplicates = normalize_export(rows)
    nodes: dict[tuple[str, str], dict] = {}
    edges: dict[tuple[str, str, str], dict] = {}
    passthrough: list[dict] = []
    for row in normalized:
        # A JSONL line is only *conventionally* an object: `[]`, `null`, `3`
        # and `"…"` all parse fine and would reach `.get` as an AttributeError,
        # which is the raw fault this boundary exists to convert into a
        # sentence. Checked here rather than in `_parse_export` so the wire
        # path gets it too — the MCP schema says `list[dict]`, but that is the
        # deployment's guarantee, not this function's.
        if not isinstance(row, dict):
            raise RuntimeError(f"{source}: export row is not a JSON object: {row!r}")  # noqa: TRY004 - bad export data, not a caller error
        if is_edge(row):
            edges[edge_key(row)] = row
            continue
        row_type = row.get("type")
        if not row_type:
            raise RuntimeError(
                f"{source}: export row is neither a node (no 'type') nor an "
                f"edge (no 'edge'): {row!r}"
            )
        slug = (row.get("data") or {}).get("slug")
        if slug:
            if (row_type, slug) in nodes:
                duplicates += 1
            nodes[(row_type, slug)] = row
        else:
            passthrough.append(row)
    return nodes, edges, passthrough, duplicates


def _parse_export(
    path: Path,
) -> tuple[
    dict[tuple[str, str], dict], dict[tuple[str, str, str], dict], list[dict], int
]:
    """Read an ``omnigraph export`` JSONL file into ``_classify_rows``'s split.

    An export is an external boundary (another process's output, not
    necessarily produced by this run), so a malformed line raises a clear
    ``RuntimeError`` naming the offending line rather than a raw
    ``JSONDecodeError``/``KeyError`` mid-reconciliation."""

    def _lines() -> Iterator[dict]:
        with open(path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    yield json.loads(line)
                except json.JSONDecodeError as exc:
                    raise RuntimeError(
                        f"{path}: corrupted export line, not valid JSON: {line!r}"
                    ) from exc

    return _classify_rows(_lines(), str(path))


def _source_wins(src_dt: datetime | None, dst_dt: datetime | None) -> bool:
    """Newest-record-wins: whether the source row replaces the target's."""
    return src_dt is not None and (dst_dt is None or src_dt > dst_dt)


def _reconcile_nodes(
    source_nodes: dict[tuple[str, str], dict],
    target_nodes: dict[tuple[str, str], dict],
    since: dict | None = None,
) -> tuple[list[dict], list[dict]]:
    """Newest-record-wins reconciliation: ``(decisions, rows to write)``.

    The single implementation of the merge rule, shared by the in-process path
    (``merge_store``, which exports both stores itself) and the MCP-tier path
    (``store_merge``, where the source rows arrive over the wire and the target
    is the deployed graph). They must not drift: a row's fate should not depend
    on which transport carried it.

    ``since`` is the previous merge's watermark for this pair of stores
    (``{"source_ts", "target_ts"}``, see :mod:`witan.merge_watermark`). Given
    one, a decision that resolved a node BOTH sides have written since then is
    additionally marked ``diverged``. That does not change who wins — the rule is
    still newest-record-wins — it changes whether the loser's edit disappears
    quietly. Without a watermark nothing is marked: record-level timestamps alone
    cannot tell a divergence from a target that is merely ahead, and guessing
    would put every ordinary node in the report.
    """
    since_src = _parse_ts((since or {}).get("source_ts"))
    since_dst = _parse_ts((since or {}).get("target_ts"))
    decisions: list[dict] = []
    winners: list[dict] = []
    for (row_type, slug), row in source_nodes.items():
        existing = target_nodes.get((row_type, slug))
        if existing is None:
            decisions.append({"type": row_type, "slug": slug, "decision": "added"})
            winners.append(row)
            continue
        src_ts = _reconcile_timestamp(row_type, row["data"])
        dst_ts = _reconcile_timestamp(row_type, existing["data"])
        src_dt = _parse_ts(src_ts)
        dst_dt = _parse_ts(dst_ts)
        won = _source_wins(src_dt, dst_dt)
        # A node the target holds carries its sync state (the status comment,
        # who holds the card), which no other store's copy knows.
        won = won and row_type != "ExternalRef"
        decision = {
            "type": row_type,
            "slug": slug,
            "decision": "updated" if won else "kept-target",
            "source_ts": src_ts,
            "target_ts": dst_ts,
        }
        # Each side against its OWN mark. Comparing `src_dt > since_dst` would
        # be comparing the source machine's clock to the target's, and any skew
        # between them would read as a divergence.
        if (
            since_src is not None
            and since_dst is not None
            and src_dt is not None
            and dst_dt is not None
            and src_dt > since_src
            and dst_dt > since_dst
        ):
            decision["diverged"] = True
            # Rendered here, where the parser already lives, because these are
            # the only timestamps in the merge report a human is asked to
            # COMPARE — and omnigraph >= 0.9 exports them as epoch millis, so
            # `source_ts`/`target_ts` reach the CLI as two 13-digit integers.
            # Re-parsing them there to print would mean a second `_parse_ts`.
            decision["source_at"] = src_dt.isoformat() + "Z"
            decision["target_at"] = dst_dt.isoformat() + "Z"
        decisions.append(decision)
        if won:
            winners.append(row)
    return decisions, _keep_target_links(decisions, winners, source_nodes, target_nodes)


def _keep_target_links(
    decisions: list[dict],
    winners: list[dict],
    source_nodes: dict[tuple[str, str], dict],
    target_nodes: dict[tuple[str, str], dict],
) -> list[dict]:
    """``winners``, rewritten so a merge neither moves a link nor doubles one.

    A task or project the target already links keeps that link. One whose
    incoming link another record holds arrives unlinked. Either way the
    incoming URL goes into its description and its decision gains ``unlinked``.
    Web links are shared, so holding one stops nobody.
    """
    linking = ("Task", "WorkflowProject")
    held = {
        ref
        for (row_type, _), row in target_nodes.items()
        if row_type in linking and (ref := row["data"].get("tracker_ref"))
    }
    by_key = {(d["type"], d["slug"]): d for d in decisions}
    rewritten: list[dict] = []
    for row in winners:
        row_type = row.get("type")
        if row_type not in linking:
            rewritten.append(row)
            continue
        data = dict(row["data"])
        out = {**row, "data": data}
        rewritten.append(out)
        existing = target_nodes.get((row_type, data["slug"]))
        current = existing["data"] if existing else {}
        # A source from before these fields has neither, which is no edit.
        if current.get("change_refs") and not data.get("change_refs"):
            data["change_refs"] = current["change_refs"]
        kept, incoming = current.get("tracker_ref"), data.get("tracker_ref")
        if kept:
            data["tracker_ref"] = kept
            if not incoming or incoming == kept:
                continue
        elif not incoming or incoming.startswith("web:") or incoming not in held:
            held.add(incoming)
            continue
        else:
            data["tracker_ref"] = None
        node = source_nodes.get(("ExternalRef", incoming)) or target_nodes.get(
            ("ExternalRef", incoming)
        )
        url = node["data"]["url"] if node else refs.url_of(incoming)
        by_key[row_type, data["slug"]]["unlinked"] = url
        ref = refs.parse_ref(url)
        if refs.carried(data, ref):
            continue
        before = dict(data)
        data["description"] = refs.with_note(data.get("description"), ref)
        if row_type != "Task":
            continue
        if existing is None:
            if digest := _digest_keeping_flag(before, before, data):
                data["screen_digest"] = digest
        # `merge_task` writes no screen column, so the target's verdict stays
        # and only its digest has to follow the note. Text that differs from
        # the target's loses the verdict with or without the note.
        elif screen.text_digest("Task", before) == screen.text_digest("Task", current):
            out["flag_digest"] = _digest_keeping_flag(current, current, data)
    return rewritten


def _reconcile_edges(
    source_edges: dict[tuple[str, str, str], dict],
    target_edges: dict[tuple[str, str, str], dict],
) -> tuple[list[dict], list[dict]]:
    """Reconcile edges on their keyed identity: ``(decisions, rows to write)``.

    From format 9 every witan edge type is keyed on ``(@src, @dst)``, so a
    loaded edge REPLACES the target's row for that pair, properties and all.
    Passing source edges through untouched, as merges did while edges only ever
    appended, would let an older source edge — or a 0.10 one with every
    property null — erase the target's ``role``, ``author`` and ``created_at``.

    The rule is the one duplicate edges collapse by
    (:func:`witan_core.export_rows.edge_rank`: confidence, then ``created_at``),
    with one difference: a tie keeps the TARGET, so re-running a merge loads
    nothing, the same repeatability ``_reconcile_nodes`` gives nodes.

    A decision carries ``type`` (the edge type) and ``slug``
    (``"<from> -> <to>"``) alongside ``edge``/``from``/``to``, so everything
    that renders a node decision renders this one — including a CLI released
    before edges were reconciled, reading a deployment's dry run.
    """
    decisions: list[dict] = []
    winners: list[dict] = []
    for key, row in source_edges.items():
        edge, src, dst = key
        existing = target_edges.get(key)
        if existing is None:
            outcome = "added"
        elif edge_rank(row) > edge_rank(existing):
            outcome = "updated"
        else:
            outcome = "kept-target"
        decisions.append(
            {
                "type": edge,
                "slug": f"{src} -> {dst}",
                "decision": outcome,
                "edge": edge,
                "from": src,
                "to": dst,
            }
        )
        if outcome != "kept-target":
            winners.append(row)
    return decisions, winners


def _newest(values: Iterable[str | int | float | None]) -> str | int | float | None:
    """The latest of some exported timestamps, returned as exported.

    Parsed to compare — an export may be either representation, see
    :func:`_parse_ts` — but returned raw, so a watermark round-trips through JSON
    as the same value the store reported it as."""
    best_raw: str | int | float | None = None
    best_dt: datetime | None = None
    for raw in values:
        parsed = _parse_ts(raw)
        if parsed is not None and (best_dt is None or parsed > best_dt):
            best_dt, best_raw = parsed, raw
    return best_raw


def _row_timestamps(rows: Iterable[dict]) -> Iterator[str | int | float | None]:
    """Each export node record's comparison timestamp, the same field
    reconciliation compares on."""
    for row in rows:
        yield _reconcile_timestamp(row.get("type", ""), row.get("data") or {})


def _next_watermark(
    carry: dict | None,
    source_nodes: dict[tuple[str, str], dict],
    target_nodes: dict[tuple[str, str], dict],
    winners: list[dict],
) -> dict:
    """The watermark to record once this merge's winners have landed.

    ``source_ts`` is simply the newest row in the source. ``target_ts`` has to
    account for the load as well as the export: the winners are about to be
    written into the target carrying their own (source) timestamps, so a mark
    taken from the pre-merge target alone would sit *below* rows this very merge
    put there — and on the next run every one of them would read as "the target
    changed since we last agreed".

    ★ THAT IS THE ONE PLACE THE PER-SIDE CLOCK RULE IS BENT, AND IT COSTS
    SOMETHING. Folding winner timestamps in mixes the SOURCE's clock into the
    TARGET's threshold. With a source clock running ahead, ``target_ts`` lands
    in the target's future, and a genuine target edit made inside that window
    stays below the mark — so a real divergence goes unreported (measured: a
    1h-ahead source hides a target edit made 30 minutes after the merge, where
    the same case with synchronised clocks reports correctly). The blind window
    is exactly the skew, and both ends are normally NTP-synced.
    The alternative is worse, not better: a pure ``target_ts`` reports a
    divergence on every row the merge itself loaded as soon as the source
    touches it again, which is the ordinary repeat-merge path rather than a
    skew corner. Removing the trade entirely needs per-record state — a
    fingerprint or a target-generated revision — not a different maximum.

    ``carry`` folds in the running watermark from an earlier batch of the same
    merge. That is how the batched MCP path accumulates one across calls without
    the client having to compare timestamps itself.
    """
    return {
        "source_ts": _newest(
            [*_row_timestamps(source_nodes.values()), (carry or {}).get("source_ts")]
        ),
        "target_ts": _newest(
            [
                *_row_timestamps(target_nodes.values()),
                *_row_timestamps(winners),
                (carry or {}).get("target_ts"),
            ]
        ),
    }


def _decision_counts(decisions: list[dict]) -> dict:
    return {
        "added": sum(1 for d in decisions if d["decision"] == "added"),
        "updated": sum(1 for d in decisions if d["decision"] == "updated"),
        "kept_target": sum(1 for d in decisions if d["decision"] == "kept-target"),
        # Cuts ACROSS the three above rather than partitioning with them: a
        # divergence is resolved as an update or a kept-target like any other
        # collision, and what the count adds is that somebody's edit lost.
        "diverged": sum(1 for d in decisions if d.get("diverged")),
    }


def _merge_accounting(
    nodes: dict, edges: dict, passthrough: list[dict], duplicates: int
) -> dict:
    """A merge's share of the identity :mod:`witan.merge_report` checks.

    Every source record is a node decision, an edge decision, a pass-through,
    or a collapsed duplicate. Counted from the classifier's own output rather
    than by re-reading the export, so the total and the buckets cannot disagree.
    """
    return {
        "source_rows": len(nodes) + len(edges) + len(passthrough) + duplicates,
        "passthrough": len(passthrough),
        "duplicate_slugs": duplicates,
    }


#: The fields a claim, a release or a close writes. A merge never overwrites a
#: task whose copy in the target changed any of them after the export the merge
#: reconciled against.
_CLAIM_FIELDS = ("status", "assignee", "claimed_at")

#: ``merge_task``'s parameters, every field of a Task.
_MERGE_TASK_FIELDS = (
    "slug",
    "title",
    "description",
    "type",
    "status",
    "priority",
    "repo",
    "project_slug",
    "parent_slug",
    "blocked_by",
    "assignee",
    "external_uri",
    "tracker_ref",
    "change_refs",
    "resolution",
    "author",
    "symbol_refs",
    "tags",
    "created_at",
    "updated_at",
    "closed_at",
    "claimed_at",
    "first_claimed_at",
    *task_outcome.FIELDS,
)
_TASK_DATETIME_FIELDS = (
    "created_at",
    "updated_at",
    "closed_at",
    "claimed_at",
    "first_claimed_at",
    "outcome_set_at",
)


_MERGE_PROJECT_FIELDS = (
    "slug",
    "title",
    "description",
    "repos",
    "status",
    "phase",
    "author",
    "created_at",
    "updated_at",
    "completed_at",
    "tags",
    "github_issue",
    "github_pr",
    "tracker_ref",
    "blocked_by",
    "preauthorized",
    "reserved_decisions",
    "preauthorized_set_by",
    "reserved_decisions_set_by",
    "fanout_enabled",
    "fanout_concurrency",
    "fanout_harnesses",
    "fanout_labels",
    "fanout_set_by",
    "screen_verdict",
    "screen_reason",
    "screen_version",
    "screen_digest",
)


def _split_new_refs(winners: list[dict]) -> tuple[list[dict], list[dict]]:
    """``(ExternalRef rows, the other winners)``. A merge never writes one over
    the target's, so each of these was absent from the target's export."""
    nodes = [row for row in winners if row.get("type") == "ExternalRef"]
    return nodes, [row for row in winners if row.get("type") != "ExternalRef"]


def _load_new_refs(store: OmnigraphClient, batch: list[dict]) -> dict[str, str]:
    """Insert the ``ExternalRef`` rows the target still lacks.

    A ``merge`` load would replace a node linked since the export, and with it
    the node's sync state. An ``append`` load refuses the whole batch over a
    key that exists and writes none of it, so the rows that exist are dropped
    and the rest sent again.

    Returns ``{slug: reason}`` for each row left as the target has it.
    """
    pending = {row["data"]["slug"]: row for row in batch}
    kept: dict[str, str] = {}
    while pending:
        try:
            store.load_batch(list(pending.values()), "append")
            break
        except (StoreUnavailable, WriteIndeterminate):
            # Not a refusal: rows found now could be this load's own.
            raise
        except RuntimeError:
            found = store.read("read.gq", "external_refs", {"slugs": list(pending)})
            if not found:
                raise
            for node in found:
                del pending[node["slug"]]
                kept[node["slug"]] = "created_meanwhile"
    return kept


def _settle_merged_links(
    store: OmnigraphClient,
    source_nodes: dict[tuple[str, str], dict],
    trackers: list[cfg_module.TrackerConfig],
) -> list[dict]:
    """Check the items a merge brought links to, after it has written.

    A load takes no precondition, so a link made between the merge's export and
    its load can leave two records on one item: those are returned as
    ``{"url", "records"}``. An item the target had unlinked and that a record
    now holds again gets the link fields a normal link gives it.
    """
    slugs = sorted(
        {
            ref
            for (node_type, _), row in source_nodes.items()
            if node_type in merge_bounds.FENCED_TYPES
            and (ref := row["data"].get("tracker_ref"))
            and not ref.startswith("web:")
        }
    )
    if not slugs:
        return []

    def attempt() -> list[dict]:
        nodes, read_commit = store.read_with_commit(
            "read.gq", "external_refs", {"slugs": slugs}
        )
        read_commit = _fence_on(read_commit, f"{len(slugs)} merged link(s)")
        by_slug = {node["slug"]: node for node in nodes}
        doubled: list[dict] = []
        steps: list[_Step] = []
        now = now_iso()
        for slug in slugs:
            holders = _records_linked_to(slug, store)
            node = by_slug.get(slug)
            url = node["url"] if node else refs.url_of(slug)
            if len(holders) > 1:
                doubled.append({"url": url, "records": sorted(holders)})
            # Unlinking stamps `updated_at`; a node the merge or a migration
            # created unsynced still has its creation time and stays off.
            if not holders or not node or node["synced"]:
                continue
            if _parse_ts(node["updated_at"]) == _parse_ts(node["created_at"]):
                continue
            if name := refs.tracker_for(trackers, refs.parse_ref(url)):
                params = {"slug": slug, **_link_fields(name, now)}
                steps.append(("mutations.gq", "link_external_ref", params))
        if steps:
            store.change_many(steps, surface_conflict=True, if_commit=read_commit)
        return doubled

    return _retry_fenced(
        attempt,
        "the merge wrote its rows but could not check their links: the graph "
        "changed on every attempt. Re-running the merge is safe.",
    )


def _split_task_collisions(
    winners: list[dict], target_nodes: dict[tuple[str, str], dict]
) -> tuple[list[dict], list[dict]]:
    """``(collisions, the other winners)``.

    A collision is a winning Task or WorkflowProject row the target already
    holds. Only these can overwrite a claim or a link made since the export,
    because nobody has a record the target does not have yet. Collisions are
    written by :func:`_write_task_batch`; every other winner is loaded as
    before.
    """
    collisions: list[dict] = []
    rest: list[dict] = []
    for row in winners:
        key = (row.get("type"), (row.get("data") or {}).get("slug"))
        if key[0] in merge_bounds.FENCED_TYPES and key in target_nodes:
            collisions.append(row)
        else:
            rest.append(row)
    return collisions, rest


def _task_kept_by(
    node_type: str, source: dict, exported: dict, current: dict
) -> str | None:
    """Why the target's record must be kept over ``source``, or ``None`` to write it.

    ``exported`` is the target row reconciliation compared ``source`` against;
    ``current`` is the same row as the fenced read just returned it.
    """
    # Linked since the export: the source row's links were computed without it.
    for field in ("tracker_ref", "change_refs"):
        if exported.get(field) != current.get(field):
            return "link_changed"
    for field in _CLAIM_FIELDS if node_type == "Task" else ():
        before, after = exported.get(field), current.get(field)
        if field == "claimed_at":
            # An export and a read can spell one instant differently (a 0.9 or
            # 0.10 export writes epoch millis), so they compare parsed.
            before, after = _parse_ts(before), _parse_ts(after)
        if before != after:
            return "claim_changed"
    src_dt = _parse_ts(_reconcile_timestamp(node_type, source))
    dst_dt = _parse_ts(_reconcile_timestamp(node_type, current))
    if not _source_wins(src_dt, dst_dt):
        return "target_newer"
    return None


def _merge_task_params(data: dict) -> dict:
    """``merge_task``'s parameters from an exported Task row.

    A 0.9 or 0.10 export spells a ``DateTime`` as epoch milliseconds, which a
    mutation parameter does not take, so each one is written back as ISO-8601
    at the millisecond precision the store holds.
    """
    params = {field: data.get(field) for field in _MERGE_TASK_FIELDS}
    return _iso_datetimes(params, _TASK_DATETIME_FIELDS)


def _merge_project_params(data: dict) -> dict:
    """``merge_workflow_project``'s parameters from an exported row."""
    params = {field: data.get(field) for field in _MERGE_PROJECT_FIELDS}
    return _iso_datetimes(params, ("created_at", "updated_at", "completed_at"))


def _iso_datetimes(params: dict, fields: tuple[str, ...]) -> dict:
    for field in fields:
        parsed = _parse_ts(params[field])
        params[field] = (
            parsed.isoformat(timespec="milliseconds") + "Z" if parsed else None
        )
    return params


def _task_batches(collisions: list[dict]) -> list[list[dict]]:
    """``collisions`` in batches of one fenced commit each, bounded by
    :mod:`witan.merge_bounds`."""
    return merge_bounds.split_by_task_budget(collisions)


def _write_task_batch(
    store: OmnigraphClient,
    batch: list[dict],
    target_nodes: dict[tuple[str, str], dict],
) -> dict[str, str]:
    """Write one batch of winning Task and WorkflowProject rows over the
    target's copies, fenced.

    Returns ``{slug: reason}`` for each record in it left as the target has it.

    ★ NOT A LOAD. A merge exports the target, reconciles, then writes, and on a
    served target nothing stops a ``task_claim`` landing in between: its write
    lock is a no-op there, because the other writers are on other hosts. A
    winning source row loaded after that claim puts back the source's status,
    assignee and ``claimed_at``, and a second claimer is then granted the task.
    ``omnigraph load`` takes no precondition (0.13 has no ``--if-commit`` on
    it), so collisions are written as ``merge_task`` mutations instead, fenced
    the way ``_update_task`` fences: the batch re-reads its tasks, decides
    again on that read, and states the read's commit as the write's
    precondition. A refused batch re-reads and decides again, through the same
    :func:`_retry_fenced`.

    The fresh read keeps the target's row when its claim fields moved since
    the export (``claim_changed``), whatever the timestamps say, and otherwise
    re-runs newest-record-wins against it (``target_newer`` when the target
    now wins).
    """
    return _retry_fenced(
        functools.partial(_write_task_batch_once, store, batch, target_nodes),
        f"the merge stopped at a batch of {len(batch)} record(s) the target already "
        f"holds: {_TASK_WRITE_MAX_ATTEMPTS} attempts each found the graph "
        "changed since they were read, and none of that batch was written. "
        "Re-running the merge is safe; rows that already landed are kept, not "
        "duplicated.",
    )


def _write_task_batch_once(
    store: OmnigraphClient,
    batch: list[dict],
    target_nodes: dict[tuple[str, str], dict],
) -> dict[str, str]:
    """One fenced attempt of :func:`_write_task_batch`."""
    slugs = [row["data"]["slug"] for row in batch]
    rows, read_commit = store.read_with_commit(
        "read.gq",
        "get_tasks_by_slugs",
        {"slugs": [r["data"]["slug"] for r in batch if r["type"] == "Task"]},
    )
    # Fenced on the first read, so a write before any later one refuses the batch.
    read_commit = _fence_on(read_commit, f"{len(slugs)} merged record(s)")
    current = {row["slug"]: row for row in rows}
    for row in batch:
        if row["type"] == "WorkflowProject":
            slug = row["data"]["slug"]
            [current[slug]] = store.read(
                "read.gq", "get_workflow_project", {"slug": slug}
            )
    kept: dict[str, str] = {}
    steps: list[_Step] = []
    for row in batch:
        data = row["data"]
        slug = data["slug"]
        node_type = row["type"]
        exported = target_nodes[(node_type, slug)]["data"]
        # Every slug here was in the export, and neither type is ever deleted
        # (mutations.gq has no `delete` for them), so the read has each one.
        reason = _task_kept_by(node_type, data, exported, current[slug])
        if reason is None and node_type == "WorkflowProject":
            params = _merge_project_params(data)
            steps.append(("mutations.gq", "merge_workflow_project", params))
        elif reason is None:
            steps.append(("mutations.gq", "merge_task", _merge_task_params(data)))
            if digest := row.get("flag_digest"):
                steps.append(_set_screen_digest(slug, digest))
        else:
            kept[slug] = reason
    store.change_many(steps, surface_conflict=True, if_commit=read_commit)
    return kept


class MergeBatchTooLarge(RuntimeError, Refusal):
    """A ``store_merge`` batch whose collisions need more than one fenced commit.

    Refused before anything is written, because one call may spend only one
    fenced commit inside the gateway's 120s (:mod:`witan.merge_bounds`). A
    client from before the split sends 2 MiB batches, so it reaches this
    whenever one batch carries newer copies of more than 32 tasks the
    deployment already holds, or more than 96 KiB of them.
    """

    # Built from a count and this module's constants.
    log_safe_message = True

    def __init__(self, collisions: int) -> None:
        super().__init__(
            f"store_merge refused this batch: it would overwrite {collisions} "
            "tasks the graph already holds, and one call writes at most "
            f"{merge_bounds.TASKS_PER_COMMIT} (and "
            f"{merge_bounds.TASK_BYTES_PER_COMMIT // 1024} KiB of them). Nothing "
            "was written. witan-council "
            f"{merge_bounds.SPLITTING_CLIENT_VERSION} and later split "
            "`witan migrate merge` batches to fit: upgrade with `uv tool "
            "upgrade ol-agent-kit` (or `uv tool upgrade witan-council`) and "
            "re-run the merge."
        )


def _keep_target(
    decisions: list[dict], collisions: list[dict], kept: dict[str, str]
) -> list[dict]:
    """Mark the records a guarded write kept as ``kept-target`` in ``decisions``
    (in place, naming why in ``fenced``), and return the collisions written."""
    for decision in decisions:
        guarded = (*merge_bounds.FENCED_TYPES, "ExternalRef")
        if decision["type"] in guarded and decision["slug"] in kept:
            decision["decision"] = "kept-target"
            decision["fenced"] = kept[decision["slug"]]
    return [row for row in collisions if row["data"]["slug"] not in kept]


def _store_client(
    uri: str, s3: cfg_module.S3Credentials | None = None
) -> OmnigraphClient:
    """An ``OmnigraphClient`` addressing ``uri`` — a store that need not be the
    configured one.

    A merge touches two stores, either of which may be a *remote*
    omnigraph-server, and a remote call has to run under the shared
    retry/classification policy: that Deployment is ``replicas=1`` +
    ``strategy=Recreate``, so every restart is a hard endpoint gap, and a bare
    ``subprocess.run`` turns a routine one into a dead merge with a raw connect
    refusal. Addressing each side through a client is what keeps this path
    inside the policy rather than beside it.

    The configured store's own token is reused when ``uri`` names it (the
    in-cluster maintenance case, where ``WITAN_MEMORY_TOKEN`` is the only
    credential in the pod); any *other* remote store falls back to the ambient
    ``OMNIGRAPH_BEARER_TOKEN``, which is what passing ``token=None`` leaves in
    place (see ``store_subprocess_env``).

    "Names it" is decided on the *resolved* address, not on the raw string. A
    deployment sets ``WITAN_MEMORY_URI`` to a bare server URL plus a separate
    ``WITAN_MEMORY_GRAPH``, while the runbook spells a deployed graph
    ``http://host:8080/graphs/<id>`` — two spellings of one graph, and a raw
    string compare would drop the only credential the pod has for it.

    The configured graph id fills in a bare server URL only when that URL *is*
    the configured server; another server's URI must carry its own, or the
    merge would silently address a graph nobody named. A URI that ends up with
    no graph id at all is a caller error, so it surfaces as a ``RuntimeError``
    (what every caller of this module, the CLI included, already handles)
    rather than the raw ``ValueError`` from the parser.

    ``s3`` follows the token rule exactly, and for the same reason: the ambient
    config's profile is applied only when ``uri`` names the configured store.
    Any *other* ``s3://`` store is a different bucket that may well belong to a
    different profile, so its credentials have to be passed in by whoever
    resolved that store — ``witan migrate merge --from/--to <name>`` reads them
    off the named target block. Left unpassed for a store that is not the
    configured one, it inherits whatever AWS credentials the environment
    already carries, which is what every merge did before this argument existed.
    """
    fallback = (
        client.graph_id
        if client.is_remote and uri.rstrip("/") == client.server_url
        else None
    )
    try:
        address = store_address(uri, fallback)
    except ValueError as exc:
        raise RuntimeError(f"{uri}: {exc}") from exc
    is_configured = address == store_address(client.graph_uri, client.graph_id)
    token = client.token if is_configured else None
    if s3 is None:
        s3 = cfg.s3 if is_configured else cfg_module.S3Credentials()
    return OmnigraphClient(
        uri,
        cfg.queries_dir,
        token,
        guard=_write_guard,
        graph_id=fallback,
        s3_profile=s3.profile,
        s3_region=s3.region,
    )


def _is_export_file(source: str) -> bool:
    """Whether ``source`` names an ``omnigraph export`` JSONL rather than a store.

    A ``.jsonl`` suffix is unambiguous — an omnigraph store is a Lance
    *directory*, never a file — so this needs no flag. It matters because a
    JSONL export is the only *transportable* form of a store: Lance embeds
    absolute paths, so a ``.omni`` directory cannot be copied to another
    machine or streamed into a pod, while its export can (`kubectl exec -i …
    'cat > /tmp/x.jsonl'`). Merging from an export is what makes the
    local → deployed cutover executable at all.
    """
    return source.endswith(".jsonl")


def _check_export_source(source: str) -> None:
    """Fail with a message that points at the real problem for a bad export path.

    An export is bytes, not a store, so witan does not fetch one — the two ways
    a ``.jsonl`` source goes wrong need different answers, and the generic
    "no such file" sends a remote URI in the wrong direction entirely.
    """
    if source.startswith(("http://", "https://", "s3://")):
        raise RuntimeError(
            f"{source}: a `.jsonl` source is read as an `omnigraph export` "
            "file, and witan does not fetch remote ones — it has no "
            "credentials for them and an export is bytes, not a store. "
            "Download it with whatever already has access (e.g. `aws s3 cp "
            f"{source} ./export.jsonl`) and pass the local path."
        )
    if not Path(source).is_file():
        raise RuntimeError(
            f"{source}: no such export file. A `.jsonl` source is read as an "
            "`omnigraph export`, not a store — produce one with "
            f"`omnigraph export --target <store> > {source}` (`--store` before "
            "omnigraph 0.14)."
        )


def merge_store(
    source: str,
    *,
    target: str | None = None,
    dry_run: bool = False,
    source_author: str | None = None,
    since: dict | None = None,
    source_s3: cfg_module.S3Credentials | None = None,
    target_s3: cfg_module.S3Credentials | None = None,
) -> dict:
    """Merge another store's data into this store, newest-record-wins on slug
    collisions.

    Implements the runbook's export → reconcile → ``load --mode merge`` path
    (docs/migration-runbook.md): for every node that exists in both stores
    (matched on ``(type, slug)``), keeps whichever has the newer comparison
    timestamp (``_RECONCILE_TS_FIELDS``) instead of relying on
    ``omnigraph load --mode merge``'s raw last-loaded-wins overwrite, which
    ignores content entirely. Rows only in ``source`` are always added; rows
    only in the target are left untouched. Edges are reconciled the same way on
    their keyed identity ``(edge, from, to)`` (see ``_reconcile_edges``).

    Repeatable by construction: re-running against the same source and an
    already-merged target loads nothing new (every source row loses
    reconciliation to its own already-applied, equal-or-newer copy) — safe to
    run on a schedule or after every session rather than as a one-shot.

    Parameters
    ----------
    source:
        What to merge from: a store URI (local path, ``s3://``, ``file://``, or
        an ``http(s)://`` omnigraph-server), or the path to an
        ``omnigraph export`` JSONL — anything ending ``.jsonl`` is read as an
        export and not re-exported, and must be a readable *local* file (witan
        fetches no remote exports). The export form is the one that crosses
        machines: a Lance ``.omni`` directory embeds absolute paths and cannot
        be copied, so handing a store to another host (or into a cluster pod)
        means handing over its export.
    target:
        Store URI to merge into. Defaults to the configured store. Created
        (schema-applied, empty) automatically if it's a local path that
        doesn't exist yet — same as ``witan serve``/``witan <cmd>`` on a
        fresh machine; no-op for a remote ``s3://``/``http(s)://`` target,
        which is assumed to already exist. An ``http(s)://`` target names a
        deployed omnigraph-server and carries its graph id either from the
        configured ``WITAN_MEMORY_GRAPH`` (when it names the configured
        server) or inline as ``http://host:8080/graphs/<id>``; a remote target
        with neither is rejected. Unlike ``source``, a ``.jsonl`` target is
        refused rather than treated as a store — merging appends to a graph,
        and an export is a snapshot of one.
    dry_run:
        Compute and return the reconciliation decisions without loading
        anything.
    source_author:
        Accepted and ignored on this path, so the CLI can pass it uniformly to
        whichever provider ``_merge_destination`` returns. It exists for the
        deployed path (``RemoteServerProxy.merge_store`` →
        ``store_merge(claim_from_author=…)``), where the identity the rows
        carry and the identity the writer has come from different namespaces.
        Merging between two local stores has no such split: both ends write
        ``cfg.author``, so there is nothing to reconcile.
    since:
        The previous merge's watermark for this pair of stores
        (``{"source_ts", "target_ts"}``), from :mod:`witan.merge_watermark`.
        Supplied, every collision both sides have written since then is marked
        ``diverged`` — the losing edit is still discarded, but no longer
        silently. Omitted, nothing is marked; see ``_reconcile_nodes``.
    source_s3, target_s3:
        The AWS profile/region each END is addressed with, when it is an
        ``s3://`` store belonging to a named target rather than the configured
        one. Per-end because the two stores can be different buckets under
        different profiles — the case ambient configuration cannot express. See
        :func:`_store_client` for what each falls back to when omitted.

    Returns counts (``added``/``updated``/``kept_target``/``diverged``) and the
    full per-``(type, slug)`` decision list, plus (when not a dry run)
    ``rows_loaded`` and the raw ``load`` output. ``watermark`` is the mark to
    record for the next merge — the caller persists it, since only the caller
    knows which two stores these were.

    Also returns ``source_rows``/``passthrough``/``duplicate_slugs``, which let
    :func:`witan.merge_report.accounting` answer "did all of it arrive?"
    without a second export of either store. A load that fails part-way leaves
    the batches before it applied; how far it got is attached to the raised
    exception by :func:`witan.merge_report.attach_partial` rather than lost.
    """
    # `_acquire_store_lock`/`_ensure_graph` build filesystem `Path`s directly
    # from the URI and don't strip a URI scheme — same convention as the rest
    # of witan (`OmnigraphClient`, `_ensure_graph`), where a local store is
    # always a plain path and only http(s)/s3 count as "remote". `omnigraph`
    # itself accepts an explicit `file://` for `--store`, so callers may
    # reasonably pass one; strip it before it reaches any local Path logic.
    source = source.removeprefix("file://")
    target = target or client.graph_uri
    target = target.removeprefix("file://")
    from_export = _is_export_file(source)
    if from_export:
        _check_export_source(source)
    if _is_export_file(target):
        # `.jsonl` means "export" on the source side, and the asymmetry is a
        # trap: a missing local target is auto-created, so `--target x.jsonl`
        # would `omnigraph init` a Lance store *directory* named `x.jsonl` and
        # report a successful merge into a store nobody will ever read.
        raise RuntimeError(
            f"{target}: a target must be a store, not an `omnigraph export` "
            "file — merging appends to a graph, and an export is a snapshot of "
            "one. Pass the store to merge into (a local path, `s3://`, or "
            "`http(s)://<host>/graphs/<id>`)."
        )

    _ensure_graph(target)
    target_client = _store_client(target, target_s3)

    # Held across export → reconcile → load, so no other writer can land
    # between the target export and the load and make the decisions stale. The
    # load inside re-enters this lock rather than blocking on it.
    #
    # An `s3://` target is held too, since agent-kit#364 gave that tier an
    # in-process mutex. So a merge into an s3 target blocks this process's other
    # writes to that graph for the whole reconcile, which can be minutes. That
    # is the same bargain a local target has always made, and it is the point:
    # a writer landing mid-reconcile is what makes the decisions stale. A served
    # target still takes no lock, because its other writers are on other hosts,
    # which is why Task collisions are written fenced (`_write_task_batch`).
    with (
        target_client.hold_write_lock(),
        tempfile.TemporaryDirectory(prefix="witan-merge-") as tmp,
    ):
        tmp_path = Path(tmp)
        target_file = tmp_path / "target.jsonl"

        if from_export:
            source_file = Path(source)
        else:
            source_file = tmp_path / "source.jsonl"
            _store_client(source, source_s3).export_to(
                source_file, label="export (source)"
            )
        target_client.export_to(target_file, label="export (target)")

        source_nodes, source_edges, source_passthrough, source_dupes = _parse_export(
            source_file
        )
        target_nodes, target_edges, _, _ = _parse_export(target_file)

        decisions, winners = _reconcile_nodes(source_nodes, target_nodes, since)
        edge_decisions, edge_winners = _reconcile_edges(source_edges, target_edges)
        watermark = _next_watermark(None, source_nodes, target_nodes, winners)
        decisions += edge_decisions
        counts = _decision_counts(decisions)
        accounting = _merge_accounting(
            source_nodes, source_edges, source_passthrough, source_dupes
        )

        if dry_run:
            return {
                "dry_run": True,
                "target": target,
                "decisions": decisions,
                "watermark": watermark,
                **accounting,
                **counts,
            }

        collisions, loadable = _split_task_collisions(winners, target_nodes)
        to_load = loadable + edge_winners + source_passthrough
        if not to_load and not collisions:
            return {
                "merged": True,
                "target": target,
                "decisions": decisions,
                "rows_loaded": 0,
                "doubled": _settle_merged_links(
                    target_client, source_nodes, tracker_cfg
                ),
                "watermark": watermark,
                **accounting,
                **counts,
            }

        # CHUNKED, even though the target may be local. Until omnigraph
        # 0.9 the only ceiling on a load was the served request body, so a
        # local merge could safely go in one call — which is why this used
        # a bare `load_batch`. 0.9 added a per-table row cap enforced by
        # the engine itself, on local stores too, so a merge with more
        # than `LOAD_MAX_ROWS` winning rows of one type is now refused
        # here exactly as it would be over HTTP.
        #
        # `chunk_records` also emits every node before any edge, which
        # matters more here than the row bound does: an edge winner whose
        # endpoint lost reconciliation resolves against the copy already in
        # the target.
        #
        # ATOMICITY IS TRADED AWAY. Batches commit independently, so a
        # failure part-way leaves the earlier ones applied. That is
        # recoverable by re-running rather than by cleanup: reconciliation
        # makes a re-sent row lose to its own already-applied copy, which
        # is the same "repeatable by construction" property this function's
        # docstring already promises.
        #
        # Task collisions go after the load, as fenced mutation batches
        # (`_write_task_batch`), and count as batches of the merge.
        outputs = []
        loaded = 0
        applied = 0
        kept: dict[str, str] = {}
        # Nodes first, so a merge that stops part-way leaves no record naming
        # a missing one.
        new_refs, to_load = _split_new_refs(to_load)
        ref_batches = list(chunking.chunk_records(new_refs))
        batches = list(chunking.chunk_records(to_load))
        task_batches = _task_batches(collisions)
        try:
            for batch in ref_batches:
                batch_kept = _load_new_refs(target_client, batch)
                kept |= batch_kept
                loaded += len(batch) - len(batch_kept)
                applied += 1
            for batch in batches:
                outputs.append(target_client.load_batch(batch, "merge"))
                loaded += len(batch)
                applied += 1
            for batch in task_batches:
                batch_kept = _write_task_batch(target_client, batch, target_nodes)
                kept |= batch_kept
                loaded += len(batch) - len(batch_kept)
                applied += 1
        except BaseException as exc:
            # The batches before this one ARE applied — the comment
            # above says so — and that is precisely what a caller
            # cannot see from an exception. Attaching how far the merge
            # got is what lets the CLI report an incomplete merge as
            # incomplete instead of only as failed.
            _keep_target(decisions, collisions, kept)
            merge_report.attach_partial(
                exc,
                {
                    "target": target,
                    "batches": len(ref_batches) + len(batches) + len(task_batches),
                    "batches_applied": applied,
                    # See the remote path's copy: an interrupt is the
                    # one failure here with no message of its own.
                    "interrupted": isinstance(exc, KeyboardInterrupt),
                    "rows_loaded": loaded,
                    **accounting,
                    **_decision_counts(decisions),
                },
            )
            raise
        load_out = "\n".join(out.strip() for out in outputs if out.strip())
        doubled = _settle_merged_links(target_client, source_nodes, tracker_cfg)

    written = _keep_target(decisions, collisions, kept)
    return {
        "merged": True,
        "target": target,
        "decisions": decisions,
        "rows_loaded": loaded,
        "batches": applied,
        "batches_applied": applied,
        "output": load_out.strip(),
        "doubled": doubled,
        "watermark": _next_watermark(
            None, source_nodes, target_nodes, loadable + written
        ),
        **accounting,
        **_decision_counts(decisions),
    }


@contextmanager
def _data_tier_outage_reads_as_retryable():
    """Turn an exhausted-retry data-tier outage into advice the caller can use.

    ``store_merge``'s caller is a person migrating their own graph through the
    MCP tier. The data tier is ClusterIP-only: they cannot see it, cannot know
    it is restarting, and omnigraph's own error hands them a Rust backtrace
    naming an internal hostname they have no access to.

    The two things they can act on are that the outage is transient and that
    re-running is safe — batches reconcile against the target as it stands, so
    a re-sent row loses to its own already-applied copy. That is also why a
    part-way failure needs no cleanup, only a re-run.

    The original stays on ``__cause__`` for whoever reads the server logs.
    """
    try:
        yield
    except StoreUnavailable as exc:
        raise RuntimeError(
            "The witan deployment's data tier is temporarily unavailable (it "
            "did not come back within the restart window). Re-run the same "
            "`witan migrate merge` command once it is back — the merge is "
            "idempotent, so any batch that already landed is kept, not "
            "duplicated."
        ) from exc


@_tool(DESTRUCTIVE_IDEMPOTENT)
def store_merge(
    rows: list[dict],
    dry_run: bool = False,
    claim_from_author: str | None = None,
    since: dict | None = None,
    watermark: dict | None = None,
) -> dict:
    """Merge a batch of exported rows into this deployment's graph, as you.

    The MCP-tier half of ``witan migrate merge`` (ADR-0007 D5). A client
    exports its own store, splits the rows into batches, and calls this once
    per batch; the server reconciles each batch against its own graph and
    writes the winners. That keeps the whole cutover inside the per-actor
    identity and Cedar model — the write is authorized as the calling user,
    not as ``svc-witan-admin``, which is the difference between this and the
    in-cluster path (ADR-0005 b).

    Every store operation here goes through the module-level ``client``, which
    re-resolves to *this request's* actor on each access. There is no service
    account behind it: an actor with no provisioned omnigraph token is refused
    rather than served under one, and a row type the caller's Cedar grant does
    not cover fails at the data tier.

    ``rows`` are ``omnigraph export`` records — ``{"type": Node, "data": {…}}``
    for a node, ``{"edge": Edge, "from": …, "to": …}`` for an edge — the shape
    ``merge_store``'s own export parsing produces. Nodes are reconciled
    newest-record-wins per ``(type, slug)`` against what this graph already
    holds, by the *same* ``_reconcile_nodes`` the in-process path uses. Edges
    are reconciled on ``(edge, from, to)`` by the same ``_reconcile_edges``.

    A winning Task or WorkflowProject row this graph already holds is not
    loaded. It is written by a mutation fenced on a fresh read of that record
    (``_write_task_batch``), so a claim, release, close or link that lands after
    the export keeps the target's row (its decision becomes ``kept-target`` with a ``fenced`` reason) rather
    than being overwritten by the source. That write is a second commit after
    the load; see the batching note below.

    Parameters
    ----------
    rows:
        One batch of ``omnigraph export`` records — ``{"type": Node, "data":
        {…}}`` for a node, ``{"edge": Edge, "from": …, "to": …}`` for an edge.
    dry_run:
        Reconcile and return the per-row ``decisions`` **without writing
        anything**. Run the whole migration this way first: it is the only way
        to see which side wins each ``(type, slug)`` before the graph changes.
    claim_from_author:
        The identity the *source* store wrote, when that store is your own.
        Rows authored by exactly this name are restamped to the calling actor
        before they are written; every other row keeps its author untouched.
        Pass your local ``cfg.author`` here — the server cannot derive it,
        having neither the caller's config nor their git checkout.

        Without it, a migrated row keeps a name that no deployed identity can
        ever match, and ``memory_delete`` refuses its own author forever
        (#267). With it, the rows you migrate end up owned by the same identity
        that owns everything you write afterwards. See ``_claim_authorship``
        for why this matches rather than stamping unconditionally.
    since:
        The watermark recorded by the caller's *previous* merge into this graph
        (``{"source_ts", "target_ts"}``). Supplied, a collision both sides have
        written since then is marked ``diverged`` in the decisions — the merge
        rule is unchanged, the losing edit is simply no longer discarded in
        silence. Same value on every batch of one merge.
    watermark:
        The running watermark returned by the *previous batch of this same
        merge*, folded into this batch's. The source is split across batches, so
        no single batch sees its newest row; carrying the running value is what
        lets the client end up with a mark covering the whole merge without
        having to compare exported timestamps itself. ``None`` on the first
        batch.

    **Batching is the caller's job, and the caller must send every node before
    any edge** (``witan_core.chunking.chunk_records`` does both), **with no more
    Task rows than one fenced commit takes**
    (``witan.merge_bounds.split_by_task_budget``). A batch whose collisions
    would need more than one fenced commit is refused with
    ``MergeBatchTooLarge`` before anything is written, so one call stays
    inside the gateway's request budget. A dry run is refused the same way,
    so it predicts the real run.

    One call is up to three commits: the ``ExternalRef`` rows the graph lacks,
    the load, then the fenced write of the records it already holds. A call
    that fails part-way (the fenced write ran out of attempts with
    ``WriteContention``, say) leaves the earlier commits applied and returns no
    result. Batches commit independently too. Both are safe to recover
    from by re-running, since reconciliation makes a re-sent row lose to its
    own already-applied copy. It is not, however, atomic, and a caller needing
    all-or-nothing has to arrange that itself.

    Returns this batch's per-row ``decisions`` plus ``added``/``updated``/
    ``kept_target``/``diverged`` counts, ``rows_loaded``, and the running
    ``watermark`` to hand to the next batch. With ``dry_run`` the decisions are
    computed and nothing is written. A real merge also returns ``doubled``, the
    issues this batch names that more than one record now holds.

    Also returns this batch's ``source_rows`` (records received),
    ``passthrough`` (typed rows with no slug — loaded as they are, never
    reconciled) and ``duplicate_slugs`` (records displaced by a LATER record
    sharing their ``(type, slug)``, plus duplicate edge rows collapsed per
    ``(edge, from, to)``; see ``_classify_rows``). Summing them across
    the batches of one merge is what lets a client confirm every source row was
    accounted for — the caller cannot export the deployed graph to check by
    hand, which is the whole reason these are reported. See
    :mod:`witan.merge_report` for the identity they satisfy.
    """
    if not rows:
        return {
            "decisions": [],
            "rows_loaded": 0,
            "dry_run": dry_run,
            "watermark": watermark or {"source_ts": None, "target_ts": None},
            "source_rows": 0,
            "passthrough": 0,
            "duplicate_slugs": 0,
            **_decision_counts([]),
        }

    source_nodes, source_edges, source_passthrough, source_dupes = _classify_rows(
        rows, "merge batch"
    )
    # This batch's share of the accounting identity — see
    # `witan.merge_report`. Summed across batches by the client, which is the
    # only side that knows how many batches one merge became.
    accounting = _merge_accounting(
        source_nodes, source_edges, source_passthrough, source_dupes
    )

    # Before reconciliation, not after: reconciliation compares timestamps, so
    # the restamp cannot change who wins, and applying it here means the winner
    # rows carry the new author without a second pass over them.
    #
    # A source row that LOSES reconciliation keeps the target's copy, author
    # and all — so this does not repair rows from an earlier migration, which
    # is what `witan migrate claim-authorship` is for.
    stamped_keys = (
        _claim_authorship(source_nodes, claim_from_author, _current_author())
        if claim_from_author
        else set()
    )

    with tempfile.TemporaryDirectory(prefix="witan-store-merge-") as tmp:
        target_file = Path(tmp) / "target.jsonl"
        with _data_tier_outage_reads_as_retryable():
            client.export_to(target_file, label="export (deployed graph)")
        target_nodes, target_edges, _, _ = _parse_export(target_file)

    decisions, winners = _reconcile_nodes(source_nodes, target_nodes, since)
    edge_decisions, edge_winners = _reconcile_edges(source_edges, target_edges)
    next_watermark = _next_watermark(watermark, source_nodes, target_nodes, winners)
    decisions += edge_decisions
    counts = _decision_counts(decisions)

    # Intersected with the WINNERS, not reported straight off the rewrite. A
    # stamped row that loses reconciliation is discarded with its new author,
    # so the rewrite count would report `authorship_claimed > 0` for a batch
    # that left every stored author exactly as it found it.
    def claimed(written: list[dict]) -> int:
        return sum(
            1
            for row in written
            if (row.get("type"), (row.get("data") or {}).get("slug")) in stamped_keys
        )

    # Checked before the dry-run return, so a dry run predicts the refusal the
    # real run would get. Reporting it as a key in the dry-run result instead
    # would reach nobody: the only callers that can hit it are clients older
    # than the split, and their proxy drops keys it does not know.
    collisions, loadable = _split_task_collisions(winners, target_nodes)
    # Only tasks count toward the refusal: a client that splits its batches by
    # Task rows alone must not be refused for the projects it also carries.
    tasks = [row for row in collisions if row["type"] == "Task"]
    if len(_task_batches(tasks)) > 1:
        raise MergeBatchTooLarge(len(tasks))
    task_batches = _task_batches(collisions)

    if dry_run:
        return {
            "dry_run": True,
            "decisions": decisions,
            "rows_loaded": 0,
            "authorship_claimed": claimed(winners),
            "watermark": next_watermark,
            **accounting,
            **counts,
        }

    to_load = loadable + edge_winners + source_passthrough
    new_refs, records = _split_new_refs(to_load)
    kept: dict[str, str] = {}
    with _data_tier_outage_reads_as_retryable():
        kept |= _load_new_refs(client, new_refs)
        if records:
            client.load_batch(records, "merge")
        for batch in task_batches:
            kept |= _write_task_batch(client, batch, target_nodes)
        doubled = _settle_merged_links(client, source_nodes, tracker_cfg)
    written = loadable + _keep_target(decisions, collisions, kept)
    return {
        "dry_run": False,
        "decisions": decisions,
        "rows_loaded": len(to_load) + len(collisions) - len(kept),
        "doubled": doubled,
        "authorship_claimed": claimed(written),
        "watermark": _next_watermark(watermark, source_nodes, target_nodes, written),
        **accounting,
        **_decision_counts(decisions),
    }


#: ``(node type, read query, write mutation, whether the row has updated_at)``
#: for authorship repair. Ordered as reported.
_AUTHORSHIP_SOURCES = (
    ("Memory", "list_all_memory_authors", "set_memory_author", True),
    (
        "WorkflowProject",
        "list_all_project_authors",
        "set_workflow_project_author",
        True,
    ),
    (
        "WorkflowSession",
        "list_all_session_authors",
        "set_workflow_session_author",
        False,
    ),
    ("WorkflowTrace", "list_all_trace_authors", "set_workflow_trace_author", False),
    ("Task", "list_all_task_authors", "set_task_author", True),
    (
        "TaskComment",
        "list_all_task_comment_authors",
        "set_task_comment_author",
        False,
    ),
    (
        "ProjectComment",
        "list_all_project_comment_authors",
        "set_project_comment_author",
        False,
    ),
)


@_tool(DESTRUCTIVE_IDEMPOTENT)
def claim_authorship(was: str, apply: bool = False) -> dict:
    """Take ownership of rows a migration left under a local identity.

    The repair half of #267. ``store_merge``'s ``claim_from_author`` fixes rows
    as they arrive, but does nothing for a store already merged — a re-sent row
    loses reconciliation to its own applied copy, so re-running the migration
    cannot rescue it. This rewrites in place instead.

    ``was`` is the identity the rows currently carry: your local ``cfg.author``
    (``WITAN_AUTHOR`` / git ``user.name`` / ``$USER``) at the time you merged,
    which is what ``witan whoami`` contrasts against your deployed identity.
    Every matching row across every authored node type is restamped to the
    calling actor.

    Dry by default — pass ``apply=True`` to write. Idempotent: a second run
    finds nothing, because the rows now carry the new identity.

    **This does not widen the trust boundary, and it is worth being explicit
    about why, because it looks like it should.** Nothing here verifies that
    ``was`` was ever *you*, so this will hand you rows written by a colleague
    if you name them. That capability already exists: ``store_merge`` accepts
    whatever ``author`` a row carries, which is exactly what makes the
    hand-edited-JSONL workaround in #267 work. This makes the existing
    capability usable without hand-editing a JSONL against a live shared graph;
    it does not create one. Constraining it means constraining ``store_merge``
    too, which is the ADR-0004 D5 revisit ("if attribution ever needs to be
    authoritative rather than descriptive"), not a change to make here alone.

    Parameters
    ----------
    was:
        The author string the rows currently carry.
    apply:
        Write the change. Without it, only report what would change.

    Returns per-type counts, the identity rows would move to, and the slugs.
    """
    now = _current_author()
    if was == now:
        return {
            "applied": False,
            "was": was,
            "now": now,
            "claimed": 0,
            "by_type": {},
            "reason": "rows already carry this identity; nothing to claim",
        }

    stamped = now_iso()
    by_type: dict[str, list[str]] = {}
    total = 0

    # This sweeps the WHOLE store, so writing per row leaves behind exactly the
    # fragmented store `_backfill_topics` batches to avoid — one Lance version
    # per matching slug, against a data tier where a deployed commit runs
    # seconds. A migrated store is hundreds of rows, which is the difference
    # between one flush and an afternoon. Bounded chunks rather than one batch:
    # the composed query is inline argv, so an unbounded body eventually
    # exceeds the payload limit.
    steps: list[tuple[str, str, dict]] = []

    def flush() -> None:
        if steps:
            client.change_many(list(steps))
            steps.clear()

    for node_type, read_query, write_query, has_updated_at in _AUTHORSHIP_SOURCES:
        slugs = [
            row["slug"]
            for row in client.read("read.gq", read_query, {})
            if row.get("author") == was
        ]
        if not slugs:
            continue
        by_type[node_type] = slugs
        total += len(slugs)
        if not apply:
            continue
        for slug in slugs:
            params = {"slug": slug, "author": now}
            if has_updated_at:
                params["updated_at"] = stamped
            steps.append(("mutations.gq", write_query, params))
            if len(steps) >= _MIGRATE_BATCH_SIZE:
                flush()
    flush()

    return {
        "applied": apply,
        "was": was,
        "now": now,
        "claimed": total,
        "by_type": {k: len(v) for k, v in by_type.items()},
        "slugs": by_type,
    }


# ── Composite re-rank (spec §7) ───────────────────────────────────


# `memory_search`'s documented result size. Applied by the caller *after*
# supersession pruning, never to the candidate set below: capping candidates
# first would let 20 superseded content hits discard every title hit and then
# prune to nothing, with a perfectly good title match sitting behind the cut.
_SEARCH_LIMIT = 20


#: The column read.gq projects ``bm25(...)`` into. A literal rather than an
#: f-string in eight queries, but named here because it is the coupling
#: between the query file and the two functions below.
_SCORE_COLUMN = "score"

#: Where :func:`_with_relevance` stashes each row's relevance. Private, and
#: stripped before a row reaches a caller (:func:`_without_scoring_keys`), so
#: the tool output shape is unchanged by the engine returning a score.
_RELEVANCE_KEY = "_relevance"

#: The band of ``[0, 1]`` each search run's relevance is scaled into. Content
#: hits occupy the upper half and title-only hits the lower, so a title-only
#: hit never outranks a content hit on the relevance term.
#:
#: Never OUTRANKS rather than always ranks below: the bands touch. A title
#: run's best row lands on exactly 0.5, and so does a content row whose score
#: the engine omitted (see :func:`_with_relevance`), so those two tie. Every
#: content row the engine actually scored is strictly above.
#:
#: ★ THIS IS A POLICY CONSTANT, AND IT IS REPLACING ONE THAT WAS IMPLICIT.
#: Before 0.11 both runs were concatenated (``_search_rows``) and relevance was
#: the row's position in that concatenation, which put title-only hits at the
#: bottom BY CONSTRUCTION — a policy nobody had to choose, because there was
#: no other way to spell it. Normalising each run against its own best would
#: silently drop it: the top title-only hit would score 1.0, the same as the
#: top content hit. For the row that sat LAST in the old concatenation that is
#: the whole ``w_bm25`` term (1.0 by default), more than the recency term can
#: ever contribute (0.3); an earlier title row moves by less. Measured on
#: 0.11.0, a memory matching only in its title tied the memory that actually
#: discusses the subject.
_CONTENT_BAND = (0.5, 1.0)
_TITLE_BAND = (0.0, 0.5)


def _with_relevance(rows: list[dict], band: tuple[float, float]) -> list[dict]:
    """Stamp each row of ONE BM25 run with its score, scaled into ``band``.

    Within the run, relevance is the row's score over the run's best, so the
    spacing between hits is the engine's rather than their rank positions'.
    Measured on 0.11.0, a run scoring 0.675/0.382/0.231 becomes 1.0/0.566/0.343
    where rank position said 1.0/0.5/0.0.

    ★ SCALED PER RUN BECAUSE THE TWO RUNS' SCORES ARE NOT COMPARABLE. Measured
    on the same corpus: a memory whose title matched and whose content said
    nothing relevant scored 0.902 on ``title``, above the 0.675 of the best
    ``content`` match, because a short field inflates under BM25 length
    normalisation. Neither the raw scores nor two independent 0-to-1
    normalisations can be compared across runs; the bands are what makes the
    comparison a stated policy instead of an accident.

    ★ OVER THE MAX, NOT MIN-MAX SCALED. Min-max pins the worst row of every run
    at the bottom of its band whatever it scored, which is the rank-position
    defect in better arithmetic.

    ★ TWO THINGS THE BANDS COST, NEITHER OF WHICH IS A BUG BUT BOTH OF WHICH
    SURPRISE:

    * A band is half as wide as the old proxy's range, so the relevance term
      now spans ``0.5 * w_bm25`` where rank position spanned ``1.0 * w_bm25``.
      Recency, corroboration and confidence therefore weigh twice as heavily
      against BM25 spacing as they did. Anyone who tuned ``WITAN_RANK_W_BM25``
      against the old range wants to double it to hold station.
    * A query matching only titles caps every hit at 0.5, where a lone
      title-only hit used to score 1.0. The title band does not widen just
      because the content run came back empty — making relevance depend on
      whether a *different* query matched would be the worse surprise.

    A row whose score the engine omitted (restored as ``None`` by
    ``witan_core``'s column refill) lands at the band's floor. That ranks it
    last within its run, which is the right direction for a row we know
    nothing about, and for a content row it means a tie with the best
    title-only hit rather than a win.

    ★ AN OMITTED SCORE IS NOT A ZERO SCORE, and conflating them inverted this.
    Coercing ``None`` to 0.0 before taking the maximum meant a run where EVERY
    score was omitted had a maximum of 0, took the all-zero branch below, and
    handed every unscored row the band's CEILING — the opposite of what the
    paragraph above promises, so an unscored content hit outranked the best
    title hit instead of tying it. The two are now separated before the
    maximum is taken: absent means "nothing known", which is the floor, and
    zero means "known to be uninformative", which is the degenerate case.

    A pruned top hit (``memory_search`` drops superseded rows after this runs)
    leaves the survivors scaled against a maximum no longer among them. So does
    a both-fields match dropped by the union's dedupe, which still sets the
    title run's maximum. Both are deliberate: the maximum is "the best this
    query found", not "the best still on the list".

    A non-positive maximum cannot arise for rows ``search()`` matched; if it
    did, every row is equally uninformative and they all take the band's top.
    """
    lo, hi = band
    if not rows:
        return rows
    scores = [r[_SCORE_COLUMN] for r in rows]
    present = [float(s) for s in scores if s is not None]
    top = max(present) if present else 0.0
    for row, score in zip(rows, scores, strict=True):
        if score is None:
            row[_RELEVANCE_KEY] = lo
        elif top <= 0:
            row[_RELEVANCE_KEY] = hi
        else:
            row[_RELEVANCE_KEY] = lo + (hi - lo) * (float(score) / top)
    return rows


def _without_scoring_keys(row: dict) -> dict:
    """A result row with the engine's score and our relevance removed."""
    return {k: v for k, v in row.items() if k not in (_SCORE_COLUMN, _RELEVANCE_KEY)}


# Content characters a `recall` or `memory_search` result carries before its
# memories are cut to excerpts. Twenty memories average about 3,400 characters
# each, and results of 65,787 and 68,767 characters both came back from Claude
# Code as a file pointer rather than as content. Where the limit sits below that
# is unmeasured, so this leaves a wide margin for the excerpts, each memory's
# other fields and JSON escaping.
_RESULT_CONTENT_BUDGET_CHARS = 24_000
# What a memory past the budget still shows, so it can be judged worth reading.
_RESULT_EXCERPT_CHARS = 280


def _fit_contents(rows: list[dict]) -> list[dict]:
    """Cut ranked memory ``rows`` to fit one tool response, best-ranked first.

    Rows are kept whole while the budget lasts. A row that does not fit keeps
    what is left of the budget or an excerpt, whichever is longer, and gains
    ``content_truncated`` and ``content_chars`` saying so; ``memory_get`` returns
    the full text. No row is dropped: the budget bounds content, not results.

    :param rows: Memory rows, best-ranked first.
    :returns: The same rows in the same order, cut where needed.
    :rtype: list[dict]
    """
    remaining = _RESULT_CONTENT_BUDGET_CHARS
    fitted: list[dict] = []
    for row in rows:
        content = row["content"]
        keep = max(remaining, _RESULT_EXCERPT_CHARS)
        if len(content) <= keep:
            fitted.append(row)
        else:
            fitted.append(
                {
                    **row,
                    "content": content[:keep],
                    "content_truncated": True,
                    "content_chars": len(content),
                }
            )
        remaining = max(0, remaining - len(content))
    return fitted


_EMPTY_REPO_REFUSAL = (
    'repo="" names no repo. Omit repo to use the current repo (or, on an '
    "update, to leave it unchanged), or pass a canonical repo URI (e.g. "
    "https://github.com/mitodl/ol-django). To span every repo, omit repo and "
    "pass all_repos=true instead."
)


def _refuse_empty_repo(repo: str | None) -> None:
    """Refuse a ``repo`` that names no repo.

    :param repo: A caller's ``repo`` argument.
    :raises ValueError: When ``repo`` is empty or whitespace.
    """
    if repo is not None and not repo.strip():
        raise ValueError(_EMPTY_REPO_REFUSAL)


def _check_scope(repo: str | None, all_repos: bool = False) -> None:
    """Refuse a ``repo``/``all_repos`` pair that names no scope or two.

    Split from :func:`_scope` so a tool with branches that ignore the repo
    can refuse a bad pair up front without paying for repo detection.

    :param repo: The caller's ``repo`` argument.
    :param all_repos: The caller's ``all_repos`` argument.
    :raises ValueError: On an empty ``repo``, or ``repo`` with ``all_repos``.
    """
    _refuse_empty_repo(repo)
    if all_repos and repo is not None:
        msg = f"Pass repo or all_repos=true, not both (got repo={repo!r})."
        raise ValueError(msg)


def _scope(repo: str | None, all_repos: bool = False) -> str | None:
    """Resolve a repo-taking tool's ``repo`` and ``all_repos`` to one repo.

    An empty ``repo`` used to mean "every repo". The most common malformed
    witan call in agent transcripts was no value at all for it
    (``"repo": }``), which the client rejects before sending, so "every repo"
    is now the ``all_repos`` flag and an empty ``repo`` is refused rather than
    read as either meaning.

    :param repo: The caller's ``repo`` argument.
    :param all_repos: The caller's ``all_repos`` argument.
    :returns: The canonical repo the call is scoped to, or ``None`` when it
        spans every repo or no repo is detected.
    :rtype: str | None
    :raises ValueError: On an empty ``repo``, or ``repo`` with ``all_repos``.
    """
    _check_scope(repo, all_repos)
    return None if all_repos else repo_module.detect(override=repo)


def _search_rows(query: str, repo: str | None, kind: str | None) -> list[dict]:
    """BM25 candidate rows in score-desc order (the seed step for §3.5 / §8).

    ``repo`` is already resolved (see :func:`_scope`); ``None`` searches every
    repo.

    Two BM25 runs — one over ``content``, one over ``title`` — unioned here
    rather than in the query, because the engine won't ``or`` two ``search``
    predicates in one match. Content hits come first and title-only hits are
    appended: the two runs' scores are not on a comparable scale, so there is
    no honest way to interleave them by score.

    ★ THE ENGINE LEARNING TO PROJECT THE SCORE DID NOT CHANGE THAT, which is
    the thing to know before trying to simplify this. omnigraph 0.11 returns
    ``bm25(…) as score``, so each run's rows carry a real relevance within that
    run, but nothing makes a title score comparable to a content score — see
    the measurement in :func:`_with_relevance`. The cross-run ordering is
    therefore still ours to state, and ``_CONTENT_BAND`` / ``_TITLE_BAND``
    state it: content in the upper half, title-only in the lower.

    Position is now the *seeding* order and the re-rank's tie-break, not a
    relevance signal — the bands carry that. Relevance is still one weighted
    term in ``_score`` alongside recency, corroboration and confidence, so a
    well-corroborated title-only hit can finish above a marginal content hit,
    exactly as it could before.

    Returns up to 2× each query's ``limit 20``. Callers cap; see
    ``_SEARCH_LIMIT``.
    """
    params = {
        "query": query,
        "repo": repo,
        "kind": kind or None,
    }
    rows = _with_relevance(
        list(client.read("read.gq", "search_memories", params)), _CONTENT_BAND
    )
    seen = {r["slug"] for r in rows}
    title_rows = _with_relevance(
        list(client.read("read.gq", "search_memories_title", params)), _TITLE_BAND
    )
    rows.extend(r for r in title_rows if r["slug"] not in seen)
    return rows


# Memories handed over unasked when a task starts. Short because each costs the
# agent context it did not ask to spend.
_SURFACED_MEMORY_LIMIT = 3

#: Where :func:`_title_matches` keeps a row's raw ``title`` BM25 score beside
#: the ``content`` one already in :data:`_SCORE_COLUMN`, for the surfaced log line.
_TITLE_SCORE_KEY = "_title_score"


def _title_matches(text: str) -> list[dict]:
    """Memories ``text`` matches closely enough to show unasked, best first.

    A task title used as a plain BM25 query mostly returns noise: every run is
    an OR over ordinary words, so any long memory scores on some of them, and
    the composite re-rank then prefers whatever is most linked. On four real
    task titles against production, `memory_search`'s top results were almost all
    unrelated, and one memory about writing GitHub issues came up for two of the
    tasks.

    Two things separate the real hits, measured on 12 task titles against a
    sample of 378 production memories. A memory must appear in BOTH runs, because
    a title is its author's summary, so a title match says the memory is about
    those words rather than mentioning them. And it must clear a RAW score floor
    (:class:`~witan.config.RankConfig`): relevance from :func:`_with_relevance` is
    relative to the run's best, so it cannot say that the best was weak. That
    left 9 memories across 5 of the titles, 6 of them useful on reading, and
    nothing for the other 7. Nothing is the right answer for a task the team has
    learned nothing about, and it is why the composite score plays no part here.
    A weak match costs more than its characters: a block that is usually
    irrelevant gets read as boilerplate
    (`les-an-inject-context-block-loses-to-whatever-bash-c-b54ccd`).

    Every repo is searched, not the task's. What was learned about a service is
    filed under whichever repo the work happened in: scoping the same sample to
    the task's repo took the tasks with a match from 5 of 12 down to 2, losing
    the real hits on Granian, ToolHive and the omnigraph pin.

    :param text: The text to match, e.g. a task's title.
    :returns: Rows as ``search_memories`` returns them, best content score first,
        each also carrying its raw title score under :data:`_TITLE_SCORE_KEY`.
    :rtype: list[dict]
    """
    params = {"query": text, "repo": None, "kind": None}
    title_scores = {
        row["slug"]: row[_SCORE_COLUMN]
        for row in client.read("read.gq", "search_memories_title", params)
    }
    return [
        {**row, _TITLE_SCORE_KEY: title_scores[row["slug"]]}
        for row in client.read("read.gq", "search_memories", params)
        if row["slug"] in title_scores
        and (row[_SCORE_COLUMN] or 0.0) >= rank_cfg.surface_min_content_score
        and (title_scores[row["slug"]] or 0.0) >= rank_cfg.surface_min_title_score
    ]


def _task_memories(task: dict) -> tuple[list[dict], dict[str, tuple]]:
    """Memories for whoever starts ``task``, as excerpts, the most certain first.

    Memories someone tied to the task come first, whether by ``Addresses`` or a
    shared ``symbol_refs`` entry; then the ones its title matches
    (:func:`_title_matches`).

    :param task: The task row.
    :returns: Up to :data:`_SURFACED_MEMORY_LIMIT` of ``slug``, ``kind``,
        ``title``, ``author`` and ``excerpt``; and, by slug, the raw
        ``(content, title)`` BM25 scores of every memory the title matched. A
        linked memory the title did not match has no entry.
    :rtype: tuple[list[dict], dict[str, tuple]]
    """
    linked = [
        row["slug"]
        for row in client.read(
            "read.gq", "addressed_memories", {"task_slug": task["slug"]}
        )
    ]
    linked += _memories_citing_symbols(task.get("symbol_refs") or [])
    linked = list(dict.fromkeys(linked))
    by_slug = {
        row["slug"]: row for row in _read_by_slugs("get_memories_by_slugs", linked)
    }
    rows = {slug: by_slug[slug] for slug in linked if slug in by_slug}
    scores = {}
    for row in _title_matches(task["title"]):
        rows.setdefault(row["slug"], row)
        # The engine can omit a score, which the floors read as 0.0; null in
        # the log is reserved for a linked memory the title did not match.
        scores[row["slug"]] = (
            row[_SCORE_COLUMN] or 0.0,
            row[_TITLE_SCORE_KEY] or 0.0,
        )
    return _surfaced_records(list(rows.values()), _SURFACED_MEMORY_LIMIT), scores


def _surfaced_records(rows: list[dict], limit: int) -> list[dict]:
    """The first ``limit`` of ``rows`` still current, as an agent is shown them.

    :param rows: Memory rows, best first.
    :param limit: How many to keep, counted after dropping superseded ones.
    :returns: ``slug``, ``kind``, ``title``, ``author``, ``excerpt`` and
        ``screening`` of each.
    :rtype: list[dict]
    """
    if not rows:
        return []
    superseded = {
        row["slug"] for row in client.read("read.gq", "all_superseded_slugs", {})
    }
    current = [row for row in rows if row["slug"] not in superseded]
    return [
        {
            "slug": row["slug"],
            "kind": row["kind"],
            "title": row["title"],
            "author": row["author"],
            "excerpt": row["content"][:_RESULT_EXCERPT_CHARS],
            "screening": row["screening"],
        }
        for row in screen.attach(client, "Memory", current[:limit])
    ]


_MCP_SESSION_HEADER = "mcp-session-id"


def _request_client_instance() -> str:
    """The calling client process's id, or ``""`` when none is known.

    Over HTTP, the ``X-Witan-Client-Instance`` header witan-core's remote proxy
    sends (``witan_core.client_instance``), else the ``Mcp-Session-Id`` a
    handshake-era MCP client sends, which is stable for its MCP session. A
    client on MCP 2026-07-28 that is not the proxy has neither, since that era
    has no transport session. With no HTTP request (local stdio, or the CLI's
    in-process server) the server runs inside the client, so it is this
    process's own id.
    """
    headers = get_http_headers(include={_MCP_SESSION_HEADER})
    if not headers:
        return _process_client_instance()
    return headers.get(CLIENT_INSTANCE_HEADER) or headers.get(_MCP_SESSION_HEADER) or ""


def _log_client_instance() -> str | None:
    """The calling client process as the memory log lines name it, or ``None``.

    Digested like :func:`_log_session`, and for a further reason: an
    ``Mcp-Session-Id`` names a live MCP session, which a log has no need to.
    """
    return _session_suffix(_request_client_instance()) or None


def _log_session(session_id: str | None) -> str | None:
    """The calling session as the memory log lines name it, or ``None``.

    The same 8-hex digest a session-qualified claim holder carries after its
    ``#`` (``readiness.session_suffix``), so a surfaced line, a read line and a
    task's ``assignee`` all join on one value, and the raw id stays out of the
    logs.

    A caller that names no session gets its client instance's digest
    (:func:`_log_client_instance`) instead. Agents pass ``session_id`` on
    ``task_claim`` because the claim prompt tells them to, and almost never on
    ``memory_get`` or ``recall``: from 2026-11-12 to 2026-11-23, 430 of 435
    read lines had a null session, so reads could be joined to the claim that
    surfaced them only on actor and slug. The client instance is what the two
    lines then share, in ``client_instance`` on both.
    """
    return (
        _session_suffix(session_state.claim_session_id(session_id))
        or _log_client_instance()
    )


#: One client process calling one memory read surface this often within
#: :data:`_BULK_READ_WINDOW_SECONDS` is a script sweeping the graph, not an
#: agent opening what it was shown. Counted per client instance as well as per
#: actor, so one person's parallel agents do not add up to a sweep. On 2026-11-17 a sweep made 1,075
#: ``memory_get`` calls over 1,068 slugs in about three minutes, and the
#: measurement of surfaced reads had to drop it by hand. The organic
#: ``memory_get`` reads in the same 11 days numbered 25.
_BULK_READ_CALLS = 20
#: The same, counted per actor across all their clients, for a sweep that does
#: not keep one client id (a new process or MCP session per call). Well above
#: what one person's parallel agents read together.
_BULK_READ_CALLS_PER_ACTOR = 100
_BULK_READ_WINDOW_SECONDS = 60.0
# Process memory by design: a lost window after a rollout leaves at most the
# first `_BULK_READ_CALLS` calls of a sweep untagged, the same as its start.
# Bounded two ways: each window keeps no more timestamps than its threshold
# needs, and a key idle for a whole window is dropped, because a sweep that
# changes client id per call would otherwise leave one key behind per call.
_recent_reads: dict[tuple, deque[float]] = {}
_recent_reads_swept = 0.0
_recent_reads_lock = threading.Lock()


def _bulk_read(surface: str) -> bool:
    """Count one ``surface`` call by the current client; whether it is a bulk read.

    True from the :data:`_BULK_READ_CALLS`-th call by one client within the
    window on, or the :data:`_BULK_READ_CALLS_PER_ACTOR`-th by one actor, so the
    first calls of a sweep are untagged; they sit seconds before the tagged ones.
    """
    global _recent_reads_swept
    now = time.monotonic()
    expired = now - _BULK_READ_WINDOW_SECONDS
    actor = _current_author()
    windows = (
        ((actor, _log_client_instance(), surface), _BULK_READ_CALLS),
        ((actor, surface), _BULK_READ_CALLS_PER_ACTOR),
    )
    with _recent_reads_lock:
        if _recent_reads_swept <= expired:
            for key in [
                k for k, calls in _recent_reads.items() if calls[-1] <= expired
            ]:
                del _recent_reads[key]
            _recent_reads_swept = now
        full = False
        for key, threshold in windows:
            calls = _recent_reads.setdefault(key, deque(maxlen=threshold))
            calls.append(now)
            while calls[0] <= expired:
                calls.popleft()
            full = full or len(calls) >= threshold
    return full


def _log_memory_read(
    surface: str, slugs: list[str], session_id: str | None, task: str | None = None
) -> None:
    """Log the memories a read returned, in the ``witan.memory.surfaced`` shape.

    The read side of the join that says whether a surfaced memory got read:
    ``session``, ``client_instance`` (or the ``actor_id`` every tool call's
    lines carry) and a slug tie this line to the ``witan.memory.surfaced`` line
    that preceded it. ``bulk`` marks a call from a sweep (:func:`_bulk_read`),
    which a measurement of what agents read should leave out. Slugs only, never
    content or the query text.
    """
    logger.info(
        "witan.memory.read",
        surface=surface,
        task=task,
        session=_log_session(session_id),
        client_instance=_log_client_instance(),
        bulk=_bulk_read(surface),
        count=len(slugs),
        slugs=slugs,
    )


def _log_surfaced(
    surface: str,
    memories: list[dict],
    scores: dict[str, tuple],
    session_id: str | None,
    **fields,
) -> None:
    """Log one ``witan.memory.surfaced`` line for ``memories``.

    ``content_scores`` and ``title_scores`` run parallel to ``slugs``: the raw
    BM25 scores the floors in :func:`_title_matches` were applied to, ``None``
    for a linked memory the title did not match. Without them a reader of the
    production lines can judge a surfaced memory off-topic but not what floor
    would have dropped it.
    """
    slugs = [m["slug"] for m in memories]
    logger.info(
        "witan.memory.surfaced",
        surface=surface,
        **fields,
        session=_log_session(session_id),
        client_instance=_log_client_instance(),
        count=len(memories),
        slugs=slugs,
        content_scores=[scores[s][0] if s in scores else None for s in slugs],
        title_scores=[scores[s][1] if s in scores else None for s in slugs],
    )


def _surfaced_for_claim(task: dict, session_id: str | None) -> list[dict]:
    """``_task_memories`` for a claim, which has already committed by now.

    A failed lookup returns nothing rather than raising: an error here would tell
    the caller that a claim it won had failed.

    Logs every first claim, including the ones with nothing to show and the ones
    whose lookup failed, because the share of claims that carried a memory is the
    number that says whether this works, and it needs the denominator.
    """
    try:
        memories, scores = _task_memories(task)
    except Exception:
        logger.warning("witan.memory.surface_failed", task=task["slug"], exc_info=True)
        memories, scores = [], {}
    _log_surfaced("task_claim", memories, scores, session_id, task=task["slug"])
    return memories


def _ref_file(symbol_id: str) -> str:
    """The code-graph file id (``repo#path``) a ``repo#path::Name`` id sits in."""
    return symbol_id.partition("::")[0]


def _task_overlaps(task: dict) -> list[dict]:
    """In-flight tasks whose ``symbol_refs`` share a symbol or a file with ``task``.

    In flight means ``in_progress`` with a live lease, by the same test
    ``task_ready`` uses, so a claim abandoned past its lease is not reported.
    Tasks sharing a symbol come first, then those sharing only a file, each
    group most recently claimed first.

    :param task: The task being claimed, as ``get_task`` returns it.
    :returns: One row per overlapping task, with ``slug``, ``title``,
        ``assignee``, ``claimed_at`` and the shared ``symbols`` and ``files``.
    :rtype: list[dict]
    """
    refs = set(task.get("symbol_refs") or [])
    if not refs:
        return []
    files = {_ref_file(ref) for ref in refs}
    overlaps = []
    for row in client.read("read.gq", "in_progress_tasks_with_refs", {}):
        if row["slug"] == task["slug"] or readiness.status_pickable(row):
            continue
        theirs = set(row.get("symbol_refs") or [])
        shared_files = files & {_ref_file(ref) for ref in theirs}
        if not shared_files:
            continue
        overlaps.append(
            {
                "slug": row["slug"],
                "title": row["title"],
                "assignee": row.get("assignee"),
                "claimed_at": row.get("claimed_at"),
                "symbols": sorted(refs & theirs),
                "files": sorted(shared_files),
            }
        )
    overlaps.sort(key=lambda o: o["claimed_at"] or "", reverse=True)
    overlaps.sort(key=lambda o: not o["symbols"])
    return overlaps


def _overlaps_for_claim(task: dict, session_id: str | None) -> list[dict]:
    """``_task_overlaps`` for a claim, which has already committed by now.

    Advisory only. Two tasks in the same file often merge cleanly, so this
    never refuses, and a failed lookup returns nothing rather than raising, for
    the reason ``_surfaced_for_claim`` gives. Logs every first claim, empty
    ones included, so the share of claims that found an overlap is countable.
    """
    try:
        overlaps = _task_overlaps(task)
    except Exception:
        logger.warning("witan.claim.overlap_failed", task=task["slug"], exc_info=True)
        overlaps = []
    logger.info(
        "witan.claim.overlaps",
        task=task["slug"],
        session=_log_session(session_id),
        count=len(overlaps),
        slugs=[o["slug"] for o in overlaps],
        shared_symbols=sum(bool(o["symbols"]) for o in overlaps),
    )
    return overlaps


# The edge index is a handful of global queries; cache it briefly so a burst of
# searches doesn't re-scan the graph each time. Keyed by store URI (test stores
# differ) and dropped on any local edge write, so it's never stale within a
# process; the TTL bounds staleness from other processes writing the shared store.
_EDGE_INDEX_TTL_SECONDS = 5.0
_edge_index_cache: dict | None = None
_edge_index_cache_key: tuple[str, float] | None = None


def _invalidate_edge_index() -> None:
    """Drop the cached edge index after a local edge write."""
    global _edge_index_cache, _edge_index_cache_key
    _edge_index_cache = None
    _edge_index_cache_key = None


def _edge_index() -> dict:
    """Tally support degrees and conflict/supersession sets across the graph.

    Runs a handful of global single-column edge queries and counts in Python:
    cheaper than per-candidate traversals and independent of result-set size.
    Bounded by edge count for corroboration and by memory count for the two
    sets. Cached (see above).
    """
    global _edge_index_cache, _edge_index_cache_key
    now = time.monotonic()
    if (
        _edge_index_cache is not None
        and _edge_index_cache_key is not None
        and _edge_index_cache_key[0] == client.graph_uri
        and now - _edge_index_cache_key[1] < _EDGE_INDEX_TTL_SECONDS
    ):
        return _edge_index_cache

    def slugs(query: str) -> list[str]:
        return [r["slug"] for r in client.read("read.gq", query, {})]

    # Corroboration counts supporting edges touching a memory: RelatedTo, AppliesTo,
    # Refines (all directions), plus provenance (Informed, SessionProduced).
    # Contradicts is NOT support — it drives the penalty instead.
    corroboration: Counter = Counter()
    for query in (
        "rel_edges_from",
        "rel_edges_to",
        "applies_edges_from",
        "applies_edges_to",
        "refines_edges_from",
        "refines_edges_to",
        "informed_edges_to",
        "produced_edges_to",
    ):
        corroboration.update(slugs(query))
    contradicted = set(slugs("contradicted_slugs"))
    superseded = set(slugs("all_superseded_slugs"))
    result = {
        "corroboration": corroboration,
        "contradicted": contradicted,
        "superseded": superseded,
    }
    _edge_index_cache = result
    _edge_index_cache_key = (client.graph_uri, now)
    return result


def _age_days(ts: str | None, now: datetime) -> float:
    """Whole/fractional days between an ISO timestamp and ``now`` (≥ 0)."""
    if not ts:
        return 0.0
    try:
        dt = parse_timestamp(ts)
    except (ValueError, TypeError):
        return 0.0
    return max(0.0, (now - dt).total_seconds() / 86400.0)


def _score(
    *,
    norm_bm25: float,
    age_days: float,
    corroboration: int,
    confidence: float | None,
    is_superseded: bool,
    is_contradicted: bool,
    rank_cfg: "cfg_module.RankConfig",
) -> float:
    """The composite memory score (spec §7.2). Pure — no I/O."""
    recency = (
        math.exp(-age_days / rank_cfg.half_life_days)
        if rank_cfg.half_life_days > 0
        else 0.0
    )
    conf = rank_cfg.default_confidence if confidence is None else confidence
    return (
        rank_cfg.w_bm25 * norm_bm25
        + rank_cfg.w_recency * recency
        + rank_cfg.w_corrob * math.log1p(corroboration)
        + rank_cfg.w_conf * conf
        - rank_cfg.penalty_superseded * is_superseded
        - rank_cfg.penalty_contradicted * is_contradicted
    )


def _rerank(
    rows: list[dict],
    *,
    now: datetime,
    rank_cfg: "cfg_module.RankConfig",
    edge_index: dict,
) -> list[dict]:
    """Re-order a BM25 candidate set by the composite score (spec §7.2).

    Relevance comes from :func:`_with_relevance`. Stable on ties via the
    original index.

    ★ IT USED TO BE RANK POSITION — ``(n - 1 - i) / (n - 1)`` — because the
    engine could not project the score before 0.11. Position says how hits
    ORDER, never how far apart they are, and it is a function of the row count
    alone: any three rows scored 1.0/0.5/0.0, so twenty near-identical weak
    matches spread across the full range while a set with one excellent match
    compressed into it. That fiction was then weighed against real recency and
    corroboration numbers.

    The scoring keys are stripped on the way out, so a caller's rows are
    unchanged.
    """
    corroboration = edge_index["corroboration"]
    contradicted = edge_index["contradicted"]
    superseded = edge_index["superseded"]
    scored = []
    for i, r in enumerate(rows):
        score = _score(
            norm_bm25=r[_RELEVANCE_KEY],
            age_days=_age_days(r.get("updated_at") or r.get("created_at"), now),
            corroboration=corroboration.get(r["slug"], 0),
            confidence=r.get("confidence"),
            is_superseded=r["slug"] in superseded,
            is_contradicted=r["slug"] in contradicted,
            rank_cfg=rank_cfg,
        )
        scored.append((score, i, r))
    scored.sort(key=lambda t: (-t[0], t[1]))
    return [_without_scoring_keys(r) for _, _, r in scored]


# ── Tools ─────────────────────────────────────────────────────────


@_tool(READ)
def memory_search(
    query: str,
    repo: str | None = None,
    kind: MemoryKind | None = None,
    include_superseded: bool = False,
    all_repos: bool = False,
) -> list[dict]:
    """
    Plain BM25 text search over memories (no graph expansion — for that use
    ``recall``).

    Returns the top-20 memories ranked by BM25 relevance. Superseded memories are
    hidden unless ``include_superseded=True``. Past a total content budget a
    memory's ``content`` is cut, marked by ``content_truncated`` and
    ``content_chars``; ``memory_get`` returns the full text.

    Parameters
    ----------
    query:
        Free-text query, matched against ``content`` and ``title``.
    repo:
        Repo scoping; see instructions.
    kind:
        Filter to one memory kind.
    include_superseded:
        Also return superseded memories.
    all_repos:
        Search every repo; see instructions.
    """
    # Relevance seeds content matches ahead of title-only ones: BM25 scores the
    # two fields on scales that cannot be compared, so the order is a policy.
    # The composite score (recency, corroboration, confidence) then decides the
    # final order, so a well-corroborated title hit can still finish higher.
    rows = _search_rows(query, _scope(repo, all_repos), kind)

    if not rows:  # nothing to prune or re-rank — skip the edge-index scan
        return rows

    edge_index = _edge_index()
    if not include_superseded:
        rows = [r for r in rows if r["slug"] not in edge_index["superseded"]]
    # Cap here, after pruning — see _SEARCH_LIMIT.
    return _fit_contents(
        _rerank(
            rows,
            now=datetime.now(UTC),
            rank_cfg=rank_cfg,
            edge_index=edge_index,
        )[:_SEARCH_LIMIT]
    )


# The literal `limit` on the capped `list_*memories*` queries in read.gq, which
# a language-filtered listing is sliced to so both paths mean the same thing
# by a full page.
_MEMORY_LIST_CAP = 100


@_tool(READ)
def memory_list(
    kind: MemoryKind | None = None,
    repo: str | None = None,
    language: str | None = None,
    include_superseded: bool = False,
    all_repos: bool = False,
) -> list[dict]:
    """
    List memories (no search), optionally filtered by kind, repo, and/or language.

    Browse stored memories without a search query — e.g. all ``lesson`` or
    ``pattern`` memories. Ordered most-recent first. To load context prefer
    ``recall``; use this for a plain kind-scoped listing (e.g.
    ``memory_list(kind="project_fact")`` at session start, or
    ``memory_list(kind="pattern", language="python")`` before writing code).

    Returns at most the 100 most recent matches, after every filter, so fewer
    than 100 rows is the whole listing. The slim unscoped listing has no cap.
    A ``language``-filtered or slim listing filters the 10,000 most recent
    memories.

    Parameters
    ----------
    kind:
        Filter to one memory kind. Omit for all kinds.
    repo:
        Repo scoping; see instructions (including the slim unscoped listing).
    language:
        Filter by language (e.g. ``python``), case-insensitive. Not applied to
        the slim listing.
    include_superseded:
        Also return superseded memories.
    all_repos:
        List every repo's memories, with full content.
    """
    detected = _scope(repo, all_repos)
    slim = not detected and not all_repos
    # Every read below prunes superseded rows in the query, before its cap, so
    # a full page means the cap was hit rather than that pruning ate into it.
    name = "list_memories" if include_superseded else "list_current_memories"
    if slim or language:
        # Filters the capped reads cannot apply before their `limit 100`, so
        # read every memory and filter here: a filter after the cap would
        # shorten the list without anything saying more matches exist.
        rows = client.read("read.gq", f"{name}_unbounded", {"kind": kind or None})
        if slim:
            # Unscoped memories (repo=null) only; memory_get any slug for more.
            return [_slim_memory(r) for r in rows if not r.get("repo")]
        return [
            r
            for r in rows
            if (not detected or r.get("repo") == detected)
            and (r.get("language") or "").lower() == language.lower()
        ][:_MEMORY_LIST_CAP]

    # No repo detected here means the explicit `all_repos` opt-in, which
    # returns full content.
    return client.read(
        "read.gq", name, {"repo": detected or None, "kind": kind or None}
    )


def _update_memory(slug: str, changes: dict) -> dict | None:
    """Read a memory, merge ``changes`` over its mutable fields, write it back.

    ``update_memory`` replaces every field it is given, so a partial update MUST
    merge onto the current row — passing only the changed fields would blank the
    omitted ones. Same read-merge-write shape as :func:`_update_task` and as the
    ``migrate_repo_keys`` rewrite. Returns the updated node or ``None``.
    """
    rows = client.read("read.gq", "get_memory", {"slug": slug})
    if not rows:
        return None
    current = rows[0]
    merged = {
        "slug": slug,
        "title": changes.get("title", current.get("title")),
        "content": changes.get("content", current.get("content")),
        "repo": changes.get("repo", current.get("repo")),
        "language": changes.get("language", current.get("language")),
        "category": changes.get("category", current.get("category")),
        "severity": changes.get("severity", current.get("severity")),
        "tags": changes.get("tags", current.get("tags")),
        "symbol_refs": changes.get("symbol_refs", current.get("symbol_refs")),
        "confidence": changes.get("confidence", current.get("confidence")),
        "updated_at": now_iso(),
        **screen.UNSCREENED,
        # For the screener, as in `_update_task_once`.
        "author": current.get("author"),
    }
    client.change("mutations.gq", "update_memory", merged)
    rows = client.read("read.gq", "get_memory", {"slug": slug})
    return rows[0] if rows else None


def _store_memory(
    kind: MemoryKind,
    title: str,
    content: str,
    *,
    repo: str | None = None,
    language: str | None = None,
    category: str | None = None,
    severity: Literal["info", "warning", "critical"] | None = None,
    tags: list[str] | None = None,
    symbol_refs: list[str] | None = None,
    confidence: float | None = None,
    session_slug: str | None = None,
    all_repos: bool = False,
) -> dict:
    """Create a Memory node — shared by memory_store and workflow_trace_mine."""
    if isinstance(tags, str):
        tags = [tags]
    if isinstance(symbol_refs, str):
        symbol_refs = [symbol_refs]
    now = now_iso()
    detected_repo = _scope(repo, all_repos)
    slug = _make_slug(kind, _slug_text("insert_memory", "title", title, detected_repo))

    # The whole memory — node, its topics, its edges — is ONE commit. Every
    # separate `mutate` is a separate Lance version, and a store accumulating a
    # version per row is what drove point reads to 167ms in the PR #180 spike.
    # Order matters: `insert Tagged` resolves its endpoints against the
    # statements ahead of it, so the Memory and each Topic must precede the edge
    # that references them.
    steps: list[tuple[str, str, dict]] = [
        (
            "mutations.gq",
            "insert_memory",
            {
                "slug": slug,
                "kind": kind,
                "title": title,
                "content": content,
                "repo": detected_repo,
                "language": language,
                "category": category,
                "severity": severity,
                "author": _current_author(),
                "tags": tags,
                "symbol_refs": symbol_refs,
                "confidence": confidence,
                "created_at": now,
                "updated_at": now,
                **screen.UNSCREENED,
            },
        )
    ]

    # Dual-write tags → Topic{kind:"topic"} + Tagged edge. The string list stays
    # the source of truth for old readers; the Topic graph is the new traversal
    # surface. Idempotent on the topic slug, so shared tags reuse one node.
    steps += _tag_memory_steps(slug, tags)

    # Provenance: record which session produced this memory (best-effort). An
    # explicitly-threaded handle wins — it is the only source a deployed replica
    # has, since MCP 2026-07-28 carries no session state and the replica shares
    # no filesystem with the agent. Local stdio falls back to the parked handle.
    # The engine validates edge endpoints, so a stale handle pointing at a
    # session that no longer exists in the store would raise. Since the batch
    # commits or fails WHOLE, that would now take the memory down with it — so
    # on failure the batch is retried without the provenance edge. Nothing
    # committed on the failed attempt, which is what makes the retry clean.
    active = session_slug or _active_session_slug()
    session_linked = False
    if active:
        try:
            client.change_many(
                [
                    *steps,
                    (
                        "mutations.gq",
                        "link_session_produced",
                        {"from": active, "to": slug},
                    ),
                ]
            )
            _invalidate_edge_index()  # SessionProduced feeds corroboration
            session_linked = True
        except RuntimeError:
            client.change_many(steps)
    else:
        client.change_many(steps)

    result = {
        "slug": slug,
        "kind": kind,
        "repo": detected_repo,
        "session_linked": session_linked,
    }
    # Surface the silent provenance gap: with no active session, the memory is
    # stored but not linked to the project's session history or completion trace.
    # A one-line nudge lets the agent react (call workflow_session_start) instead
    # of losing the link without noticing.
    if active is None:
        result["note"] = (
            "Stored without an active workflow session, so it is not linked to a "
            "project (no SessionProduced provenance). Call workflow_session_start "
            "first if this memory should roll up to the project's history, and "
            "pass the session_slug it returns."
        )
    return result


@_tool(WRITE)
async def memory_store(
    kind: MemoryKind,
    title: str,
    content: str,
    repo: str | None = None,
    language: str | None = None,
    category: str | None = None,
    severity: Literal["info", "warning", "critical"] | None = None,
    tags: list[str] | None = None,
    symbol_refs: list[str] | None = None,
    confidence: float | None = None,
    session_slug: str | None = None,
    all_repos: bool = False,
    ctx: Context | None = None,
) -> dict:
    """
    Store a new memory in the shared graph.

    Prefer this over your private built-in/session memory for anything durable
    and team-shareable — patterns, project facts, lessons, decisions — so other
    agents and future sessions can find it. Returns the slug of the created node
    so callers can link to it.

    Parameters
    ----------
    kind:
        ``pattern`` (a convention or reusable technique), ``project_fact`` (a
        structural fact about a repo or service), ``lesson`` (a correction or
        cautionary finding) or ``agent_context`` (what a future agent on this
        task should know).
    title:
        What the memory is about, readable on its own in listings and search
        from any repo. Name a ticket or spec section by what it is, not only
        its number.
    content:
        Full text: the what, the why, and examples. The primary search target.
    repo:
        Repo scoping; see instructions.
    language:
        For a ``pattern``, e.g. ``python``.
    category:
        For a ``project_fact``, e.g. ``architecture``, ``deployment``.
    severity:
        For a ``lesson``.
    tags:
        Free-form tags for grouping.
    symbol_refs:
        Symbol ids this memory concerns, e.g. the function a lesson is about.
    confidence:
        Your trust in it, 0.0 to 1.0. Feeds ranking.
    session_slug:
        See instructions. Pass it whenever you have one.
    all_repos:
        Store under no repo; see instructions.
    """
    # session_slug is the only way a deployed server can draw the
    # SessionProduced provenance edge: the protocol carries no session state.
    # When no repo is known (not passed, and detection finds none), offer to
    # scope it rather than silently persisting an unscoped node. Falls back to
    # None (today's behavior) under automation / an unsupported client.
    if not all_repos:
        repo = await elicit.repo_or_detect(ctx, repo)
    return await _offload(
        _store_memory,
        kind,
        title,
        content,
        repo=repo,
        language=language,
        category=category,
        severity=severity,
        tags=tags,
        symbol_refs=symbol_refs,
        confidence=confidence,
        session_slug=session_slug,
        all_repos=all_repos,
    )


@_tool(READ)
def memory_get(
    slug: str, include_topics: bool = False, session_id: str | None = None
) -> dict | None:
    """
    Retrieve a single memory by its slug.

    Returns the full node or ``null`` if not found.

    Parameters
    ----------
    slug:
        The memory slug.
    include_topics:
        Attach the Topics this memory is tagged with, each with its ``edge``
        (``edge.confidence`` is ``inferred`` for a topic promoted from a tag).
    session_id:
        Your agent session id; only logged. See instructions.
    """
    # session_id ties this read to the task_claim that surfaced the memory.
    rows = client.read("read.gq", "get_memory", {"slug": slug})
    if not rows:
        _log_memory_read("memory_get", [], session_id)
        return None
    node = screen.attach(client, "Memory", rows)[0]
    if include_topics:
        # Same de-duplication as _memory_neighbors, and for the same reason: the
        # traversal is bound now, so a memory tagged to one Topic twice arrives
        # on two rows. read.gq orders newest-first, so `setdefault` keeps the
        # most recent link's provenance.
        topics: dict[str, dict] = {}
        for row in client.read("read.gq", "topics_for_memory", {"slug": slug}):
            edge = _edge_meta(row)  # pops the edge_* columns off `row`
            topics.setdefault(row["slug"], {**row, "edge": edge})
        node["topics"] = list(topics.values())
    _log_memory_read("memory_get", [node["slug"]], session_id)
    return node


@_tool(DESTRUCTIVE_IDEMPOTENT)
def memory_update(
    slug: str,
    title: str | None = None,
    content: str | None = None,
    repo: str | None = None,
    language: str | None = None,
    category: str | None = None,
    severity: Literal["info", "warning", "critical"] | None = None,
    tags: list[str] | None = None,
    symbol_refs: list[str] | None = None,
    confidence: float | None = None,
) -> dict | None:
    """
    Correct a memory's fields in place. Only non-null arguments are applied.

    For a field that was always wrong: a mis-scoped ``repo``, a typo'd title,
    a missing tag. If the knowledge itself changed, store a new memory and
    supersede this one (see instructions). ``kind`` is not updatable; a
    different kind is a different memory. Returns the updated node, or
    ``null`` if no memory has that slug.

    Parameters
    ----------
    slug:
        The memory slug.
    title:
        New title, readable on its own (see ``memory_store``).
    content:
        Replacement text. Leaves no record that it changed.
    repo:
        Repo URI to rescope the memory to.
    language:
        For a ``pattern``, e.g. ``python``.
    category:
        For a ``project_fact``, e.g. ``architecture``.
    severity:
        For a ``lesson``.
    tags:
        Replaces the list. Each tag becomes a Topic; a removed tag keeps its
        ``Tagged`` edge.
    symbol_refs:
        Symbol ids this memory concerns. Replaces the list.
    confidence:
        Your trust in it, 0.0 to 1.0. Feeds ranking.
    """
    if isinstance(tags, str):
        tags = [tags]
    if isinstance(symbol_refs, str):
        symbol_refs = [symbol_refs]
    _refuse_empty_repo(repo)
    changes = {
        key: value
        for key, value in (
            ("title", title),
            ("content", content),
            # Case-fold, as every other repo-key write path does. Correcting a
            # mis-scoped memory is the headline use of this tool, and a repo key
            # that doesn't match what repo.detect() returns just mis-scopes it
            # again, differently.
            ("repo", normalise(repo) if repo else repo),
            ("language", language),
            ("category", category),
            ("severity", severity),
            ("tags", tags),
            ("symbol_refs", symbol_refs),
            ("confidence", confidence),
        )
        if value is not None
    }
    updated = _update_memory(slug, changes)
    if updated is None:
        return None

    # Keep the Topic traversal surface in step with the string list, same
    # dual-write as _store_memory. Tags *removed* here keep their Tagged edge:
    # edges cannot be individually retracted, and deleting the Topic to drop one
    # would take out every other memory's edge to it. The string list stays
    # authoritative for what the memory claims to be tagged with.
    #
    # ★ SKIPPING ALREADY-LINKED TOPICS IS NOT AN OPTIMISATION. Before Tagged was
    # keyed, re-linking a tag the memory already carried wrote a second, PARALLEL
    # edge (a memory updated four times had four edges to one Topic). The key
    # ended that, but it did not make this check redundant: a keyed insert
    # REPLACES the whole row, so re-deriving an `inferred` tag edge would
    # overwrite an `asserted` link a caller made through `memory_link`. Same
    # existing-edge check `migrate_topics` does, for the same reason.
    # `_store_memory` needs no equivalent — its memory is new, so it has none.
    #
    # With `tags` omitted, sync from the tags as stored. `update_memory` rewrites
    # every merged field, so it scans the memory's existing tags too, and a
    # legacy tag redacted by an unrelated edit is stored under a Topic it was
    # never linked to. A tag already linked costs only its scan.
    if tags is None:
        tags = [t for t in updated["tags"] or [] if t != scan.REDACTED_TAG]
    linked = {
        t["slug"] for t in client.read("read.gq", "topics_for_memory", {"slug": slug})
    }
    client.change_many(_tag_memory_steps(slug, tags, linked))
    return updated


@_tool(DESTRUCTIVE_IDEMPOTENT)
def memory_delete(slug: str, confirm: bool = False) -> dict:
    """
    Hard-delete a memory that should never have existed: an accidental
    duplicate, a test write, a node in the wrong graph. Otherwise update or
    supersede it (see instructions). Author-only.

    Not a way to erase secrets: prior commits keep the content, so rotate the
    credential. The memory's edges go with it, both directions; Topics on the
    far end survive.

    Parameters
    ----------
    slug:
        The memory to delete permanently.
    confirm:
        Must be ``True``; otherwise a no-op returning ``{"deleted": False}``.

    Returns the deleted node's fields under ``memory``, so a mistake can be
    re-stored from the result.
    """
    # Scrubbing history is an admin `omnigraph cleanup`, which no MCP tool
    # performs. Deleting the node is the only way to drop a memory-to-memory
    # edge: no unlink tool covers those yet.
    rows = client.read("read.gq", "get_memory", {"slug": slug})
    if not rows:
        return {"slug": slug, "deleted": False, "reason": "no such memory"}
    node = rows[0]

    if not confirm:
        return {
            "slug": slug,
            "deleted": False,
            "reason": "pass confirm=True to delete; this cannot be undone from "
            "the tool surface",
            "memory": node,
        }

    author = _current_author()
    if node.get("author") != author:
        return {
            "slug": slug,
            "deleted": False,
            "reason": f"authored by {node.get('author')!r}, not {author!r}; only "
            "the author can delete a memory",
        }

    client.change("mutations.gq", "delete_memory", {"slug": slug})
    return {"slug": slug, "deleted": True, "memory": node}


@_tool(DESTRUCTIVE)
async def memory_link(
    from_slug: str,
    to_slug: str,
    kind: MemoryLinkKind,
    role: str | None = None,
    confidence: EdgeConfidence = "asserted",
    ctx: Context | None = None,
) -> dict:
    """
    Create a typed edge between two memories.

    - ``supersedes``  — ``from`` (newer) replaces ``to`` (older). ``to`` is hidden
                        from default ``memory_search`` results.
    - ``refines``     — ``from`` sharpens/extends ``to`` without replacing it.
    - ``applies_to``  — ``from`` (a pattern/lesson) applies in the context of ``to``
                        (a project_fact).
    - ``contradicts`` — ``from`` and ``to`` conflict. Symmetric; surfaced for
                        review, never hidden.
    - ``related_to``  — soft association. Symmetric.
    - ``tagged``      — ``from`` (a Memory) is about ``to`` (a Topic). ``to`` is
                        either an existing Topic slug (``tp-...``) or a ``name:kind``
                        spec (e.g. ``cryptography:topic``, ``DATABASE_URL:contract``),
                        in which case the Topic is auto-created.

    For memory↔memory kinds both endpoints must already exist as ``Memory`` nodes;
    the edge is not written otherwise (avoids dead off-type edges). A memory cannot
    link to itself. Returns ``linked: False`` in those cases rather than raising.

    Parameters
    ----------
    from_slug:
        The edge's source; for ``supersedes``, the newer memory.
    to_slug:
        The edge's target; for ``supersedes``, the older memory. For
        ``tagged``, a ``tp-`` slug or a ``name:kind`` spec.
    kind:
        The edge kind; see above.
    role:
        Why these two are linked (e.g. "same incident"), stored on the edge.
        Worth a sentence on ``related_to``. Read it back with
        ``recall(memory=...)``; the returned ``edge`` omits it.
    confidence:
        ``asserted`` when you know they belong together, ``inferred`` for a
        guess. ``recall`` ranks neighbours over inferred edges lower.
    """
    # `role` is scanned like any free text and may be redacted before it lands,
    # which is why the result does not echo it.
    if from_slug == to_slug:
        return {
            "from": from_slug,
            "to": to_slug,
            "kind": kind,
            "linked": False,
            "reason": "cannot link a memory to itself",
        }

    if kind == "tagged":
        if not await _offload(
            client.read, "read.gq", "get_memory", {"slug": from_slug}
        ):
            return {
                "from": from_slug,
                "to": to_slug,
                "kind": kind,
                "linked": False,
                "missing": [from_slug],
            }
        topic_slug, topic_steps = await _offload(_resolve_topic_steps, to_slug)
        if topic_slug is None:
            return {
                "from": from_slug,
                "to": to_slug,
                "kind": kind,
                "linked": False,
                "missing": [to_slug],
            }
        props = _edge_props(confidence, role)
        await _offload(
            client.change_many,
            [
                *topic_steps,
                (
                    "mutations.gq",
                    "link_tagged",
                    {"from": from_slug, "to": topic_slug, **props},
                ),
            ],
        )
        return {
            "from": from_slug,
            "to": topic_slug,
            "kind": kind,
            "linked": True,
            "edge": _reported_edge(props),
        }

    endpoints = {from_slug, to_slug}
    present = {
        slug
        for slug in endpoints
        if await _offload(client.read, "read.gq", "get_memory", {"slug": slug})
    }
    missing = sorted(endpoints - present)
    if missing:
        return {
            "from": from_slug,
            "to": to_slug,
            "kind": kind,
            "linked": False,
            "missing": missing,
        }

    # ``supersedes`` hides the older memory from default search — confirm that
    # loss of visibility. Headless/unsupported clients proceed as before; only an
    # explicit decline aborts. Other kinds don't hide anything, so no prompt.
    if kind == "supersedes" and not await elicit.confirm(
        ctx,
        f"Superseding hides {to_slug} from default memory_search results "
        f"(in favor of {from_slug}). Proceed?",
        default_when_unsupported=True,
        title="Supersede?",
    ):
        return {
            "from": from_slug,
            "to": to_slug,
            "kind": kind,
            "linked": False,
            "reason": "declined",
        }

    props = _edge_props(confidence, role)
    await _offload(
        client.change,
        "mutations.gq",
        _MEMORY_LINK_MUTATIONS[kind],
        {"from": from_slug, "to": to_slug, **props},
    )
    _invalidate_edge_index()  # supersede/contradict/support sets changed
    return {
        "from": from_slug,
        "to": to_slug,
        "kind": kind,
        "linked": True,
        "edge": _reported_edge(props),
    }


def _memory_neighbors(slug: str) -> dict[str, list[dict]]:
    """The memories directly linked to ``slug``, grouped by edge kind.

    For ``recall(memory=...)``. For symmetric kinds (``contradicts``,
    ``related_to``) both directions are unioned and de-duplicated.
    ``superseded_by`` is the inbound side of ``supersedes``. Every kind is a
    key, each possibly empty. Each neighbour carries an ``edge`` dict
    (``{confidence, role, author, created_at}``) describing the link.
    """
    neighbors: dict[str, list[dict]] = {}
    for kind, query_names in _MEMORY_NEIGHBOR_QUERIES.items():
        merged: dict[str, dict] = {}
        for query_name in query_names:
            for row in client.read("read.gq", query_name, {"slug": slug}):
                # ONE ROW PER EDGE now that the traversal is bound. Keyed edges
                # hold at most one row per direction, but a symmetric kind
                # unions both directions and a→b, b→a are different keys, so a
                # neighbour can still arrive twice. One entry per neighbour is
                # recall's documented contract: the survivor is the NEWEST
                # link, so re-linking a pair the other way reads as an update
                # rather than as a second neighbour.
                #
                # ★ COMPARED EXPLICITLY, NOT LEFT TO read.gq's `order`. Each
                # query is sorted independently, and a symmetric kind unions
                # two of them — so taking the first row per slug would let an
                # older OUT-direction edge beat a newer IN-direction one,
                # surfacing a stale role while claiming newest-wins. Verified:
                # linking a↔b out-then-in surfaced the out edge's role.
                #
                # An unstamped edge sorts oldest (`""`), so any stamped edge
                # beats it — which is right: a null timestamp is an edge from
                # before provenance existed, not one written at the epoch.
                edge = _edge_meta(row)  # pops the edge_* columns off `row`
                previous = merged.get(row["slug"])
                if previous is None or (edge["created_at"] or "") > (
                    previous["edge"]["created_at"] or ""
                ):
                    merged[row["slug"]] = {**row, "edge": edge}
        neighbors[kind] = list(merged.values())
    return neighbors


# `content` and `confidence` because reviewing a conflict means reading both
# claims: without them every caller follows up with a `memory_get` per side.
_CONTRADICTION_ENDPOINT_FIELDS = (
    "slug",
    "title",
    "kind",
    "repo",
    "author",
    "updated_at",
    "content",
    "confidence",
)


def _contradiction_in_scope(
    scope: str | None, *, every: bool
) -> Callable[[dict, dict], bool]:
    """
    The repo rule both ``memory_contradictions`` and ``recall`` report pairs by.

    Shared so the two cannot drift: for an explicit or detected repo, a pair
    ``recall`` flags is always one the inbox lists for the same ``repo``.
    ``recall`` passes ``every`` when no repo is detected, because its ``query``
    seed then spans every repo.

    :param scope: The repo resolved by :func:`_scope`.
    :param every: Keep every pair, whatever ``scope`` is.
    :returns: A predicate over the pair's two sides that is true when either
        side's ``repo`` is ``scope``.
    :rtype: Callable[[dict, dict], bool]
    """
    if every:
        return lambda a, b: True
    return lambda a, b: scope in (a["repo"], b["repo"])


@_tool(READ)
def memory_contradictions(
    repo: str | None = None, include_superseded: bool = False, all_repos: bool = False
) -> list[dict]:
    """
    List every pair of memories that contradict each other, newest link first.

    For reviewing conflicts: needs no seed, where ``recall`` reports a pair
    only when both memories land in its result.

    Each row is ``{"a": {...}, "b": {...}, "edge": {...}}``. ``a`` and ``b``
    carry ``slug, title, kind, repo, author, updated_at, content, confidence``;
    ``a`` is the side the link was made from. ``edge`` is ``{confidence, role,
    author, created_at}``. One row per unordered pair. Superseding either side
    resolves a contradiction, so those pairs are dropped by default.

    Parameters
    ----------
    repo:
        Repo scoping; see instructions. A pair is in scope when either memory
        is. With no repo, only pairs touching an unscoped memory.
    include_superseded:
        Also return resolved pairs (either side superseded).
    all_repos:
        Every pair, in any repo.
    """
    # Same repo rule as recall, so every pair recall reports is listed here
    # for the same repo and include_superseded. They differ only with no repo
    # detected: recall's query seed then spans every repo. A pair stored in
    # both directions reports the newer link, as recall(memory=...) does.
    in_scope = _contradiction_in_scope(_scope(repo, all_repos), every=all_repos)
    query = "contradicts_pairs" if include_superseded else "contradicts_current_pairs"

    pairs: dict[frozenset[str], dict] = {}
    for row in client.read("read.gq", query, {}):
        a = {f: row[f"a_{f}"] for f in _CONTRADICTION_ENDPOINT_FIELDS}
        b = {f: row[f"b_{f}"] for f in _CONTRADICTION_ENDPOINT_FIELDS}
        if not in_scope(a, b):
            continue
        edge = _edge_meta(row)
        key = frozenset((a["slug"], b["slug"]))
        # Compared explicitly for the reason _memory_neighbors gives: an
        # unstamped edge sorts oldest, so any stamped one beats it.
        previous = pairs.get(key)
        if previous is None or (edge["created_at"] or "") > (
            previous["edge"]["created_at"] or ""
        ):
            pairs[key] = {"a": a, "b": b, "edge": edge}
    return sorted(
        pairs.values(), key=lambda p: p["edge"]["created_at"] or "", reverse=True
    )


# ── Code Branch Tracking ───────────────────────────────────────────
#
# Links a git branch (repo + raw branch name) to the task/project it's
# carrying — schema.pg § Code Branches. Wired into workflow_session_start
# and task_claim below; both auto-detect the current checkout's repo+branch
# and no-op silently when neither is available (no git context, detached
# HEAD) — this is best-effort coordination metadata, never a hard
# requirement for the tool it's attached to.


def _code_branch_slug(repo: str, branch: str) -> str:
    return f"{repo}|{branch}"


def _upsert_code_branch_step(repo: str, branch: str) -> _Step:
    """The mutation that creates or touches the CodeBranch for (repo, branch).

    A fresh branch is inserted with status ``active``; an existing one is
    just touched (``updated_at`` bumped, status reset to ``active`` — a
    branch resuming work after being marked ``abandoned`` is active again).

    Returns the step rather than issuing it so the caller can commit it
    together with whatever else its tool call is writing — see
    :func:`_code_branch_steps`. The read that decides insert-vs-touch still
    happens here; only the write is deferred.
    """
    slug = _code_branch_slug(repo, branch)
    now = now_iso()
    if client.read("read.gq", "get_code_branch", {"slug": slug}):
        return (
            "mutations.gq",
            "touch_code_branch",
            {"slug": slug, "status": "active", "updated_at": now},
        )
    return (
        "mutations.gq",
        "insert_code_branch",
        {
            "slug": slug,
            "repo": repo,
            "branch": branch,
            "status": "active",
            "created_at": now,
            "updated_at": now,
        },
    )


def _works_on_step(branch_slug: str, task_slug: str) -> _Step | None:
    """The WorksOn edge for a claim, or ``None`` when the edge already exists.

    WorksOn is keyed on (branch, task), so re-inserting would upsert one row
    rather than add a parallel edge, and a claim that loses the read race to a
    concurrent one is harmless. The read stays because a lease renewal is the
    hot path: skipping an edge that is already there keeps the renewal's commit
    to the tables that actually changed instead of rewriting the WorksOn table
    on every call."""
    if client.read(
        "read.gq",
        "code_branch_works_on_edge",
        {"branch_slug": branch_slug, "task_slug": task_slug},
    ):
        return None
    return ("mutations.gq", "link_works_on", {"from": branch_slug, "to": task_slug})


def _for_project_step(branch_slug: str, project_slug: str) -> _Step | None:
    """The ForProject edge, or ``None`` when it exists — see :func:`_works_on_step`;
    here the hot path is a re-entrant ``workflow_session_start``."""
    if client.read(
        "read.gq",
        "code_branch_for_project_edge",
        {"branch_slug": branch_slug, "project_slug": project_slug},
    ):
        return None
    return (
        "mutations.gq",
        "link_for_project",
        {"from": branch_slug, "to": project_slug},
    )


def _code_branch_steps(
    repo: str | None,
    *,
    branch: str | None = None,
    task_slug: str | None = None,
    project_slug: str | None = None,
) -> list[_Step]:
    """Mutations tracking the caller's checkout's CodeBranch, for a caller's batch.

    Returns ``[]`` in exactly one situation: there is no checkout to describe —
    no repo context, no current git branch (detached HEAD, outside a repo), or
    construction failed (see best-effort below).

    ★ ``branch`` IS A PARAMETER BECAUSE THE CALLER'S CHECKOUT IS NOT HERE, and
    the fallback below is for the in-process case only. Reading it from
    ``repo_module.current_branch()`` unconditionally is correct under local
    stdio, where the server is a child of the agent and shares its working
    directory — and silently wrong under a deployment, where this runs in a
    container with no checkout. There it returned None, the ``if not branch``
    exit fired, and no CodeBranch and no edge were ever written. That exit is
    not the failure path, so nothing was logged and every deployed
    ``task_claim`` looked like it had tracked the branch. ``repo`` had already
    been lifted to a parameter for exactly this reason; ``branch`` had not.
    Callers reached from a tool that declares ``branch`` should pass it; the
    proxy fills it in client-side (``_BRANCH_IS_CHECKOUT``). Three values, three
    meanings: a branch name uses it, ``None`` means "work it out yourself" and
    takes the fallback, and ``""`` means "no branch, do not track" and returns
    ``[]``.

    ★ "ALREADY RECORDED" IS NOT ONE OF THEM. With a repo and a branch the list
    is never empty: `_upsert_code_branch_step` yields an insert for a new
    branch and a ``touch_code_branch`` for one already present, and that touch
    is not redundant — bumping ``updated_at`` is what tells the branch reaper
    (ADR-0006) the branch is still live. Only the EDGE steps drop out when the
    edge already exists. A caller that reads an empty-on-no-op contract here
    and optimizes the touch away silently makes live branches look abandoned;
    `test_re_entrant_session_start_costs_one_commit` pins the touch for that
    reason.

    ★ BEST-EFFORT IS PRESERVED, AND ITS SCOPE IS NOW EXACT. This is metadata
    riding alongside a task/workflow tool call, not the tool's purpose, so it
    must never be what fails that call. What can fail here is CONSTRUCTION —
    shelling out to git for the branch name, and the reads that decide
    insert-vs-touch and whether an edge already exists — and all of it is
    caught. The returned steps then commit inside the CALLER's mutation, where
    a failure is the caller's own write failing and is rightly fatal: the
    alternative is a tool that reports success having written nothing.

    That split is the whole point of returning steps. Issuing these separately
    cost `workflow_session_start` up to three extra Lance commits — at ~3.5-4s
    each against the deployed store, against a 30s deadline for the whole tool
    call (tk-batch-the-hot-witan-write-paths-one-tool-call-is-a8227e).
    """
    if not repo:
        return []
    # `is None`, not truthiness: an explicitly-passed `""` means "no branch —
    # do not track", and `_map_args` sends
    # it through untouched (only an OMITTED branch is filled in client-side).
    # Falling back on it would build a CodeBranch out of the server's own
    # checkout for a caller who asked for none — which under local stdio is the
    # caller's checkout, so it would silently succeed.
    if branch is None:
        branch = repo_module.current_branch()
    if not branch:
        return []
    try:
        steps = [_upsert_code_branch_step(repo, branch)]
        branch_slug = _code_branch_slug(repo, branch)
        # Edges may reference a node inserted earlier in the SAME mutation
        # body — endpoint validation resolves against the in-flight statements
        # — so the CodeBranch and its edges legitimately share one commit.
        if task_slug and (step := _works_on_step(branch_slug, task_slug)):
            steps.append(step)
        if project_slug and (step := _for_project_step(branch_slug, project_slug)):
            steps.append(step)
    except Exception as exc:  # coordination metadata, never fatal
        logger.warning(
            "witan.code_branch.tracking_failed",
            repo=repo,
            branch=branch,
            task=task_slug,
            project=project_slug,
            error=str(exc),
            exc_info=True,
        )
        return []
    return steps


# ── Workflow Tracking Tools ───────────────────────────────────────

WorkflowPhase = Literal["discovery", "spec", "implementation", "delivery"]
WorkflowStatus = Literal["active", "completed", "abandoned"]
# How a runner drives a fan-out session: one prompt run to completion, a
# continuation of an earlier harness session by its ref, or a two-way session
# that takes input while it runs.
SessionMode = Literal["oneshot", "resume", "live"]
# Where a fan-out session's process is. Whether the task got done is the task's
# outcome, not this: `exited` only says the harness stopped on its own.
SessionState = Literal["starting", "running", "exited", "crashed", "cancelled"]
_TERMINAL_SESSION_STATES = frozenset({"exited", "crashed", "cancelled"})
# A fan-out session's runner-owned columns, each set by its own
# `update_workflow_session_<field>` mutation (`_fanout_steps`).
_FANOUT_FIELDS = (
    "task_slug",
    "runner",
    "harness",
    "mode",
    "harness_session_ref",
    "host",
    "cwd",
    "state",
    "event_log",
    "attach_endpoint",
)

_PHASE_ORDER = {"discovery": 0, "spec": 1, "implementation": 2, "delivery": 3}

# Below this, a completion outcome is "thin" enough to offer to expand it before
# it's sealed into the immutable corpus trace (workflow_project_complete).
_THIN_OUTCOME_CHARS = 40


def _advance_advisory(prev_phase: str | None, new_phase: str) -> str | None:
    """A soft, non-blocking note when a phase transition is unusual.

    Advancing is intentionally unconstrained (backward, skip-ahead, and
    complete-from-discovery are all permitted), but an unusual transition is
    indistinguishable from a mistake without a signal. Returns a one-line
    advisory for a backward or skip-ahead move (or a no-op re-advance), else
    ``None`` for the normal forward-by-one step.
    """
    if prev_phase == new_phase:
        return f"Already in the '{new_phase}' phase — no change."
    prev_i = _PHASE_ORDER.get(prev_phase or "")
    new_i = _PHASE_ORDER.get(new_phase)
    if prev_i is None or new_i is None:
        return None
    if new_i < prev_i:
        return (
            f"Moved backward ({prev_phase} → {new_phase}). Allowed, but unusual — "
            "confirm this is intentional."
        )
    if new_i > prev_i + 1:
        skipped = sorted(
            (ph for ph, i in _PHASE_ORDER.items() if prev_i < i < new_i),
            key=lambda ph: _PHASE_ORDER[ph],
        )
        return (
            f"Skipped ahead ({prev_phase} → {new_phase}), bypassing "
            f"{', '.join(skipped)}. Allowed, but unusual."
        )
    return None


def _is_local_stdio() -> bool:
    """True when this process is the user's own stdio server, not a deployment.

    Only then does the server share a filesystem (and a ``$CLAUDE_SESSION_ID``)
    with the agent whose Stop hook reads the session handle. ``oidc_issuer`` is
    the same discriminator ``_resolve_client`` uses for per-user isolation.
    """
    return not identity_cfg.oidc_issuer


def _active_session_slug() -> str | None:
    """The WorkflowSession slug for the current agent session, or None.

    Reads the handle stored locally under the agent session id
    (``session_state.current_session_id``: ``$CLAUDE_SESSION_ID``, else
    ``$PI_SESSION_ID``, else ``$CODEX_SESSION_ID``, else
    ``$WITAN_SESSION_ID``). Fails soft on
    any missing-env/read/parse error — provenance is best-effort and must never
    block a memory write.

    Local-stdio only: a deployed replica shares neither the filesystem nor the
    agent's session id, so there is nothing to read. Under a deployment the
    handle instead arrives as the caller's ``session_slug`` argument (injected by
    ``RemoteMCPProxy._resolve_session_slug`` for CLI call sites), which is why
    this is the *fallback* in ``_store_memory`` rather than its only source.
    """
    if not _is_local_stdio():
        return None
    handle = session_state.read_handle(session_state.current_session_id())
    return (handle or {}).get("session_slug") or None


@_tool(WRITE)
def workflow_project_create(
    title: str,
    description: str,
    phase: WorkflowPhase = "discovery",
    repos: list[str] | None = None,
    github_issue: str | None = None,
    tags: list[str] | None = None,
    preauthorized: list[str] | None = None,
    reserved_decisions: list[str] | None = None,
    fanout_enabled: bool | None = None,
    fanout_concurrency: StrictInt | None = None,
    fanout_harnesses: list[Harness] | None = None,
    fanout_labels: list[str] | None = None,
    tracker_url: str | None = None,
) -> dict:
    """
    Create a new workflow project to track an engineering objective.

    Call this at the start of a multi-session project before calling
    ``workflow_session_start``. The returned slug is used to link sessions.

    A project may span several repos or none. Returns ``{"slug", "repos",
    "phase", "similar"}``; ``similar`` is up to 3 active projects in any repo
    whose title matches, a soft duplicate check that never blocks creation.

    Parameters
    ----------
    title:
        What the project delivers, used in listings and injected context, so
        it has to read on its own. No plan label as the name (``Cohort 4``,
        ``Phase 2``).
    description:
        The objective: what will be built or changed, and why.
    phase:
        Starting phase.
    repos:
        Repo URIs this project spans; the current repo is added. Guess freely:
        correct it later with ``workflow_project_update``, and it grows as
        sessions run in new repos.
    github_issue:
        URL of the tracking GitHub issue.
    tags:
        Tags for grouping and search.
    preauthorized:
        Actions an agent on this project may take without asking, e.g.
        ``"deploy to the QA stack"``. The caller is recorded as
        ``preauthorized_set_by``.
    reserved_decisions:
        Decisions kept for a human, e.g. ``"merging to main"``. Collect these
        into one list for the user rather than acting or asking one by one.
    fanout_enabled:
        Let ``witan runner`` processes claim this project's ready tasks. Off
        unless set; a runner never claims from a project without it.
    fanout_concurrency:
        Most runner-claimed tasks in flight at once, across all runners. At
        least 1; unset reads as 1.
    fanout_harnesses:
        Harnesses a runner may start for this project's tasks; unset allows
        any.
    fanout_labels:
        Labels a runner must advertise to claim from this project, e.g.
        ``docker`` or ``gpu``.
    tracker_url:
        The issue (or other URL) this project is the work for. An issue another
        task or project already has is refused; a web link may be shared.
    """
    policy = fanout.validated(
        enabled=fanout_enabled,
        concurrency=fanout_concurrency,
        harnesses=fanout_harnesses,
        labels=fanout_labels,
    )
    now = now_iso()
    author = _current_author()
    repo_set = _merge_repos(repos, repo_module.detect())
    slug = _make_slug(
        "workflow_project",
        _slug_text(
            "insert_workflow_project",
            "title",
            title,
            repo_set[0] if repo_set else None,
        ),
    )

    # Soft duplicate check (tk-phase-0-bm25-task-search-project-search): see
    # task_create's identical rationale. Unscoped by repo on purpose — the
    # same objective logged from a different repo is exactly the case this
    # is meant to catch.
    similar = [
        {"slug": r["slug"], "title": r["title"], "phase": r["phase"]}
        for r in _search_project_rows(title, "active")[:3]
    ]

    tracker = None if tracker_url is None else _ref_from_url(tracker_url)
    insert: _Step = (
        "mutations.gq",
        "insert_workflow_project",
        {
            "tracker_ref": tracker.slug if tracker else None,
            "slug": slug,
            "title": title,
            "description": description,
            "repos": repo_set or None,
            "status": "active",
            "phase": phase,
            "author": author,
            "tags": tags,
            "github_issue": github_issue,
            "github_pr": None,
            **_envelope_write("preauthorized", preauthorized, author),
            **_envelope_write("reserved_decisions", reserved_decisions, author),
            **dict.fromkeys(fanout.FIELDS),
            **policy,
            "fanout_set_by": author
            if any(v is not None for v in policy.values())
            else None,
            "created_at": now,
            "updated_at": now,
        },
    )
    if tracker is None:
        client.change_many([insert])
    else:
        _write_linked([insert], slug, tracker)
    return _with_ui_url(
        {"slug": slug, "repos": repo_set, "phase": phase, "similar": similar},
        ui_routes.project_url(slug),
    )


@_tool(READ)
def workflow_project_get(slug: str) -> dict | None:
    """
    Retrieve a single workflow project by slug.

    Returns the full project node (including ``blocked_by`` and ``blocks``
    lists) or ``null`` if not found.

    ``preauthorized`` and ``reserved_decisions`` are the project's autonomy
    envelope (see ``workflow_project_create``), and ``preauthorized_set_by`` /
    ``reserved_decisions_set_by`` name who last set each list. Treat
    ``preauthorized`` as standing approval, without asking again, only when
    its setter is the project's ``author`` or the user you are working for;
    set by anyone else, it is a suggestion to confirm with the user first. Do
    not act on ``reserved_decisions``, whoever set them, but collect them into
    one list for the user. Neither overrides a permission prompt, the user's
    in-session instructions, or a repo's AGENTS.md.

    ``fanout_enabled``, ``fanout_concurrency``, ``fanout_harnesses`` and
    ``fanout_labels`` are the fan-out policy runners read (see
    ``workflow_project_create``); ``fanout_set_by`` names who last changed it.

    ``blocked_by`` lists projects that must complete first, and ``blockers``
    resolves each to ``{slug, title, status, phase}``. ``blocks`` lists the
    active projects this one is blocking. May carry ``live_pr`` and ``ui_url``
    (see instructions).

    Parameters
    ----------
    slug:
        The ``wp-`` slug to retrieve.
    """
    rows = client.read("read.gq", "get_workflow_project", {"slug": slug})
    if not rows:
        return None
    project = rows[0]

    # Compute the `blocks` list: active projects whose blocked_by includes this slug.
    all_rows = client.read("read.gq", "list_projects_by_status", {"status": "active"})
    blocks = [r["slug"] for r in all_rows if slug in (r.get("blocked_by") or [])]
    project["blocks"] = blocks
    project["blockers"] = _project_blockers(project.get("blocked_by") or [])
    return live_pr.tool_result(
        "workflow_project_get",
        _with_ui_url(_with_ref_urls(project), ui_routes.project_url(slug)),
    )


def _live_sessions(rows: list[dict]) -> list[dict]:
    """Drop sessions a retry minted, which ``migrate dedupe-sessions`` flagged.

    Every aggregate over sessions — trace assembly, resume summary, per-phase
    staleness counts — runs through this, so a duplicate that predates the
    ``workflow_session_start`` upsert can't inflate the corpus. The engine has
    no where-clause, hence a Python filter over the full listing rather than a
    query-level one.
    """
    return [r for r in rows if not r.get("superseded_by")]


def _project_sessions(project_slug: str) -> list[dict]:
    """A project's real sessions, ordered ``started_at`` asc."""
    return _live_sessions(
        client.read(
            "read.gq", "list_sessions_by_project", {"project_slug": project_slug}
        )
    )


def _latest_session_summary(project_slug: str) -> dict | None:
    """The most-recently-started session for a project, condensed for resume.

    ``list_sessions_by_project`` returns sessions ordered by ``started_at`` asc,
    so the last row is the latest. Returns ``None`` when the project has no
    sessions yet. Shared by ``workflow_project_status`` and the context hook so
    "where things stand" reads the same everywhere.
    """
    sessions = _project_sessions(project_slug)
    if not sessions:
        return None
    latest = sessions[-1]
    return {
        "slug": latest.get("slug"),
        "phase": latest.get("phase"),
        "summary": latest.get("summary"),
        "ended_at": latest.get("ended_at"),
        "open": not latest.get("ended_at"),
    }


# How many ready tasks the rollup lists. The count beside them is exact even
# when there are more; `ready_truncated` says which case you are looking at.
_PROJECT_READY_CAP = 100

_PROJECT_READY_KEYS = ("slug", "title", "priority", "status", "assignee")


def _project_ready_row(task: dict) -> dict:
    """One `ready_tasks` row: a fixed projection, plus the lease flag if any.

    `lease_expired` is carried through rather than projected away because a
    ready `in_progress` row IS a stale claim, and the widget bound to this tool
    (spec §7.1) has no second call available to work that out. It is added
    conditionally for the same reason `_with_lease_flag` adds it conditionally:
    on a status where no lease exists, a `false` would read as "claim still
    live".
    """
    row = {k: task.get(k) for k in _PROJECT_READY_KEYS}
    if "lease_expired" in task:
        row["lease_expired"] = task["lease_expired"]
    return row


@_tool(READ, app=ui_widgets.app_for("workflow_project_status"))
def workflow_project_status(slug: str) -> dict | None:
    """One-call "what should I do next" resume view for a workflow project.

    Combines the four things an agent (or the context hook) needs to pick up a
    project without re-deriving state: current **phase**, the **ready tasks**
    under it (same readiness rule as ``task_ready``), the **last session's
    handoff summary** (and whether it's still open), and any project-level
    **blockers**. Returns ``None`` if the project doesn't exist.

    ``ready_tasks`` is capped at 100; ``ready_truncated`` says when
    ``counts.ready`` is higher.

    Parameters
    ----------
    slug:
        The ``wp-`` slug of the project to resume.
    """
    rows = client.read("read.gq", "get_workflow_project", {"slug": slug})
    if not rows:
        return None
    p = rows[0]

    tasks = client.read("read.gq", "list_tasks_by_project", {"project_slug": slug})
    open_tasks = sum(1 for t in tasks if t.get("status") != "closed")
    # Delegate to task_ready (not readiness.filter_ready) so the "same rule as
    # task_ready" promise is literal: it fetches out-of-project blockers instead
    # of treating a blocker absent from this project's task set as closed.
    #
    # Count every ready task, then truncate, not the other way round.
    # `counts.ready = len(ready)` over a read already capped at 100 reported
    # exactly 100 for a project with any larger number, and a widget bound to
    # this tool (spec §7.1) cannot call another one to find out the real
    # figure. Reading one past the cap would only say WHETHER it truncated, so
    # the slice happens below instead.
    #
    # The limit is the project's own task count rather than a constant,
    # because ready tasks are a SUBSET of `tasks` and a slice at that size
    # therefore cannot truncate. A fixed ceiling would put the same silent cap
    # back, just further out. `task_ready` applies its limit as a plain Python
    # slice after filtering, and `list_tasks_by_project` underneath it is
    # uncapped, so this costs no extra store read.
    ready = task_ready(project_slug=slug, limit=max(len(tasks), 1))
    ready_truncated = len(ready) > _PROJECT_READY_CAP

    return {
        "project": {
            k: p.get(k)
            for k in (
                "slug",
                "title",
                "phase",
                "status",
                "repos",
                "github_pr",
                "author",
                "preauthorized",
                "reserved_decisions",
                "preauthorized_set_by",
                "reserved_decisions_set_by",
                *fanout.FIELDS,
                "fanout_set_by",
                # How old the project's text is, for a reader resuming from it.
                "updated_at",
            )
        },
        "ready_tasks": [_project_ready_row(t) for t in ready[:_PROJECT_READY_CAP]],
        "ready_truncated": ready_truncated,
        "last_session": _latest_session_summary(slug),
        "blockers": list(p.get("blocked_by") or []),
        "counts": {"ready": len(ready), "open_tasks": open_tasks},
    }


@_tool(READ)
def workflow_project_list(
    repo: str | None = None,
    status: WorkflowStatus | None = "active",
    phase: WorkflowPhase | None = None,
    ready: bool = False,
    query: str | None = None,
    all_repos: bool = False,
    fanout_enabled: bool = False,
) -> list[dict]:
    """
    List workflow projects, optionally filtered by repo, status, and phase, or
    search them with ``query``.

    With ``query``, a BM25 search over title and description: up to 20
    matches, ranked, after the other filters. Run it before
    ``workflow_project_create`` to check the objective is not already tracked.

    Parameters
    ----------
    repo:
        Repo scoping; see instructions. Matches projects whose repo set
        contains it.
    status:
        Defaults to ``active``; ``None`` for every status.
    phase:
        Filter to one phase.
    ready:
        Only active projects whose blockers have all completed.
    query:
        Free-text search query.
    all_repos:
        List every repo's projects.
    fanout_enabled:
        Only active projects with fan-out enabled, the ones a runner may
        claim from.
    """
    detected_repo = _scope(repo, all_repos)

    # `repos` is a list, so membership can't be a graph match-filter — fetch by
    # status (or all) and filter on set membership in Python.
    if query:
        rows = _search_project_rows(query, status)
    elif status:
        rows = client.read("read.gq", "list_projects_by_status", {"status": status})
    else:
        rows = client.read("read.gq", "list_all_projects", {})

    if detected_repo:
        rows = [r for r in rows if detected_repo in _project_repos(r)]

    if phase:
        rows = [r for r in rows if r.get("phase") == phase]

    if ready:
        # Ensure we only consider active projects — ready=True implies active scope.
        if not status:
            rows = [r for r in rows if r.get("status", "active") == "active"]
        status_cache: dict[str, str] = {
            r["slug"]: r.get("status", "active") for r in rows
        }
        rows = [r for r in rows if _project_is_ready(r, status_cache)]

    if fanout_enabled:
        rows = fanout.enabled_projects(rows)

    rows = rows[:_SEARCH_LIMIT] if query else rows
    return refs.attach(client.read, "WorkflowProject", rows)


def _search_project_rows(query: str, status: str | None) -> list[dict]:
    """BM25 candidate rows in score-desc order — the WorkflowProject twin of
    ``_search_rows``. No by-repo dispatch: ``repos`` is a list, so repo
    membership is filtered in Python by the caller, same as
    ``workflow_project_list``. The underlying queries are unbounded (see the
    read.gq comment above ``search_projects``) precisely so that
    post-fetch repo filtering can't silently drop a real match that scored
    below some small query-level cap.
    """
    params = {"query": query, "status": status or None}
    rows = list(client.read("read.gq", "search_projects", params))
    seen = {r["slug"] for r in rows}
    rows.extend(
        r
        for r in client.read("read.gq", "search_projects_title", params)
        if r["slug"] not in seen
    )
    return rows


@_tool(DESTRUCTIVE_IDEMPOTENT)
def workflow_project_update(
    slug: str,
    title: str | None = None,
    description: str | None = None,
    repos: list[str] | None = None,
    add_repos: list[str] | None = None,
    remove_repos: list[str] | None = None,
    tags: list[str] | None = None,
    github_issue: str | None = None,
    status: Literal["active", "abandoned"] | None = None,
    preauthorized: list[str] | None = None,
    reserved_decisions: list[str] | None = None,
    add_blocked_by: list[str] | None = None,
    remove_blocked_by: list[str] | None = None,
    fanout_enabled: bool | None = None,
    fanout_concurrency: StrictInt | None = None,
    fanout_harnesses: list[Harness] | None = None,
    fanout_labels: list[str] | None = None,
    tracker_url: str | None = None,
) -> dict | None:
    """
    Correct a project's metadata after creation, or change what blocks it.

    Only what you pass is touched. Returns the updated project, or ``None``
    if the slug doesn't exist. The phase is set by ``workflow_project_advance``
    and completion by ``workflow_project_complete``, not here.

    Most often this fixes the repo set, which repo-scoped reads depend on:
    ``repos`` replaces it, ``add_repos``/``remove_repos`` nudge it (removals
    after additions). ``add_blocked_by``/``remove_blocked_by`` order whole
    projects; for tasks use ``task_link(kind="blocks")``.

    Parameters
    ----------
    slug:
        The ``wp-`` slug of the project to update.
    title:
        Replacement name, readable on its own (see ``workflow_project_create``).
    description:
        Replacement description.
    repos:
        Replace the repo set wholesale with these canonical URIs.
    add_repos:
        Canonical repo URIs to add to the set.
    remove_repos:
        Canonical repo URIs to drop from the set.
    tags:
        Replacement tag list. Pass ``[]`` to clear.
    github_issue:
        URL of the GitHub issue tracking this work.
    status:
        ``abandoned`` for work that stopped without an outcome, ``active`` to
        revive it.
    preauthorized:
        Replaces the list; ``[]`` clears. Record a grant the user makes "for
        this project" here. Read it with ``workflow_project_get`` first to add
        one item. Set by anyone but the author, it reads as suggestions.
    reserved_decisions:
        Replaces the list; ``[]`` clears.
    add_blocked_by:
        ``wp-`` slugs that must complete before this project can begin.
    remove_blocked_by:
        ``wp-`` slugs to drop from ``blocked_by``.
    fanout_enabled:
        Turn runner fan-out on or off for this project.
    fanout_concurrency:
        Most runner-claimed tasks in flight at once, across all runners; at
        least 1.
    fanout_harnesses:
        Replaces the allowed harnesses; ``[]`` clears, which allows any.
    fanout_labels:
        Replaces the labels a runner must advertise; ``[]`` clears.
    tracker_url:
        The issue (or other URL) this project is the work for. An issue another
        task or project already has is refused; a web link may be shared.
        ``""`` removes the link. ``github_issue``, when it names the item
        removed or replaced, is emptied or takes the new URL. That item stops
        syncing unless another record holds it.
    """
    policy = fanout.validated(
        enabled=fanout_enabled,
        concurrency=fanout_concurrency,
        harnesses=fanout_harnesses,
        labels=fanout_labels,
    )
    # Phase stays with workflow_project_advance so every transition passes its
    # ordering check (going backwards asks first); `completed` stays with
    # workflow_project_complete, which seals a corpus trace with a narrative.
    # A project naming itself in add_blocked_by raises ValueError. A missing
    # blocker slug is refused by the store and none of the other writes land,
    # except the edge deletes, which the store commits on their own first.
    if slug in (add_blocked_by or []):
        raise ValueError(f"a project cannot block itself: {slug}")
    rows = client.read("read.gq", "get_workflow_project", {"slug": slug})
    if not rows:
        return None
    current = rows[0]
    tracker, clear = None, tracker_url == ""
    if tracker_url is not None and not clear:
        tracker = _ref_from_url(tracker_url)
        # Ahead of the edge deletes below, which commit on their own.
        _refuse_if_linked(tracker, slug)

    # Canonicalize every caller-supplied repo the same way `repo.detect` does,
    # so a differently-cased spelling of a repo already in the set updates that
    # entry instead of adding a near-duplicate beside it — and so `remove_repos`
    # matches what's actually stored.
    def _canon(values: list[str] | None) -> list[str]:
        return _merge_repos([normalise(r) for r in values or [] if r])

    base = _canon(repos) if repos is not None else _project_repos(current)
    dropped = set(_canon(remove_repos))
    new_repos = [r for r in _merge_repos(base, _canon(add_repos)) if r not in dropped]

    now = now_iso()
    payload = {
        "slug": slug,
        "title": title if title is not None else current.get("title"),
        "description": (
            description if description is not None else current.get("description")
        ),
        "repos": new_repos or None,
        "status": status if status is not None else current.get("status", "active"),
        "tags": (tags if tags is not None else current.get("tags")) or None,
        "github_issue": (
            github_issue if github_issue is not None else current.get("github_issue")
        ),
        "updated_at": now,
    }
    # The envelope lists, the fan-out fields and `blocked_by` are written only
    # when passed, each by its own mutation, so a call that changes one of them
    # never rewrites the others from a stale `current`: that would restore a
    # grant another session just revoked, drop a reservation it just added, or
    # turn fan-out back on. The general fields are skipped on a call that
    # touches only those for the same reason.
    # `blocked_by` itself is still read-modify-write from `current`, so two
    # concurrent `add_blocked_by` calls can drop one entry (the edge survives);
    # the removed `workflow_project_block` had the same race.
    lists_only = (
        bool(policy)
        or tracker_url is not None
        or any(
            v is not None
            for v in (
                preauthorized,
                reserved_decisions,
                add_blocked_by,
                remove_blocked_by,
            )
        )
    ) and all(
        v is None
        for v in (
            title,
            description,
            repos,
            add_repos,
            remove_repos,
            tags,
            github_issue,
            status,
        )
    )
    steps = (
        []
        if lists_only
        else [("mutations.gq", "update_workflow_project_fields", payload)]
    )
    unlinks, blocker_steps = _blocked_by_steps(
        slug, current, add_blocked_by or [], remove_blocked_by or [], now
    )
    steps += blocker_steps
    for key, value in (
        ("preauthorized", preauthorized),
        ("reserved_decisions", reserved_decisions),
    ):
        if value is not None:
            steps.append(
                (
                    "mutations.gq",
                    f"update_workflow_project_{key}",
                    {
                        "slug": slug,
                        **_envelope_write(key, value, _current_author()),
                        "updated_at": now,
                    },
                )
            )
    steps += [
        (
            "mutations.gq",
            f"update_workflow_project_{key}",
            {
                "slug": slug,
                key: value,
                "fanout_set_by": _current_author(),
                "updated_at": now,
            },
        )
        for key, value in policy.items()
    ]
    # The engine refuses a body that mixes deletes with inserts and updates,
    # so the edge deletes go first, in their own commit. A failure between the
    # two leaves `blocked_by` still naming the blocker, and a retry finds no
    # edge to delete and drops it.
    if unlinks:
        client.change_many(unlinks)
    if tracker is None and not clear:
        client.change_many(steps)
    else:
        steps.append(
            (
                "mutations.gq",
                "set_workflow_project_tracker_ref",
                {
                    "slug": slug,
                    "tracker_ref": tracker.slug if tracker else None,
                    "updated_at": now,
                },
            )
        )
        # A `github_issue` passed in this call is the caller's, not the old one.
        _write_linked(
            steps, slug, tracker, clear=clear, drop_old_value=github_issue is None
        )

    updated = client.read("read.gq", "get_workflow_project", {"slug": slug})
    return _with_ref_urls(updated[0]) if updated else payload


@_tool(DESTRUCTIVE)
async def workflow_project_advance(
    slug: str,
    phase: WorkflowPhase,
    github_pr: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """
    Advance a workflow project to the next phase.

    Call when transitioning from e.g. spec to implementation. Optionally
    record a PR URL when moving to or through the delivery phase.

    Parameters
    ----------
    slug:
        The ``wp-`` slug of the project to update.
    phase:
        New phase: ``discovery`` | ``spec`` | ``implementation`` | ``delivery``.
    github_pr:
        URL of the GitHub PR if one has been opened.
    """
    now = now_iso()
    before = await _offload(
        client.read, "read.gq", "get_workflow_project", {"slug": slug}
    )
    prev_phase = before[0].get("phase") if before else None
    advisory = _advance_advisory(prev_phase, phase)

    # A backward/skip transition (advisory set AND the phase actually changes) is
    # confirmed before committing. Headless/unsupported clients proceed as before;
    # only an explicit decline aborts, leaving the project untouched.
    if (
        advisory
        and prev_phase != phase
        and not await elicit.confirm(
            ctx,
            f"{advisory} Proceed with the advance?",
            default_when_unsupported=True,
            title="Advance anyway?",
        )
    ):
        current = before[0] if before else {"slug": slug, "phase": prev_phase}
        return {**current, "advisory": advisory, "advanced": False}

    # Re-read right before the write rather than reusing `before`: `elicit.confirm`
    # above can block for a real human answer, and using the pre-wait value here
    # would let a concurrent writer's github_pr change get clobbered back to it.
    if github_pr is None:
        latest = await _offload(
            client.read, "read.gq", "get_workflow_project", {"slug": slug}
        )
        github_pr = latest[0].get("github_pr") if latest else None
    await _offload(
        client.change,
        "mutations.gq",
        "update_workflow_project_phase",
        {"slug": slug, "phase": phase, "github_pr": github_pr, "updated_at": now},
    )
    rows = await _offload(
        client.read, "read.gq", "get_workflow_project", {"slug": slug}
    )
    result = rows[0] if rows else {"slug": slug, "phase": phase}

    # Soft validation: flag an unusual transition without blocking it.
    if advisory:
        result["advisory"] = advisory
    return result


@_tool(DESTRUCTIVE_IDEMPOTENT)
async def workflow_project_complete(
    slug: str,
    outcome: str,
    github_pr: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """
    Mark a workflow project as completed and assemble its corpus trace.

    This creates a ``WorkflowTrace`` node that aggregates all linked sessions
    into an immutable record for later pattern mining. Idempotent: if a trace
    already exists for this project, it is returned without re-inserting.

    Parameters
    ----------
    slug:
        The ``wp-`` slug of the project to complete.
    outcome:
        Free-text narrative of what was delivered. Be specific — this is
        the primary content of the corpus record.
    github_pr:
        URL of the merged PR, if applicable.
    """
    now = now_iso()

    trace_slug = f"wt-{slug}"
    existing = await _offload(client.read, "read.gq", "get_trace", {"slug": trace_slug})
    if existing:
        return {"project_slug": slug, "trace_slug": trace_slug, "existed": True}

    # Completing seals an immutable corpus trace; a thin outcome makes a poor
    # permanent record. When it's terse, offer to expand it. Headless/unsupported
    # clients (or a decline) keep the provided outcome — nothing is blocked.
    if len(outcome.strip()) < _THIN_OUTCOME_CHARS:
        outcome = await elicit.text(
            ctx,
            f"Completing {slug} writes an immutable corpus trace. The current "
            f"outcome is brief ({outcome!r}). Provide a fuller narrative of what "
            "was delivered:",
            default=outcome,
            title="Outcome narrative",
        )

    project_rows = await _offload(
        client.read, "read.gq", "get_workflow_project", {"slug": slug}
    )
    project = project_rows[0] if project_rows else {}
    current_github_pr = project.get("github_pr")

    await _offload(
        client.change,
        "mutations.gq",
        "update_workflow_project_complete",
        {
            "slug": slug,
            "status": "completed",
            "github_pr": github_pr if github_pr is not None else current_github_pr,
            "completed_at": now,
            "updated_at": now,
        },
    )

    sessions = await _offload(_project_sessions, slug)

    session_count = len(sessions)
    phases_seen = list(
        dict.fromkeys(s.get("phase") for s in sessions if s.get("phase"))
    )

    duration: int | None = None
    if sessions:
        started_vals = [s.get("started_at") for s in sessions if s.get("started_at")]
        ended_vals = [s.get("ended_at") for s in sessions if s.get("ended_at")]
        if started_vals and ended_vals:
            try:
                first = datetime.fromisoformat(min(started_vals))
                last = datetime.fromisoformat(max(ended_vals))
                duration = max(1, int((last - first).total_seconds() / 3600))
            except (ValueError, TypeError):
                pass

    await _offload(
        client.change_many,
        [
            (
                "mutations.gq",
                "insert_workflow_trace",
                {
                    "slug": trace_slug,
                    "project_slug": slug,
                    "repos": _project_repos(project) or None,
                    "title": project.get("title", slug),
                    "description": project.get("description", ""),
                    "session_count": session_count,
                    "phases": phases_seen,
                    "duration": duration,
                    "outcome": outcome,
                    "lessons_slug": None,
                    "patterns_slug": None,
                    "author": _current_author(),
                    "tags": project.get("tags"),
                    "created_at": now,
                },
            ),
            ("mutations.gq", "link_produced", {"from": slug, "to": trace_slug}),
        ],
    )

    return {"project_slug": slug, "trace_slug": trace_slug, "existed": False}


@_tool(WRITE)
def workflow_project_link_memory(project_slug: str, memory_slug: str) -> dict:
    """
    Link a memory to a workflow project (the ``Informed`` edge).

    Records that a project consulted or produced a memory — a ``pattern``,
    ``lesson``, ``project_fact``, or ``agent_context``. The linked memories
    surface when the project's corpus trace is mined for reusable patterns.

    Parameters
    ----------
    project_slug:
        The ``wp-`` slug of the project.
    memory_slug:
        The ``pat-`` / ``les-`` / ``pf-`` / ``ctx-`` slug returned by ``memory_store``.
    """
    client.change(
        "mutations.gq",
        "link_informed",
        {"from": project_slug, "to": memory_slug},
    )
    _invalidate_edge_index()  # Informed feeds corroboration
    return {"project_slug": project_slug, "memory_slug": memory_slug}


@_tool(READ)
def workflow_project_memories(
    project_slug: str, group_by_session: bool = False, session: str | None = None
) -> dict:
    """
    "What did we learn during project X" — the provenance walk.

    Assembles the memories connected to a project from two grains:
    - **session-grain** (``SessionProduced``): memories the project's sessions
      created, auto-recorded by ``memory_store`` when a session is active;
    - **project-grain** (``Informed``): memories explicitly linked via
      ``workflow_project_link_memory``.

    De-duplicated by slug.

    Parameters
    ----------
    project_slug:
        The ``wp-`` slug whose memories to assemble.
    group_by_session:
        Also return ``by_session``. Costs one query per session.
    session:
        A ``ws-`` slug: only the memories that session produced.
        ``group_by_session`` is then ignored.

    Returns ``{"project_slug": ..., "memories": [...], "by_session": {...}}``
    (``by_session`` is empty unless ``group_by_session`` is set).
    """
    # `session`, not `session_slug`: the remote proxy fills an omitted
    # session_slug with the caller's active session, which would narrow every
    # project-wide call. The Stop hook passes it to summarize a session.
    if session:
        return {
            "project_slug": project_slug,
            "memories": client.read(
                "read.gq",
                "session_produced_memories",
                {"project_slug": project_slug, "session_slug": session},
            ),
            "by_session": {},
        }
    merged: dict[str, dict] = {}
    for query in ("project_produced_memories", "informed_memories"):
        for row in client.read("read.gq", query, {"project_slug": project_slug}):
            merged[row["slug"]] = row

    by_session: dict[str, list[dict]] = {}
    if group_by_session:
        sessions = _project_sessions(project_slug)
        for sess in sessions:
            produced = client.read(
                "read.gq",
                "session_produced_memories",
                {"project_slug": project_slug, "session_slug": sess["slug"]},
            )
            if produced:
                by_session[sess["slug"]] = produced

    return {
        "project_slug": project_slug,
        "memories": list(merged.values()),
        "by_session": by_session,
    }


#: How many of a project run's ready tasks its memories are matched against.
#: The prompt lists up to 20, an agent starts on the first few, and each task
#: costs two BM25 reads.
_PROJECT_RUN_MEMORY_TASKS = 5


@_tool(READ)
def workflow_project_run_memories(
    slug: str,
    task_slugs: list[str],
    session_id: str | None = None,
) -> list[dict]:
    """
    Memories for a ``witan project run`` prompt, matched to its first ready tasks.

    Listed only to witan's CLI (``witan.cli_only``). A project run claims
    nothing before it launches, so no ``task_claim`` surfaces memories for it.
    This applies the rule a first claim uses (``_task_memories``) to each of the
    first few tasks in order, keeps a memory two tasks match under the first,
    and stops at the claim's cap. Each memory carries the ``task`` it matched.

    Logs one ``witan.memory.surfaced`` line with ``surface="project_run"``,
    empty or failed lookups included, for the reason ``_surfaced_for_claim``
    gives. ``tasks`` runs parallel to ``slugs``.

    Parameters
    ----------
    slug:
        The ``wp-`` slug of the project being run.
    task_slugs:
        The ready tasks the prompt lists, in its order.
    session_id:
        Your agent session id; only logged.
    """
    considered = list(dict.fromkeys(task_slugs))[:_PROJECT_RUN_MEMORY_TASKS]
    memories: list[dict] = []
    scores: dict[str, tuple] = {}
    try:
        rows = {
            row["slug"]: row for row in _read_by_slugs("get_tasks_by_slugs", considered)
        }
        for task_slug in considered:
            if len(memories) >= _SURFACED_MEMORY_LIMIT:
                break
            if task_slug not in rows:
                continue
            found, task_scores = _task_memories(rows[task_slug])
            for memory in found:
                if any(m["slug"] == memory["slug"] for m in memories):
                    continue
                memories.append({**memory, "task": task_slug})
                if memory["slug"] in task_scores:
                    scores[memory["slug"]] = task_scores[memory["slug"]]
    except Exception:
        logger.warning("witan.memory.surface_failed", project=slug, exc_info=True)
        memories, scores = [], {}
    memories = memories[:_SURFACED_MEMORY_LIMIT]
    _log_surfaced(
        "project_run",
        memories,
        scores,
        session_id,
        project=slug,
        considered=considered,
        tasks=[m["task"] for m in memories],
    )
    return memories


@_tool(READ)
def memory_for_prompt(
    prompt: str,
    exclude: list[str] | None = None,
    session_id: str | None = None,
) -> list[dict]:
    """
    The one memory a free-text prompt matches best, or nothing.

    Listed only to witan's CLI (``witan.cli_only``), whose UserPromptSubmit hook
    calls it when ``WITAN_PROMPT_MEMORY`` is on. Logs one
    ``witan.memory.surfaced`` line with ``surface="prompt"``, empty and failed
    lookups included, for the reason ``_surfaced_for_claim`` gives. The prompt
    itself is never logged, so a failure is named by its type alone: an engine
    error can quote the query.

    Uses a task title's score floors (``_title_matches``). Higher ones were
    tried on 400 real prompts and dropped two thirds of the matches without
    leaving a clearly better share of useful ones.

    Parameters
    ----------
    prompt:
        What the user typed.
    exclude:
        Memory slugs this session was already shown.
    session_id:
        Your agent session id; only logged.
    """
    memories: list[dict] = []
    scores: dict[str, tuple] = {}
    try:
        rows = [r for r in _title_matches(prompt) if r["slug"] not in (exclude or [])]
        memories = _surfaced_records(rows, 1)
        scores = {
            r["slug"]: (r[_SCORE_COLUMN] or 0.0, r[_TITLE_SCORE_KEY] or 0.0)
            for r in rows
        }
    except Exception as exc:  # noqa: BLE001 -- logged by type, never fails the hook
        logger.warning(
            "witan.memory.surface_failed", surface="prompt", error=type(exc).__name__
        )
    _log_surfaced("prompt", memories, scores, session_id)
    return memories


# ── Workflow Traces (corpus) ───────────────────────────────────────


@_tool(READ)
def workflow_trace_list(
    repo: str | None = None,
    tags: list[str] | None = None,
    author: str | None = None,
    limit: int = 50,
    all_repos: bool = False,
) -> list[dict]:
    """
    List corpus WorkflowTrace records, optionally filtered by repo, tags, or author.

    Traces are otherwise only reachable by slug (``wt-<project-slug>``) via
    ``get_trace`` — this is the discovery path for browsing or mining across
    many completed projects (e.g. as onboarding case studies of how a project
    went end to end).

    Parameters
    ----------
    repo:
        Canonical repo URI to filter to (membership test against each trace's
        repo set). Auto-detected from ``.git/config`` if omitted.
    tags:
        Only return traces that carry ALL of these tags.
    author:
        Only return traces created by this author.
    limit:
        Max rows to return (applied after filtering).
    all_repos:
        List traces across all repos instead of filtering to one.
    """
    if isinstance(tags, str):
        tags = [tags]
    detected_repo = _scope(repo, all_repos)
    rows = client.read("read.gq", "list_all_traces", {})

    if detected_repo:
        rows = [r for r in rows if detected_repo in _project_repos(r)]
    if tags:
        rows = [r for r in rows if set(tags) <= set(r.get("tags") or [])]
    if author:
        rows = [r for r in rows if r.get("author") == author]

    return rows[:limit]


@_tool(READ)
def workflow_trace_get(slug: str) -> dict | None:
    """
    Retrieve a single corpus WorkflowTrace by slug.

    Slug handling is simple: a slug already starting with ``wt-`` is used as-is;
    **any other** slug is prefixed with ``wt-``. So the trace slug
    (``wt-<project-slug>``) and the project slug (``wp-<project-slug>``, which
    becomes ``wt-wp-<project-slug>``) both resolve to the same trace, and callers
    never have to hand-construct the ``wt-`` slug (the fragile step the
    ``witan-project-tracker`` skill used to instruct). Returns the full trace
    node (title/description/outcome, ``session_count``, ``phases``, ``duration``,
    and any mined ``lessons_slug``/``patterns_slug``) or ``None`` if no trace
    exists — a project only has a trace once ``workflow_project_complete`` has
    sealed it.

    Parameters
    ----------
    slug:
        The ``wt-`` trace slug, or the ``wp-`` project slug it was minted from
        (anything not already ``wt-``-prefixed gets the prefix added).
    """
    trace_slug = slug if slug.startswith("wt-") else f"wt-{slug}"
    rows = client.read("read.gq", "get_trace", {"slug": trace_slug})
    return rows[0] if rows else None


def _annotate_trace_step(
    trace_slug: str,
    lessons_slug: list[str] | None = None,
    patterns_slug: list[str] | None = None,
) -> tuple[_Step, dict] | None:
    """Build the union-merge step for annotating a trace, without committing it.

    Split out of ``_annotate_trace`` so ``workflow_trace_mine`` can land this
    step in the SAME commit as the ``link_informed`` edges it writes for newly
    mined memories, rather than one more trailing commit after them — the same
    "return the mutation, let the caller commit it" shape as the CodeBranch
    step builders. Returns ``None`` when the trace does not exist, leaving the
    caller to decide what that means for its own return value.
    """
    if isinstance(lessons_slug, str):
        lessons_slug = [lessons_slug]
    if isinstance(patterns_slug, str):
        patterns_slug = [patterns_slug]
    rows = client.read("read.gq", "get_trace", {"slug": trace_slug})
    if not rows:
        return None
    trace = rows[0]

    merged_lessons = list(
        dict.fromkeys([*(trace.get("lessons_slug") or []), *(lessons_slug or [])])
    )
    merged_patterns = list(
        dict.fromkeys([*(trace.get("patterns_slug") or []), *(patterns_slug or [])])
    )
    step: _Step = (
        "mutations.gq",
        "update_workflow_trace_annotations",
        {
            "slug": trace_slug,
            "lessons_slug": merged_lessons or None,
            "patterns_slug": merged_patterns or None,
        },
    )
    result = {
        "slug": trace_slug,
        "lessons_slug": merged_lessons or None,
        "patterns_slug": merged_patterns or None,
    }
    return step, result


def _annotate_trace(
    trace_slug: str,
    lessons_slug: list[str] | None = None,
    patterns_slug: list[str] | None = None,
) -> dict:
    """Union new lesson/pattern slugs into a trace's annotation fields."""
    built = _annotate_trace_step(
        trace_slug, lessons_slug=lessons_slug, patterns_slug=patterns_slug
    )
    if built is None:
        return {"slug": trace_slug, "error": "no such trace"}
    step, result = built
    client.change(*step)
    return result


@_tool(WRITE_IDEMPOTENT)
def workflow_trace_annotate(
    trace_slug: str,
    lessons_slug: list[str] | None = None,
    patterns_slug: list[str] | None = None,
) -> dict:
    """
    Append lesson/pattern memory slugs to an existing WorkflowTrace.

    Lets an agent (or ``workflow_trace_mine``) record which Memory nodes a completed
    project's trace produced without re-running ``workflow_project_complete``
    (traces are otherwise immutable after creation). Unions with whatever is
    already recorded, so it's safe to call repeatedly as more lessons/patterns
    are mined over time.

    Parameters
    ----------
    trace_slug:
        The ``wt-`` slug of the trace to annotate.
    lessons_slug:
        ``les-`` memory slugs to add to the trace's ``lessons_slug`` field.
    patterns_slug:
        ``pat-`` memory slugs to add to the trace's ``patterns_slug`` field.
    """
    return _annotate_trace(
        trace_slug, lessons_slug=lessons_slug, patterns_slug=patterns_slug
    )


@_tool(WRITE)
def workflow_trace_mine(
    trace_slug: str,
    patterns: list[dict] | None = None,
    lessons: list[dict] | None = None,
    session_slug: str | None = None,
) -> dict:
    """
    Turn a completed WorkflowTrace into reusable Pattern/Lesson Memory nodes.

    Call with no ``patterns``/``lessons`` first — returns the trace itself
    (title, description, outcome) plus every session summary from its project,
    the raw material to mine for reusable knowledge. Review that, then call
    again with the patterns/lessons you propose to persist them: each becomes
    a ``Memory`` node, gets an ``Informed`` edge back to the trace's project,
    and its slug is appended to the trace's ``lessons_slug``/``patterns_slug``
    fields.

    These mined memories are read by other agents for self-improvement, but
    are equally a corpus of worked examples for people onboarding onto this
    system — write ``title``/``content`` so a newcomer unfamiliar with the
    project can follow the reasoning, not just a terse note for a future agent.

    Parameters
    ----------
    trace_slug:
        The ``wt-`` slug of the trace to mine.
    patterns:
        Proposed pattern memories to create on this call. Each dict needs
        ``title`` and ``content``; may also include ``repo``, ``language``,
        ``tags``, and ``all_repos`` (``true`` stores it under no repo, as on
        ``memory_store``; not with ``repo``).
    lessons:
        Proposed lesson memories to create on this call. Each dict needs
        ``title`` and ``content``; may also include ``repo``, ``severity``,
        ``tags``, and ``all_repos`` (as for ``patterns``).
    session_slug:
        The ``ws-`` handle from ``workflow_session_start``, recorded as the
        provenance of every memory mined on this call — see ``memory_store``.

    Returns
    -------
    Without proposals: ``{"trace": ..., "sessions": [...]}``.
    With proposals: ``{"created_patterns": [...], "created_lessons": [...]}``
    — the slugs of the memories just created.
    """
    rows = client.read("read.gq", "get_trace", {"slug": trace_slug})
    if not rows:
        return {"slug": trace_slug, "error": "no such trace"}
    trace = rows[0]

    if isinstance(patterns, dict):
        patterns = [patterns]
    if isinstance(lessons, dict):
        lessons = [lessons]

    if patterns is None and lessons is None:
        sessions = _project_sessions(trace["project_slug"])
        return {"trace": trace, "sessions": sessions}

    for label, specs in (("pattern", patterns), ("lesson", lessons)):
        for spec in specs or []:
            if (
                not isinstance(spec, dict)
                or "title" not in spec
                or "content" not in spec
            ):
                raise ValueError(
                    f"Each proposed {label} must be a dict containing 'title' and 'content', got {spec!r}"
                )
            if not isinstance(spec.get("all_repos", False), bool):
                raise TypeError(
                    f"A proposed {label}'s all_repos must be true or false, got {spec['all_repos']!r}"
                )
            _check_scope(spec.get("repo"), spec.get("all_repos", False))

    created_patterns = [
        _store_memory(
            "pattern",
            spec["title"],
            spec["content"],
            repo=spec.get("repo"),
            language=spec.get("language"),
            tags=spec.get("tags"),
            session_slug=session_slug,
            all_repos=spec.get("all_repos", False),
        )["slug"]
        for spec in patterns or []
    ]
    created_lessons = [
        _store_memory(
            "lesson",
            spec["title"],
            spec["content"],
            repo=spec.get("repo"),
            severity=spec.get("severity"),
            tags=spec.get("tags"),
            session_slug=session_slug,
            all_repos=spec.get("all_repos", False),
        )["slug"]
        for spec in lessons or []
    ]

    # One commit for every trailing write, not N+1: an `Informed` edge per
    # mined memory plus the trace's own annotation update used to be N+1
    # separate commits after the (unavoidably separate, one per row)
    # `_store_memory` calls above.
    steps: list[_Step] = [
        ("mutations.gq", "link_informed", {"from": trace["project_slug"], "to": slug})
        for slug in (*created_patterns, *created_lessons)
    ]
    if created_patterns or created_lessons:
        _invalidate_edge_index()  # Informed feeds corroboration

    annotate = _annotate_trace_step(
        trace_slug,
        lessons_slug=created_lessons or None,
        patterns_slug=created_patterns or None,
    )
    if annotate is not None:
        steps.append(annotate[0])
    client.change_many(steps)

    return {"created_patterns": created_patterns, "created_lessons": created_lessons}


def _blocked_by_steps(
    slug: str, current: dict, add: list[str], remove: list[str], now: str
) -> tuple[list[_Step], list[_Step]]:
    """The edge writes and ``blocked_by`` sync for ``workflow_project_update``.

    An added blocker's edge is written even when ``blocked_by`` already names
    it, so a project whose edge went missing gets it back. A removed one's edge
    is deleted only when it exists, since the delete is matched on both
    endpoints and a no-op delete would still cost a write. A slug in both
    lists is removed, so it is not linked first.

    :param slug: The blocked project.
    :param current: Its row, as read for this update.
    :param add: Blocker slugs to add.
    :param remove: Blocker slugs to remove, applied after ``add``.
    :param now: The update's timestamp.
    :returns: The edge deletes, which need a commit of their own, and the
        inserts and updates for the update's main commit.
    :rtype: tuple[list[_Step], list[_Step]]
    """
    dropped = set(remove)
    unlinks: list[_Step] = []
    for blocker in dict.fromkeys(remove):
        out = client.read("read.gq", "project_blocks_to_slugs", {"from": blocker})
        if slug in {r["slug"] for r in out}:
            unlinks.append(
                ("mutations.gq", "unlink_project_blocks", {"from": blocker, "to": slug})
            )
    steps: list[_Step] = [
        ("mutations.gq", "link_project_blocks", {"from": blocker, "to": slug})
        for blocker in dict.fromkeys(add)
        if blocker not in dropped
    ]
    existing = current.get("blocked_by") or []
    blocked_by = [
        b
        for b in [*existing, *(a for a in dict.fromkeys(add) if a not in existing)]
        if b not in dropped
    ]
    if blocked_by != existing:
        steps.append(
            (
                "mutations.gq",
                "update_workflow_project_blocked_by",
                {"slug": slug, "blocked_by": blocked_by or None, "updated_at": now},
            )
        )
    return unlinks, steps


def _project_blockers(blocked_by: list[str]) -> list[dict]:
    """``{slug, title, status, phase}`` for each blocker, in ``blocked_by`` order."""
    if not blocked_by:
        return []
    by_slug = {
        r["slug"]: r
        for r in client.read(
            "read.gq", "get_workflow_projects_by_slugs", {"slugs": blocked_by}
        )
    }
    return [
        {k: by_slug[b].get(k) for k in ("slug", "title", "status", "phase")}
        for b in blocked_by
        if b in by_slug
    ]


def _project_blocker_status(blocker_slug: str, status_cache: dict[str, str]) -> str:
    """Return the status of a blocking project, using a cache to avoid repeated reads."""
    if blocker_slug in status_cache:
        return status_cache[blocker_slug]
    fetched = client.read(
        "read.gq", "get_workflow_project_by_slug", {"slug": blocker_slug}
    )
    status = fetched[0].get("status", "completed") if fetched else "completed"
    status_cache[blocker_slug] = status
    return status


def _project_is_ready(p: dict, status_cache: dict[str, str]) -> bool:
    """True when a project has no incomplete upstream blockers."""
    blocked_by = p.get("blocked_by") or []
    return all(
        _project_blocker_status(b, status_cache) == "completed" for b in blocked_by
    )


def _open_session_for_key(project_slug: str, session_id: str) -> dict | None:
    """The still-open session already recorded for this (project, session_id).

    "Still open" — ``ended_at`` unset — is deliberately narrower than the pair
    alone. The pair is *not* unique in practice: one ``$CLAUDE_SESSION_ID``
    routinely spans several working stints, each closed with its own summary
    (the corpus has clusters of eight such sessions, each a distinct piece of
    work). Keying idempotency on the pair alone would fold those into one node
    and destroy seven summaries. A retry, reconnect or replica failover, by
    contrast, always re-fires *before* the first call was ended — so an open
    session with the same pair is the duplicate this must not mint, and a closed
    one is a finished stint this must not touch.

    Sessions already flagged by ``witan migrate dedupe-sessions`` are skipped;
    the newest open match wins if somehow several survive.
    """
    rows = client.read(
        "read.gq",
        "sessions_for_key",
        {"project_slug": project_slug, "session_id": session_id},
    )
    open_rows = [
        r for r in rows if not r.get("ended_at") and not r.get("superseded_by")
    ]
    return open_rows[-1] if open_rows else None


def _dedupe_open_sessions(
    project_slug: str, session_id: str, slug: str, started_at: str
) -> tuple[str, str]:
    """Collapse open sessions a concurrent start raced into existence.

    The check-then-insert above is not atomic: two starts for one
    (project, session_id) — a client retrying while the first request is still
    in flight, or two replicas handling the same retry — can both find no open
    session and both insert. The engine can't arbitrate that the way it does for
    ``task_claim``: optimistic concurrency detects competing writes to *one*
    row, and these are two rows under two freshly-minted slugs.

    So resolve it after the fact. Writes serialize through the store, and a
    reader sees every write that preceded it, so the racer who inserted second
    necessarily sees both rows. It keeps the earliest-started as canonical and
    supersedes the rest — a rule both racers compute identically, so they
    converge on the same handle no matter which of them observes the collision.
    Returns the (possibly reassigned) slug and its start time.

    Costs one extra read per *new* session; the re-entrant path never reaches
    here. Best-effort: a failure to read or mark leaves the duplicate for
    ``witan migrate dedupe-sessions``, and must not fail the session start.
    """
    try:
        rows = client.read(
            "read.gq",
            "sessions_for_key",
            {"project_slug": project_slug, "session_id": session_id},
        )
    except RuntimeError:
        return slug, started_at

    open_rows = [
        r for r in rows if not r.get("ended_at") and not r.get("superseded_by")
    ]
    if len(open_rows) < 2:
        return slug, started_at

    canonical = min(open_rows, key=lambda r: r.get("started_at") or "")
    for row in open_rows:
        if row["slug"] != canonical["slug"]:
            try:
                client.change(
                    "mutations.gq",
                    "update_workflow_session_superseded",
                    {"slug": row["slug"], "superseded_by": canonical["slug"]},
                )
            except RuntimeError:
                pass
    return canonical["slug"], canonical.get("started_at") or started_at


def _fanout_steps(slug: str, changes: dict) -> list[_Step]:
    """One ``update_workflow_session_<field>`` step per fan-out field in
    ``changes`` that is not ``None``.

    Writing only the given fields, rather than a whole row merged over a read,
    means a field another writer set since (an end's ``crashed``) is never
    overwritten with the value read before it.
    """
    return [
        (
            "mutations.gq",
            f"update_workflow_session_{field}",
            {"slug": slug, field: value},
        )
        for field, value in changes.items()
        if value is not None
    ]


@_tool(WRITE_IDEMPOTENT)
def workflow_session_start(
    project_slug: str,
    session_id: str,
    phase: WorkflowPhase,
    repo: str | None = None,
    branch: str | None = None,
    tags: list[str] | None = None,
    all_repos: bool = False,
    task_slug: str | None = None,
    runner: str | None = None,
    harness: str | None = None,
    mode: SessionMode | None = None,
    harness_session_ref: str | None = None,
    host: str | None = None,
    cwd: str | None = None,
    state: SessionState | None = None,
    event_log: str | None = None,
) -> dict:
    """
    Link the current agent session to a workflow project.

    Call at the start of a session contributing to a tracked project; the
    injected context names the ``project_slug``. Returns a handle
    (``session_slug``, ``project_slug``, ``phase``, ``session_id``,
    ``started_at``): pass ``session_slug`` to ``workflow_session_end``.

    Re-entrant: while the session for this (``project_slug``, ``session_id``)
    is open, a repeat returns the same handle with ``existed: true``, merging
    any new ``repo``, ``tags`` and fan-out fields; ``phase`` stays as first
    set. After it ends, the same ``session_id`` starts a fresh session. Also
    links your branch to the project when a repo and branch are known.

    ``task_slug`` through ``event_log`` are for a ``witan runner`` starting a
    session to work one task; an agent linking its own session omits them.
    ``workflow_session_update`` changes them while the session runs.

    Parameters
    ----------
    project_slug:
        The ``wp-`` slug of the project this session belongs to.
    session_id:
        Your agent session id; see instructions.
    phase:
        The phase this session is working in.
    repo:
        Repo scoping; see instructions.
    branch:
        Your git branch. witan's CLI proxy fills it in; under local stdio it
        defaults to the server's checkout.
    tags:
        Optional tags.
    all_repos:
        Record the session under no repo; see instructions.
    task_slug:
        The ``tk-`` task a runner started this session to work.
    runner:
        A label for the runner and slot that launched the session. Not a
        hostname; ``host`` is.
    harness:
        The coding harness running it, e.g. ``claude`` or ``pi``.
    mode:
        ``oneshot`` (one prompt run to completion), ``resume`` (continues an
        earlier harness session) or ``live`` (takes input while running).
    harness_session_ref:
        The harness's own session id, which resumes it on the same host.
    host:
        Hostname the harness runs on. A harness keeps its sessions per host,
        so only this host can resume the session.
    cwd:
        The worktree path the harness runs in. A harness also keeps its
        sessions per working directory, so a resume has to run here.
    state:
        Where the session's process is: ``starting``, ``running``, or
        ``exited``/``crashed``/``cancelled`` once it stopped.
    event_log:
        Path or URI of the session's JSONL event log on the runner's host.
    """
    # The handle is the only thing tying start to end: the protocol carries no
    # session state and consecutive calls may land on different replicas, which
    # is also why the call is re-entrant (a hook retry or failover must not mint
    # a second session). Two simultaneous starts can both insert, since check
    # and insert are not atomic; `_dedupe_open_sessions` resolves that right
    # after, and both racers return the same handle. The CodeBranch upsert
    # (schema.pg § Code Branches) is best-effort and never fails the start.
    now = now_iso()
    detected_repo = _scope(repo, all_repos)
    existing = _open_session_for_key(project_slug, session_id)
    fanout = {
        "task_slug": task_slug,
        "runner": runner,
        "harness": harness,
        "mode": mode,
        "harness_session_ref": harness_session_ref,
        "host": host,
        "cwd": cwd,
        "state": state,
        "event_log": event_log,
    }

    # ONE commit for everything this call writes. Each of the four writes below
    # used to be its own `mutate` — insert+edge, the project's repo set, the
    # CodeBranch upsert, the ForProject edge — and against the deployed store
    # each costs ~3.5-4s, so a session start could spend 14-16s of ToolHive's
    # 30s deadline before another user contended for anything. They are
    # independent rows with no read-back between them, which is exactly the
    # shape `change_many` exists for.
    steps: list[_Step] = []

    if existing:
        slug = existing["slug"]
        # Merge, never clear: a repeat call that omits repo/tags must not wipe
        # what the first one recorded.
        merged_repo = detected_repo or existing.get("repo")
        merged_tags = list(
            dict.fromkeys([*(existing.get("tags") or []), *(tags or [])])
        )
        if merged_repo != existing.get("repo") or merged_tags != (
            existing.get("tags") or []
        ):
            steps.append(
                (
                    "mutations.gq",
                    "update_workflow_session_meta",
                    {"slug": slug, "repo": merged_repo, "tags": merged_tags or None},
                )
            )
        # Only the fields this call changes, so a retry cannot write back a
        # field an end recorded after `existing` was read.
        steps += _fanout_steps(
            slug,
            {
                field: value
                for field, value in fanout.items()
                if value != existing.get(field)
            },
        )
        phase = existing.get("phase") or phase
        started_at = existing.get("started_at") or now
    else:
        slug = _make_slug("workflow_session", project_slug)
        started_at = now
        steps += [
            (
                "mutations.gq",
                "insert_workflow_session",
                {
                    "slug": slug,
                    "project_slug": project_slug,
                    "session_id": session_id,
                    "repo": detected_repo,
                    "phase": phase,
                    "summary": "",
                    "author": _current_author(),
                    "tags": tags,
                    "started_at": now,
                    **fanout,
                },
            ),
            (
                "mutations.gq",
                "link_belongs_to",
                {"from": slug, "to": project_slug},
            ),
        ]

    # Accrete this session's repo into the project's repo set, so a project's
    # association grows as it's worked across repos without explicit declaration.
    if detected_repo:
        project_rows = client.read(
            "read.gq", "get_workflow_project", {"slug": project_slug}
        )
        if project_rows:
            current = _project_repos(project_rows[0])
            if detected_repo not in current:
                steps.append(
                    (
                        "mutations.gq",
                        "update_workflow_project_repos",
                        {
                            "slug": project_slug,
                            "repos": _merge_repos(current, detected_repo),
                            "updated_at": now,
                        },
                    )
                )

    steps += _code_branch_steps(detected_repo, branch=branch, project_slug=project_slug)

    # Empty only when there is nothing to say: a re-entrant call with no meta
    # change, no new repo for the project, and no checkout to track. A
    # re-entrant call ON a git branch still writes — the CodeBranch liveness
    # touch — so this guard is not a "nothing changed" fast path.
    if steps:
        client.change_many(steps)

    # AFTER the commit, and only for a new session: the dedupe reads
    # `sessions_for_key` and has to see this insert plus any racer's, so it
    # cannot join the batch above — a read cannot observe a write that has not
    # committed. This is why the floor here is one commit and not zero.
    if not existing:
        slug, started_at = _dedupe_open_sessions(project_slug, session_id, slug, now)

    handle = {
        "session_slug": slug,
        "project_slug": project_slug,
        "phase": phase,
        "session_id": session_id,
        "started_at": started_at,
        "existed": existing is not None,
    }
    # Convenience only, and only when the server is the user's own stdio process:
    # then it shares a filesystem with the Stop hook, so it can park the handle
    # itself and a bare `workflow_session_start` tool call still auto-closes. A
    # deployed replica shares nothing with the hook — the client persists the
    # returned handle instead (``witan session start``). See ``session_state``.
    if _is_local_stdio():
        session_state.write_handle(session_id, handle)

    return handle


@_tool(DESTRUCTIVE_IDEMPOTENT)
def workflow_session_update(
    session_slug: str,
    state: SessionState | None = None,
    harness_session_ref: str | None = None,
    event_log: str | None = None,
) -> dict:
    """
    Record a running fan-out session's progress.

    For a ``witan runner``: the harness's process changes state and reports its
    own session id after ``workflow_session_start`` has already been called.
    Only the fields passed change; omitted ones keep their stored value.
    ``host`` and ``cwd`` are set by ``workflow_session_start`` only, since a
    session cannot move hosts or worktrees. Works on an ended session too, since a Stop hook may close the session
    before its runner sees the process exit. Returns the session's fan-out
    fields as stored after the update.

    Parameters
    ----------
    session_slug:
        The ``ws-`` slug returned by ``workflow_session_start``.
    state:
        ``starting``, ``running``, ``exited``, ``crashed`` or ``cancelled``.
    harness_session_ref:
        The harness's own session id, once the harness has reported it.
    event_log:
        Path or URI of the session's JSONL event log on the runner's host.
    """
    # Write first, read after: the read only reports what is stored, so no
    # field is ever written back from it.
    steps = _fanout_steps(
        session_slug,
        {
            "state": state,
            "harness_session_ref": harness_session_ref,
            "event_log": event_log,
        },
    )
    if steps:
        client.change_many(steps)
    rows = client.read("read.gq", "get_workflow_session_fanout", {"slug": session_slug})
    if not rows:
        raise MissingReference(
            "workflow_session_update", "WorkflowSession", session_slug
        )
    return {
        "session_slug": session_slug,
        **{field: rows[0].get(field) for field in _FANOUT_FIELDS},
    }


@_tool(DESTRUCTIVE)
def workflow_session_end(
    session_slug: str,
    summary: str,
    tools_used: list[str] | None = None,
    files_changed: list[str] | None = None,
    state: SessionState | None = None,
) -> dict:
    """
    Close the current session with a summary of work accomplished.

    Call this before ending a session to produce a high-quality corpus record.
    The ``Stop`` hook will auto-close sessions that did not call this, but
    with a summary it can only derive from what was recorded (tasks claimed
    and closed, memories stored, commits, uncommitted files), not why.

    For best corpus quality, write a summary that includes:
    - What was done this session
    - What remains for the next session
    - Any blockers or decisions made

    Parameters
    ----------
    session_slug:
        The ``ws-`` slug returned by ``workflow_session_start`` (its
        ``session_slug`` field). Not the agent's own session id
        (``$CLAUDE_SESSION_ID`` and the like): this tool takes no
        ``session_id`` parameter.
    summary:
        Description of what was accomplished and what remains. It is injected
        into later sessions' context and read by people, so name tasks by
        title and PR, not by slug or its hex suffix.
    tools_used:
        List of tool names used. e.g. ``["Edit", "Bash", "Read"]``.
    files_changed:
        List of file paths modified in this session.
    state:
        For a fan-out session, how its process stopped: ``exited``,
        ``crashed`` or ``cancelled``. Omit it to leave the state as it is.
    """
    now = now_iso()
    steps: list[_Step] = [
        (
            "mutations.gq",
            "update_workflow_session_end",
            {
                "slug": session_slug,
                "summary": summary,
                "tools_used": tools_used,
                "files_changed": files_changed,
                "ended_at": now,
            },
        )
    ]
    if state is not None:
        if state not in _TERMINAL_SESSION_STATES:
            msg = (
                f"workflow_session_end: state must be one of "
                f"{sorted(_TERMINAL_SESSION_STATES)}, got {state!r}"
            )
            raise ValueError(msg)
        steps += _fanout_steps(session_slug, {"state": state})
    client.change_many(steps)

    # Drop the local handle so the Stop hook doesn't re-close this session.
    # Local-stdio only — a deployed replica would be scanning its own container's
    # temp dir, where the client's handle was never written; the client clears
    # its own copy (``witan session end`` / ``witan session-checkpoint``).
    if _is_local_stdio():
        session_state.clear_handle_for_slug(session_slug)

    return {"session_slug": session_slug, "ended_at": now}


def _ended_at_or_after(ended_at: str | None, since: datetime) -> bool:
    """Whether a session falls inside a ``since`` window.

    An open session (no ``ended_at``) is always in: it is running now, so no
    window that reaches the present can exclude it, and dropping it would hide
    exactly the sessions a live view exists to show.

    A naive ``ended_at`` is read as UTC, the same tolerance
    ``readiness.lease_expired`` extends for the same reason: a legacy or
    hand-edited row can lack the offset, and comparing it against an aware one
    raises ``TypeError`` rather than answering.

    An unparseable ``ended_at`` is kept rather than dropped. A malformed
    stored timestamp is a visible oddity when it shows up; silently vanishing
    from every windowed read is not. The CALLER's ``since`` gets the opposite
    treatment and is parsed once, by the caller — see ``workflow_session_list``.
    """
    if not ended_at:
        return True
    try:
        return parse_timestamp(ended_at) >= since
    except (ValueError, TypeError):
        return True


def _parse_since(since: str) -> datetime:
    """Parse a caller's window bound, loudly.

    Separate from the per-row parse so a bad value is one error rather than a
    silently empty filter: the comparison runs per row, and swallowing a bad
    ``since`` there would make every row compare true.
    """
    try:
        return parse_timestamp(since)
    except (ValueError, TypeError):
        msg = f"since must be an ISO timestamp, got {since!r}"
        raise ValueError(msg) from None


@_tool(READ)
def workflow_session_list(
    project_slug: str | None = None,
    open_only: bool = False,
    include_superseded: bool = False,
    since: str | None = None,
    task_slug: str | None = None,
) -> list[dict]:
    """
    List workflow sessions, newest last.

    Mainly for finding sessions that leaked open (the agent died, or its Stop
    hook could not reach the graph). An open session skews its project's
    corpus trace and drives the context hook's staleness nag. ``witan session
    sweep`` closes them in bulk.

    Parameters
    ----------
    project_slug:
        Restrict to one project's sessions. Omit for every project.
    open_only:
        Only sessions with no ``ended_at``. Superseded sessions are excluded.
    include_superseded:
        Keep rows superseded by ``witan migrate dedupe-sessions``.
    since:
        ISO timestamp: sessions that ended at or after it, plus every open
        one. An unparseable value, ``""`` included, raises ``ValueError``.
    task_slug:
        Restrict to the sessions a runner started to work this ``tk-`` task,
        with their fan-out fields. Combines with ``project_slug``.
    """
    # An open session inflates the trace's session_count, adds its phase with
    # nothing recorded, and cannot extend `duration` (max(ended_at)). `since`
    # refuses what it cannot parse because `since="last week"` silently
    # returning every session is the unbounded read it exists to stop. The
    # filter runs in Python (read.gq cannot compare a DateTime), so it bounds
    # the response, not the store read.
    # `is not None`, not truthiness: an explicit `since=""` would otherwise
    # skip the filter silently, which is the behaviour this parameter's
    # "unparseable values raise" promise exists to rule out. Omitted stays
    # omitted; supplied-and-empty is a bad value and says so.
    since_at = _parse_since(since) if since is not None else None
    if task_slug:
        # Filters ON task_slug, so put the column back as the project branch
        # below does for project_slug.
        rows = [
            {**r, "task_slug": task_slug}
            for r in client.read(
                "read.gq", "list_sessions_by_task", {"task_slug": task_slug}
            )
            if not project_slug or r["project_slug"] == project_slug
        ]
    elif project_slug:
        rows = client.read(
            "read.gq", "list_sessions_by_project", {"project_slug": project_slug}
        )
        # That query filters ON project_slug so it doesn't return the column.
        # Put it back, so a caller sees one row shape either way.
        rows = [{**r, "project_slug": project_slug} for r in rows]
    else:
        rows = client.read("read.gq", "list_all_sessions", {})
    if not include_superseded:
        rows = [r for r in rows if not r.get("superseded_by")]
    if open_only:
        rows = [r for r in rows if not r.get("ended_at")]
    if since_at:
        rows = [r for r in rows if _ended_at_or_after(r.get("ended_at"), since_at)]
    return rows


# ── Task Tracking Tools ───────────────────────────────────────────
#
# A dependency-aware tracker living in the same graph as memory and workflow.
# Tasks are hierarchical (epic → sub-issue via `parent`) and can block one
# another; `task_ready` surfaces open tasks whose blockers are all closed.

TaskType = Literal["bug", "feature", "task", "chore", "epic"]
TaskStatus = Literal["open", "in_progress", "blocked", "closed"]
TaskPriority = Literal["p0", "p1", "p2", "p3"]
TaskLinkKind = Literal["blocks", "parent", "discovered_from", "addresses"]
TaskOutcomeKind = Literal["ready_for_review", "needs_human", "cannot_proceed"]

_PRIORITY_ORDER = {"p0": 0, "p1": 1, "p2": 2, "p3": 3}

# Upper bound on an explicit `task_list` limit, and the ceiling
# `workflow_project_status` counts ready work up to. Matches the literal cap in
# the `*_uncapped` queries, so asking for more than the query can return is a
# ValueError rather than a silently short answer.
_MAX_TASK_LIMIT = 10000


def _with_ui_url(record: dict, url: str | None) -> dict:
    """``record`` with ``ui_url`` set to ``url``, or unchanged when there is none."""
    return {**record, "ui_url": url} if url else record


def _with_lease_flag(row: dict) -> dict:
    """Stamp ``lease_expired`` onto an ``in_progress`` row; pass anything else through.

    "Who is holding a stale claim" needs the SERVER's rule, not a copy of it.
    `readiness.status_pickable` is that rule for `in_progress` — including the
    `updated_at` fallback for a row with no `claimed_at` — and it is what
    `task_ready` already decides reclaimability with, so a UI reading this flag
    and the board reading `task_ready` can never disagree.

    Deriving it in the browser was the alternative and it drifts: the lease
    window is `readiness.claim_lease_seconds()`, and a client copy of that
    constant goes stale the day the server's changes. Inferring it from
    `task_ready` membership does not work either — an `in_progress` task whose
    lease lapsed while it still has an open blocker never appears in Ready
    (`readiness.is_ready` requires every blocker closed), and that is exactly
    the abandoned-and-blocking case worth seeing.

    Only `in_progress` carries the key. On any other status a lease is not a
    thing that exists, and a `false` there would read as "claim still live".
    """
    if row.get("status") != "in_progress":
        return row
    return {**row, "lease_expired": readiness.status_pickable(row)}


def _task_statuses(slugs: Iterable[str]) -> dict[str, str | None]:
    """Status of each task in ``slugs``. A slug with no task is absent."""
    rows = _read_by_slugs("task_statuses", list(dict.fromkeys(slugs)))
    return {r["slug"]: r.get("status") for r in rows}


def _unblock_dependents() -> list[str]:
    """Flip ``blocked`` tasks back to ``open`` once all their blockers are closed.

    Called after a task closes, so ``task_list`` status stays truthful, and
    before ``task_claim`` refuses a ``blocked`` task. Sweeps every repo, because
    a dependent often lives in a different repo from its blocker.

    Returns the slugs it could not sweep because their fenced write exhausted
    its retries. One dependent's contention must not abort the rest, and must
    not reach ``task_close``'s caller as an error: the close itself has already
    committed by the time this runs. A dependent left ``blocked`` with every
    blocker closed is still ready (``readiness.status_pickable``), and the next
    sweep (any close, or a claim of that task) retries it.
    """
    blocked = client.read("read.gq", "list_blocked_tasks", {})
    status_by_slug = {r["slug"]: r.get("status") for r in blocked}
    status_by_slug.update(
        _task_statuses(
            b
            for r in blocked
            for b in r.get("blocked_by") or []
            if b not in status_by_slug
        )
    )

    def reopen_if_unblocked(current: dict) -> dict | None:
        # Decided again on the row the write is fenced on: by now the task may
        # have been closed, claimed or re-blocked by someone else.
        if current.get("status") != "blocked":
            return None
        blockers = current.get("blocked_by") or []
        statuses = _task_statuses(blockers) if blockers else {}
        if all(statuses.get(b, "closed") == "closed" for b in blockers):
            return {"status": "open"}
        return None

    # A blocker that no longer exists does not hold anything back.
    unswept: list[str] = []
    for r in blocked:
        blockers = r.get("blocked_by") or []
        if all(status_by_slug.get(b, "closed") == "closed" for b in blockers):
            try:
                _update_task(r["slug"], reopen_if_unblocked)
            except WriteContention:
                logger.warning(
                    "witan.unblock_dependents.contention", task_slug=r["slug"]
                )
                unswept.append(r["slug"])
    return unswept


def _with_unswept_warning(task: dict, unswept: list[str]) -> dict:
    """``task`` plus a warning naming the dependents a sweep could not reopen."""
    if not unswept:
        return task
    return {
        **task,
        "warning": (
            f"{task['slug']} is closed, but {len(unswept)} dependent(s) are still "
            f"marked blocked because concurrent writes refused the update: "
            f"{', '.join(unswept)}. Every blocker of each is closed, so task_ready "
            "already lists them; the next close, or a claim of one "
            "of them, reopens it."
        ),
    }


#: A task row change, or a function computing one from the row the write is
#: fenced on (``None`` for "nothing to change").
_TaskChanges = dict | Callable[[dict], dict | None]
_ExtraSteps = list[_Step] | Callable[[], list[_Step]]


def _update_task(
    slug: str,
    changes: _TaskChanges,
    *,
    extra_steps: _ExtraSteps | None = None,
    default_if_missing: dict[str, Callable[[], object]] | None = None,
    require: Callable[[dict], None] | None = None,
    fenced_steps: Callable[[dict], list[_Step]] | None = None,
) -> dict | None:
    """Read a task, merge ``changes`` over its mutable fields, write it back.

    Mirrors the read-merge-write pattern documented for ``update_memory`` so we
    avoid per-field update queries. Returns the updated node, or ``None`` when
    the task did not exist (nothing was written).

    ★ EVERY WRITE IS FENCED ON THE READ IT MERGED FROM. ``update_task`` sets
    the whole row, so a write merged from a stale read puts the stale values
    of every field back, not only the ones the caller changed: a description
    edit that read the row before a claim landed would reopen the task and
    clear the holder. The write therefore states the read's
    ``graph_commit_id`` as its precondition (omnigraph's
    ``/mutate/if-graph-commit``, the CLI's ``--if-commit``) and is refused,
    having changed nothing, if anything committed since. A refusal re-reads and
    merges again, up to ``_TASK_WRITE_MAX_ATTEMPTS`` times, then raises
    :class:`~witan_core.omnigraph.WriteContention`. Both transports report the
    read's commit on omnigraph 0.13, so a read without one raises rather than
    sending the write unconditionally.

    ``changes`` may be a function of the row. A caller whose change depends on
    the row's current values (``task_link`` appending to ``blocked_by``)
    passes one, so the decision is made again on each attempt's read rather
    than once on a read the fence does not cover. Returning ``None`` changes
    nothing; ``extra_steps`` are still written, fenced the same way.

    ``require`` is called with the row each attempt read, before anything is
    written, and raises to refuse the write. It decides on the same snapshot
    the precondition names, so a write that then succeeds proves the row still
    looked that way when it landed. ``task_claim`` checks claimability here.

    ``fenced_steps`` is called with the row, after ``require``, and returns
    more steps for the same commit. Its reads are covered by the fence, which
    is what linking a tracker item needs (:func:`_ref_steps`).

    ``extra_steps`` ride in the SAME commit as the update — for a caller whose
    change is one logical edit spanning a row and an edge. ``task_update`` with
    a ``parent`` is that caller: it used to write the row, then the ParentOf
    edge, then the row again to record ``parent_slug``, which is three Lance
    commits (~3.5-4s each deployed) for one edit. They also cannot be seen
    half-applied now, which is the more important half: the edge and the
    ``parent_slug`` field are two encodings of one fact.

    ``extra_steps`` may also be a function of no arguments, called at the
    start of each attempt, BEFORE the fenced read. ``task_claim`` passes one:
    its CodeBranch steps are built from reads (insert vs. touch, whether the
    WorksOn edge exists). Those reads stay outside the fence window on
    purpose. The precondition is the whole graph head, so every read between
    the fenced read and the commit widens the interval in which any write
    anywhere refuses the attempt. The cost is that the steps can be one
    commit staler than the row: a rival that creates the same CodeBranch in
    between makes our ``insert_code_branch`` land on an existing key, which
    omnigraph 0.13 upserts (``created_at`` moves by that gap), and a WorksOn
    re-insert upserts the same way. A refused attempt rebuilds them, so the
    reads are repeated only when the fence refuses.

    A missing task still writes NOTHING, extras included — the early return
    below happens before any step is issued.

    ``default_if_missing`` fills a field ONLY from the read this attempt just
    took, never from a value a caller precomputed earlier: ``task_update``'s
    ``assignee`` gap-fill must not overwrite a holder that a ``task_claim``
    set after the caller decided there was none.
    """
    return _retry_fenced(
        lambda: _update_task_once(
            slug,
            changes,
            extra_steps=extra_steps,
            default_if_missing=default_if_missing,
            require=require,
            fenced_steps=fenced_steps,
        ),
        f"{slug} was not updated: {_TASK_WRITE_MAX_ATTEMPTS} attempts each found "
        "the graph changed since the task was read. Nothing was written; retry "
        "once the other writers are done.",
    )


def _update_task_once(
    slug: str,
    changes: _TaskChanges,
    *,
    extra_steps: _ExtraSteps | None,
    default_if_missing: dict[str, Callable[[], object]] | None,
    require: Callable[[dict], None] | None,
    fenced_steps: Callable[[dict], list[_Step]] | None,
) -> dict | None:
    """One fenced attempt of :func:`_update_task`. Raises ``OmnigraphConflict``
    when the store refuses the precondition or another writer moved the head."""
    if callable(extra_steps):
        extra_steps = extra_steps()
    rows, read_commit = client.read_with_commit("read.gq", "get_task", {"slug": slug})
    if not rows:
        return None
    current = rows[0]
    read_commit = _fence_on(read_commit, slug)
    if require is not None:
        require(current)
    if fenced_steps is not None:
        extra_steps = [*(extra_steps or []), *fenced_steps(current)]
    if callable(changes):
        changes = changes(current)
    if changes is None:
        if extra_steps:
            client.change_many(
                extra_steps, surface_conflict=True, if_commit=read_commit
            )
        return current
    if default_if_missing:
        for field, factory in default_if_missing.items():
            if field not in changes and not current.get(field):
                changes = {**changes, field: factory()}
    # ★ `closed_at` AND `first_claimed_at` ARE DERIVED FROM THE MERGED STATUS,
    # not merged field-by-field like everything else below. Both are invariants
    # of status, and deriving them here is what makes them hold for every
    # writer: `task_close`, `task_update`, `task_release` and `task_claim` all
    # funnel through this function, and three of them used to get it wrong.
    #
    # `closed_at` was merged as an ordinary field before this, which made it
    # "when this last closed" rather than "this is closed". `task_release`
    # takes a status that may be `closed` and wrote only status/assignee/
    # claimed_at, producing a closed row with NO close time; a reopen through
    # `task_update` kept the old value, producing an OPEN row carrying one. A
    # timeline cannot draw a bar from either.
    merged_status = changes.get("status", current.get("status"))
    merged_claimed_at = changes.get("claimed_at", current.get("claimed_at"))

    if merged_status != "closed":
        merged_closed_at = None
    elif current.get("status") == "closed" and current.get("closed_at"):
        # ALREADY closed, so neither an unrelated edit nor a retried
        # `task_close` (whose first attempt landed but whose caller saw an
        # error) may re-stamp it.
        merged_closed_at = current.get("closed_at")
    elif changes.get("closed_at"):
        # `task_close` naming its own timestamp.
        merged_closed_at = changes["closed_at"]
    else:
        # ARRIVING at closed. The current value is not carried over even when
        # there is one: a row that was not closed but carries a `closed_at` is
        # precisely what this rule exists to correct, and keeping it would date
        # the close before the work.
        merged_closed_at = now_iso()

    # ★ A LEASE THIS WRITE IS ACTUALLY TAKING, not merely a row that is
    # in_progress. Two writes reach here with `in_progress` and no claim in
    # them: `task_release(status="in_progress")`, which explicitly nulls
    # `claimed_at`, and any unrelated edit to an in_progress row, which merely
    # copies the lease already there. Stamping on either would make
    # `first_claimed_at` mean "noticed while in progress", and on a migrated
    # row it would silently backfill it from `claimed_at` — the substitution
    # this field exists to avoid.
    taking_lease = changes.get("claimed_at") is not None
    merged_first_claimed_at = current.get("first_claimed_at") or (
        changes["claimed_at"]
        if taking_lease and merged_status == "in_progress"
        else None
    )

    # ★ AN OUTCOME BELONGS TO ONE ATTEMPT. `task_record_outcome` writes it and
    # `task_release` clears it, each by naming the fields. Otherwise a write
    # that starts a new attempt clears it (taking a lease, i.e. a claim or a
    # `task_update` to in_progress, or reopening a closed task), and every
    # other write carries it forward, `task_close` included: the branch,
    # commits and check output are the evidence the close rests on.
    if "outcome" in changes:
        merged_outcome = {f: changes.get(f) for f in task_outcome.FIELDS}
    elif taking_lease or (
        current.get("status") == "closed" and merged_status != "closed"
    ):
        merged_outcome = task_outcome.CLEARED
    else:
        merged_outcome = {f: current.get(f) for f in task_outcome.FIELDS}

    merged = {
        "slug": slug,
        "title": changes.get("title", current.get("title")),
        "description": changes.get("description", current.get("description")),
        "type": changes.get("type", current.get("type")),
        "status": changes.get("status", current.get("status")),
        "priority": changes.get("priority", current.get("priority")),
        "repo": changes.get("repo", current.get("repo")),
        "project_slug": changes.get("project_slug", current.get("project_slug")),
        "parent_slug": changes.get("parent_slug", current.get("parent_slug")),
        "blocked_by": changes.get("blocked_by", current.get("blocked_by")),
        "assignee": changes.get("assignee", current.get("assignee")),
        "external_uri": changes.get("external_uri", current.get("external_uri")),
        "tracker_ref": changes.get("tracker_ref", current.get("tracker_ref")),
        "change_refs": changes.get("change_refs", current.get("change_refs")),
        "resolution": changes.get("resolution", current.get("resolution")),
        "symbol_refs": changes.get("symbol_refs", current.get("symbol_refs")),
        "tags": changes.get("tags", current.get("tags")),
        # Stamped on arrival at `closed`, cleared on leaving it. Derived
        # above, because which of the three sources wins depends on the
        # CURRENT status as well as the merged one.
        "closed_at": merged_closed_at,
        "claimed_at": merged_claimed_at,
        # Set once, on the first claim ever, and NEVER cleared: not by a
        # release, not by a close, not by a reopen. `claimed_at` cannot serve
        # this purpose — `task_claim` overwrites it on every lease renewal and
        # `task_release` nulls it, so any task worked longer than one lease has
        # already lost its first claim. It takes the instant of the lease this
        # same write is setting, so a first claim records ONE time rather than
        # two a few milliseconds apart.
        "first_claimed_at": merged_first_claimed_at,
        **merged_outcome,
        "updated_at": now_iso(),
        **screen.UNSCREENED,
        # For the screener, not the graph (`update_task` does not declare it):
        # the classifier sees the author, so an update must show it the same
        # payload the insert did, or a claim re-classifies unchanged text.
        "author": current.get("author"),
    }
    update: _Step = ("mutations.gq", "update_task", merged)
    # ★ THE PRECONDITION IS THE COMMIT FROM THIS ATTEMPT'S OWN READ, not one the
    # caller supplies. `merged` is built from THAT snapshot, so demanding the
    # head has not moved since is exactly "nothing changed under the values I
    # am about to write back". A token from any earlier read would fence the
    # wrong interval. `surface_conflict` turns a refusal into the
    # `OmnigraphConflict` `_update_task` re-reads on, instead of a blind retry
    # of a merge that is already stale.
    client.change_many(
        [update, *(extra_steps or [])], surface_conflict=True, if_commit=read_commit
    )
    return client.read("read.gq", "get_task", {"slug": slug})[0]


@_tool(WRITE)
async def task_create(
    title: str,
    description: str,
    type: TaskType = "task",
    priority: TaskPriority = "p2",
    repo: str | None = None,
    project_slug: str | None = None,
    parent: str | None = None,
    blocked_by: list[str] | None = None,
    discovered_from: list[str] | None = None,
    external_uri: str | None = None,
    symbol_refs: list[str] | None = None,
    tags: list[str] | None = None,
    all_repos: bool = False,
    ctx: Context | None = None,
    tracker_url: str | None = None,
    change_urls: list[str] | None = None,
) -> dict:
    """
    Create a task in the work-coordination graph.

    Tasks are dependency-aware and hierarchical. Use ``parent`` to attach a
    sub-issue to an ``epic`` (or any parent task); use ``blocked_by`` to record
    dependencies so ``task_ready`` can withhold the task until its blockers
    close.

    Returns ``{"slug", "status", "repo", "similar"}``; ``similar`` is up to 3
    existing tasks in any repo and status that match, a soft duplicate check.
    If one is the same work, close this task as a duplicate.

    Parameters
    ----------
    title:
        What the work is, readable on its own beside other repos' tasks. No
        prefix from a spec or plan (``A3:``, ``Phase 1:``); cite the spec
        section by name in the description.
    description:
        Full text of the work.
    type:
        The kind of work; ``epic`` for a parent of sub-issues.
    priority:
        ``p0`` is highest. Drives ``task_ready`` ordering.
    repo:
        Repo scoping; see instructions.
    project_slug:
        ``wp-`` slug of the WorkflowProject this task rolls up to.
    parent:
        ``tk-`` slug of the parent task/epic. Sets the hierarchy edge.
    blocked_by:
        ``tk-`` slugs that must close before this task is ready.
    discovered_from:
        ``tk-`` slugs of tasks during which this work was discovered.
    external_uri:
        A reference URI — e.g. a GitHub issue or PR.
    symbol_refs:
        Symbol ids this task concerns.
    tags:
        Optional free-form tags.
    all_repos:
        Create the task under no repo, so every repo's task reads include it.
    tracker_url:
        The issue (or other URL) this task is the work for. An issue another
        task or project already has is refused; a web link may be shared.
    change_urls:
        Pull requests that deliver this task.
    """
    now = now_iso()
    # Offer to scope the task when nothing is detected; falls back to an
    # unscoped task (today's behavior) under automation / an unsupported client.
    if not all_repos:
        repo = await elicit.repo_or_detect(ctx, repo)
    detected_repo = _scope(repo, all_repos)
    slug = _make_slug("task", _slug_text("insert_task", "title", title, detected_repo))
    tracker = (
        None if tracker_url is None else await _offload(_ref_from_url, tracker_url)
    )
    changes = await _offload(_change_refs_from_urls, change_urls or [])
    # Soft duplicate check (tk-phase-0-bm25-task-search-project-search).
    # Warn-only — never blocks the create — since a lexical hit is a decent
    # duplicate signal but nowhere near certain; the caller decides whether a
    # `similar` hit means "use that one instead."
    similar_query = _similar_task_query(title, description)
    similar = [
        {
            "slug": r["slug"],
            "title": r["title"],
            "status": r["status"],
            "repo": r.get("repo"),
        }
        for r in (
            await _offload(_search_task_rows, similar_query, "", None)
            if similar_query
            else []
        )[:3]
    ]
    # Only "blocked" if a blocker is not already closed — otherwise it's ready
    # now and would never be auto-unblocked.
    status: TaskStatus = "open"
    blocker_statuses = await _offload(_task_statuses, blocked_by or [])
    if any(s != "closed" for s in blocker_statuses.values()):
        status = "blocked"

    # One commit for the task and every edge it arrives with — a task created
    # with a project, a parent and two blockers was five Lance versions. The
    # node is first because each edge below resolves an endpoint against it.
    steps: list[tuple[str, str, dict]] = [
        (
            "mutations.gq",
            "insert_task",
            {
                "slug": slug,
                "title": title,
                "description": description,
                "repo": detected_repo,
                "type": type,
                "status": status,
                "priority": priority,
                "project_slug": project_slug,
                "parent_slug": parent,
                "blocked_by": blocked_by,
                "assignee": None,
                "external_uri": external_uri,
                "tracker_ref": tracker.slug if tracker else None,
                "change_refs": [r.slug for r in changes] or None,
                "author": _current_author(),
                "symbol_refs": symbol_refs,
                "tags": tags,
                "created_at": now,
                "updated_at": now,
                # Both null even when `status` is `in_progress`: a task created
                # in that state has not been claimed, and `claimed_at` has said
                # so since before this field existed.
                "claimed_at": None,
                "first_claimed_at": None,
                **screen.UNSCREENED,
            },
        )
    ]
    if project_slug:
        steps.append(
            (
                "mutations.gq",
                "link_task_belongs_to",
                {"from": slug, "to": project_slug},
            )
        )
    if parent:
        steps.append(("mutations.gq", "link_parent_of", {"from": parent, "to": slug}))
    for blocker in blocked_by or []:
        steps.append(("mutations.gq", "link_blocks", {"from": blocker, "to": slug}))
    for source in discovered_from or []:
        steps.append(
            ("mutations.gq", "link_discovered_from", {"from": slug, "to": source})
        )
    if tracker or changes:
        await _offload(_write_linked, steps, slug, tracker, changes)
    else:
        await _offload(client.change_many, steps)

    return _with_ui_url(
        {
            "slug": slug,
            "status": status,
            "repo": detected_repo,
            "similar": similar,
        },
        ui_routes.task_url(slug),
    )


@_tool(READ)
def task_get(slug: str) -> dict | None:
    """Retrieve a single task by slug. Returns the full node or ``null``.

    The node carries a ``comments`` list — attributed, append-only notes left by
    ``task_comment``, oldest first. READ THEM BEFORE EXECUTING: a comment is how
    another agent says the task's stated premise is wrong without overwriting
    your description, so it is often a correction to the very plan the
    description sets out.

    It also carries ``blocks`` (the tasks this one holds back), ``children``
    and ``branches`` (the ``CodeBranch``es working it), and may carry
    ``lease_expired``, ``live_pr`` and ``ui_url`` (see instructions).

    Parameters
    ----------
    slug:
        The ``tk-`` slug to retrieve.
    """
    # DiscoveredFrom is not included: it has no read query, and nothing has
    # needed it.
    rows = client.read("read.gq", "get_task", {"slug": slug})
    if not rows:
        return None
    # `blocks` and `children` are unguarded on purpose: both touch only `Task`
    # and `Blocks`, which every store that can answer `get_task` already has,
    # so a failure there is a real read failure and should propagate.
    #
    # `branches` is guarded, because `CodeBranch` has the same history
    # `TaskComment` does — a store provisioned before the type was added
    # answers "unknown node type" — and `context.py:353-368` has isolated the
    # identical read for that reason since the type landed. Letting it through
    # would break `task_get` outright on such a store, which is the failure
    # `_task_comments` exists to avoid, reintroduced to add one field.
    children = client.read("read.gq", "list_tasks_by_parent", {"parent_slug": slug})
    blocks = client.read("read.gq", "blocks_to_slugs", {"from": slug})
    return live_pr.tool_result(
        "task_get",
        _with_ui_url(
            {
                **_with_ref_urls(
                    _with_lease_flag(screen.attach(client, "Task", rows)[0])
                ),
                "comments": screen.attach(client, "TaskComment", _task_comments(slug)),
                "blocks": [r["slug"] for r in blocks],
                "children": [
                    {k: c.get(k) for k in ("slug", "title", "status")} for c in children
                ],
                "branches": _task_branches(slug),
            },
            ui_routes.task_url(slug),
        ),
    )


def _task_branches(slug: str) -> list[dict]:
    """The ``CodeBranch``es working a task; ``[]`` if the store has no such type."""
    try:
        return client.read("read.gq", "task_code_branches", {"task_slug": slug})
    except RuntimeError as exc:
        if not _no_such_type(exc, "CodeBranch"):
            raise
        logger.warning(
            "witan.task_branches.unavailable",
            task_slug=slug,
            hint=_schema_hint(_MIGRATE_HINT),
        )
        return []


def _no_such_type(exc: Exception, type_name: str) -> bool:
    """Whether ``exc`` is the store saying it has never heard of ``type_name``.

    Reachable in two ways, neither of them exotic. ``_ensure_graph`` re-applies
    ``schema.pg`` only to a LOCAL store, so a deployed graph provisioned before
    a node type existed answers ``unknown node/edge type``. And a local store
    whose schema has drifted far enough that ``schema apply`` REFUSES the
    migration outright ("removing constraints from 'Task' is not supported")
    never picks up any new type either, silently, since the re-apply is
    best-effort by design.

    Not specific to ``TaskComment``: ``CodeBranch`` has the same history, and
    ``context.py``'s ``code_branch_tasks`` read has guarded against exactly
    this since that type was added.
    """
    message = str(exc).lower()
    return "unknown node" in message and type_name.lower() in message


def _no_comment_type(exc: Exception) -> bool:
    """``_no_such_type`` for ``TaskComment``."""
    return _no_such_type(exc, "TaskComment")


_MIGRATE_HINT = (
    "this store is missing a node type this read needs — run `witan migrate "
    "schema`, and if that refuses the migration, the store needs an "
    "export/re-init"
)


def _task_comments(slug: str) -> list[dict]:
    """A task's comments, oldest first; ``[]`` if the store cannot answer.

    Isolated exactly as the context hook isolates its ``code_branch_tasks``
    read: an unguarded read here would let a store without the type break
    ``task_get`` outright, breaking the whole task surface to add one field to
    it. Only the missing-type case is swallowed — anything else is a real read
    failure and propagates.
    """
    try:
        return client.read("read.gq", "list_task_comments", {"task_slug": slug})
    except RuntimeError as exc:
        if not _no_comment_type(exc):
            raise
        logger.warning(
            "witan.task_comments.unavailable",
            task_slug=slug,
            hint=_schema_hint(_MIGRATE_HINT),
        )
        return []


@_tool(WRITE)
def task_comment(slug: str, body: str) -> dict:
    """
    Leave an attributed, append-only comment ON a task without changing it.

    THIS IS THE TOOL FOR SAYING SOMETHING *ABOUT* SOMEONE ELSE'S TASK. Reach for
    it when you have found a problem with a task you are not executing — its
    premise is wrong, its mechanism cannot fire, the work is already done
    elsewhere. The alternatives are both worse: ``task_update`` overwrites the
    other author's description, and ``task_create`` puts an item that is not
    work into everyone's ready-work list.

    The comment is attributed to you and stamped, and appears in ``task_get`` —
    and, for a task the holder's session is actively working, in their injected
    context. Flat and permanent: no threading, no editing, no deleting.

    NOT for your own execution notes on your own task (that is the task's
    ``description`` or ``resolution``), except the one-line ``checkpoint``
    the witan-task skill has a holder leave after each durable step so a
    cut-off run can resume. And not for reusable repo knowledge (that is
    ``memory_store`` — a comment is read once by one executor).

    Parameters
    ----------
    slug:
        The ``tk-`` slug to comment on.
    body:
        The comment text. Say the thing itself, with evidence — the holder is
        mid-execution and will act on this instead of the description.
    """
    body = body.strip()
    if not body:
        return {"commented": False, "reason": "comment body is empty"}
    task_rows = client.read("read.gq", "get_task", {"slug": slug})
    if not task_rows:
        return {"commented": False, "reason": f"no task {slug!r}"}

    now = now_iso()
    author = _current_author()
    comment_slug = _make_slug(
        "task_comment",
        _slug_text("insert_task_comment", "body", body, task_rows[0].get("repo")),
    )
    # The task's own row is deliberately left untouched — not merely to avoid a
    # second commit. ``status_pickable`` falls back to ``updated_at`` as the
    # lease start for an ``in_progress`` task with no ``claimed_at``, so bumping
    # it here would silently renew a stranger's advisory claim every time
    # somebody commented on their task.
    try:
        client.change(
            "mutations.gq",
            "insert_task_comment",
            {
                "slug": comment_slug,
                "task_slug": slug,
                "body": body,
                "author": author,
                "created_at": now,
                **screen.UNSCREENED,
                # For the write guard, not for the graph: `_repo_of(params)` is
                # how a `[scan.overlay]` table keyed on a repo reaches a node
                # that has no repo of its own. `insert_task_comment` does not
                # declare `$repo` and its insert body does not reference it, so
                # the stored row is unaffected — an undeclared param is ignored
                # rather than rejected. That is engine behaviour rather than a
                # documented guarantee, which is why the end-to-end
                # `task_comment` tests run against the real binary: if a future
                # omnigraph rejects it, they fail here rather than in the field.
                "repo": task_rows[0].get("repo"),
            },
        )
    except RuntimeError as exc:
        # The read side degrades to "no comments", which is indistinguishable
        # from a task nobody has commented on. A write must not degrade the
        # same way: reporting success for text that was never stored is how a
        # correction gets lost. Say what is wrong and what fixes it.
        if not _no_comment_type(exc):
            raise
        return {"commented": False, "reason": _schema_hint(_MIGRATE_HINT)}
    return {
        "commented": True,
        "slug": comment_slug,
        "task_slug": slug,
        "author": author,
        "created_at": now,
    }


def _unfiled_rows(
    all_rows: list[dict], repo_rows: list[dict], include: bool
) -> list[dict]:
    """The rows of ``all_rows`` filed under no repo and not in ``repo_rows``,
    or none when ``include`` is false: a repo-scoped task read's second half."""
    if not include:
        return []
    seen = {r["slug"] for r in repo_rows}
    return [r for r in all_rows if not r.get("repo") and r["slug"] not in seen]


@_tool(READ, app=ui_widgets.app_for("task_list"))
def task_list(
    repo: str | None = None,
    status: TaskStatus | None = None,
    project_slug: str | None = None,
    parent: str | None = None,
    assignee: str | None = None,
    limit: int | None = None,
    all_repos: bool = False,
    include_unfiled: bool = True,
) -> list[dict]:
    """
    List tasks, filtered by repo, status, project, parent, and/or assignee.

    ``project_slug`` and ``parent`` are the primary scope; other filters
    apply on top. ``closed_at`` is set exactly when status is ``closed``.
    ``first_claimed_at`` is the first claim ever and survives release, close
    and reopen; ``claimed_at`` is the current lease.

    Parameters
    ----------
    repo:
        Repo scoping; see instructions.
    status:
        Filter to one status.
    project_slug:
        List the tasks of a WorkflowProject.
    parent:
        List the direct children of a parent task/epic.
    assignee:
        Filter to one holder; ``"@me"`` is you (every session).
    limit:
        Max rows, 1 to 10,000. Omitted: 50 unscoped, all when scoped by repo,
        project or parent. On the default repo scope, rows are this repo's
        then the unscoped ones, so a limit may drop the unscoped ones.
    all_repos:
        List every repo's tasks, in one ``updated_at`` order.
    include_unfiled:
        On the repo scope, also list tasks filed under no repo (the default).
        ``false`` keeps to the repo's own tasks.
    """
    # `limit` is nullable rather than `int = 50` because a plain default would
    # either cap the scoped reads (uncapped today) or make an explicit
    # limit=50 indistinguishable from not asking. `closed_at` rows written
    # before the invariant held are corrected the next time anything writes
    # them; `first_claimed_at` has no backfill.
    if limit is not None and not 1 <= limit <= _MAX_TASK_LIMIT:
        msg = f"limit must be between 1 and {_MAX_TASK_LIMIT}, got {limit}"
        raise ValueError(msg)
    _check_scope(repo, all_repos)
    if assignee == _ME:
        assignee = _holder_identity(_current_author())
    if project_slug:
        rows = client.read(
            "read.gq", "list_tasks_by_project", {"project_slug": project_slug}
        )
    elif parent:
        rows = client.read("read.gq", "list_tasks_by_parent", {"parent_slug": parent})
    elif detected := _scope(repo, all_repos):
        # Include repo-scoped tasks and unscoped (repo=null) tasks. Unscoped
        # tasks were created without git context (e.g. via MCP from a global
        # server) and should be visible regardless of which repo you're in.
        repo_rows = client.read(
            "read.gq",
            "list_tasks_by_repo",
            {"repo": detected, "status": status or None},
        )
        all_rows = client.read("read.gq", "list_tasks_uncapped", {"status": None})
        rows = repo_rows + _unfiled_rows(all_rows, repo_rows, include_unfiled)
    else:
        # The all-repos read is the only one capped in the query, at 50
        # rows — which is why "all repos" silently truncated. An explicit
        # limit swaps in the uncapped twin (same projection and order,
        # `limit 10000`) and slices below.
        rows = client.read(
            "read.gq",
            "list_tasks_uncapped" if limit else "list_tasks",
            {"status": status or None},
        )

    if status:
        rows = [r for r in rows if r.get("status") == status]
    if assignee:
        rows = [r for r in rows if _holder_matches(r.get("assignee"), assignee)]
    if limit is not None:
        # After filtering, so a limit bounds what the caller receives rather
        # than what survives the filters. On the repo-detected branch the rows
        # are repo-scoped ones followed by unscoped ones rather than one
        # `updated_at` ordering, so a limit there keeps this repo's tasks
        # first, which is the useful half of that read.
        rows = rows[:limit]
    return [_with_lease_flag(r) for r in refs.attach(client.read, "Task", rows)]


def _search_task_bm25(params: dict, name: str = "search_tasks") -> list[dict]:
    """One content-then-title BM25 union for the Task search query pair
    ``name`` / ``{name}_title``. Same reasoning as the Memory search pairs
    (§ header note in read.gq).
    """
    rows = list(client.read("read.gq", name, params))
    seen = {r["slug"] for r in rows}
    rows.extend(
        r
        for r in client.read("read.gq", f"{name}_title", params)
        if r["slug"] not in seen
    )
    return rows


# How much of a new task's description joins its title in the duplicate query.
_SIMILAR_QUERY_DESCRIPTION_CHARS = 400


def _similar_task_query(title: str, description: str) -> str:
    """The BM25 query ``task_create``'s soft duplicate check runs.

    Replayed against 42 tasks closed as duplicates in production (2026-11-10),
    with tasks created after each duplicate filtered out, the original ranked in
    the top 3 for 36 of them when the query was the title alone, scoped to the
    duplicate's repo. Searching every repo with the title plus the first
    :data:`_SIMILAR_QUERY_DESCRIPTION_CHARS` characters of the description found
    40. Three of the recovered pairs were the same repo spelled two ways (e.g.
    ``mitodl/ol-llm`` and ``https://github.com/mitodl/ol-llm``), which an exact
    repo match cannot see; two moved into the top 3 from ranks 4 and 10. One
    pair fell from 1st to 7th, and one (titles sharing only "Cohort 2", in
    different repos) is missed either way.

    Punctuation becomes whitespace so a description's markdown and paths read
    as words.

    :param title: The new task's title.
    :param description: The new task's description.
    :returns: The query text.
    :rtype: str
    """
    text = f"{title} {description[:_SIMILAR_QUERY_DESCRIPTION_CHARS]}"
    return re.sub(r"[^\w\s]", " ", text).strip()


# Each repo-scoped task search pair's twin for the unscoped half: the same
# read with a repo-null predicate in place of the repo match.
_UNSCOPED_TASK_SEARCH = {
    "search_tasks": "search_tasks_unscoped",
    "search_tasks_all_uncapped": "search_tasks_unscoped_uncapped",
}


def _search_task_rows(
    query: str,
    detected: str | None,
    status: str | None,
    name: str = "search_tasks",
    filters: dict | None = None,
) -> list[dict]:
    """BM25 candidate rows in score-desc order — the Task twin of
    ``_search_rows``; `description` stands in for Memory's `content` as the
    primary matched field. ``detected`` is resolved by :func:`_scope`.
    ``name`` picks the query pair: the capped default, or
    ``search_tasks_all_uncapped`` for a limit above it. ``filters`` holds any
    further params the pair declares (the uncapped pair's assignee filter).
    """
    params = {"query": query, "status": status or None} | (filters or {})
    if not detected:
        return _search_task_bm25(params | {"repo": None}, name)

    # Followed by the unscoped (repo=None) matches, task_list's convention:
    # unscoped tasks were created without git context and should stay visible
    # regardless of which repo you're searching from. They come from their own
    # pair, because picking them out of the all-repos read after its cap let
    # other repos' higher-ranked matches crowd them out.
    return _search_task_bm25(params | {"repo": detected}, name) + _search_task_bm25(
        params, _UNSCOPED_TASK_SEARCH[name]
    )


def _filtered_task_search_rows(
    query: str,
    detected: str | None,
    status: str | None,
    project_slug: str | None,
    assignee: str | None,
) -> list[dict]:
    """``_search_task_rows`` narrowed by project and/or assignee, uncapped.

    Reads through the uncapped query pairs, because the capped ones return the
    top 20 of the UNFILTERED query and filtering those afterwards loses every
    match ranked below them. Project, repo, status and assignee filter in the
    query, ahead of its cap. The query selects the assignee's holder exactly,
    plus, when it is unqualified, the ``[assignee#, assignee$)`` range that
    holds its sessions; ``_holder_matches`` still narrows the rows here,
    because that range also admits a ``#`` suffix that is not a session
    qualifier. A project scope replaces the repo scope, as in ``task_list``: a
    project spans repos. ``detected`` is resolved by :func:`_scope`.
    """
    if assignee == _ME:
        assignee = _holder_identity(_current_author())
    filters = {"assignee": None, "sessions_from": None, "sessions_to": None}
    if assignee:
        sessions = f"{assignee}#"
        filters = {
            "assignee": assignee,
            "sessions_from": sessions,
            "sessions_to": sessions if _is_qualified(assignee) else f"{assignee}$",
        }
    if project_slug:
        rows = _search_task_bm25(
            {"query": query, "project_slug": project_slug, "status": status or None}
            | filters,
            "search_tasks_by_project",
        )
    else:
        rows = _search_task_rows(
            query, detected, status, "search_tasks_all_uncapped", filters
        )
    if assignee:
        rows = [r for r in rows if _holder_matches(r.get("assignee"), assignee)]
    return rows


@_tool(READ)
def task_search(
    query: str,
    repo: str | None = None,
    status: TaskStatus | None = None,
    project_slug: str | None = None,
    assignee: str | None = None,
    limit: int = _SEARCH_LIMIT,
    all_repos: bool = False,
) -> list[dict]:
    """
    Plain BM25 text search over tasks (no graph expansion).

    Returns up to ``limit`` tasks ranked by relevance over description and
    title. Run it before ``task_create`` to check the work is not already
    tracked. For "the next task" in a project use
    ``task_ready(project_slug=...)``.

    Parameters
    ----------
    query:
        Free-text search query.
    repo:
        Repo scoping; see instructions. Includes unscoped tasks. Ignored with
        ``project_slug``.
    status:
        Filter to one status. Omit to include closed tasks, which can show the
        work is already done.
    project_slug:
        Search only this project's tasks, in every repo.
    assignee:
        Filter to one holder; ``"@me"`` is you.
    limit:
        Max hits, 1 to 10,000, applied after every filter.
    all_repos:
        Search every repo's tasks.
    """
    # The limit applies after every filter, so a match that ranks below it on
    # the unfiltered query is still returned. Description matches are seeded
    # ahead of title-only ones, as in memory_search.
    if not 1 <= limit <= _MAX_TASK_LIMIT:
        msg = f"limit must be between 1 and {_MAX_TASK_LIMIT}, got {limit}"
        raise ValueError(msg)
    detected = _scope(repo, all_repos)
    # The default read pair caps each half at 20 in the query, so a larger
    # limit goes through the uncapped pair, as task_list swaps in its uncapped
    # twin when asked for more than its query cap.
    if project_slug or assignee or limit > _SEARCH_LIMIT:
        rows = _filtered_task_search_rows(
            query, detected, status, project_slug, assignee
        )
    else:
        rows = _search_task_rows(query, detected, status)
    return rows[:limit]


@_tool(DESTRUCTIVE)
def task_update(
    slug: str,
    title: str | None = None,
    description: str | None = None,
    type: TaskType | None = None,
    status: TaskStatus | None = None,
    priority: TaskPriority | None = None,
    repo: str | None = None,
    assignee: str | None = None,
    project_slug: str | None = None,
    parent: str | None = None,
    external_uri: str | None = None,
    symbol_refs: list[str] | None = None,
    tags: list[str] | None = None,
    session_id: str | None = None,
    force: bool = False,
    if_no_outcome_since: str | None = None,
    tracker_url: str | None = None,
    change_urls: list[str] | None = None,
) -> dict | None:
    """
    Update a task's mutable fields. Only non-null arguments are applied.

    Re-prioritise, re-parent, reassign, fix the repo, or attach an
    ``external_uri``. To take a task use ``task_claim``, to finish one
    ``task_close``, to add a dependency ``task_link``.

    Parameters
    ----------
    slug:
        The ``tk-`` slug of the task to update.
    title:
        New title, readable on its own (see ``task_create``).
    description:
        Replacement description (not appended).
    type:
        The kind of work.
    status:
        ``in_progress`` stamps a fresh lease, filling a missing assignee with
        you, without ``task_claim``'s checks. ``closed`` unblocks dependents
        and is refused while another person holds a live claim (see
        ``force``). Prefer ``task_claim``/``task_close`` for those two.
        ``in_progress``, or any move out of ``closed``, clears a recorded
        outcome.
    priority:
        ``p0`` is highest. Drives ``task_ready`` ordering.
    repo:
        Repo URI to reassign the task to.
    assignee:
        Reassign to this holder. Unlike ``task_claim``, does not check who
        holds the task.
    project_slug:
        ``wp-`` slug of the WorkflowProject this task rolls up to.
    parent:
        ``tk-`` slug of the parent task. Re-parenting leaves the old
        ``ParentOf`` edge; remove it with ``task_link(kind="parent",
        remove=True)``.
    external_uri:
        Reference URI, e.g. the GitHub issue or PR this task tracks.
    symbol_refs:
        Symbol ids this task concerns. Replaces the list.
    tags:
        Free-form tags. Replaces the list.
    session_id:
        Your agent session id, for the assignee ``in_progress`` fills in; see
        instructions.
    force:
        With ``status="closed"``, close despite another person's live claim.
    if_no_outcome_since:
        An ISO timestamp. Refuse (``reason: "outcome_recorded"``), writing
        nothing, if an outcome was recorded at or after it. Journal replay
        passes the time the write was queued.
    tracker_url:
        The issue (or other URL) this task is the work for. An issue another
        task or project already has is refused; a web link may be shared.
        ``""`` removes the link. ``external_uri``, when it names the item
        removed or replaced, is emptied or takes the new URL. That item stops
        syncing unless another record holds it.
    change_urls:
        Pull requests that deliver this task. Replaces the list, so include
        the ones already there (``task_get``'s ``change_urls``).
    """
    # The write is fenced on the read it merged from (the whole branch head)
    # and re-merged up to five times, so an edit cannot revert a claim that
    # landed after its read. The cost is availability: writes anywhere refuse
    # it. In the 7 days to 2026-10-16 production peaked near 9 write calls a
    # minute (p95 ~5s here, 10s+ for task_close/task_claim); at that peak one
    # attempt is refused about half the time and all five a few percent. A
    # row-scoped guard (match on slug and updated_at) is unexplored.
    #
    # `closed_at` follows the status: set on arrival at closed, cleared on any
    # move away. Defaulting the assignee on `in_progress` (via _claim_holder)
    # keeps (in_progress, claimed_at set, assignee null) unreachable: a live
    # lease nobody is named on, which task_claim refuses and cannot attribute.
    # `force` compares the caller, never `assignee`, which names who the task
    # goes to. `session_id` is last so it cannot shift a positional caller.
    # A blank ``assignee`` is "not provided", not "provided as nothing".
    # ``_claim_holder`` already reads it that way (``if assignee:``), and
    # without this the two disagree: the ``is not None`` test below would write
    # the blank straight through while the ``in_progress`` default further down
    # declined to fill it, reconstructing the exact
    # ``(in_progress, claimed_at set, no nameable holder)`` state this surface
    # exists to make unrepresentable — see the ``status`` parameter's docstring.
    # Normalised once, here, so every later branch agrees on what "provided"
    # means rather than each re-deciding. Whitespace counts as blank because a
    # holder is displayed to humans and matched by ``_holder_matches``; " "
    # names nobody either.
    #
    # Not an error: the caller's intent (leave the assignee alone) is
    # unambiguous and already expressible, so refusing would only turn a
    # harmless call into a failed one. Clearing an assignee is deliberately
    # still not offered here — the docstring calls this "reassign to", and
    # nothing has asked for an unassign path.
    if assignee is not None and not assignee.strip():
        assignee = None

    changes: dict = {}
    if title is not None:
        changes["title"] = title
    if description is not None:
        changes["description"] = description
    if type is not None:
        changes["type"] = type
    if priority is not None:
        changes["priority"] = priority
    if repo is not None:
        _refuse_empty_repo(repo)
        changes["repo"] = repo
    if assignee is not None:
        changes["assignee"] = assignee
    if project_slug is not None:
        changes["project_slug"] = project_slug
    if external_uri is not None:
        changes["external_uri"] = external_uri
    if symbol_refs is not None:
        changes["symbol_refs"] = symbol_refs
    if tags is not None:
        changes["tags"] = tags
    tracker, change_refs = None, []
    clear = tracker_url == ""
    if clear:
        changes["tracker_ref"] = None
    if (tracker_url is not None and not clear) or change_urls is not None:
        rows = client.read("read.gq", "get_task", {"slug": slug})
        if not rows:
            return None
        if tracker_url is not None and not clear:
            tracker = _ref_from_url(tracker_url)
            changes["tracker_ref"] = tracker.slug
        if change_urls is not None:
            change_refs = _change_refs_from_urls(change_urls)
            changes["change_refs"] = [r.slug for r in change_refs] or None
    # tk-task-update-can-still-manufacture-an-unnameable--9ba86a: a lease with
    # no named holder is unrepresentable through this surface, not just
    # discouraged. Resolved inside `_update_task`, against the read IT takes
    # immediately before writing — not from a value decided here off an
    # earlier, separate read — so a `task_claim` landing in between cannot be
    # silently overwritten by a stale default; see `_update_task`'s own
    # `default_if_missing` docstring for why that distinction matters. Only
    # fills a GAP either way: a task that already has an assignee keeps it
    # unless `assignee` was passed explicitly above, so a colleague marking a
    # task in_progress to log status does not silently reassign it.
    default_if_missing: dict[str, Callable[[], object]] = {}
    if status is not None:
        changes["status"] = status
        # `closed_at` is NOT stamped here, and `first_claimed_at` is not either:
        # both are derived from the merged status inside `_update_task`, so they
        # hold for `task_release` and `task_close` as well as for this surface.
        # Stamping a second time here would just be a second opinion.
        if status == "in_progress":
            # Stamp a lease here too, not just in task_claim, so "started" has one
            # representation (see readiness.status_pickable's updated_at fallback
            # for stores/rows written before this existed).
            changes["claimed_at"] = now_iso()
            if assignee is None:
                default_if_missing["assignee"] = lambda: _claim_holder(None, session_id)

    # The parent is one edit in two encodings — the `parent_slug` field and the
    # ParentOf edge — so it is one commit, not three. It used to update the
    # row, write the edge, then update the row AGAIN just to record
    # `parent_slug`; a reader between those commits saw a task parented one way
    # and not the other.
    extra_steps: list[_Step] = []
    if parent is not None:
        changes["parent_slug"] = parent
        extra_steps.append(
            ("mutations.gq", "link_parent_of", {"from": parent, "to": slug})
        )

    # The close check runs here too, or `task_close`'s refusal is one call
    # away from being sidestepped.
    require_closable = (
        _require_closable(
            slug,
            _claim_holder(None, session_id),
            force,
            f"witan task update {slug} --status closed --force",
        )
        if status == "closed"
        else None
    )

    def require(current: dict) -> None:
        _refuse_outcome_since(slug, if_no_outcome_since, current, "updated")
        if require_closable is not None:
            require_closable(current)

    def link(current: dict) -> list[_Step]:
        return _ref_steps(
            slug,
            tracker,
            change_refs,
            linked_ref=current.get("tracker_ref"),
            trackers=tracker_cfg,
            clear=clear,
            old_value=current.get("external_uri") if external_uri is None else None,
        )

    try:
        updated = _update_task(
            slug,
            changes,
            extra_steps=extra_steps,
            default_if_missing=default_if_missing or None,
            require=require,
            fenced_steps=link if tracker or change_refs or clear else None,
        )
    except _TaskWriteRefused as refused:
        return refused.result

    # Closing here must unblock dependents too, matching task_close.
    if status == "closed" and updated is not None:
        updated = _with_unswept_warning(updated, _unblock_dependents())

    return None if updated is None else _with_ref_urls(updated)


@_tool(DESTRUCTIVE_IDEMPOTENT)
def task_close(
    slug: str,
    resolution: str | None = None,
    assignee: str | None = None,
    force: bool = False,
) -> dict | None:
    """
    Close a task: set status ``closed``, stamp ``closed_at``, record a resolution.

    Closing a blocker unblocks its dependents. Refuses, writing nothing, while
    another person holds a live claim: ``{"closed": false, "reason": "held",
    "held_by", "claimed_at", "remedy"}``. Claims held by any of your own
    sessions, expired leases and unheld tasks close. A retry of a close that
    landed keeps its ``closed_at``. A ``warning`` names dependents that could
    not be reopened; ``task_ready`` lists them anyway.

    Parameters
    ----------
    slug:
        The ``tk-`` slug to close.
    resolution:
        What was actually done: what a later reader sees when asking why the
        task ended.
    assignee:
        Holder identity closing it; defaults to you. Pass it when the claim
        was taken under an explicit name (a worker, a CI job).
    force:
        Close even while another person's claim is live.
    """
    # The held check stops a worker whose lease lapsed, and whose task was
    # taken over, from closing the new holder's work when it finishes late. It
    # reads the row the close is fenced on, so a claim that lands first is
    # seen. Reopening each dependent is its own fenced write after the close
    # commits, so running out of attempts there warns instead of failing; the
    # next close anywhere or a claim of the dependent reopens it.
    try:
        closed = _update_task(
            slug,
            {"status": "closed", "closed_at": now_iso(), "resolution": resolution},
            require=_require_closable(
                slug, _claim_holder(assignee), force, f"witan task close {slug} --force"
            ),
        )
    except _TaskWriteRefused as refused:
        return refused.result
    if closed:
        closed = _with_unswept_warning(closed, _unblock_dependents())
    return closed


@_tool(WRITE)
async def task_claim(
    slug: str,
    assignee: str | None = None,
    session_id: str | None = None,
    force: bool = False,
    repo: str | None = None,
    branch: str | None = None,
    ctx: Context | None = None,
) -> dict | None:
    """
    Claim a task for work: set it ``in_progress`` under ``assignee`` with a lease.

    Call it before starting a ready task so others see it is taken.
    Re-calling renews the lease; an expired lease makes the task reclaimable.
    Returns ``{"claimed": true, "lease_seconds": ..., ...}`` (renew before
    ``lease_seconds`` pass), or ``{"claimed": false, "reason":
    ...}`` when the task is closed, blocked, held (``held``/``lost_race``), or
    the graph stayed too busy (``contention``, safe to retry).

    A first claim also returns ``memories``, up to three teammates' notes the
    task links to or matches (read them before the first edit; empty does not
    mean nothing exists, ``recall`` searches wider), and ``overlaps``, other
    in-flight tasks sharing a symbol or file in ``symbol_refs``. A shared
    symbol is a likely merge conflict: read that task first and
    ``task_comment`` it if the plans collide. A ``warning`` key means a
    deployed call named no session, so your parallel sessions share one
    holder.

    Parameters
    ----------
    slug:
        The ``tk-`` slug to claim.
    assignee:
        Holder identity; defaults to you, qualified by ``session_id``.
        Override for a worker or CI job.
    session_id:
        Your agent session id; see instructions. Without it, a deployed witan
        records your parallel sessions under one holder.
    force:
        Steal the task even if another holder's lease is still valid.
    repo:
        Repo scoping; used only to link your branch, not to scope the claim.
    branch:
        Your git branch, linked to the task. witan's CLI proxy fills it in;
        under local stdio it defaults to the server's checkout.
    """
    # The claim is a compare-and-swap on the branch head the task was read at,
    # and that read decides claimability, so a granted claim means nobody else
    # claimed, closed or blocked the task first (docs/adr/0003). The holder can
    # still change later through a write meant to change it: `force`, a
    # task_update of assignee or status, task_release --force, or a claim after
    # the lease lapses. An unknown outcome may have claimed: the server
    # finishes an admitted write after its caller disconnects.
    #
    # `qualified` says whether the holder names the session. An explicit
    # assignee wins over session_id and is unqualified by design, so only the
    # `warning` key flags the real problem: a deployed call whose defaulted
    # holder names no session, leaving that person's sessions
    # indistinguishable to the contention check. It warns rather than refuses
    # because the server cannot supply the id itself. `overlaps` is advisory:
    # work in one file often merges cleanly.
    # Before the steal prompt below, so nobody confirms a steal that then fails.
    _refuse_empty_repo(repo)
    # This first read only decides whether to refuse or offer a steal; the
    # claim loop below re-decides on the row its conditional write is fenced
    # on (see docs/adr/0003). The claim also upserts a CodeBranch for the
    # caller's repo+branch and links it WorksOn this task, in the same commit.
    holder = _claim_holder(assignee, session_id)
    # Same blank-is-missing test as `_claim_holder`: only a defaulted holder
    # may adopt the caller's own bare claim (`_own_claim`).
    identity = None if assignee else _current_author()
    rows = await _offload(client.read, "read.gq", "get_task", {"slug": slug})
    if not rows:
        return None
    task = rows[0]
    status = task.get("status")
    if status == "closed":
        return {"slug": slug, "claimed": False, "reason": "closed"}
    if status == "blocked":
        # A task can be stale-blocked (blocked_by is empty or all closed). Run the
        # unblock sweep before rejecting so stale status doesn't permanently prevent
        # claiming. Contention on another dependent is that dependent's problem;
        # contention on this one means it is still blocked only because the
        # reopen was refused, which is load, not a reason to refuse the claim.
        unswept = await _offload(_unblock_dependents)
        if slug in unswept:
            return _claim_contention(
                slug,
                holder,
                "attempts to reopen this stale-blocked task (every blocker is "
                "closed) were each refused because the graph changed after it "
                "was read",
            )
        rows = await _offload(client.read, "read.gq", "get_task", {"slug": slug})
        if not rows or rows[0].get("status") == "blocked":
            return {"slug": slug, "claimed": False, "reason": "blocked"}
        task = rows[0]
        status = task.get("status")

    current_holder = task.get("assignee")
    claimed_at = task.get("claimed_at")
    # Being unable to name the holder is not evidence there isn't one: a task
    # moved to in_progress via task_update (no task_claim call) has no assignee
    # and no claimed_at, but is still someone's work-in-progress until its lease
    # (falling back to updated_at, same as readiness.status_pickable) lapses.
    lease_started_at = claimed_at or task.get("updated_at")
    held = status == "in_progress" and not _lease_expired(lease_started_at)
    own = _own_claim(current_holder, holder, identity)
    if held and not own and not force:
        # Offer to steal instead of a flat refusal. Headless/unsupported clients
        # get the historical behavior (no steal); an explicit confirm proceeds as
        # if ``force`` had been passed.
        holder_desc = current_holder or _UNKNOWN_HOLDER
        stole = await elicit.confirm(
            ctx,
            f"Task {slug} is held by {holder_desc} (claimed {claimed_at}). "
            "Steal the claim?",
            default_when_unsupported=False,
            title="Steal claim?",
        )
        if not stole:
            return {
                "slug": slug,
                "claimed": False,
                "reason": "held",
                "held_by": holder_desc,
                "claimed_at": claimed_at,
                "remedy": _claim_remedy(slug, holder_desc, lease_started_at),
            }
        force = True

    now = now_iso()
    claim = {"status": "in_progress", "assignee": holder, "claimed_at": now}

    # The claim is a compare-and-swap. `_update_task` fences the write on the
    # branch head it read the task at, and `require` decides claimability on
    # that same row, so a write that succeeds proves nobody claimed, closed or
    # blocked the task between that read and our commit. A rival whose claim
    # lands later must have read ours (and is refused here) or fenced on an
    # older head (and gets a 412). Every other `_update_task` write is fenced
    # the same way, so a stale `task_update` cannot put a pre-claim row back
    # either. That is why there is no read-back after the write.
    #
    # A conflict (any concurrent write to the graph, since the precondition is
    # the whole branch head) is retried inside `_update_task`, and each attempt
    # re-runs `require` on its own read.
    def require_claimable(current: dict) -> None:
        if (
            refusal := _claim_refusal(slug, current, holder, identity, force)
        ) is not None:
            raise _TaskWriteRefused(refusal)

    # The CodeBranch upsert and WorksOn edge ride in the claim's own commit.
    # They used to be a second commit after the claim, and on omnigraph 0.13
    # same-branch commits serialize at about 1s each, so every claim (lease
    # renewals included) took two slots in that lane. The fence makes this
    # safe: a refused attempt writes neither, so the metadata still lands only
    # with a won claim. Construction stays best-effort (`_code_branch_steps`
    # returns `[]` on a failed read); a failed commit is the claim failing.
    branch_steps = functools.partial(
        _code_branch_steps,
        _scope(repo),
        branch=branch,
        task_slug=slug,
    )
    try:
        claimed = await _offload(
            _update_task,
            slug,
            claim,
            extra_steps=branch_steps,
            require=require_claimable,
        )
    except _TaskWriteRefused as refused:
        return refused.result
    except WriteContention:
        # Every attempt was refused by some write. One more read says whether
        # that write was a rival taking the task, and reports it as such
        # rather than as load (tk-task-claim-exhausts-its-3-attempt-no-backoff-
        # cas-674414 is why exhaustion is an answer and not a raw error).
        rows = await _offload(client.read, "read.gq", "get_task", {"slug": slug})
        if not rows:
            return None
        if (
            refusal := _claim_refusal(slug, rows[0], holder, identity, force)
        ) is not None:
            return refusal
        return _claim_contention(
            slug,
            holder,
            "claim attempts were each refused because the graph changed after "
            "the task was read, and it is still claimable, so the writes were "
            "elsewhere on the graph",
        )
    if claimed is None:
        # Deleted between the first read and the fenced one.
        return None
    result = {
        "slug": slug,
        "claimed": True,
        "assignee": holder,
        "claimed_at": now,
        "qualified": _is_qualified(holder),
        "stole": bool(held and not own),
        # The server's configured lease, so a client renewing it derives its
        # schedule from this rather than a copy of the default.
        "lease_seconds": readiness.claim_lease_seconds(),
    }
    # The moment an agent starts a task is the one call every agent makes, so
    # relevant memories arrive here without anyone deciding to look. A renewal
    # is the same holder carrying on, which already had them.
    if not (held and own):
        result["memories"] = await _offload(_surfaced_for_claim, claimed, session_id)
        if result["memories"]:
            result["memories_note"] = provenance.TEAMMATE_NOTES
        result["overlaps"] = await _offload(_overlaps_for_claim, claimed, session_id)
    if not result["qualified"] and not assignee and not _is_local_stdio():
        # A deployed caller that sent no session_id (or an empty one — see the
        # `if assignee:` predicate in `_claim_holder`, which treats "" the
        # same as omitted) claims under its bare identity, so this person's
        # other concurrent sessions share the holder string and
        # `current_holder != holder` above cannot separate them — the second
        # session renews the first's lease and is told it claimed. The server
        # cannot supply the id (a pod has no $CLAUDE_SESSION_ID and MCP
        # 2026-07-28 carries no session state), so the collision stays
        # possible; saying so here is what keeps it from being silent.
        result["warning"] = (
            f"Claimed as {holder!r}, which names no session. Your other "
            "concurrent sessions claim under this same name and cannot be "
            "told apart from this one, so one of them may hold this task "
            "already. Pass session_id to task_claim to qualify it."
        )
    return result


@_tool(DESTRUCTIVE)
def task_release(
    slug: str,
    assignee: str | None = None,
    session_id: str | None = None,
    status: TaskStatus = "open",
    force: bool = False,
    if_claimed_at: str | None = None,
    if_no_outcome_since: str | None = None,
) -> dict | None:
    """
    Release a claim: clear the assignee/lease and return the task to ``open``.

    Call when stepping away from an unfinished task so others can pick it up
    (closing a finished task — use ``task_close`` — also ends the claim). Refuses
    if the task is held by a different ``assignee`` unless ``force`` is set.
    With ``if_claimed_at``, also refuses (``reason: "claim_changed"``) unless
    the task is still ``in_progress`` under the claim taken at that instant.
    Releasing also requeues a task waiting on a person: it clears the outcome
    ``task_record_outcome`` set (``cleared_outcome`` names it), unless the
    status released to is ``closed``.

    Parameters
    ----------
    slug:
        The ``tk-`` slug to release.
    assignee:
        Holder identity releasing it; defaults to you. Any of your sessions'
        claims count as yours; another person's needs ``force``.
    session_id:
        Your agent session id; see instructions.
    status:
        Status to return the task to.
    force:
        Release even if held by a different assignee.
    if_claimed_at:
        The ``claimed_at`` a ``task_claim`` returned. Release only that claim:
        not one renewed since, and not a task that has left ``in_progress``.
        ``force`` does not lift this check.
    if_no_outcome_since:
        An ISO timestamp. Refuse (``reason: "outcome_recorded"``) if an
        outcome was recorded at or after it, rather than clear one the caller
        never saw. Journal replay passes the time the release was queued.
        ``force`` does not lift this check.
    """
    holder = _claim_holder(assignee, session_id)
    # Parsed rather than compared as strings: task_claim returns now_iso(),
    # with a +00:00 offset, and the graph returns DateTime columns without one
    # (docs/adr/0012, "Release after a failed launch").
    fence = parse_timestamp(if_claimed_at) if if_claimed_at is not None else None

    def require_held_by_caller(current: dict) -> None:
        if fence is not None and (
            current["status"] != "in_progress"
            or not current.get("claimed_at")
            or parse_timestamp(current["claimed_at"]) != fence
        ):
            raise _TaskWriteRefused(
                {
                    "slug": slug,
                    "released": False,
                    "reason": "claim_changed",
                    "status": current["status"],
                    "claimed_at": current.get("claimed_at"),
                    "remedy": (
                        f"{slug} is no longer the claim taken at {if_claimed_at}: "
                        "it was renewed, released or closed since, so it is "
                        "left as it is."
                    ),
                }
            )
        # Checked on the row the release is fenced on, so a claim someone else
        # took after an earlier read is refused rather than released.
        # Identity-level match, so you can release a claim your *other* session
        # took (same person, different `#<session>` qualifier) without reaching
        # for force. Another person's claim still needs it.
        current_holder = current.get("assignee")
        if current_holder and not _same_person(current_holder, holder) and not force:
            raise _TaskWriteRefused(
                {
                    "slug": slug,
                    "released": False,
                    "held_by": current_holder,
                    "remedy": (
                        f"{slug} is held by {current_holder}, not {holder}. "
                        f"Release it anyway with `witan task release {slug} "
                        "--force`."
                    ),
                }
            )

    # Releasing is how a task with an outcome is requeued, so the outcome goes
    # with the claim. Releasing to `closed` keeps it, as `task_close` does.
    cleared: dict[str, str | None] = {}

    def require_and_note_outcome(current: dict) -> None:
        _refuse_outcome_since(slug, if_no_outcome_since, current, "released")
        require_held_by_caller(current)
        cleared["outcome"] = current.get("outcome") if status != "closed" else None

    changes: dict = {"status": status, "assignee": None, "claimed_at": None}
    if status != "closed":
        changes.update(task_outcome.CLEARED)
    try:
        released = _update_task(slug, changes, require=require_and_note_outcome)
    except _TaskWriteRefused as refused:
        return refused.result
    if released is None:
        return None
    result = {"slug": slug, "released": True, "status": status}
    if cleared.get("outcome"):
        result["cleared_outcome"] = cleared["outcome"]
    if status == "closed":
        result = _with_unswept_warning(result, _unblock_dependents())
    return result


@_tool(DESTRUCTIVE)
def task_record_outcome(
    slug: str,
    outcome: TaskOutcomeKind,
    detail: str | None = None,
    branch: str | None = None,
    commits: list[str] | None = None,
    check_output: str | None = None,
    assignee: str | None = None,
    session_id: str | None = None,
    force: bool = False,
) -> dict | None:
    """
    Record how your attempt at a claimed task ended, and end the claim.

    A fan-out worker calls this exactly once, last. ``ready_for_review``
    needs ``branch``, ``commits`` and ``check_output``; ``needs_human`` needs
    the question in ``detail``; ``cannot_proceed`` the reason in ``detail``.
    The task returns to ``open`` with no holder, and while it carries the
    outcome it waits on a person: ``task_ready`` leaves it out and
    ``task_claim`` refuses it until ``task_release`` requeues it, which
    clears the outcome. ``task_get`` returns it as the ``outcome*`` fields,
    with ``outcome_set_by`` and ``outcome_set_at``.

    Refuses, writing nothing, unless you hold the claim: ``{"recorded":
    false, "reason": "not_claimed"}`` when the task is not ``in_progress``
    (including one whose outcome is already recorded), ``"held"`` when
    another holder, another session of yours included, has it.

    Parameters
    ----------
    slug:
        The ``tk-`` slug the attempt was on.
    outcome:
        ``ready_for_review``, ``needs_human`` or ``cannot_proceed``.
    detail:
        The question (``needs_human``), the reason (``cannot_proceed``), or
        an optional summary (``ready_for_review``).
    branch:
        The pushed branch holding the work.
    commits:
        The commits on ``branch`` for this task, e.g. full SHAs.
    check_output:
        Output of the check that proves the acceptance criteria.
    assignee:
        Holder identity the claim was taken under; defaults to you, qualified
        by ``session_id``. Pass it when the claim named an explicit holder.
    session_id:
        Your agent session id; see instructions.
    force:
        Record it anyway: on a task you do not hold, or over an outcome
        already recorded.
    """
    # Exact holder, not `_same_person` as `task_close` decides it: runners act
    # as the user, so two workers on one task are the same person in two
    # sessions, and a worker whose lease lapsed must not end its successor's
    # claim. `_own_claim` still lets a qualified caller finish a bare claim it
    # was launched under (`witan task run`).
    recorded = task_outcome.TaskOutcome(
        outcome=outcome,
        detail=detail,
        branch=branch,
        commits=commits,
        check_output=check_output,
    )
    holder = _claim_holder(assignee, session_id)
    identity = None if assignee else _current_author()

    def require_held_by_caller(current: dict) -> None:
        if force:
            return
        if current.get("status") != "in_progress":
            prior = current.get("outcome")
            already = f", and already carries {prior}" if prior else ""
            raise _TaskWriteRefused(
                {
                    "slug": slug,
                    "recorded": False,
                    "reason": "not_claimed",
                    "status": current.get("status"),
                    "outcome": prior,
                    "remedy": (
                        f"{slug} is {current.get('status')}, not claimed"
                        f"{already}. Claim it first, or record over it with "
                        f"`witan task outcome {slug} {outcome} --force`."
                    ),
                }
            )
        current_holder = current.get("assignee")
        if not _own_claim(current_holder, holder, identity):
            held_by = current_holder or _UNKNOWN_HOLDER
            raise _TaskWriteRefused(
                {
                    "slug": slug,
                    "recorded": False,
                    "reason": "held",
                    "held_by": held_by,
                    "claimed_at": current.get("claimed_at"),
                    "remedy": (
                        f"{slug} is held by {held_by}, not {holder}. Leave the "
                        f"outcome to that holder, or record it anyway with "
                        f"`witan task outcome {slug} {outcome} --force`."
                    ),
                }
            )

    set_at = now_iso()

    def record(current: dict) -> dict:
        fields = recorded.graph_fields(holder, set_at)
        # Only a claim ends here. A forced record on an open or closed task
        # leaves its status alone rather than reopening it.
        if current.get("status") != "in_progress":
            return fields
        return {"status": "open", "assignee": None, "claimed_at": None, **fields}

    try:
        updated = _update_task(slug, record, require=require_held_by_caller)
    except _TaskWriteRefused as refused:
        return refused.result
    if updated is None:
        return None
    return {
        "slug": slug,
        "recorded": True,
        "outcome": recorded.outcome.value,
        "status": updated.get("status"),
        "outcome_set_by": holder,
        "outcome_set_at": set_at,
    }


@_tool(READ, app=ui_widgets.app_for("task_ready"))
def task_ready(
    repo: str | None = None,
    project_slug: str | None = None,
    assignee: str | None = None,
    limit: int = 20,
    all_repos: bool = False,
    include_unfiled: bool = True,
) -> list[dict]:
    """
    Return ready-to-work tasks: pickable tasks whose blockers are all closed.

    Call it to pick the next item. A task is ready when it is ``open`` or
    ``blocked``, or ``in_progress`` with an expired lease, every task in
    its ``blocked_by`` is closed, and it carries no recorded ``outcome``
    (one waiting on a person; see ``task_record_outcome``). An ``in_progress`` result is a reclaim
    (``lease_expired: true``): check ``assignee`` and ``claimed_at`` (or
    ``updated_at`` when that is null) first.
    Ordered by priority, ``p0`` first.

    Parameters
    ----------
    repo:
        Repo scoping; see instructions.
    project_slug:
        Restrict to a single WorkflowProject.
    assignee:
        Filter to one holder.
    limit:
        Maximum tasks to return.
    all_repos:
        Return every repo's ready tasks.
    include_unfiled:
        On the repo scope, also return tasks filed under no repo (the
        default). ``false`` keeps to the repo's own tasks.
    """
    # Pickability is readiness.status_pickable.
    # The candidate set and the blocker-status lookup are built from different
    # row sets on purpose. A task in ANOTHER repo is never a candidate here,
    # but it is routinely a blocker of one — and ``list_tasks_uncapped`` is an
    # all-Task scan, so it has already been fetched. Narrowing the lookup to
    # the candidates threw those rows away and then re-read them one blocker at
    # a time: ~3.0s of a 4.2s ``task_ready`` against the deployed service,
    # which is most of what blows the context hook's timeout (agent-kit#349).
    known: list[dict] = []
    _check_scope(repo, all_repos)
    if project_slug:
        rows = client.read(
            "read.gq", "list_tasks_by_project", {"project_slug": project_slug}
        )
    elif detected := _scope(repo, all_repos):
        repo_rows = client.read(
            "read.gq", "list_tasks_by_repo", {"repo": detected, "status": None}
        )
        all_rows = client.read("read.gq", "list_tasks_uncapped", {"status": None})
        rows = repo_rows + _unfiled_rows(all_rows, repo_rows, include_unfiled)
        known = all_rows
    else:
        rows = client.read("read.gq", "list_tasks_uncapped", {"status": None})

    # ``rows`` last: where a slug appears in both, the candidate row is the one
    # the readiness decision is about, so its status wins.
    status_by_slug = {r["slug"]: r.get("status") for r in (*known, *rows)}
    # Blockers outside the rows read above (another repo's tasks), in one read.
    fetched = _task_statuses(
        b for r in rows for b in r.get("blocked_by") or [] if b not in status_by_slug
    )

    def blocker_status(blocker_slug: str) -> str:
        if blocker_slug in status_by_slug:
            return status_by_slug[blocker_slug] or "open"
        # A blocker that no longer exists does not hold anything back.
        return fetched.get(blocker_slug) or "closed"

    ready = [
        r
        for r in rows
        if readiness.is_ready(r, blocker_status)
        and _holder_matches(r.get("assignee"), assignee)
    ]
    ready.sort(key=lambda r: _PRIORITY_ORDER.get(r.get("priority"), 9))
    rows = refs.attach(client.read, "Task", ready[:limit])
    return [_with_lease_flag(r) for r in rows]


@_tool(READ)
def task_for_branch(branch: str, repo: str | None = None) -> list[dict]:
    """
    Return the tasks linked to a git branch — "what is this branch already for".

    Only a successful ``task_claim`` writes the link, so a non-empty result
    means somebody holds a task on this branch. Call it before starting fresh
    work on a branch you did not create, and continue or coordinate rather
    than open a second task. An empty result does not mean nobody is working
    the branch. Closed tasks are included.

    Parameters
    ----------
    branch:
        Git branch name. Required: a deployed server cannot infer it.
    repo:
        Repo scoping; see instructions.
    """
    # A lost claim race does not link, and workflow_session_start links the
    # same CodeBranch ForProject rather than WorksOn.
    detected = _scope(repo)
    if not detected or not branch:
        return []
    rows = client.read(
        "read.gq",
        "code_branch_tasks",
        {"branch_slug": _code_branch_slug(detected, branch)},
    )
    return refs.attach(client.read, "Task", rows)


@_tool(DESTRUCTIVE)
def task_link(
    from_slug: str, to_slug: str, kind: TaskLinkKind, remove: bool = False
) -> dict:
    """
    Link two tasks (or a task to a memory), or with ``remove=True`` unlink them.

    The meaning of ``from``/``to`` depends on ``kind``:
    - ``blocks``          — ``from`` is the blocker, ``to`` is the blocked task.
      This is the only way to set a task's ``blocked_by`` after creation
      (``task_update`` does not).
    - ``parent``          — ``from`` is the parent/epic, ``to`` is the child.
      Sets the same edge as ``task_update(parent=…)``; prefer ``task_update``.
    - ``discovered_from`` — ``from`` is the new task, ``to`` is the source it came from.
    - ``addresses``       — ``from`` is the task, ``to`` is a Memory slug it addresses.

    For ``blocks`` and ``parent`` the denormalized ``blocked_by`` / ``parent_slug``
    fields on the affected task are kept in sync so ``task_ready`` stays correct.

    ``remove=True`` removes a link, passing the endpoints as it was written.
    Removing a ``blocks`` link returns the task from ``blocked`` to ``open``
    once its remaining blockers are closed. Removing an absent link returns
    ``removed: False``, not an error.

    Parameters
    ----------
    from_slug:
        The ``tk-`` slug the edge points from; see ``kind`` above.
    to_slug:
        The slug the edge points to; a Memory slug for ``addresses``.
    kind:
        The edge kind. Direction matters: for ``blocks`` it decides which task
        ``task_ready`` withholds.
    remove:
        Remove the ``from -> to`` edge of ``kind`` instead of adding it.
    """
    if remove:
        return _task_unlink(from_slug, to_slug, kind)
    if kind == "blocks":
        # The edge always lands; the denormalized `blocked_by`/`status` sync
        # only when there's something new to sync. Both land in ONE commit via
        # `extra_steps`, and the sync is computed from the row that commit is
        # fenced on, so a concurrent `blocked_by` append or status change is
        # merged with rather than overwritten.
        link_step: _Step = (
            "mutations.gq",
            "link_blocks",
            {"from": from_slug, "to": to_slug},
        )

        def block_on_from(current: dict) -> dict | None:
            existing = current.get("blocked_by") or []
            if from_slug in existing:
                return None
            changes: dict = {"blocked_by": [*existing, from_slug]}
            if current.get("status") == "open":
                blocker = client.read("read.gq", "get_task", {"slug": from_slug})
                if blocker and blocker[0].get("status") != "closed":
                    changes["status"] = "blocked"
            return changes

        if _update_task(to_slug, block_on_from, extra_steps=[link_step]) is None:
            # No such task: let the engine refuse the edge, as it always has.
            client.change(*link_step)
    elif kind == "parent":
        # Edge + `parent_slug` sync are one logical edit, always both — the
        # same `extra_steps` mechanism `_update_task`'s own `parent_slug`
        # writes already use for their CodeBranch edges.
        # `_update_task` reads the child first and writes nothing when it is
        # absent, so the engine never sees the edge and cannot refuse it.
        updated = _update_task(
            to_slug,
            {"parent_slug": from_slug},
            extra_steps=[
                ("mutations.gq", "link_parent_of", {"from": from_slug, "to": to_slug})
            ],
        )
        if updated is None:
            raise MissingReference("task_link", "Task", to_slug)
    elif kind == "discovered_from":
        client.change(
            "mutations.gq", "link_discovered_from", {"from": from_slug, "to": to_slug}
        )
    elif kind == "addresses":
        client.change(
            "mutations.gq", "link_addresses", {"from": from_slug, "to": to_slug}
        )

    return {"from": from_slug, "to": to_slug, "kind": kind}


# Per edge kind: the read listing what `from` points at, and the exact delete.
_EDGE_OPS: dict[str, dict[str, str]] = {
    "blocks": {"to_q": "blocks_to_slugs", "unlink": "unlink_blocks"},
    "parent": {"to_q": "parent_of_to_slugs", "unlink": "unlink_parent_of"},
    "discovered_from": {
        "to_q": "discovered_from_to_slugs",
        "unlink": "unlink_discovered_from",
    },
    "addresses": {"to_q": "addresses_to_slugs", "unlink": "unlink_addresses"},
}


def _unlink_edge(kind: str, from_slug: str, to_slug: str) -> bool:
    """Remove one ``from -> to`` edge, leaving every other edge of that kind.

    Returns whether the edge existed. A no-op (and no mutation at all) when it
    did not, so calling this twice is safe. The delete names both endpoints, so
    no other edge is touched.
    """
    ops = _EDGE_OPS[kind]
    out = [r["slug"] for r in client.read("read.gq", ops["to_q"], {"from": from_slug})]
    if to_slug not in out:
        return False
    client.change("mutations.gq", ops["unlink"], {"from": from_slug, "to": to_slug})
    return True


def _task_unlink(from_slug: str, to_slug: str, kind: TaskLinkKind) -> dict:
    """``task_link(remove=True)``: delete one edge and resync the denormalized fields."""
    removed = _unlink_edge(kind, from_slug, to_slug)

    # Both syncs are computed from the row their write is fenced on, so a
    # concurrent edit to the same task is merged with rather than overwritten.
    if kind == "blocks":

        def unblock_from(current: dict) -> dict | None:
            existing = current.get("blocked_by") or []
            if from_slug not in existing:
                return None
            remaining = [s for s in existing if s != from_slug]
            changes: dict = {"blocked_by": remaining or None}
            # Only clear `blocked` once nothing open is still holding it.
            if current.get("status") == "blocked":
                still_held = any(
                    s != "closed" for s in _task_statuses(remaining).values()
                )
                if not still_held:
                    changes["status"] = "open"
            return changes

        _update_task(to_slug, unblock_from)
    elif kind == "parent":
        # Not gated on `removed`: the edge delete is its own commit, so a call
        # whose sync then ran out of attempts leaves the edge gone and
        # `parent_slug` set, and a retry finds no edge to remove. The row is
        # what says whether there is still something to clear.

        def orphan(current: dict) -> dict | None:
            if current.get("parent_slug") != from_slug:
                return None
            return {"parent_slug": None}

        _update_task(to_slug, orphan)

    return {"from": from_slug, "to": to_slug, "kind": kind, "removed": removed}


def _symbol_repo(symbol_id: str) -> str | None:
    """The repo a ``repo#path::Name`` id names, else the detected one."""
    return symbol_id.split("#", 1)[0] if "#" in symbol_id else repo_module.detect()


def _memory_ref_rows(repo: str | None) -> list[dict]:
    """Memory rows carrying ``symbol_refs``, for one repo when there is one."""
    if repo:
        return client.read("read.gq", "memories_by_repo", {"repo": repo})
    return client.read("read.gq", "memories_with_refs", {})


def _memories_citing_symbols(symbol_ids: Sequence[str]) -> list[str]:
    """Slugs of the memories citing any of ``symbol_ids``.

    One read per repo, however many symbols a task names in it. Each read is
    repo-wide, so reading per symbol fetches the same rows again.

    :param symbol_ids: Code-graph symbol ids.
    :returns: Each matching memory's slug, once per repo.
    :rtype: list[str]
    """
    by_repo: dict[str | None, set[str]] = {}
    for symbol_id in symbol_ids:
        by_repo.setdefault(_symbol_repo(symbol_id), set()).add(symbol_id)
    return [
        row["slug"]
        for repo, wanted in by_repo.items()
        for row in _memory_ref_rows(repo)
        if wanted & set(row.get("symbol_refs") or [])
    ]


def _context_for_symbol(symbol_id: str) -> dict:
    repo = _symbol_repo(symbol_id)
    mem_rows = _memory_ref_rows(repo)
    if repo:
        task_rows = client.read("read.gq", "tasks_by_repo_refs", {"repo": repo})
    else:
        task_rows = client.read("read.gq", "tasks_with_refs", {})

    memories = [m for m in mem_rows if symbol_id in (m.get("symbol_refs") or [])]
    tasks = [t for t in task_rows if symbol_id in (t.get("symbol_refs") or [])]
    return {"symbol_id": symbol_id, "memories": memories, "tasks": tasks}


# ── Hard memory↔symbol / memory↔contract links (spec §4) ──────────

ContractKind = Literal["env_var", "endpoint", "package", "service"]


def _code_server():
    """The witan-code server module if installed/reachable, else None.

    Cross-store resolution (symbol definitions, bridge bindings) is best-effort:
    witan-code is an optional sibling package, so callers degrade to raw refs
    and empty bindings when it is absent — never an edge into another store.

    The result (module or None) is cached on the function: a failed import isn't
    cached in ``sys.modules``, so without this every call would re-scan
    ``sys.path``. A broad ``except`` keeps a witan-code that's installed but
    import-broken from raising into a memory operation.
    """
    if not hasattr(_code_server, "_cached"):
        try:
            from witan_code import server as code_server

            _code_server._cached = code_server
        except Exception:  # optional dependency; degrade to None
            # Info, not warning: witan-code genuinely is optional, so absence is
            # a supported configuration. But it is cached forever after this, so
            # if it failed for a *broken* install rather than an absent one,
            # this line is the only chance to find out.
            logger.info("witan.code_server.unavailable", exc_info=True)
            _code_server._cached = None
    return _code_server._cached


def _code_result(result):
    """The value of a witan-code tool call, awaited when the tool is async.

    witan-code's read tools became ``async def`` when they gained elicitation,
    and calling one from here returns a coroutine. Every caller is a sync tool,
    which FastMCP runs in a worker thread with no event loop, so
    ``asyncio.run`` is safe here.
    """
    return asyncio.run(result) if inspect.isawaitable(result) else result


def _contract_bindings(key_norm: str, kind: ContractKind) -> dict:
    """witan-code's providers and consumers of a contract, best-effort.

    The two stores are joined in Python on the shared ``key_norm``, never by an
    edge across them. Empty when witan-code is absent or the lookup fails.
    """
    bindings: dict = {"providers": [], "consumers": []}
    code = _code_server()
    if code is not None:
        try:
            bindings = {
                "providers": _code_result(
                    code.code_interface_providers(kind, key_norm)
                ),
                "consumers": _code_result(
                    code.code_interface_consumers(kind, key_norm)
                ),
            }
        except Exception:  # cross-store lookup is best-effort
            # Info: the contract answer is still returned, just without its
            # code bindings — a quietly thinner result that otherwise looks
            # like "this contract has no providers or consumers".
            logger.info(
                "witan.contract.bindings_lookup_failed",
                kind=kind,
                key=key_norm,
                exc_info=True,
            )

    return bindings


def _memory_symbols(node: dict | None) -> list[dict]:
    """Each of a memory's ``symbol_refs``, with its live definition when found.

    For ``recall(memory=...)``. The definition comes from witan-code when it is
    reachable; otherwise, or for a ref that is not a ``repo#path::Name`` id,
    the entry is the raw ref alone.
    """
    if node is None:
        return []
    code = _code_server()
    symbols: list[dict] = []
    for ref in node.get("symbol_refs") or []:
        entry = {"symbol_ref": ref}
        # Only a well-formed symbol id (repo#path::Name) is worth resolving.
        # Look it up by id: a name lookup is capped at 50 rows, so a name that
        # repeats across files (every `<module>`) could miss the ref's own.
        if code is not None and "#" in ref and "::" in ref:
            try:
                defs = _code_result(code.code_find_definition(symbol_id=ref))
                if defs:
                    entry["definition"] = defs
            except Exception:  # best-effort enrichment
                # Debug: one symbol failing to resolve a definition is common
                # (a renamed or removed symbol still referenced by a memory),
                # and this runs per symbol, so anything louder would be noisy.
                logger.debug(
                    "witan.symbol.definition_lookup_failed", ref=ref, exc_info=True
                )
        symbols.append(entry)
    return symbols


def _unknown(refs: Iterable[str], reason: str) -> dict[str, dict]:
    return {ref: {"status": "unknown", "reason": reason} for ref in refs}


def _resolve_symbol_refs(refs: Iterable[str]) -> dict[str, dict]:
    """Classify each ref against the code graph as live, missing or unknown.

    A ref is ``missing`` only when its repo has a readable index and the id is
    not in it. Everything that stops us asking (witan-code absent, the graph
    unreachable, the repo never indexed) is ``unknown``, because reporting those
    as stale would flag every memory in a repo nobody indexed.

    :param refs: Distinct ``symbol_refs`` values.
    :returns: Each ref mapped to ``{"status", "reason"?, "candidates"?}``.
    :rtype: dict[str, dict]
    """
    refs = list(refs)
    code = _code_server()
    if code is None:
        return _unknown(refs, "witan-code is not installed")
    try:
        indexed = {row["repo"]: row for row in code.code_indexed_repos()}
    except Exception:  # cross-store lookup is best-effort
        logger.info("witan.stale_refs.code_graph_unreachable", exc_info=True)
        return _unknown(refs, "code graph unreachable")

    out: dict[str, dict] = {}
    for ref in refs:
        # The repo has to be in the ref. Borrowing the cwd's, as symbol_context
        # does for a bare id, would judge the ref against whichever repo the
        # caller happens to run from.
        repo, _, rest = ref.partition("#")
        path, _, name = rest.rpartition("::")
        if not (repo and path and name):
            out[ref] = {"status": "unknown", "reason": "not a repo#path::Name id"}
            continue
        repo = repo_module.normalise(repo)
        row = indexed.get(repo)
        if row is None:
            out[ref] = {"status": "unknown", "reason": f"{repo} is not indexed"}
            continue
        if row.get("files") is None:
            out[ref] = {
                "status": "unknown",
                "reason": f"{repo}'s code graph is unreadable: {row.get('unreadable')}",
            }
            continue
        symbol_id = f"{repo}#{path}::{name}"
        try:
            # Liveness is an exact-id lookup. A name lookup is capped at 50 rows
            # in no stable order, so a qualified name that repeats across files
            # (every `<module>`, Django's `Command.handle`) would report a live
            # symbol as missing; a file read resolves a relative path against
            # the cwd when it exists there, which names a different file.
            if _code_result(code.code_find_definition(symbol_id=symbol_id)):
                out[ref] = {"status": "live"}
                continue
            defs = _code_result(code.code_find_definition(name, repo))
        except Exception:  # cross-store lookup is best-effort
            logger.info("witan.stale_refs.lookup_failed", ref=ref, exc_info=True)
            out[ref] = {"status": "unknown", "reason": "definition lookup failed"}
            continue
        ids = {d["symbol_id"] for d in defs}
        # A reindex deletes a file's rows and loads their replacements as
        # separate writes, so the exact lookup can land between the two and
        # miss while the later name lookup sees the reloaded id.
        if symbol_id in ids:
            out[ref] = {"status": "live"}
            continue
        # Same-named symbols elsewhere in the repo: the likely rename/move
        # targets a reviewer checks before deciding the memory is stale.
        out[ref] = {"status": "missing", "candidates": sorted(ids)}
    return out


@_tool(READ)
def memory_stale_refs(
    repo: str | None = None, all_repos: bool = False, include_superseded: bool = False
) -> dict:
    """
    Memories whose ``symbol_refs`` no longer resolve in the code graph.

    A review list, never an edit. Resolves every current memory's (or, with
    ``include_superseded``, every memory's) ``symbol_refs`` against witan-code
    and reports each ref as ``live`` (the
    symbol is still defined), ``missing`` (its repo is indexed and the symbol is
    not), or ``unknown`` (not a ``repo#path::Name`` id, the repo has no readable
    index, or witan-code is unreachable). A missing symbol may have been renamed
    or moved, so the memory can still be true: ``candidates`` lists the indexed
    symbols with the same name to check first, then ``memory_update`` the refs
    or supersede the memory.

    Parameters
    ----------
    repo:
        Repo scoping; see instructions.
    all_repos:
        Check every repo's memories.
    include_superseded:
        Also check superseded memories.

    Returns ``{"repo", "checked", "counts", "memories"}``. ``checked`` is how
    many memories carry refs; ``counts`` tallies refs by status. ``memories``
    holds only those with a ref that is not live, each with ``status``
    (``stale`` when any ref is missing, else ``unknown``) and its ``refs``.
    """
    detected = _scope(repo, all_repos)
    name = "memory_refs" if include_superseded else "current_memory_refs"
    rows = [
        r
        for r in client.read("read.gq", name, {"repo": detected})
        if r.get("symbol_refs")
    ]
    resolved = _resolve_symbol_refs({ref for r in rows for ref in r["symbol_refs"]})

    counts: Counter[str] = Counter({"live": 0, "missing": 0, "unknown": 0})
    flagged = []
    for row in rows:
        refs = [{"symbol_ref": ref, **resolved[ref]} for ref in row["symbol_refs"]]
        statuses = {r["status"] for r in refs}
        counts.update(r["status"] for r in refs)
        if statuses == {"live"}:
            continue
        flagged.append(
            {
                "slug": row["slug"],
                "kind": row.get("kind"),
                "title": row.get("title"),
                "repo": row.get("repo"),
                "status": "stale" if "missing" in statuses else "unknown",
                "refs": refs,
            }
        )
    return {
        "repo": detected,
        "checked": len(rows),
        "counts": dict(counts),
        "memories": flagged,
    }


# ── Graph-aware recall (spec §8) ──────────────────────────────────


#: The expansion queries, and which edge-confidence columns each row carries.
#: ``expand_topic_siblings`` reports the SIBLING's Tagged edge only — see read.gq
#: for why binding the seed's as well was quadratic in parallel edges rather than
#: merely thorough (a store rebuilt with keyed edges has none).
#: ``expand_provenance_siblings`` traverses ``SessionProduced``, which carries no
#: properties, so its rows report none and score as the default.
_EXPANSION_QUERIES: dict[str, tuple[str, ...]] = {
    "expand_applies_to_targets": ("edge_confidence",),
    "expand_applies_to_sources": ("edge_confidence",),
    "expand_related_out": ("edge_confidence",),
    "expand_related_in": ("edge_confidence",),
    "expand_topic_siblings": ("edge_confidence",),
    "expand_provenance_siblings": (),
}


def _expand_neighbors(slugs: Sequence[str]) -> dict[str, dict[str, bool]]:
    """Each of ``slugs`` → its one-hop memory neighbours → was the hop ASSERTED.

    Covers AppliesTo/RelatedTo, topic siblings (Tagged), and provenance
    siblings (same producing session). A memory with no neighbours is absent.

    One read per relation per chunk of ``slugs``, however many memories that
    is. ``recall``'s latency is dominated by round trips to omnigraph rather
    than by rows, so a read per frontier memory is what made it take minutes.

    BEST PATH WINS. A neighbour reachable by both an asserted and an inferred
    route is asserted: the inferred route is extra evidence for a link we
    already trust, not a reason to trust it less. Since the queries are bound
    traversals now, one neighbour can arrive on many rows (several shared
    topics, both directions of a symmetric link), and this is the rule that
    collapses them.
    """
    out: dict[str, dict[str, bool]] = {}
    for query, confidence_columns in _EXPANSION_QUERIES.items():
        for row in _read_by_slugs(query, slugs):
            source, neighbor = row["source_slug"], row["neighbor_slug"]
            if source == neighbor:
                continue
            asserted = all(
                (row.get(column) or _EDGE_CONFIDENCE_DEFAULT) == "asserted"
                for column in confidence_columns
            )
            neighbors = out.setdefault(source, {})
            neighbors[neighbor] = neighbors.get(neighbor, False) or asserted
    return out


def _expand_from_seeds(candidates: dict[str, float], hops: int) -> None:
    """Walk ``hops`` out from the seeds in ``candidates``, recording distance.

    Mutates ``candidates`` in place: seeds start at 0, and each neighbour ends
    up holding the cheapest distance found to it.

    The distance is FRACTIONAL, not a hop count — reaching a neighbour over an
    ``inferred`` edge costs an extra ``w_inferred_edge``. That makes the
    surcharge a RANKING penalty rather than a pruning one: an inferred
    neighbour is still expanded from and still returned, just further down.
    ``w_inferred_edge = 0`` reproduces the uniform-hop behaviour recall had
    before edges carried confidence.

    ★ COST ACCUMULATES ALONG THE PATH — the parent's cost, plus one hop, plus
    THIS edge's surcharge. Charging from the hop number instead throws away
    every earlier penalty: an inferred first edge followed by an asserted
    second one put its neighbour at exactly 2.0, indistinguishable from a route
    that was asserted the whole way, so a guess laundered itself by being
    extended. It now lands at 2.35.

    ``min`` rather than first-wins: within one hop, two frontier memories can
    reach the same neighbour at different costs, so which arrived first is not
    the same question as which route is cheapest. Only the first arrival joins
    the frontier, so a later cost improvement re-ranks that neighbour without
    re-expanding from it — an approximation, and a deliberate one while ``hops``
    is capped at 2, where a cheaper route found late has at most one hop left to
    propagate into.
    """
    frontier = set(candidates)
    for _ in range(hops):
        nxt: set[str] = set()
        for slug, neighbors in _expand_neighbors(sorted(frontier)).items():
            parent_cost = candidates[slug]
            for neighbor, asserted in neighbors.items():
                cost = (
                    parent_cost + 1.0 + (0.0 if asserted else rank_cfg.w_inferred_edge)
                )
                if neighbor not in candidates:
                    nxt.add(neighbor)
                    candidates[neighbor] = cost
                else:
                    candidates[neighbor] = min(candidates[neighbor], cost)
        frontier = nxt
        if not frontier:
            break


@_tool(READ, app=ui_widgets.app_for("recall"))
def recall(
    query: str | None = None,
    symbol_id: str | None = None,
    task: str | None = None,
    topic: str | None = None,
    repo: str | None = None,
    kind: MemoryKind | None = None,
    hops: int = 1,
    limit: int = 20,
    include_superseded: bool = False,
    session_id: str | None = None,
    memory: str | None = None,
    contract: str | None = None,
    contract_kind: ContractKind | None = None,
    all_repos: bool = False,
) -> dict:
    """
    Graph-aware contextual recall — the composition of every other memory tool.

    Seeds from any combination of ``query`` (BM25), ``symbol_id`` (memories
    whose symbol_refs include it), ``task`` (memories it Addresses, those
    sharing its symbol_refs, and those its title closely matches), ``topic``
    and ``contract`` (memories tagged to it), and ``memory`` (that memory).
    Expands ``hops``
    (default 1, capped at 2) along AppliesTo/RelatedTo edges, topic siblings, and
    provenance siblings; prunes superseded memories (unless
    ``include_superseded``); flags Contradicts pairs; and re-ranks with the
    composite score minus a distance penalty so seeds outrank neighbours.

    A Contradicts pair is reported when both memories are returned and at
    least one is in ``repo`` (with ``all_repos=True``, any pair). A neighbour
    reached over an ``inferred`` edge ranks below one over an asserted edge.
    With no edges in the graph the result equals ``memory_search``.

    Returns ``{"memories": [...ranked...], "contradictions": [...], "seeds": {...}}``.
    Past a total content budget a memory's ``content`` is cut, marked by
    ``content_truncated`` and ``content_chars``; ``memory_get`` returns the full
    text.

    Some seeds also add a section about the seed itself, which the ranked list
    has no room for. Each key is present only when its argument was passed:

    - ``topic``: the resolved Topic node, or ``null`` when there is none.
    - ``symbol``: ``{"symbol_id", "tasks"}``, the tasks whose ``symbol_refs``
      include it (direction: symbol -> work).
    - ``memory``: ``{"slug", "neighbors", "symbols"}``. ``neighbors`` holds the
      memories directly linked to it, grouped by edge kind (``supersedes``,
      ``superseded_by``, ``refines``, ``applies_to``, ``related_to``,
      ``contradicts``; every kind present, each possibly empty, symmetric kinds
      unioned over both directions), each carrying an ``edge`` dict
      (``{confidence, role, author, created_at}``, all ``null`` on links made
      before edge properties existed). ``symbols`` is each of its
      ``symbol_refs`` as ``{"symbol_ref", "definition"?}`` (direction: memory
      -> symbols), the definition looked up in witan-code when it is reachable.
    - ``contract``: ``{"key_norm", "kind", "topic", "bindings"}``, where
      ``bindings`` is ``{"providers", "consumers"}`` from witan-code's bridge
      store when ``contract_kind`` is given and witan-code is reachable, and
      empty lists otherwise.

    To list exactly what a seed resolves to, pass ``hops=0``,
    ``include_superseded=True`` and a ``limit`` above the expected count.

    Parameters
    ----------
    query:
        Free-text query, matched against ``content`` and ``title``.
    symbol_id:
        Seed from memories and tasks whose ``symbol_refs`` include this symbol.
        Use it before editing a symbol.
    task:
        Seed from a ``tk-`` task: memories it addresses, shares symbols with,
        or matches by title. Loads context for a task without claiming it.
    topic:
        Seed from a ``tp-`` slug or ``name:kind`` spec (e.g. ``uv:topic``).
        Crosses repos.
    repo:
        Repo scoping; see instructions. Scopes the ``query`` seed and which
        contradiction pairs are reported; other seeds and expansion cross
        repos.
    kind:
        Restrict the ``query`` seed to one memory kind.
    hops:
        Expansion depth, 0 to 2. ``0`` returns the seeds alone; ``1`` is
        almost always right.
    limit:
        Maximum memories to return after re-ranking.
    include_superseded:
        Also return superseded memories (history, not current knowledge).
    session_id:
        Your agent session id; only logged.
    memory:
        Seed from a memory slug; adds the ``memory`` section (its links and
        the code symbols it names).
    contract:
        Seed from a normalised contract key (e.g. ``DATABASE_URL``) through its
        ``<key>:contract`` Topic. Adds the ``contract`` section. Tag a memory
        to one with ``memory_link(<slug>, "<key_norm>:contract", "tagged")``.
    contract_kind:
        With ``contract``, also look up the code that provides or consumes the
        key in witan-code.
    all_repos:
        Seed ``query`` from every repo and report every contradiction pair.
    """
    # Contradiction scoping matches memory_contradictions, so every pair here
    # is listed there for the same repo and include_superseded; they differ
    # only with no repo detected, where the query seed spans every repo.
    #
    # Expansion is confidence-weighted: an inferred edge (today, a Tagged edge
    # promoted from a tag) costs `w_inferred_edge` extra distance, accumulated
    # along the path, and a neighbour reachable two ways scores at its best
    # route. Unstamped (pre-property) edges score as asserted, so the graph is
    # reweighted as it is rewritten; WITAN_RANK_W_INFERRED_EDGE=0 turns it
    # off. `hops` counts hops, not that fractional distance: the surcharge
    # reranks and never truncates the walk. Seeds are BM25 only; there are no
    # embeddings. A topic spec resolves through the slugify used on write.
    scope = _scope(repo, all_repos)
    hops = max(0, min(hops, 2))
    now = datetime.now(UTC)

    # ── Seed ──────────────────────────────────────────────────────
    # slug → the seed's relevance (`_with_relevance`). Was the seed's POSITION
    # until omnigraph 0.11 learned to project the score; see `_rerank` for why
    # that mattered. Plain assignment for the query seed: `_search_rows` already
    # dedupes by slug, so a slug reaches it once. The task seed comes later and
    # can meet a slug again, so it says what happens then.
    seed_relevance: dict[str, float] = {}
    seeds: dict[str, list[str]] = {
        "query": [],
        "symbol": [],
        "task": [],
        "topic": [],
        "memory": [],
        "contract": [],
    }
    # The sections a seed adds about itself; see the docstring.
    sections: dict = {}
    # slug → cheapest distance from a seed. FRACTIONAL, not the hop count: an
    # inferred edge costs `w_inferred_edge` extra, so a neighbour reached only
    # by a guessed link sits further out than one reached by an asserted link
    # at the same hop. Seeds are always 0.
    candidates: dict[str, float] = {}
    # The task as the graph has it, for the read log line: `task` is caller
    # text, and only a slug that resolved is safe to log.
    logged_task: str | None = None

    def add_seed(slug: str, bucket: str) -> None:
        seeds[bucket].append(slug)
        candidates.setdefault(slug, 0)

    if query:
        for r in _search_rows(query, scope, kind):
            seed_relevance[r["slug"]] = r[_RELEVANCE_KEY]
            add_seed(r["slug"], "query")
    if symbol_id:
        found = _context_for_symbol(symbol_id)
        for m in found["memories"]:
            add_seed(m["slug"], "symbol")
        sections["symbol"] = {"symbol_id": symbol_id, "tasks": found["tasks"]}
    if task:
        # A link someone chose gets the top of the content band and a title
        # match the band below it. That leads rather than guarantees: recency,
        # corroboration and confidence still count, so a well-corroborated match
        # can pass a link. `_task_memories` is the strict ordering.
        for m in client.read("read.gq", "addressed_memories", {"task_slug": task}):
            seed_relevance[m["slug"]] = _CONTENT_BAND[1]
            add_seed(m["slug"], "task")
        task_rows = client.read("read.gq", "get_task", {"slug": task})
        logged_task = task_rows[0]["slug"] if task_rows else None
        refs = (task_rows[0].get("symbol_refs") if task_rows else None) or []
        for slug in _memories_citing_symbols(refs):
            seed_relevance[slug] = _CONTENT_BAND[1]
            add_seed(slug, "task")
        if task_rows:
            matches = _title_matches(task_rows[0]["title"])
            for m in _with_relevance(matches, _TITLE_BAND):
                seed_relevance.setdefault(m["slug"], m[_RELEVANCE_KEY])
                add_seed(m["slug"], "task")
    if topic:
        sections["topic"] = _resolve_topic(topic)
        if sections["topic"]:
            for m in client.read(
                "read.gq",
                "memories_for_topic",
                {"topic_slug": sections["topic"]["slug"]},
            ):
                add_seed(m["slug"], "topic")
    if contract:
        contract_topic = _resolve_topic(f"{contract}:contract")
        if contract_topic:
            for m in client.read(
                "read.gq", "memories_for_topic", {"topic_slug": contract_topic["slug"]}
            ):
                add_seed(m["slug"], "contract")
        sections["contract"] = {
            "key_norm": contract,
            "kind": contract_kind,
            "topic": contract_topic,
            "bindings": (
                _contract_bindings(contract, contract_kind)
                if contract_kind
                else {"providers": [], "consumers": []}
            ),
        }
    if memory:
        rows = client.read("read.gq", "get_memory", {"slug": memory})
        if rows:
            add_seed(memory, "memory")
        sections["memory"] = {
            "slug": memory,
            "neighbors": _memory_neighbors(memory),
            "symbols": _memory_symbols(rows[0] if rows else None),
        }

    # ── Expand ────────────────────────────────────────────────────
    _expand_from_seeds(candidates, hops)

    # No seeds matched (and nothing to expand from) — skip the global edge scan.
    if not candidates:
        _log_memory_read("recall", [], session_id, logged_task)
        return {"memories": [], "contradictions": [], "seeds": {}, **sections}

    # ── Prune + score ─────────────────────────────────────────────
    edge_index = _edge_index()
    if not include_superseded:
        candidates = {
            s: h for s, h in candidates.items() if s not in edge_index["superseded"]
        }

    def norm_bm25(slug: str) -> float:
        """0.0 for a candidate no seed gave a relevance — a ``symbol_id`` or
        topic seed, or a neighbour pulled in by expansion. Those are ranked by
        the rest of the composite score and their distance penalty."""
        return seed_relevance.get(slug, 0.0)

    # Scored from the score columns alone: expansion can reach most of the graph
    # to return twenty memories, so `content` is read for the winners only.
    # Walked in `candidates` order, not row order: the sort is stable, so seed
    # position is what breaks a tie.
    score_rows = {
        row["slug"]: row
        for row in _read_by_slugs("memory_score_columns", list(candidates))
    }
    scored: list[tuple[float, str]] = []
    for slug, hop in candidates.items():
        row = score_rows.get(slug)
        if row is None:
            continue
        base = _score(
            norm_bm25=norm_bm25(slug),
            age_days=_age_days(row.get("updated_at") or row.get("created_at"), now),
            corroboration=edge_index["corroboration"].get(slug, 0),
            confidence=row.get("confidence"),
            is_superseded=slug in edge_index["superseded"],
            is_contradicted=slug in edge_index["contradicted"],
            rank_cfg=rank_cfg,
        )
        scored.append((base - rank_cfg.w_hop * hop, slug))
    scored.sort(key=lambda t: -t[0])
    ranked = [slug for _, slug in scored][:limit]
    nodes = {
        row["slug"]: row for row in _read_by_slugs("get_memories_by_slugs", ranked)
    }
    # A memory deleted between the two reads has no row.
    returned = _fit_contents([nodes[slug] for slug in ranked if slug in nodes])

    # ── Contradictions among the RETURNED memories ────────────────
    # Only over the limited result set, so every pair references a memory the
    # caller actually receives.
    returned_by_slug = {n["slug"]: n for n in returned}
    in_scope = _contradiction_in_scope(scope, every=scope is None)
    contradictions: list[dict] = []
    seen_pairs: set[tuple[str, str]] = set()
    position = {slug: i for i, slug in enumerate(returned_by_slug)}
    # Matched on the source end only and filtered on the target here, so a
    # pair whose two ends fall in different chunks is still found. `limit` has
    # no cap, so the returned set can outgrow one chunk.
    edges = [
        e
        for e in _read_by_slugs("contradicts_out_of", list(position))
        if e["b_slug"] in position
    ]
    # Ordered by the returned memories, so the result does not depend on the
    # order the engine yields edges in.
    for edge in sorted(
        edges, key=lambda e: (position[e["a_slug"]], position[e["b_slug"]])
    ):
        a, b = edge["a_slug"], edge["b_slug"]
        if not in_scope(returned_by_slug[a], returned_by_slug[b]):
            continue
        pair = tuple(sorted((a, b)))
        if pair not in seen_pairs:
            seen_pairs.add(pair)
            contradictions.append({"a": pair[0], "b": pair[1]})

    _log_memory_read("recall", [n["slug"] for n in returned], session_id, logged_task)
    return {
        "memories": returned,
        "contradictions": contradictions,
        "seeds": {k: v for k, v in seeds.items() if v},
        **sections,
    }
