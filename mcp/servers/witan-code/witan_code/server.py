import asyncio
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from fastmcp import Context, FastMCP
from mcp.types import ToolAnnotations

from witan_core import caching
from witan_core.observability import get_logger
from witan_core.observability.middleware import ObservabilityMiddleware

from . import bridge, bridge_extractors, elicit, indexer, ingest, stitch, views
from . import config as cfg_module
from . import identity as identity_module
from . import repo as repo_module
from . import store as store_module
from .graph import OmnigraphClient

if TYPE_CHECKING:
    from .remote.store import RemoteStoreClient

# ── Startup ───────────────────────────────────────────────────────

logger = get_logger("witan.code.server")

cfg = cfg_module.load()

mcp = FastMCP(
    "witan-code",
    instructions=(
        "Tree-sitter code graph across one or many repositories: resolve symbol "
        "definitions, callers, callees, references, and change-impact, and trace "
        "cross-repo contracts (env vars, endpoints, packages, services).\n\n"
        "Symbol ids have the form `<repo>#<path/to/file.py>::<QualifiedName>` "
        "(a whole module is `<repo>#<path/to/file.py>::<module>`). Name-based "
        "tools return this id in the `symbol_id` field; pass it straight back to "
        "the id-routed tools (code_find_references / code_callers / code_impact / "
        "code_cross_repo_impact), or to code_find_definition(symbol_id=...) to "
        "check that one id still exists. Symbol ids compose with witan memory via soft "
        "references.\n\n"
        "Repo scoping: tools auto-detect the current repo from `.git/config`. Pass "
        "`repo` (a canonical URI like `https://github.com/mitodl/ol-django`) to "
        "scope to one repo, or omit it when outside any repo to fan out across "
        "every indexed repo. An empty `repo` behaves like omitting it; it does "
        "not force a fan-out. A fan-out concatenates each store's BM25-ranked "
        "results rather than producing one global ordering.\n\n"
        "Branch semantics: name-routed tools (code_find_definition, "
        "code_search_symbol, code_symbols_in_file) accept `branch` — either a "
        "git branch name, or a specific writer's view of one (`act-bob/feature_x`, "
        "as listed by code_indexed_branches). A branch has one view per writer, "
        "so reads prefer this process's own and fall back to another's; naming a "
        "view reads exactly that agent's in-flight work. The default follows the "
        "current checkout's branch ONLY when querying the current detected repo; "
        "when you pass `repo` for a different repo and omit `branch`, you read "
        "that store's default (main) view — pass `branch` "
        "explicitly to target another view. `symbol_id` does not encode a "
        "branch, so the id-routed tools follow the same default, reading the "
        "checkout's branch view when the id's repo is the current detected repo "
        "and that store's main view otherwise. code_callers, code_impact and "
        "code_cross_repo_impact and code_find_references also accept `branch` "
        "for the id's repo (pass the default branch, e.g. `main`, to read main "
        "from a checkout whose own branch is indexed — where a symbol the "
        "branch removed no longer exists).\n\n"
        "min_precision (`heuristic` default | `precise`) on the interface and "
        "cross-repo tools: `precise` keeps only edges also confirmed by a "
        "canonical-symbol join, suppressing false positives.\n\n"
        "Calls/References edges are heuristic (syntactic name resolution), not a "
        "precise call graph; code_find_references includes code_callers."
    ),
    # Let clients cache this server's tool list instead of re-listing it every
    # session. Scope stays private: a code graph is scoped to its repos.
    **caching.hint_kwargs(),
)

# Registered FIRST so it ends up OUTERMOST — see the note in
# witan_core.observability.middleware about why it must sit outside MRTR.
mcp.add_middleware(ObservabilityMiddleware())

# Carries `elicit.confirm`/`elicit.text` asks over MCP 2026-07-28, which has no
# server→client back-channel to run them on. Inert on the handshake eras.
mcp.add_middleware(elicit.MRTRElicitationMiddleware())

# The `io.modelcontextprotocol/tasks` extension (SEP-2663), which lets a client
# take a handle on a long `code_reindex` and poll it instead of holding a tool
# call open for minutes. Optional (`witan-code[tasks]`): it pulls a Docket/Redis
# stack that the default in-process `memory://` backend does not need. The
# flag has to gate the tool declaration too — a `task=True` tool refuses to
# serve at all when the extension is missing, rather than degrading.
#
# Note the backend defaults to in-process `memory://`, which is what a per-repo
# stdio server wants. A multi-replica deployment polling through a round-robin
# LB would need a shared Docket backend (FASTMCP_DOCKET_URL) — moot today, since
# indexing needs a git checkout the deployment doesn't have.
try:
    from fastmcp_tasks import TasksExtension
except ImportError:
    TASKS_ENABLED = False
else:
    TASKS_ENABLED = True
    mcp.add_extension(TasksExtension())

# Client cache keyed by "store path|branch" ("" = main).
_clients: dict[str, OmnigraphClient] = {}

# Known branch sets per store, with a short TTL: a cache miss re-lists (so a
# branch created after server start appears immediately) and expiry bounds how
# long a deleted branch (e.g. `branches --prune`) keeps routing reads before
# they degrade back to main.
_store_branches: dict[str, tuple[float, frozenset[str]]] = {}
_BRANCH_CACHE_TTL = 30.0

# repo_module.detect()/store_branch() spawn git subprocesses, and every
# per-repo AND bridge read that follows "the current checkout" calls them.
# A short TTL amortizes a burst of tool calls within one agent turn (the
# common case) while still picking up a branch switch within a couple
# seconds. Tests DO have to know about it: the TTL outlives a single test, so
# it leaks across test boundaries and a later test's WITAN_REPO/branch setup
# is silently ignored inside the window. Whether that lands depends on how
# fast the preceding tests ran, which makes it a race rather than a reliable
# failure. The autouse ``_fresh_git_context`` fixture clears it between tests;
# tests that change git state *mid-test* must still call
# ``_git_context.clear()`` themselves.
_git_context: dict[str, tuple[float, str | None]] = {}
_GIT_CONTEXT_TTL = 2.0

# Whether reads that name no repo or branch follow this process's own
# checkout. See ``use_config(follow_checkout=False)``.
_follow_checkout = True


def _cached_git(key: str, fn) -> str | None:
    cached = _git_context.get(key)
    if cached is not None:
        stamp, val = cached
        if time.monotonic() - stamp < _GIT_CONTEXT_TTL:
            return val
    val = fn()
    _git_context[key] = (time.monotonic(), val)
    return val


def _cached_detect() -> str | None:
    if not _follow_checkout:
        return None
    return _cached_git("detect", lambda: store_module.detect_repo(cfg))


def _cached_store_branch() -> str | None:
    return _cached_git("store_branch", repo_module.store_branch)


def _client_for_ref(ref, branch: str | None = None) -> OmnigraphClient:
    key = f"{ref}|{branch or ''}"
    if key not in _clients:
        _clients[key] = ref.client(cfg, branch=branch)
    return _clients[key]


def _branch_in_store(ref, branch: str) -> bool:
    key = str(ref)
    cached = _store_branches.get(key)
    if cached is not None:
        stamp, branches = cached
        if time.monotonic() - stamp < _BRANCH_CACHE_TTL and branch in branches:
            return True
    try:
        branches = frozenset(_client_for_ref(ref).list_branches())
    except Exception:  # noqa: BLE001 — degrade to main on any listing failure
        return False
    _store_branches[key] = (time.monotonic(), branches)
    return branch in branches


def _known_branches(store) -> list[str]:
    """``store``'s branch names as of the last listing — no subprocess of its own.

    Only meaningful right after a ``_branch_in_store`` miss, which is the one
    path that reaches it: a miss re-lists and refreshes this cache (or fails,
    leaving nothing, which degrades to main). Listing again here would double
    the ``branch list`` subprocesses on every read that falls back.
    """
    cached = _store_branches.get(str(store))
    return sorted(cached[1]) if cached else []


def _resolve_branch(store, repo: str, requested: str | None) -> str | None:
    """Effective omnigraph branch for a read: None = the store's main branch.

    An explicit ``requested`` value is either a full view name (it carries a
    ``/``, so it names one specific writer's view — that is how an agent reads
    a *teammate's* in-flight work, the payoff of keeping branch views on the
    shared graph) or a git branch name, which resolves to this process's own
    view of it and then, failing that, to anyone's. Unknown either way it
    degrades to main rather than erroring.

    With no request, a query against the *current* repo follows the checkout's
    branch, again preferring this process's own view: an agent on a feature
    branch sees what it itself indexed, not a colleague's half-written state.
    """
    if requested:
        # Only an actor prefix tells a view name from a git branch — a git
        # branch may contain "/" itself (`feature/new-api`) — and a name that
        # looks like a view but isn't in this store falls through to being
        # read as a branch rather than silently degrading to main.
        if views.owner(requested) and _branch_in_store(store, requested):
            return requested
        # Same git→store mapping as indexing, so a request for branch "main"
        # in a master-default repo routes to its "_main" views rather than the
        # store's default view.
        return _view_for_branch(store, repo_module.branch_store_name(requested))
    if repo == _cached_detect():
        b = _cached_store_branch()
        if b:
            return _view_for_branch(store, b)
    return None


def _view_for_branch(store, branch: str) -> str | None:
    """This actor's view of ``branch`` in ``store``, else any, else main.

    ``branch`` is the sanitized component, already mapped by the caller (see
    ``views.views_for_branch``).

    Falling back to another writer's view is deliberate: before a developer
    has indexed a branch themselves, the closest thing to "the code on
    feature-x" is whatever view of feature-x does exist, and reading — unlike
    writing — is not the operation that needs an owner. Ties break by actor id
    so the choice is at least stable between calls.
    """
    mine = views.repo_view(branch, actor=identity_module.actor_id())
    if _branch_in_store(store, mine):
        return mine
    candidates = views.views_for_branch(_known_branches(store), branch)
    return candidates[0].name if candidates else None


def _client_for_repo(repo: str, branch: str | None = None) -> OmnigraphClient | None:
    """Client for a specific repo's store (origin scoping), or None if absent."""
    store = store_module.store_for_repo(repo, cfg)
    if not store.exists():
        return None
    return _client_for_ref(store, _resolve_branch(store, repo, branch))


def _client_for_symbol(
    symbol_id: str, branch: str | None = None
) -> OmnigraphClient | None:
    """Route a `repo#path::Name` id to the store of its repo prefix.

    ``branch`` selects the view as it does for ``_client_for_repo``; omitted,
    the read follows the checkout's branch only for the detected repo.
    """
    return _client_for_repo(symbol_id.split("#", 1)[0], branch)


def _all_clients() -> list[OmnigraphClient]:
    """A client per indexed per-repo store (excludes the shared bridge store)."""
    return [_client_for_ref(ref) for ref in store_module.per_repo_stores(cfg)]


def _resolve_clients(
    repo: str | None, branch: str | None = None
) -> list[OmnigraphClient]:
    """Stores to query: the named repo → the current repo → all repos (fan-out).

    Rows already carry their `repo`, so fan-out results are self-tagging.
    ``branch`` scopes the single-repo cases; fan-out always reads main.
    """
    if repo:
        client = _client_for_repo(repo, branch)
        return [client] if client else []
    slug = _cached_detect()
    if slug:
        client = _client_for_repo(slug, branch)
        if client is not None:
            return [client]
    return _all_clients()


def _resolve_bridge_branch(
    store, repo: str | None, requested: str | None = None
) -> str | None:
    """Effective bridge branch for reads scoped to ``repo``: None = bridge main.

    Mirrors ``_resolve_branch``'s "current repo only" rule: the overlay is a
    *specific* repo's in-flight bindings on top of everyone else's main
    (docs/BRANCH_INDEXING.md § Bridge store), so it only applies
    automatically when ``repo`` is the checkout's own detected repo — an
    agent asking about some other repo's symbol while sitting elsewhere
    should not silently pick up an unrelated overlay branch.

    ``requested`` is a git branch name, read through the same git→store
    mapping as indexing, so the repo's default branch (or any branch with no
    overlay for ``repo``) reads bridge main. That is how a caller pins a read
    to main from a checkout whose own branch has an overlay.

    It mirrors the owner preference too: this actor's overlay first, then any
    writer's overlay of the same repo+branch.
    """
    if repo is None:
        return None
    if requested:
        branch = repo_module.branch_store_name(requested)
    elif repo != _cached_detect():
        return None
    else:
        branch = _cached_store_branch()
    if not branch:
        return None
    mine = views.bridge_view(branch, repo, actor=identity_module.actor_id())
    if _branch_in_store(store, mine):
        return mine
    candidates = views.views_for_branch(
        _known_branches(store), branch, bridge=True, repo=repo
    )
    return candidates[0].name if candidates else None


def _bridge_client(
    repo: str | None = None, branch: str | None = None
) -> OmnigraphClient | None:
    """Resolve the shared cross-repo bridge client, or None if not built yet.

    When ``repo`` is omitted, auto-detects the current checkout's repo. Reads
    are scoped to that repo's bridge branch overlay when it's on a
    non-default git branch that has already been written to the bridge;
    otherwise (no repo context, on the default branch, or nothing written to
    that branch's overlay yet) reads see bridge main. ``branch`` names the git
    branch whose overlay to read instead of the checkout's.
    """
    store = store_module.bridge_store(cfg)
    if not store.exists():
        return None
    if repo is None:
        repo = _cached_detect()
    return _client_for_ref(store, _resolve_bridge_branch(store, repo, branch))


def _remote_caller() -> bool:
    """Whether this request came from a token-authenticated remote caller.

    The index-now fallbacks index the SERVER's working directory. A remote
    caller's checkout is not on this machine, and a read-only token (the web
    UI's, see ``witan.ui_access``) must not reach a write through a read tool,
    so neither fallback offers itself to one. A local stdio server has no
    token and keeps the offer.
    """
    # Imported at call time, as in ``ingest``: it is only meaningful inside a
    # request, and this module is imported by the CLI too.
    from fastmcp.server.dependencies import get_access_token

    return get_access_token() is not None


async def _confirm_and_reindex(
    ctx: Context | None, repo: str
) -> OmnigraphClient | None:
    """Offer to index ``repo`` now if its store is missing AND it's the repo
    we're actually sitting in (code_reindex has no way to index anything
    else). Returns a fresh client on an accepted+successful index, else None
    — callers must fall back to their existing shaped-empty return exactly as
    before elicitation existed. Never offered to a remote caller
    (``_remote_caller``).
    """
    if _remote_caller() or repo != _cached_detect():
        return None
    ok = await elicit.confirm(
        ctx,
        f"No code graph indexed yet for {repo}. Index it now? "
        "(may take a while on a large repo)",
        default_when_unsupported=False,
        title="Index now?",
    )
    if not ok:
        return None
    target = repo_module.root() or Path.cwd()
    try:
        await asyncio.to_thread(indexer.index_path, target, force=False, config=cfg)
    except Exception:  # noqa: BLE001 — indexing failure degrades like a missing store
        return None
    return _client_for_repo(repo)


async def _confirm_and_reindex_bridge(ctx: Context | None) -> OmnigraphClient | None:
    """Offer to index the CURRENT repo when the shared cross-repo bridge store
    doesn't exist at all yet (indexing any repo creates/populates it). Same
    additive fallback contract as ``_confirm_and_reindex``, and likewise never
    offered to a remote caller.
    """
    if _remote_caller():
        return None
    repo = _cached_detect()
    if repo is None:
        return None
    ok = await elicit.confirm(
        ctx,
        f"No cross-repo graph indexed yet. Index the current repo ({repo}) "
        "now to start building it?",
        default_when_unsupported=False,
        title="Index now?",
    )
    if not ok:
        return None
    target = repo_module.root() or Path.cwd()
    try:
        await asyncio.to_thread(indexer.index_path, target, force=False, config=cfg)
    except Exception:  # noqa: BLE001 — indexing failure degrades like a missing store
        return None
    return _bridge_client()


def _fan_out(clients: list[OmnigraphClient], fn) -> list[dict]:
    """Run ``fn(client) -> list[dict]`` across clients in parallel threads.

    Falls back to a simple loop for 0–1 clients to avoid thread-pool overhead
    on the common single-repo case.
    """
    if len(clients) <= 1:
        return [row for c in clients for row in fn(c)]
    out: list[dict] = []
    errors: list[Exception] = []
    with ThreadPoolExecutor(max_workers=min(len(clients), 8)) as pool:
        futures = {pool.submit(fn, c): c for c in clients}
        for f in as_completed(futures):
            try:
                out.extend(f.result())
            except Exception as exc:  # noqa: BLE001 - re-raised if every client failed
                errors.append(exc)
    if errors and not out:
        raise errors[0]
    return out


def _as_symbol_id(rows: list[dict]) -> list[dict]:
    """Rename the identifier field `slug` → `symbol_id` on returned Symbol rows.

    Queries project the Symbol's identifier as `slug`, but every tool that
    consumes an id names its parameter `symbol_id`. Renaming at the output
    boundary makes the value round-trip under one name (definition → references)
    without changing the stored field or the internal traversal code.
    """
    return [{"symbol_id" if k == "slug" else k: v for k, v in r.items()} for r in rows]


def _file_id(path: str, repo: str) -> str:
    """Build the CodeFile id (`repo#relpath`) for a repo-relative or abs path."""
    p = Path(path)
    if _follow_checkout:
        base = repo_module.root() or Path.cwd()
    elif not p.is_absolute():
        # The cwd's checkout is not the file's (see use_config), so a relative
        # path is already relative to its repo's root.
        return f"{repo}#{p.as_posix()}"
    else:
        # Nor is an absolute path under the cwd's checkout: use its own.
        base = repo_module.root(p.parent) or p.parent
    try:
        rel = (
            p.resolve().relative_to(base.resolve()).as_posix()
            if p.is_absolute() or p.exists()
            else p.as_posix()
        )
    except ValueError:
        rel = p.as_posix()
    return f"{repo}#{rel}"


# ── Tools ─────────────────────────────────────────────────────────

#: MCP tool annotations; every tool here carries one. A read that finds no
#: index can offer to build it (``_confirm_and_reindex``), but only after the
#: user accepts an elicitation, so those reads still count as read-only.
READ = ToolAnnotations(read_only_hint=True)
#: Writes derived data a re-run reproduces without deleting any: a branch view.
REBUILD = ToolAnnotations(
    read_only_hint=False, destructive_hint=False, idempotent_hint=True
)
#: Rebuilds an index a re-run reproduces, but deletes the stale rows of changed,
#: vanished and newly ignored files before loading their replacements, so a
#: load that fails part-way leaves those files missing from the index.
REINDEX = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=True
)
#: Runs arbitrary named mutations or loads, which can overwrite or delete rows.
MUTATE = ToolAnnotations(read_only_hint=False, destructive_hint=True)


@mcp.tool(annotations=READ)
async def code_find_definition(
    name: str | None = None,
    repo: str | None = None,
    branch: str | None = None,
    symbol_id: str | None = None,
    ctx: Context | None = None,
) -> list[dict]:
    """
    Find symbol definitions whose name or qualified name matches ``name``.

    Returns matching symbols (function, method, class, module, …) with their
    ``symbol_id``, file, line range, signature, docstring, and ``repo`` of
    origin. Feed a returned ``symbol_id`` to code_find_references / code_callers
    / code_impact. A name lookup returns at most 50 rows per repo; to check
    whether one known id still exists, pass ``symbol_id`` instead.

    Parameters
    ----------
    name:
        Bare name (``run``) or qualified name (``Service.run``). Pass this or
        ``symbol_id``, not both.
    repo:
        Repo to search; see instructions.
    branch:
        Branch or view to read; see instructions.
    symbol_id:
        One exact id to look up instead of a name. Returns that symbol alone,
        or ``[]`` when the id's repo has no index or the index has no such
        symbol. Routed by the id's repo, so ``repo`` is ignored; ``branch``
        still selects the view.
    """
    if (name is None) == (symbol_id is None):
        msg = (
            "Pass name or symbol_id, not both or neither "
            f"(got name={name!r}, symbol_id={symbol_id!r})."
        )
        raise ValueError(msg)
    if symbol_id is not None:
        client = _client_for_symbol(symbol_id, branch)
        if client is None:
            return []
        return _as_symbol_id(
            client.read("code_read.gq", "get_symbol", {"id": symbol_id})
        )

    def _query(client: OmnigraphClient) -> list[dict]:
        rows = client.read(
            "code_read.gq", "find_by_qualified_name", {"qualified_name": name}
        )
        return rows or client.read("code_read.gq", "find_by_name", {"name": name})

    matches = _as_symbol_id(_fan_out(_resolve_clients(repo, branch), _query))

    if repo is None:
        repos = sorted({m["repo"] for m in matches if m.get("repo")})
        if len(repos) > 1:
            chosen = await elicit.choose_repo(
                ctx,
                f"'{name}' matches in {len(repos)} repos: {', '.join(repos)}. "
                "Reply with one repo URI to narrow the results, or leave blank "
                "to see every match.",
                repos,
            )
            if chosen is not None:
                matches = [m for m in matches if m.get("repo") == chosen]

    return matches


@mcp.tool(annotations=READ)
async def code_find_references(
    symbol_id: str,
    branch: str | None = None,
    consumer_branches: dict[str, str] | None = None,
    ctx: Context | None = None,
) -> list[dict]:
    """
    Find symbols that reference or call ``symbol_id`` (incoming edges).

    Supersets code_callers (references includes calls); use code_callers when
    you want calls only. Heuristic — may miss or over-report.

    For a definition in a shared package namespace (``mitol.*``) the rows also
    hold its uses in other indexed repos, from the cross-repo bridge. Each
    names the enclosing symbol, with ``start_line`` and ``end_line`` the line
    of the use, and at most 200 are listed. A use is any load of the name (a
    call, a base class, a constant), imported by its module path or through
    the parent package that re-exports it.

    Those uses come from the bridge view ``branch`` selects for the
    definition's repo, which holds every other repo as bridge main has it (a
    branch overlay, as main had it when the overlay was forked). A
    repo named in ``consumer_branches`` whose branch has a bridge overlay has
    its uses read from that overlay instead. An overlay is a copy of bridge
    main taken when the branch was first indexed, so outside the files the
    branch has re-indexed it holds what main held then: one forked before
    main had the repo's uses shows none in the files the branch left alone.

    Parameters
    ----------
    symbol_id:
        The symbol to start from (a ``symbol_id`` from a name-based tool).
    branch:
        Branch or view of ``symbol_id``'s repo to read; see instructions.
    consumer_branches:
        Git branch to read each other repo's uses at, keyed by repo URI (e.g.
        the branch each open editor folder is on). A repo left out, or whose
        branch has no bridge overlay, reads its default branch's uses.
    """
    client = _client_for_symbol(symbol_id, branch)
    if client is None:
        # As in code_callers: the fallback's client reads the checkout's view.
        if await _confirm_and_reindex(ctx, symbol_id.split("#", 1)[0]) is None:
            return []
        client = _client_for_symbol(symbol_id, branch)
    refs = client.read("code_read.gq", "referencers", {"id": symbol_id})
    callers = client.read("code_read.gq", "callers", {"id": symbol_id})
    seen = {r["slug"] for r in refs}
    return _as_symbol_id(
        refs + [c for c in callers if c["slug"] not in seen]
    ) + _external_uses(symbol_id, branch, client, consumer_branches or {})


#: Uses from other repos ``code_find_references`` lists, as many as the
#: ``referencers`` query returns. The bridge read's own limit is a ceiling.
_EXTERNAL_USES_LIMIT = 200


def _external_uses(
    symbol_id: str,
    branch: str | None,
    repo_client: OmnigraphClient,
    consumer_branches: dict[str, str],
) -> list[dict]:
    """Uses of ``symbol_id`` in other repos (``ExternalUse`` rows), in
    ``code_find_references``' row shape.

    By its module path, and by its package's name for it when ``repo_client``
    (the definition repo's graph) holds the package's re-export of it. A repo
    in ``consumer_branches`` with a bridge overlay for its branch has its rows
    replaced by the overlay's before the rows are capped.
    """
    targets = bridge.imported_as(symbol_id)
    if not targets:
        return []
    definition_repo = symbol_id.split("#", 1)[0]
    client = _bridge_client(repo=definition_repo, branch=branch)
    if client is None:
        return []
    alias = bridge.package_alias(symbol_id)
    if alias is not None:
        try:
            importers = repo_client.read(
                "code_read.gq", "importing_files", {"id": alias.exported}
            )
        except Exception:  # a deployed witan whose code_read.gq predates it
            # Unconfirmed, the package's name is left out: matching it without
            # the re-export could list another submodule's same-named
            # definition's uses.
            logger.warning("witan.code.references.re_export_read_failed", exc_info=True)
            importers = []
        if any(row["slug"] in alias.init_files for row in importers):
            targets.append(alias.name)
    store = store_module.bridge_store(cfg)
    branch_rows: list[dict] = []
    replaced: list[str] = []
    for repo, git_branch in consumer_branches.items():
        if repo == definition_repo:
            continue  # `client` already reads this repo at `branch`
        overlay = _resolve_bridge_branch(store, repo, git_branch)
        if overlay is None:
            continue
        try:
            branch_rows += _client_for_ref(store, overlay).read(
                "bridge.gq",
                "external_uses_by_targets_in_repo",
                {"targets": targets, "repo": repo},
            )
        except Exception:  # an overlay forked from a bridge before ExternalUse
            logger.warning(
                "witan.code.references.consumer_uses_failed",
                repo=repo,
                view=overlay,
                exc_info=True,
            )
            continue
        replaced.append(repo)
    try:
        rows = client.read(
            "bridge.gq",
            "external_uses_by_targets",
            {"targets": targets, "except_repos": replaced},
        )
    except Exception:  # a bridge or deployment from before ExternalUse
        # The in-repo rows are already read; losing them to this one would
        # turn an upgrade into a Find References that fails outright. An
        # overlay indexed since the upgrade still has its repo's rows.
        logger.warning("witan.code.references.external_uses_failed", exc_info=True)
        rows = []
    rows += branch_rows
    rows.sort(key=lambda r: (r["repo"], r["file"], r["line"]))
    out: dict[tuple[str, str, int], dict] = {}
    for row in rows:
        key = (row["repo"], row["file"], row["line"])
        if key in out:
            continue  # the module path and the package's re-export on one line
        if len(out) == _EXTERNAL_USES_LIMIT:
            break
        file_id = f"{row['repo']}#{row['file']}"
        enclosing = row["symbol_id"] or f"{file_id}::<module>"
        qualified_name = enclosing.partition("::")[2]
        out[key] = {
            "symbol_id": enclosing,
            "repo": row["repo"],
            "file_id": file_id,
            "name": qualified_name.rpartition(".")[2],
            "qualified_name": qualified_name,
            "kind": None,
            "start_line": row["line"],
            "end_line": row["line"],
        }
    return list(out.values())


# Each value is also the name of the code_read.gq query that answers it.
CallDirection = Literal["callers", "callees"]


@mcp.tool(annotations=READ)
async def code_callers(
    symbol_id: str,
    direction: CallDirection = "callers",
    branch: str | None = None,
    ctx: Context | None = None,
) -> list[dict]:
    """
    Find symbols that call ``symbol_id``, or that ``symbol_id`` calls.

    Follows Calls edges into ``symbol_id`` by default, or out of it with
    ``direction="callees"``. Heuristic name-resolution based; not a precise
    call graph. For calls plus other references use code_find_references.

    Parameters
    ----------
    symbol_id:
        The symbol to start from (a ``symbol_id`` from a name-based tool).
    direction:
        ``callers`` (default) or ``callees``. A call into another file of the
        repo is listed when it goes through an import (Python, TS/JS); a call
        through an instance or a re-export, or into a library, is not.
    branch:
        Branch or view of ``symbol_id``'s repo to read; see instructions.
    """
    client = _client_for_symbol(symbol_id, branch)
    if client is None:
        # The fallback's client reads the checkout's view; re-resolve so an
        # explicit `branch` still applies on this first call.
        if await _confirm_and_reindex(ctx, symbol_id.split("#", 1)[0]) is None:
            return []
        client = _client_for_symbol(symbol_id, branch)
    return _as_symbol_id(client.read("code_read.gq", direction, {"id": symbol_id}))


@mcp.tool(annotations=READ)
async def code_impact(
    symbol_id: str,
    max_depth: int = 5,
    max_nodes: int = 200,
    branch: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """
    Estimate change impact: the transitive set of callers of ``symbol_id``.

    Performs a breadth-first traversal over Calls edges, capping at ``max_depth``
    levels and ``max_nodes`` total. Returns the reached symbols and whether the
    traversal was truncated. Heuristic — see code_callers.

    Parameters
    ----------
    symbol_id:
        The symbol to start from (a ``symbol_id`` from a name-based tool).
    max_depth:
        Maximum BFS depth (default 5).
    max_nodes:
        Cap on total symbols returned (default 200).
    branch:
        Branch or view of ``symbol_id``'s repo to walk; see instructions.
        Callers in other repos are read from their default view.
    """
    root_repo = symbol_id.split("#", 1)[0]

    def client_for(sid: str) -> OmnigraphClient | None:
        # `branch` names a view of the root's repo; another repo has no view
        # of that name to read, so it keeps its own default.
        repo = sid.split("#", 1)[0]
        return _client_for_repo(repo, branch if repo == root_repo else None)

    if (
        client_for(symbol_id) is None
        and await _confirm_and_reindex(ctx, root_repo) is None
    ):
        return {"root": symbol_id, "impacted": [], "truncated": False}

    visited: dict[str, dict] = {}
    frontier = [symbol_id]
    truncated = False
    depth = 0

    while frontier and depth < max_depth:
        next_frontier: list[str] = []
        for sid in frontier:
            # Route each node to its repo's store, so impact can cross repos.
            client = client_for(sid)
            if client is None:
                continue
            for caller in client.read("code_read.gq", "callers", {"id": sid}):
                cid = caller["slug"]
                if cid in visited or cid == symbol_id:
                    continue
                if len(visited) >= max_nodes:
                    truncated = True
                    break
                caller["depth"] = depth + 1
                visited[cid] = caller
                next_frontier.append(cid)
            if truncated:
                break
        if truncated:
            break
        frontier = next_frontier
        depth += 1

    if frontier and depth >= max_depth:
        truncated = True

    return {
        "root": symbol_id,
        "impacted": _as_symbol_id(list(visited.values())),
        "truncated": truncated,
    }


@mcp.tool(annotations=READ)
async def code_symbols_in_file(
    path: str,
    repo: str | None = None,
    branch: str | None = None,
    ctx: Context | None = None,
) -> list[dict]:
    """
    List symbols defined in ``path`` (repo-relative or absolute).

    A file is inherently repo-local, so this resolves a single repo (no fan-out):
    the given ``repo`` or, if omitted, the current repo.

    Parameters
    ----------
    path:
        Source file path.
    repo:
        Repo the file belongs to. Defaults to the current repo.
    branch:
        Branch or view to read; see instructions.
    """
    slug = repo or _cached_detect()
    if slug is None:
        slug = await elicit.text(
            ctx,
            "No repo detected for this file (not in a git repo, or no remote). "
            "Enter its canonical repo URI (e.g. https://github.com/org/name):",
            default="",
            title="Repo URI",
        )
        if not slug:
            return []
    client = _client_for_repo(slug, branch)
    if client is None:
        client = await _confirm_and_reindex(ctx, slug)
        if client is None:
            return []
    return _as_symbol_id(
        client.read(
            "code_read.gq", "symbols_in_file", {"file_id": _file_id(path, slug)}
        )
    )


SymbolKind = Literal[
    "function",
    "method",
    "class",
    "module",
    "variable",
    "interface",
    "type",
    "enum",
    "key",
    "table",
    "cte",
    "block",
]


#: omnigraph's typecheck code for a ``search`` over a field with no full-text
#: index. A store still on the schema from before ``Symbol.docstring`` gained
#: ``@index`` answers the docstring run with it on omnigraph 0.15 (0.13 scans
#: the field instead and answers).
_NO_FTS_INDEX = "T27:"

#: Marks a docstring-run row inside one store's results until the union
#: in ``code_search_symbol`` has placed it. Never reaches a caller.
_DOCSTRING_ONLY = "_docstring_only"

#: Marks the row a store adds to its results when it skipped the docstring
#: run, carrying the reason. ``code_search_symbol`` turns these into its
#: ``note``; the row itself never reaches a caller.
_DOCSTRING_SKIPPED = "_docstring_skipped"


def _docstring_search(
    client: "OmnigraphClient | RemoteStoreClient", name: str, params: dict
) -> tuple[list[dict], str | None]:
    """The docstring BM25 run's rows, and why it was skipped if it was.

    Two cases answer with no rows and a reason instead of failing the search. A
    store whose schema lacks the index refuses the run with ``T27``: a local
    store gains the index on its next index, which applies the schema
    (``store.ensure_store``), and a cluster graph when the data tier's
    ``cluster apply`` runs with the new schema. And a deployed MCP tier older
    than the query (``code_transport = "mcp"``, ``RemoteStoreClient``) looks
    the name up in its own bundled ``code_read.gq`` and refuses one it does not
    have. Either way the name run still answers, so the mismatch costs
    docstring matches, not the search. The reason goes back to the caller as
    well as to the log, because against a deployed store the log line lands in
    the server's log, which the agent holding the partial result never sees.
    """
    try:
        return client.read("code_read.gq", name, params), None
    except RuntimeError as exc:
        text = str(exc)
        if _NO_FTS_INDEX in text:
            reason = (
                "the store has no full-text index on Symbol.docstring (reindex "
                "the repo for a local store; a deployed store gains it when the "
                "data tier applies the current schema)"
            )
        elif f"{name!r} not found in source" in text:
            reason = (
                "the witan-code tier serving the store predates docstring "
                "search (roll out the witan-code tier)"
            )
        else:
            raise
        logger.warning(
            "witan.code.search.docstring_search_unavailable",
            store=str(client),
            error=text,
            recovery=(
                "reindex the repo (local store), or roll out the data tier and "
                "witan-code tier (deployment)"
            ),
        )
        return [], reason


@mcp.tool(annotations=READ)
def code_search_symbol(
    query: str,
    kind: SymbolKind | None = None,
    repo: str | None = None,
    branch: str | None = None,
) -> dict:
    """
    Full-text search over symbol qualified names and docstrings (BM25-ranked).

    Use to locate a symbol when you only remember part of its name, or by what
    its docstring says it does (e.g. "rate limiting"). Each result carries its
    ``symbol_id`` and ``repo`` of origin.

    Name matches come first, then symbols whose docstring matches and whose
    name does not. Each group holds up to 50 results per store.

    Only the first 500 characters of a docstring are indexed, so a phrase that
    appears later in a long docstring does not match.

    Returns ``{"symbols": [...]}``. When a store could not run the docstring
    search (its schema has no docstring index, or the deployed tier predates
    the query), the result also carries a ``note`` starting with ``docstring
    search unavailable`` that says why. Results from that store are then name
    matches only, so a symbol findable only by its docstring is missing.

    Parameters
    ----------
    query:
        Search terms matched against ``qualified_name`` and ``docstring``.
    kind:
        Filter to one symbol kind. ``kind="function"`` leaves out the many
        YAML ``key`` symbols when searching for code.
    repo:
        Repo to search; see instructions.
    branch:
        Branch or view to read; see instructions.
    """

    # Two runs unioned here, because the engine will not `or` two `search`
    # predicates in one match. Both run inside one fan-out, so a store that
    # fails fails both and the healthy stores' rows survive, as `_fan_out`
    # promises. The rows are then split, so across repos too every name match
    # precedes every docstring-only one.
    suffix = "_by_kind" if kind else ""
    params = {"query": query, "kind": kind} if kind else {"query": query}

    def _query(client: "OmnigraphClient | RemoteStoreClient") -> list[dict]:
        names = client.read("code_read.gq", f"search_symbols{suffix}", params)
        docstrings, skipped = _docstring_search(
            client, f"search_symbols_docstring{suffix}", params
        )
        rows = [*names, *({**r, _DOCSTRING_ONLY: True} for r in docstrings)]
        return rows if skipped is None else [*rows, {_DOCSTRING_SKIPPED: skipped}]

    clients = _resolve_clients(repo, branch)
    rows = _fan_out(clients, _query)
    skipped = [r[_DOCSTRING_SKIPPED] for r in rows if _DOCSTRING_SKIPPED in r]
    rows = [r for r in rows if _DOCSTRING_SKIPPED not in r]
    named = [r for r in rows if _DOCSTRING_ONLY not in r]
    seen = {r["slug"] for r in named}
    named.extend(
        {k: v for k, v in r.items() if k != _DOCSTRING_ONLY}
        for r in rows
        if _DOCSTRING_ONLY in r and r["slug"] not in seen
    )
    result: dict = {"symbols": _as_symbol_id(named)}
    if skipped:
        scope = (
            ", so these are name matches only"
            if len(clients) == 1
            else f" in {len(skipped)} of the {len(clients)} stores searched, so "
            "results from those stores are name matches only"
        )
        result["note"] = (
            f"docstring search unavailable{scope}: {'; '.join(sorted(set(skipped)))}."
        )
    return result


BindingKind = Literal["env_var", "endpoint", "package", "service"]
PrecisionTier = Literal["precise", "heuristic", "fuzzy"]


def _precise_pairs(repo: str | None = None, branch: str | None = None) -> frozenset:
    """(consumer_repo, provider_repo, kind, key_norm) covered by a Stage-2 join."""
    client = _bridge_client(repo=repo, branch=branch)
    if client is None:
        return frozenset()
    from . import edges as edges_module

    rows = client.read("bridge.gq", "all_repo_symbols", {})
    return edges_module.precise_pairs(rows)


def _filter_by_precision(rows: list[dict], min_precision: str) -> list[dict]:
    if not rows or min_precision != "precise":
        return rows
    key_norms = {(kind, key_norm) for _, _, kind, key_norm in _precise_pairs()}
    return [r for r in rows if (r.get("kind"), r.get("key_norm")) in key_norms]


@mcp.tool(annotations=READ)
async def code_interface_providers(
    kind: BindingKind,
    key: str,
    min_precision: PrecisionTier = "heuristic",
    in_repo: str | None = None,
    ctx: Context | None = None,
) -> list[dict]:
    """
    Find repos that PROVIDE a cross-repo contract ``key`` of ``kind``.

    Spans every indexed repo via the shared bridge store. Examples:
    ``code_interface_providers("env_var", "MITOL_APP_BASE_URL")`` returns the
    ol-infrastructure binding that sets it; ``("endpoint", "/api/v1/courses/")``
    returns the Django/OpenAPI route that serves it.

    Parameters
    ----------
    kind:
        ``env_var``, ``package``, ``service``, or ``endpoint``.
    key:
        The contract value. For ``endpoint`` a raw path is accepted and
        normalized (path params collapse to ``{}``).
    min_precision:
        See instructions.
    in_repo:
        Keep only the bindings in this exact repo URI. Omitted, every repo.
    """
    return await _bindings_by_role(kind, key, "provider", min_precision, in_repo, ctx)


@mcp.tool(annotations=READ)
async def code_interface_consumers(
    kind: BindingKind,
    key: str,
    min_precision: PrecisionTier = "heuristic",
    in_repo: str | None = None,
    ctx: Context | None = None,
) -> list[dict]:
    """
    Find repos that CONSUME a cross-repo contract ``key`` of ``kind``.

    The mirror of ``code_interface_providers`` — e.g. which repos read an env var
    or call an API endpoint. Spans every indexed repo.

    An ``endpoint`` path also returns the calls made through a generated OpenAPI
    client to the operations a spec serves at that path. Each such row carries
    ``operation_providers``: the repos whose spec serves its operation, which
    tells apart two repos that serve the same path.

    Parameters
    ----------
    kind:
        ``env_var``, ``package``, ``service``, or ``endpoint``.
    key:
        The contract value (``endpoint`` paths are normalized).
    min_precision:
        See instructions.
    in_repo:
        Keep only the bindings in this exact repo URI. Omitted, every repo.
    """
    return await _bindings_by_role(kind, key, "consumer", min_precision, in_repo, ctx)


async def _bindings_by_role(
    kind: str,
    key: str,
    role: str,
    min_precision: str = "heuristic",
    in_repo: str | None = None,
    ctx: Context | None = None,
) -> list[dict]:
    """The rows behind code_interface_providers / _consumers.

    ``in_repo`` is deliberately not named ``repo``. The remote proxy fills an
    omitted ``repo`` with the caller's detected repo (``_map_args``), which
    here would silently narrow every existing "who else provides this?" call
    to the one repo it is least useful for.
    """
    client = _bridge_client()
    if client is None:
        client = await _confirm_and_reindex_bridge(ctx)
        if client is None:
            return []
    key_norm = bridge_extractors.normalize_key(kind, key)
    # A path's consumers include the calls through a generated client, which
    # are keyed on the operation the spec serves at that path. Its providers
    # are the spec's own path rows already.
    operations = (
        _operation_providers(client, key_norm)
        if kind == "endpoint" and role == "consumer"
        else {}
    )
    rows: list[dict] = []
    for norm in [key_norm, *operations]:
        if in_repo:
            found = client.read(
                "bridge.gq",
                "bindings_by_key_role_repo",
                {"kind": kind, "key_norm": norm, "role": role, "repo": in_repo},
            )
        else:
            found = client.read(
                "bridge.gq",
                "bindings_by_key_role",
                {"kind": kind, "key_norm": norm, "role": role},
            )
        # Two repos' specs can serve the same path, so a path query can reach
        # client calls to either; each call names the provider it is through.
        if norm in operations:
            for row in found:
                row["operation_providers"] = operations[norm]
        rows += found
    return _filter_by_precision(rows, min_precision)


def _expand_endpoint_keys(client: OmnigraphClient, key_norm: str) -> list[str]:
    """``key_norm``, then the ``op:`` keys of the operations a spec serves at
    that path (docs/SYMBOL_FORMAT.md § Generated client operations).

    A generated client's call holds no path, so it is stored under the
    operation's key; this is what lets a path query reach it. An ``op:`` key
    is returned as it is. Through a deployed witan whose ``bridge.gq`` predates
    ``operation_bindings_for_path`` the read fails, and the query answers for
    the path alone.
    """
    return [key_norm, *_operation_providers(client, key_norm)]


def _operation_providers(
    client: OmnigraphClient, key_norm: str
) -> dict[str, list[str]]:
    """The ``op:`` keys of the operations specs serve at the path ``key_norm``,
    each with the repos whose spec serves it, in the order first read.

    Empty for an ``op:`` key, and through a deployed witan whose ``bridge.gq``
    predates ``operation_bindings_for_path``.
    """
    if key_norm.startswith("op:"):
        return {}
    try:
        rows = client.read(
            "bridge.gq",
            "operation_bindings_for_path",
            {
                "kind": "endpoint",
                "sub_kind": "operation",
                "role": "provider",
                "key": key_norm,
            },
        )
    except (RuntimeError, KeyError) as exc:
        # A deployed witan-code tier older than the query looks the name up in
        # its own bundled bridge.gq and refuses it (RemoteToolFailed, a
        # RuntimeError carrying extract_query's message). Anything else, an
        # outage or an auth failure, is not this and propagates.
        if "'operation_bindings_for_path' not found in source" not in str(exc):
            raise
        # Warning: the answer goes on without the client calls at this path.
        logger.warning(
            "witan.code.bridge.operation_keys_unavailable",
            error=str(exc),
            recovery="roll out the witan-code tier",
        )
        return {}
    providers: dict[str, list[str]] = {}
    for row in rows:
        if not row.get("key_norm"):
            continue
        repos = providers.setdefault(row["key_norm"], [])
        if row.get("repo") and row["repo"] not in repos:
            repos.append(row["repo"])
    return providers


@mcp.tool(annotations=READ)
def code_interface_bindings_in_file(
    path: str, repo: str | None = None, branch: str | None = None
) -> list[dict]:
    """
    List the cross-repo interface bindings in one source file, with their lines.

    Each row is a contract the file provides or consumes: its ``kind``
    (``env_var``, ``package``, ``service``, ``endpoint``), ``key`` as written,
    ``key_norm``, ``role``, ``line`` (1-based; null for a binding with no
    single line), and the enclosing ``symbol_id``. Pass a row's ``kind`` and
    ``key`` to code_interface_providers / code_interface_consumers to find the
    other side. Returns ``[]`` when the bridge store does not exist yet.

    Parameters
    ----------
    path:
        Source file path, repo-relative or absolute.
    repo:
        Repo the file belongs to. Defaults to the current repo.
    branch:
        Branch whose bridge overlay for ``repo`` to read; see instructions. A
        branch with no overlay reads bridge main.
    """
    slug = repo or _cached_detect()
    if slug is None:
        return []
    client = _bridge_client(repo=slug, branch=branch)
    if client is None:
        return []
    return client.read(
        "bridge.gq",
        "bindings_in_file",
        {"repo": slug, "file": _file_id(path, slug).split("#", 1)[1]},
    )


@mcp.tool(annotations=READ)
async def code_cross_repo_impact(
    symbol_id: str,
    min_precision: PrecisionTier = "heuristic",
    branch: str | None = None,
    ctx: Context | None = None,
) -> dict:
    """
    Find the cross-repo surface of a symbol.

    Looks up the interface bindings attributed to ``symbol_id`` (env vars it
    reads, packages it imports, endpoints it serves/calls), then returns every
    binding for those same contracts in OTHER repos — i.e. who else is coupled to
    this symbol across the SOA. Returns a shaped empty result when the symbol has
    no cross-repo surface or the bridge store does not exist yet.

    Generic env vars (DEBUG, PORT, …) are flagged ``generic`` and excluded from
    the cross-repo fan-out so a trivial edit doesn't appear to touch every repo.

    Parameters
    ----------
    symbol_id:
        The symbol whose cross-repo surface to trace.
    min_precision:
        See instructions.
    branch:
        Branch whose bridge overlay for ``symbol_id``'s repo to read; see
        instructions. A branch with no overlay reads bridge main.
    """
    empty = {"symbol_id": symbol_id, "bindings": [], "cross_repo": []}
    own_repo = symbol_id.split("#", 1)[0]
    # Scope the bridge read to the SYMBOL's own repo, not blindly the cwd:
    # _bridge_client only applies an overlay when repo matches the checkout
    # (it can't discover another repo's branch state from here regardless),
    # so this just avoids picking up an unrelated overlay from the caller's
    # own cwd when asking about a symbol in some other repo.
    client = _bridge_client(repo=own_repo, branch=branch)
    if client is None:
        client = await _confirm_and_reindex_bridge(ctx)
        if client is None:
            return empty

    own = client.read("bridge.gq", "bindings_for_symbol", {"symbol_id": symbol_id})
    if not own:
        return empty

    pairs = (
        _precise_pairs(repo=own_repo, branch=branch)
        if min_precision == "precise"
        else None
    )
    seen: set[str] = set()
    cross: list[dict] = []
    for b in own:
        if b.get("generic"):
            continue
        # An endpoint path also reaches the generated-client calls of the
        # operation a spec serves there.
        key_norms = (
            _expand_endpoint_keys(client, b["key_norm"])
            if b["kind"] == "endpoint"
            else [b["key_norm"]]
        )
        for key_norm in key_norms:
            for other in client.read(
                "bridge.gq",
                "bindings_by_key",
                {"kind": b["kind"], "key_norm": key_norm},
            ):
                if other["repo"] == own_repo or other["slug"] in seen:
                    continue
                if pairs is not None and not (
                    (own_repo, other["repo"], b["kind"], key_norm) in pairs
                    or (other["repo"], own_repo, b["kind"], key_norm) in pairs
                ):
                    continue
                seen.add(other["slug"])
                cross.append(other)
    return {"symbol_id": symbol_id, "bindings": own, "cross_repo": cross}


@mcp.tool(annotations=READ)
async def code_precise_edges(
    repo: str | None = None, ctx: Context | None = None
) -> list[dict]:
    """
    Precise cross-repo edges resolved by canonical symbol string.

    Joins every repo's unresolved external-symbol references against other
    repos' exported symbols — a read-time join, distinct from the coarser
    (kind, key_norm) heuristic grouping ``code_interface_*`` use. Each edge
    carries ``match_count`` (how many providers a reference joined to) and
    ``ambiguous_version`` (true when more than one provider survives version
    disambiguation); filter to ``preferred`` edges to narrow a fan-out to its
    best candidate(s). A reference with no precise match shows up in
    ``code_unresolved_symbols`` instead.

    Parameters
    ----------
    repo:
        Keep only edges whose consumer OR provider is this repo. Omit to see
        every precise edge in the bridge store.
    """
    client = _bridge_client(repo=repo)
    if client is None:
        client = await _confirm_and_reindex_bridge(ctx)
        if client is None:
            return []
    rows = client.read("bridge.gq", "all_repo_symbols", {})
    edges, _ = stitch.resolve(rows)
    return [
        e.as_dict()
        for e in edges
        if repo is None or repo in (e.consumer_repo, e.provider_repo)
    ]


@mcp.tool(annotations=READ)
async def code_unresolved_symbols(
    repo: str | None = None, ctx: Context | None = None
) -> list[dict]:
    """
    External symbol references with no precise cross-repo match.

    Surfaces indexing-coverage gaps: a repo consumes a contract (env var,
    package, endpoint, service) that no indexed repo currently exports —
    either the provider repo isn't indexed yet, or the reference genuinely has
    no provider in this SOA. These still get a heuristic-tier chance via
    ``code_interface_consumers``/``_providers``; this tool finds what's NOT
    precisely resolved.

    Parameters
    ----------
    repo:
        Keep only unresolved references from this consumer repo. Omit to see
        every unresolved reference in the bridge store.
    """
    client = _bridge_client(repo=repo)
    if client is None:
        client = await _confirm_and_reindex_bridge(ctx)
        if client is None:
            return []
    rows = client.read("bridge.gq", "all_repo_symbols", {})
    _, unresolved = stitch.resolve(rows)
    return [r for r in unresolved if repo is None or r["repo"] == repo]


@mcp.tool(annotations=READ)
async def code_repo_symbols(
    repo: str | None = None,
    role: Literal["exported", "external"] | None = None,
    scheme: str | None = None,
    ctx: Context | None = None,
) -> list[dict]:
    """
    A repo's cross-repo symbol table (docs/SYMBOL_TABLE.md).

    One row per (role, symbol): ``exported`` rows are the repo's public
    contract surface — what other repos can resolve against — and ``external``
    rows are the unresolved references Stage 2 joins against other repos'
    exports. Use it to see what a repo publishes and what it expects from the
    rest of the SOA; ``code_precise_edges`` is the resolved join over the same
    table.

    Parameters
    ----------
    repo:
        Canonical repo URI. Defaults to the current detected repo.
    role:
        Filter to ``exported`` or ``external`` rows.
    scheme:
        Filter to one symbol scheme (``http``/``env``/``pkg``/``svc``).
    """
    if repo is None:
        repo = _cached_detect()
    if repo is None:
        return []
    client = _bridge_client(repo=repo)
    if client is None:
        client = await _confirm_and_reindex_bridge(ctx)
        if client is None:
            return []
    rows = client.read("bridge.gq", "repo_symbols", {"repo": repo})
    return [
        r
        for r in rows
        if (role is None or r.get("role") == role)
        and (scheme is None or r.get("scheme") == scheme)
    ]


@mcp.tool(annotations=READ)
async def code_repo_dependencies(
    kind: BindingKind | None = None,
    repo: str | None = None,
    min_precision: PrecisionTier = "heuristic",
    ctx: Context | None = None,
) -> dict:
    """
    The repo-to-repo dependency graph over every indexed repo.

    Aggregates the bridge store's interface bindings into "repo A depends on
    repo B" links (A consumes a contract B provides; for ``service`` bindings,
    the deploying repo depends on what it deploys). Returns
    ``{"repos": [...], "edges": [{consumer, provider, weight, kinds,
    contracts}]}`` — the coarse, whole-SOA view, where
    ``code_interface_providers``/``_consumers`` answer about one contract key.

    Parameters
    ----------
    kind:
        Filter to one contract kind (``env_var``/``package``/``service``/``endpoint``).
    repo:
        Keep only links touching a repo whose URI contains this substring.
    min_precision:
        See instructions.
    """
    from . import visualize

    client = _bridge_client()
    if client is None:
        client = await _confirm_and_reindex_bridge(ctx)
        if client is None:
            return {"repos": [], "edges": []}
    rows = client.read("bridge.gq", "all_bindings", {})
    repo_symbol_rows = (
        client.read("bridge.gq", "all_repo_symbols", {})
        if min_precision == "precise"
        else None
    )
    graph = visualize.build_graph(
        rows,
        kind=kind,
        repo=repo,
        min_precision=min_precision,
        repo_symbol_rows=repo_symbol_rows,
    )
    return visualize.as_payload(graph)


@mcp.tool(annotations=READ)
def code_indexed_repos() -> list[dict]:
    """
    The repositories that have a code graph indexed, and how big each is.

    Use it to check coverage before trusting a negative result — a symbol
    search returning nothing means something different when the repo in
    question was never indexed. ``last_indexed`` is a Unix timestamp.

    ``files: null`` means the store could not be read (``unreadable`` says
    why), so no ``code_*`` tool can query that repo: its empty results are not
    "nothing found". ``bytes`` and ``last_indexed`` are null for a graph on the
    shared omnigraph-server.
    """
    # bytes/last_indexed describe a directory on this machine, which a client
    # of a shared graph does not have; `files` is a query, so it stays real.

    def describe(ref) -> dict:
        size, mtime = ref.stats()
        health = store_module.store_health(ref, cfg)
        return {
            "repo": store_module.repo_for_store(ref, cfg),
            "files": health.files,
            "unreadable": health.error,
            "bytes": size,
            "last_indexed": mtime,
        }

    return store_module.map_refs(store_module.per_repo_stores(cfg), describe)


@mcp.tool(annotations=READ)
def code_store_health() -> dict:
    """
    Whether every code graph — per-repo AND the shared cross-repo bridge — opens.

    The readiness check for witan-code. Call it when ``code_*`` tools return
    errors, or return nothing where you expected something, before concluding
    that a symbol or a consumer does not exist.

    Covers the cross-repo bridge graph too, which the interface and
    cross-repo tools read and no repo listing shows.

    Returns ``{"stores": [{store, label, kind, ok, files, error,
    stale_schema}], "ok": bool, "stale_schema": [store, ...]}``. ``label``
    names which graph a row is. ``stale_schema`` lists stores the installed
    omnigraph can no longer read; rebuild them with
    ``witan-code reindex --rebuild``.
    """
    # Its own tool, not a column on code_indexed_repos, because the bridge
    # belongs to no repo: a bridge that would not open once broke every
    # interface tool for six weeks while every per-repo listing looked healthy.
    # `label` exists because a cluster graph's address ends in the endpoint,
    # identical on every row.
    report = store_module.health_report(cfg)
    return {
        "stores": [
            {
                "store": str(h.ref),
                # The full `store` address is the same endpoint on every row
                # under a deployed target, so it cannot be used as the column
                # that tells the rows apart. See StoreRef.label.
                "label": h.ref.label,
                "kind": "bridge" if h.is_bridge else "repo",
                "ok": h.ok,
                "files": h.files,
                "error": h.error,
                "stale_schema": h.stale_schema,
            }
            for h in report
        ],
        "ok": all(h.ok for h in report),
        "stale_schema": [str(h.ref) for h in report if h.stale_schema],
    }


def use_config(config: cfg_module.Config, *, follow_checkout: bool = True) -> None:
    """Read ``config``'s stores from here on, instead of the import-time load.

    For the CLI commands that call this module in-process (``doctor``,
    ``why``): the import-time :func:`config.load` takes no target, so a
    ``--target`` forwarded into :mod:`witan_code.selected_target` never
    reaches it. Clients and branch listings cached under the old config are
    dropped with it.

    ``follow_checkout=False`` is for the language server, which serves several
    checkouts from one process and names the repo and branch of every read
    itself. The process's own checkout (its cwd) then means nothing, as on a
    deployment: a read that names no repo fans out across every store, and one
    that names no branch reads the store's main view.
    """
    global cfg, _follow_checkout
    cfg = config
    _follow_checkout = follow_checkout
    _clients.clear()
    _store_branches.clear()
    _git_context.clear()


def indexed_file(repo: str, rel_path: str, checkout: Path) -> dict:
    """``rel_path``'s row in the view the ``code_*`` tools read for ``checkout``.

    The view is the one :func:`_resolve_branch` picks for a read from inside
    ``checkout``: this actor's view of its branch, else anyone's, else main.
    Resolved from ``checkout`` rather than the cwd, so a file in another
    checkout is looked up where that checkout's reads go.

    Returns ``{"store", "view", "file"}``: the store's label (``None`` with
    ``view`` when the repo has no code graph at all), the view name (``None``
    for main), and the ``CodeFile`` row, or ``None`` when the view has none.

    :raises store.ClusterUnreachable: when a cluster graph cannot be asked
        about at all (a rejected token, a closed port), which
        :meth:`StoreRef.exists` would report as an absent graph.
    """
    absent = {"store": None, "view": None, "file": None}
    store = store_module.store_for_repo(repo, cfg)
    if store.is_remote:
        try:
            store_module.probe_cluster_graph(store, f"{repo}'s code graph", cfg)
        except store_module.ClusterGraphMissing:
            return absent
    elif not store.exists(cfg):
        return absent
    branch = repo_module.store_branch(checkout)
    view = _view_for_branch(store, branch) if branch else None
    rows = _client_for_ref(store, view).read(
        "code_read.gq", "get_file", {"id": f"{repo}#{rel_path}"}
    )
    return {"store": store.label, "view": view, "file": rows[0] if rows else None}


@mcp.tool(annotations=READ)
def code_indexed_branches(branch: str | None = None) -> list[dict]:
    """
    The in-flight branch views each indexed repo's store carries, and who owns each.

    A non-default branch is indexed onto a view per writer
    (docs/BRANCH_INDEXING.md). Pass ``branch`` to see every writer's view of
    it, which is how you find a teammate's in-flight work, and pass a returned
    ``view`` back as the ``branch`` argument of the name-routed tools.

    Each row is ``{repo, views}``, where a view is
    ``{view, branch, actor}`` — ``view`` the name to pass back, ``branch`` the
    sanitized git branch it is a view of, ``actor`` its owner (null on a
    single-writer local store). ``views`` is null for a store that could not be
    listed.

    Parameters
    ----------
    branch:
        A git branch name (not a view name). Omit to list every view.
    """
    wanted = repo_module.branch_store_name(branch) if branch else None

    def describe(ref) -> dict:
        try:
            names = _client_for_ref(ref).list_branches()
        except Exception:  # noqa: BLE001 — one bad store shouldn't abort the list
            return {"repo": store_module.repo_for_store(ref, cfg), "views": None}
        if wanted:
            found = views.views_for_branch(names, wanted)
        else:
            found = sorted(
                (views.parse_view(n) for n in names if n != "main"),
                key=lambda v: (v.branch, v.actor or ""),
            )
        return {
            "repo": store_module.repo_for_store(ref, cfg),
            "views": [
                {"view": v.name, "branch": v.branch, "actor": v.actor} for v in found
            ],
        }

    return store_module.map_refs(store_module.per_repo_stores(cfg), describe)


@mcp.tool(annotations=READ)
async def code_interface_search(
    query: str,
    kind: BindingKind | None = None,
    min_precision: PrecisionTier = "heuristic",
    ctx: Context | None = None,
) -> list[dict]:
    """
    BM25 search over cross-repo interface bindings (by normalized key).

    Use to discover contract keys when you only remember part of a name —
    e.g. ``code_interface_search("BASE_URL")`` or ``("courses", kind="endpoint")``.

    Parameters
    ----------
    query:
        Search terms matched against the normalized key.
    kind:
        Optional filter to one kind.
    min_precision:
        See instructions.
    """
    client = _bridge_client()
    if client is None:
        client = await _confirm_and_reindex_bridge(ctx)
        if client is None:
            return []
    if kind:
        rows = client.read(
            "bridge.gq", "search_bindings_by_kind", {"query": query, "kind": kind}
        )
    else:
        rows = client.read("bridge.gq", "search_bindings", {"query": query})
    return _filter_by_precision(rows, min_precision)


@mcp.tool(task=TASKS_ENABLED, annotations=REINDEX)
async def code_reindex(path: str | None = None, force: bool = False) -> dict:
    """
    Index (or re-index) the current repo, or a subpath of it.

    Incremental by default — unchanged files (matching content hash) are
    skipped. Lazily creates the per-repo store on first run. Returns a summary of
    files scanned/indexed/skipped and symbols/edges written.

    Supports task-augmented execution (`io.modelcontextprotocol/tasks`) for a
    client that would rather poll than hold the call open.

    Parameters
    ----------
    path:
        File or directory under the repo. Defaults to the repo root.
    force:
        Re-index every file regardless of content hash.
    """
    target = Path(path) if path else (repo_module.root() or Path.cwd())
    # Off the event loop: indexing is CPU- and IO-bound and would otherwise
    # stall every other request on this server for its whole run.
    stats = await asyncio.to_thread(indexer.index_path, target, force=force, config=cfg)
    return {
        "path": str(target),
        "scanned": stats.scanned,
        "indexed": stats.indexed,
        "skipped": stats.skipped,
        "symbols": stats.symbols,
        "edges": stats.edges,
        "bindings": stats.bindings,
        "errors": stats.errors,
        "purged": stats.purged,
    }


# ── Store tier (machine-facing) ───────────────────────────────────
#
# The four store operations a remote indexer performs, served on its behalf
# against the cluster graphs this deployment can reach and it cannot
# (:mod:`witan_code.ingest`). Not for agents: they carry no code-graph meaning
# on their own, and `code_store_mutate` runs named mutations. Registered only
# where a remote indexer can exist — see `ingest.store_tools_enabled`.


def code_store_read(
    graph: str,
    query: str,
    name: str,
    params: dict | None = None,
    view: str | None = None,
) -> list[dict]:
    """
    Run a bundled named read query against a code graph. Machine-facing.

    Parameters
    ----------
    graph:
        Canonical repo URI, or ``bridge`` for the cross-repo bridge graph.
    query:
        Bundled query file (e.g. ``code_read.gq``).
    name:
        Named query within that file.
    params:
        Query parameters.
    view:
        Branch view to read; omit for the graph's default (main) view.
    """
    return ingest.read(graph, view, query, name, params or {})


def code_store_mutate(
    graph: str,
    query: str,
    name: str,
    params: dict | None = None,
    view: str | None = None,
) -> dict:
    """
    Run a bundled named mutation against a code graph view you own. Machine-facing.

    Refused unless the request's own identity owns ``view`` — see
    docs/BRANCH_INDEXING.md. Same arguments as ``code_store_read``.
    """
    ingest.mutate(graph, view, query, name, params or {})
    return {"graph": graph, "view": view, "query": f"{query}:{name}"}


def code_store_mutate_many(
    graph: str,
    steps: list[dict],
    view: str | None = None,
) -> dict:
    """
    Run several bundled named mutations as ONE commit. Machine-facing.

    ``steps`` is ``[{"query": file, "name": named, "params": {…}}, …]`` — the
    batch form of ``code_store_mutate``, run in order and committed once, so a
    reindex's per-file deletes cost one Lance version instead of one apiece.
    Refused unless the request's own identity owns ``view``.
    """
    return {
        "graph": graph,
        "view": view,
        "applied": ingest.mutate_many(graph, view, steps),
    }


def code_store_load(
    graph: str,
    records: list[dict],
    mode: str = "merge",
    view: str | None = None,
) -> dict:
    """
    Bulk-load node/edge records into a code graph view you own. Machine-facing.

    ``records`` are JSONL-shaped: ``{"type": Node, "data": {…}}`` for a node,
    ``{"edge": Edge, "from": key, "to": key}`` for an edge. Refused unless the
    request's own identity owns ``view``.
    """
    return {"written": ingest.load_records(graph, view, records, mode)}


def code_store_open(graph: str, view: str) -> dict:
    """
    Create a branch view (forked from main) if it does not exist. Machine-facing.

    Refused unless the request's own identity owns ``view``.
    """
    return {"view": ingest.open_view(graph, view)}


def code_store_views(graph: str) -> list[str]:
    """Every branch view on a code graph, ``main`` included. Machine-facing."""
    return ingest.views(graph)


def code_store_graphs() -> list[str]:
    """
    Canonical repo URI of every per-repo code graph served here. Machine-facing.

    The bridge graph is not listed: it is one fixed graph, addressed by name.
    """
    return ingest.graphs()


_STORE_TOOLS = (
    (code_store_read, READ),
    (code_store_mutate, MUTATE),
    (code_store_mutate_many, MUTATE),
    (code_store_load, MUTATE),
    (code_store_open, REBUILD),
    (code_store_views, READ),
    (code_store_graphs, READ),
)
_store_tools_registered = False


def register_store_tools() -> None:
    """Add the store tools to this server's surface. Idempotent.

    Called at import where a remote indexer can exist. Exposed as a function
    because whether these are registered is a property of the *process*, not
    of the module, and a test serving them in-memory has to be able to say so
    after the import that decided otherwise.
    """
    global _store_tools_registered
    if _store_tools_registered:
        return
    for tool, annotations in _STORE_TOOLS:
        mcp.tool(tool, annotations=annotations)
    _store_tools_registered = True


if ingest.store_tools_enabled():
    register_store_tools()
