"""Tree-sitter code indexer for the Layer-2 code graph.

Walks a repo, extracts symbols (functions, methods, classes, modules) and
best-effort relationship edges, and writes them to a per-repo Omnigraph store.

Call/Reference/Import/Inherits resolution is HEURISTIC: identifiers are matched
to Symbol names defined in the same file, and, for Python and TS/JS calls and
imports, to symbols in other files of the repo through the file's imports
(:mod:`witan_code.xref`). It is intentionally syntactic and will miss dynamic
dispatch and produce occasional false links.
"""

import contextlib
import functools
import hashlib
import importlib
import os
import posixpath
import time
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import NamedTuple

from witan_core import chunking, now_iso
from witan_core.graph_ids import code_graph_id
from witan_core.observability import get_logger

from . import bridge as bridge_module
from . import bridge_extractors, package_map, views, xref
from . import config as cfg_module
from . import identity as identity_module
from . import repo as repo_module
from .bridge_extractors import ParsedBinding
from .graph import OmnigraphClient, check_writable, owns_view
from .store import ensure_store, served_graph_ids

logger = get_logger("witan.code.index")

# ── Language support ──────────────────────────────────────────────
#
# Adding a language = adding one LanguageSpec: file extensions, the
# tree-sitter grammar name, the .scm query file, and the capture→kind map.

_QUERIES_TS_DIR = Path(__file__).parent / "queries_ts"

# Delete statements per commit when clearing reindexed/purged files. A full-repo
# reindex can touch thousands of files, so the batch has to be capped rather than
# built whole. Two statements per file, so this is 64 files per commit.
#
# ★ THE BINDING CONSTRAINT IS TIME, NOT ARGV. The original cap was 500, justified
# by the composed query riding in a single argv element. That reasoning does not
# apply to the deployed indexer at all: it uses the pooled HTTP transport, where
# the query travels in a JSON body and argv is never involved. Meanwhile a
# MATCHING delete costs ~362ms server-side, so 500 statements is ~181 SECONDS —
# past `witan_core.omnigraph_http.DEFAULT_TIMEOUT_SECONDS` (120s), and the chunk
# fails with a bare "timed out".
#
# That is not hypothetical: it is why `witan-ci-index` failed every run from
# 2026-08-07, in CI and Production alike, always on ol-infrastructure —
# `indexer.py` change_many → chunk of 500 → timeout → "indexed 13, failed 1".
#
# Measured 2026-08-12 against the CI data tier, inserting then deleting real rows
# in `code-github-com-mitodl-lehrer`:
#      50 matching deletes   19.23s   (385 ms/stmt)
#     100 matching deletes   36.29s   (363 ms/stmt)
#     250 matching deletes   90.47s   (362 ms/stmt)
# Linear, and — measured on the SMALLEST graph (1,567 rows) — essentially
# independent of table size, so this is not a big-repo problem. Any repo whose
# reindex touches ~165 files in one run would hit it; ol-infrastructure is simply
# the one busy enough to do so every four hours.
#
# 128 statements is ~46s, a 2.5x margin under the timeout. It does NOT make a
# reindex faster — the cost is linear per statement either way — it makes it
# COMPLETE, which for a four-hourly job is the property that matters.
#
# ★ Raising DEFAULT_TIMEOUT_SECONDS instead would be the wrong lever: that
# budget exists to catch a genuinely wedged server, and widening it to fit a
# known-slow operation blunts the one signal that says the server is stuck.
# The real defect is that a single keyed delete costs 362ms at all — tracked as
# tk-upstream-omnigraph-a-single-row-insert-costs-a-f-eeeae3.
_DELETE_BATCH_SIZE = 128

# Stand-in written into CodeFile.content_hash for the duration of a load, so a
# run that fails part-way leaves nothing the incremental skip check will match.
# Any non-sha256 string does; this one is obvious in a store dump. See
# `_defer_content_hashes`.
_PENDING_CONTENT_HASH = "pending"

# Bump when the indexer writes different rows for a file whose bytes have not
# changed: a new edge kind, a resolver fix, a new extracted field. Each
# CodeFile row records it in `index_version`, and a writer that checks it
# (`_checks_index_version`) treats a file stored under any other version as
# changed, so the next CI run parses every file once and an unchanged file
# gets the new rows. Without it the content-hash skip kept those files on the
# old rows indefinitely: after #654, `bridge.py`'s call into
# `graph.check_writable` had no edge on production because nobody had edited
# `bridge.py` since.
#
# A shared graph's branch views compare content only. A view is a copy of main
# taken when it is forked, so one forked after CI's re-parse already has the
# new rows, and an older one keeps its rows for the files it has not changed
# until the reaper drops it. Re-parsing a whole repo onto a view instead would
# push every file through the MCP tier, which is sized for the few files a
# branch changes. A local store's views check the version, since nothing
# re-forks them from a re-parsed main and the re-parse costs no MCP traffic.
#
# 1: every row written before the version was recorded (`index_version` null).
# 2: cross-file Calls edges through imports (#654, #674).
# 3: uses of another repo's package names (ExternalUse rows in the bridge), and
#    a Python package's re-exports as Imports edges.
# 4: calls through a generated OpenAPI client as endpoint consumers keyed on
#    the operation (`_client_call_bindings`).
INDEX_VERSION = 4


class _StoredFile(NamedTuple):
    """What the incremental skip reads back from one stored CodeFile row."""

    content_hash: str | None
    #: Null on a row an indexer before ``INDEX_VERSION`` 2 wrote, and absent
    #: from rows read through a deployed MCP tier that predates the field.
    index_version: int | None


# A load whose records fit one batch at this budget is one commit through an
# in-process client, which chunks at the 8 MiB omnigraph budget. This is the
# smaller MCP budget, a conservative margin: a load between 2 and 8 MiB still
# takes the deferred two-load path, which is correct, only one commit more.
# See `_hashes_need_deferring`.
_ONE_LOAD_MAX_BYTES = chunking.MCP_LOAD_MAX_BYTES


@dataclass(frozen=True)
class LanguageSpec:
    name: str
    extensions: tuple[str, ...]
    grammar: str
    # None = no hand-written query: bootstrap from the grammar wheel's own
    # bundled `tags.scm` (see _translate_tags_captures) instead of a file in
    # queries_ts/. Only viable for grammars that ship one (most of the
    # tree-sitter org's own; not community/config grammars like sql/hcl/yaml).
    scm: str | None
    # capture prefix "symbol.<kind>" → Symbol kind
    kinds: dict[str, str]
    # Node kinds that scope nesting/qualified-name resolution (_walk_defs).
    # PER-LANGUAGE, not shared: node-type-name strings collide across
    # unrelated grammars (Python's statement suite is also called "block",
    # which is what HCL calls its resource/variable/… blocks) with very
    # different nesting semantics, so a single global set is unsafe.
    def_node_types: frozenset[str]


# All JS/TS variants use the `tsx` grammar (a superset of TS, JS, and JSX): the
# plain `javascript` grammar rejects the TS node types in typescript.scm.
_TS_KINDS = {
    "function": "function",
    "method": "method",
    "class": "class",
    "interface": "interface",
    "type": "type",
    "enum": "enum",
}

_TS_DEF_NODE_TYPES = frozenset(
    {
        "function_declaration",
        "generator_function_declaration",
        "class_declaration",
        "method_definition",
        "public_field_definition",  # class arrow methods
        "interface_declaration",
        "type_alias_declaration",
        "enum_declaration",
        "variable_declarator",
    }
)

_LANGUAGES: tuple[LanguageSpec, ...] = (
    LanguageSpec(
        name="python",
        extensions=(".py", ".pyi"),
        grammar="python",
        scm="python.scm",
        kinds={"function": "function", "class": "class"},
        def_node_types=frozenset({"function_definition", "class_definition"}),
    ),
    LanguageSpec(
        name="typescript",
        extensions=(".ts", ".mts", ".cts", ".tsx"),
        grammar="tsx",
        scm="typescript.scm",
        kinds=_TS_KINDS,
        def_node_types=_TS_DEF_NODE_TYPES,
    ),
    LanguageSpec(
        name="javascript",
        extensions=(".js", ".jsx", ".mjs", ".cjs"),
        grammar="tsx",
        scm="typescript.scm",
        kinds=_TS_KINDS,
        def_node_types=_TS_DEF_NODE_TYPES,
    ),
    LanguageSpec(
        name="bash",
        extensions=(".sh", ".bash", ".zsh"),
        grammar="bash",
        scm="bash.scm",
        kinds={"function": "function"},
        def_node_types=frozenset({"function_definition"}),
    ),
    LanguageSpec(
        name="yaml",
        extensions=(".yaml", ".yml"),
        grammar="yaml",
        scm="yaml.scm",
        kinds={"key": "key"},
        def_node_types=frozenset({"block_mapping_pair"}),
    ),
    LanguageSpec(
        name="go",
        extensions=(".go",),
        grammar="go",
        scm=None,  # bootstrapped from tree_sitter_go's bundled tags.scm
        kinds={"function": "function", "method": "method", "type": "type"},
        def_node_types=frozenset(
            {"function_declaration", "method_declaration", "type_spec"}
        ),
    ),
    LanguageSpec(
        name="sql",
        extensions=(".sql",),
        grammar="sql",
        scm="sql.scm",
        kinds={"table": "table", "function": "function", "cte": "cte"},
        def_node_types=frozenset(
            {"create_table", "create_view", "create_function", "cte"}
        ),
    ),
    LanguageSpec(
        name="hcl",
        extensions=(".hcl", ".tf"),
        grammar="hcl",
        scm="hcl.scm",
        kinds={"block": "block"},
        def_node_types=frozenset({"block"}),
    ),
)

_EXT_TO_SPEC: dict[str, LanguageSpec] = {
    ext: spec for spec in _LANGUAGES for ext in spec.extensions
}

# Standalone tree-sitter grammar wheels (no language-pack): grammar name → the
# (module, factory) that yields the compiled grammar capsule. Adding a language =
# add its `tree-sitter-<lang>` wheel to pyproject + an entry here.
_GRAMMAR_MODULES: dict[str, tuple[str, str]] = {
    "python": ("tree_sitter_python", "language"),
    "tsx": ("tree_sitter_typescript", "language_tsx"),
    "bash": ("tree_sitter_bash", "language"),
    "yaml": ("tree_sitter_yaml", "language"),
    "go": ("tree_sitter_go", "language"),
    "sql": ("tree_sitter_sql", "language"),
    "hcl": ("tree_sitter_hcl", "language"),
}


@functools.cache
def _ts_language(grammar: str):
    """Build (and cache) a ``tree_sitter.Language`` from its standalone wheel."""
    from tree_sitter import Language

    module_name, factory = _GRAMMAR_MODULES[grammar]
    module = importlib.import_module(module_name)
    return Language(getattr(module, factory)())


_SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    "__pycache__",
    "dist",
    "build",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".tox",
    ".next",
}


# ── Extracted-symbol records ──────────────────────────────────────


@dataclass
class ParsedSymbol:
    id: str
    name: str
    qualified_name: str
    kind: str
    start_line: int
    end_line: int
    signature: str | None
    docstring: str | None
    decorators: list[str] | None = None


@dataclass
class ParsedFile:
    file_id: str
    path: str
    language: str
    content_hash: str
    symbols: list[ParsedSymbol] = field(default_factory=list)
    # (container_qualified_name | None, child_qualified_name) for Contains
    contains: list[tuple[str | None, str]] = field(default_factory=list)
    # raw call/reference identifier names seen in the file
    call_names: set[str] = field(default_factory=set)
    # (enclosing_qualified_name, call_identifier_name) for precise Calls edges
    calls: list[tuple[str, str]] = field(default_factory=list)
    # base class identifier names per class qualified_name
    inherits: dict[str, list[str]] = field(default_factory=dict)
    # imported identifier names
    imports: set[str] = field(default_factory=set)
    # local name -> what it imports, for the languages xref resolves
    import_bindings: dict[str, xref.ImportBinding] = field(default_factory=dict)
    # (enclosing_qualified_name, callee name chain), for the same languages
    call_chains: list[tuple[str, tuple[str, ...]]] = field(default_factory=list)
    # (line, (receiver, method)) for each `receiver.method()` call
    # (TypeScript/JavaScript only), for `_client_call_bindings`
    member_calls: list[tuple[int, tuple[str, str]]] = field(default_factory=list)
    # (line, name chain) for each load of a name imported from a shared
    # package namespace (Python only); `_cross_file_records` keeps the ones
    # whose module is not a file of this repo
    name_uses: list[tuple[int, tuple[str, ...]]] = field(default_factory=list)
    # the file's module-level `from` imports in source order, and the names a
    # star import of the file takes (Python only), for a package's re-exports
    module_imports: list[xref.ModuleImport] = field(default_factory=list)
    exports: frozenset[str] = frozenset()
    # cross-repo interface bindings (env vars, packages, endpoints) in this file
    bindings: list[ParsedBinding] = field(default_factory=list)


@dataclass
class IndexStats:
    scanned: int = 0
    indexed: int = 0
    skipped: int = 0
    symbols: int = 0
    edges: int = 0
    bindings: int = 0
    errors: int = 0
    bridge_failed: bool = False
    """The cross-repo bridge write raised, so ``bindings`` is not a count.

    Without this, ``bindings=0`` means both "nothing to write" and "the write
    threw", and the summary line is the only thing most people read. On
    production those two states were indistinguishable for 15 hours.
    """
    purged: int = 0
    """Files dropped from the store because they are no longer part of the
    repo — deleted, or newly excluded (a nested checkout, a skipped
    directory). Full-repo runs, plus a single-file run on a file that is gone;
    reported so a mass cleanup is visible rather than silent."""

    store: str = ""
    """Where the run wrote — a local directory, or the shared graph's address.

    ``witan code index`` is the command whose whole output is about where
    symbols went, and it happily wrote to a laptop under a deployed target
    without comment. Carried on the stats rather than recomputed by the
    printer so a FAILED run reports the same destination a successful one
    does — that is precisely the run where "which graph was this?" is the
    open question.
    """

    branch: str = ""
    """The branch view written, or empty on the repo's default branch."""


class IndexFailed(RuntimeError):
    """A write phase of :func:`index_path` failed, carrying what it knows.

    ★ THE FAILING RUN IS THE ONE THAT REPORTED LEAST. A successful index prints
    ``scanned=… indexed=… skipped=… symbols=…``; a failing one printed only the
    exception, because the exception replaced the summary — so the run you most
    need data from was the only one that gave you none. That is why the CI
    indexer's ``ol-infrastructure`` timeout sat unexplained for five days
    (tk-the-ci-indexer-s-failure-says-only-timed-out-no--50f61c): attributing it
    needed a traceback line number, a source read to find the constant, row
    counts from three graphs and a live timing experiment, almost all of which
    the numbers below would have answered directly.

    ``stats`` is the partial :class:`IndexStats` as of the failure, ``phase``
    names the write that failed, and ``detail`` carries the sizes that phase was
    working with. ``elapsed`` is the seconds that phase ran before dying, which
    is what says whether a timeout was hit or something failed early.
    """

    def __init__(
        self,
        phase: str,
        cause: BaseException,
        *,
        stats: IndexStats,
        elapsed: float,
        detail: dict[str, object],
    ) -> None:
        self.phase = phase
        self.stats = stats
        self.elapsed = elapsed
        self.detail = detail
        described = " ".join(f"{k}={v}" for k, v in detail.items())
        super().__init__(
            f"{phase} failed after {elapsed:.1f}s"
            + (f" ({described})" if described else "")
            + f": {cause}"
        )


@contextlib.contextmanager
def _write_phase(phase: str, stats: IndexStats, **detail: object) -> Iterator[None]:
    """Re-raise anything from a write as :class:`IndexFailed` with its sizes."""
    started = time.monotonic()
    try:
        yield
    except Exception as exc:
        raise IndexFailed(
            phase,
            exc,
            stats=stats,
            elapsed=time.monotonic() - started,
            detail=detail,
        ) from exc


# ── Public entry points ───────────────────────────────────────────


def resolve_repo_key(target: Path, repo_override: str | None = None) -> str:
    """The repo key ``target``'s code graph is written under, or refuse.

    REFUSES rather than guessing. This used to fall back to the target's
    directory name, which writes a permanent store into the SHARED per-repo
    store directory under a key that is neither unique (two `/tmp/*/tests`
    layouts collide on `tests`, one silently overwriting the other) nor
    recognizable next to real repo graphs. It accumulated: 36 such stores on one
    machine, named `out2`, `tmp`, `data`, `sf`. Indexing something with no
    remote is nearly always accidental — a scratch checkout, a temp repro layout
    — so the opt-in is explicit.

    ★ SEPARATE FROM :func:`index_path` SO THE DESTRUCTIVE PATHS CAN ASK FIRST.
    ``reindex --rebuild`` deletes stores *before* indexing, and it has to delete
    the store this key names, not the one a directory-name fallback would. It
    also must not delete anything at all on a run that is about to be refused:
    with the refusal living only inside ``index_path``, `--rebuild --yes` on a
    remoteless checkout could drop the shared bridge graph and only then decline
    to index. So the key is resolved once, up front, by whoever is about to act
    on it.
    """
    repo_root = repo_module.root(anchor_dir(target))
    slug = repo_module.detect(
        override=repo_override, start=repo_root or target, dirname_fallback=False
    )
    if slug is None:
        raise repo_module.RepoNotDetected(
            f"{target} has no git remote to key a code graph on, so indexing it "
            f"would file it under a bare directory name in the shared store "
            f"directory. Pass an explicit repo URI to index it anyway: "
            f"`--repo <uri>` on the CLI, or WITAN_REPO=<uri> in the environment."
        )
    return slug


def index_path(
    target: Path,
    *,
    force: bool = False,
    repo_override: str | None = None,
    config: cfg_module.Config | None = None,
) -> IndexStats:
    """Index ``target`` (a file or directory) into the repo's code store.

    Incremental by default: unchanged files (matching content_hash) are skipped.
    On the default view a file stored by an older indexer counts as changed
    (see ``INDEX_VERSION``). ``force`` re-indexes regardless of hash.

    A ``target`` that no longer exists is a file deleted or moved away since
    it was named, and indexing it as it is now means dropping its rows. That
    is how the PostToolUse hook clears a file a Codex ``apply_patch`` deleted
    or renamed, which otherwise kept answering ``code_*`` queries until the
    next full-repo run purged it.
    """
    return index_paths(
        [target], force=force, repo_override=repo_override, config=config
    )


def cluster_serves(target: Path) -> bool:
    """Whether the cluster serves a code graph for ``target``'s repo.

    The hook drainer asks this before each batch, so an edit in a repo that
    provisioning does not declare is skipped without a server call. Indexing
    it would only be refused, and each refusal counts as a failed tool call on
    the server, which feeds its error-ratio alert. An explicit ``witan-code
    index`` does not ask, and still surfaces the refusal.

    ``True`` whenever it cannot tell: not on a cluster, no repo key, a bad
    config, or a listing that failed or came back empty (the deployment
    degrades its own failed listing to empty), so a broken listing costs the
    old behaviour rather than dropped edits.

    Assumes a cluster refuses a graph it does not list. An MCP-tier deployment
    over LOCAL stores instead creates one on first write, and there a hook
    edit in a repo it holds no store for yet is skipped: that repo's first
    index has to be an explicit one.
    """
    try:
        cfg = cfg_module.load()
        if not cfg.is_cluster:
            return True
        slug = resolve_repo_key(target.resolve())
        served = _served_graph_ids(cfg)
    except Exception:  # cannot tell, so index as before
        logger.debug("witan.code.index.served_check_failed", exc_info=True)
        return True
    if not served or code_graph_id(slug) in served:
        return True
    logger.debug("witan.code.index.repo_not_served", repo=slug)
    return False


_SERVED_GRAPHS: dict[tuple[str | None, str, str | None], frozenset[str]] = {}


def _served_graph_ids(cfg: cfg_module.Config) -> frozenset[str]:
    """The served graphs of ``cfg``'s cluster, asked once per process and
    cluster: a drainer keeps the answer while it keeps draining, so a graph
    provisioned meanwhile is picked up by the next drainer. Keyed on the
    target and address, so a repo is never checked against another cluster's
    listing. A failure is not cached."""
    key = (cfg.target_name, cfg.code_transport, cfg.code_server)
    if key not in _SERVED_GRAPHS:
        _SERVED_GRAPHS[key] = served_graph_ids(cfg)
    return _SERVED_GRAPHS[key]


def index_paths(
    targets: Sequence[Path],
    *,
    force: bool = False,
    repo_override: str | None = None,
    config: cfg_module.Config | None = None,
) -> IndexStats:
    """Index several ``targets`` of one checkout as ONE write.

    :func:`index_path` for a batch. Every phase below commits once for the
    whole batch rather than once per target, so N edited files cost the same
    commits on the branch view as one file does: one delete, one load while
    the records fit one load batch, and a content-hash load unless
    :func:`_hashes_need_deferring` says the load is one atomic commit.
    The PostToolUse drainer hands its accumulated queue here for that reason.

    :param targets: files or directories, all under the same git root. Without
        a git root there is no checkout for them to share, so a batch of more
        than one is refused.
    :raises ValueError: when ``targets`` is empty, or holds more than one
        target and they do not share a git root.
    """
    cfg = config or cfg_module.load()
    resolved = list(dict.fromkeys(t.resolve() for t in targets))
    if not resolved:
        raise ValueError("index_paths needs at least one target")
    target = resolved[0]

    repo_root = repo_module.root(anchor_dir(target))
    if len(resolved) > 1 and (
        repo_root is None
        or any(repo_module.root(anchor_dir(t)) != repo_root for t in resolved[1:])
    ):
        raise ValueError(
            "index_paths batches targets of one git checkout; got "
            + ", ".join(str(t) for t in resolved)
        )
    slug = resolve_repo_key(target, repo_override)
    base = repo_root or anchor_dir(target)

    # Non-default git branches index onto their own omnigraph branch, forked
    # from main on first write (docs/BRANCH_INDEXING.md), so in-flight work
    # never overwrites the shared main view and stays visible per-branch. The
    # view is named for its writer as well as the git branch
    # (:mod:`witan_code.views`): on a shared graph the git branch alone is not
    # a unique key — two checkouts on `feature-x` are two working trees — and
    # the un-namespaced name is what let them overwrite each other.
    actor = identity_module.actor_id()
    git_branch = repo_module.store_branch(base) if repo_root else None
    branch = views.repo_view(git_branch, actor=actor) if git_branch else None

    store = ensure_store(slug, cfg)
    # Built HERE, before the first remote call, not after the setup reads
    # below. The guarantee is that a failed run still says which graph it was
    # writing to, and the setup calls are remote — an unreachable endpoint or a
    # rejected token raised before `stats` existed, so `_index` had nothing to
    # print and the run that most needed a destination reported none.
    stats = IndexStats(store=str(store), branch=branch or "")

    client = store.client(cfg, branch=branch)
    # Deliberately OUTSIDE the phases below. This raises
    # SharedGraphWriteRefused, which is a clean, self-explanatory refusal with
    # its own message — not the unattributed failure the phases exist to
    # annotate — and callers assert on that type directly
    # (tests/test_indexer_scope.py). Wrapping it would rename the exception for
    # no diagnostic gain.
    check_writable(
        is_remote=client.is_remote, branch=branch, cfg=cfg, slug=slug, actor=actor
    )
    bridge_migrated = bridge_module.migrate_local(cfg)
    # The hash read below never forks; create the branch before reading.
    with _write_phase("branch setup", stats, branch=branch or ""):
        view_existed = client.ensure_branch()

    # One query for all existing file hashes → the incremental skip check is
    # in-memory, not a query per file. Read even under `force` (where the
    # hashes go unused): a full-repo run also needs the stored file set to
    # find rows for files that are no longer part of the repo.
    existing: dict[str, _StoredFile] = {}
    with _write_phase("existing-hash read", stats):
        for row in client.read_view("code_read.gq", "all_file_hashes", {}):
            existing[row["slug"]] = _StoredFile(
                row.get("content_hash"), row.get("index_version")
            )

    # A bridge view forked from bridge main again, under a repo view that
    # already held this branch's hashes, would get main's bindings and uses
    # for every file the content-hash skip below passes over, and every later
    # run would pass over them too. So this run indexes the whole checkout and
    # re-parses every file, whatever it was asked to index. A repo view this
    # run created is forked from main too, so the two agree without it. A
    # migration that failed above counts as lost too, since the one in
    # write_bindings can still drop the bridge view after the skip.
    bridge_lost = view_existed and (
        not bridge_migrated
        or bridge_module.view_lost(cfg, slug, branch=git_branch, actor=actor)
    )
    if bridge_lost:
        logger.info("witan.code.index.full_for_lost_bridge_view", repo=slug)
        force = True
        if base.resolve() not in resolved:
            resolved = [base.resolve(), *resolved]

    records: list[dict] = []
    parsed_files: list[ParsedFile] = []
    reindexed_file_ids: list[str] = []
    bindings: list[ParsedBinding] = []
    touched_files: list[str] = []

    # A directory the walk could not read makes `collected` incomplete in a way
    # that is invisible from the result alone — and the purge below reads
    # "missing from the collected set" as "no longer part of the repo".
    walk_errors: list[OSError] = []
    gone = [t for t in resolved if not t.exists()]
    # A file named directly (the edit hook's case) is held to the rules a full
    # walk of the repo applies: the path rules, then git's ignore rules in one
    # call for the batch. The rules see the file under its walk name
    # (`_walk_name`), so `alias.py -> build/real.py` is indexed as the walk
    # indexes it, and `link/mod.py` below a symlinked `link/` is skipped as
    # the walk skips it. A skipped file's rows (stored under its resolved
    # path) are dropped only when that resolved path fails the rules too: the
    # walk collects `src/mod.py` and `a.py` under their own names, whatever
    # `link/` or an excluded `build/alias.py -> ../a.py` does. An edit naming
    # `build/real.py` itself still drops the rows `alias.py` gives it until the
    # next full index, since finding the links to a file would mean scanning
    # the repo.
    skipped: frozenset[Path] = frozenset()
    dropped: list[Path] = []
    if repo_root is not None:
        names: dict[Path, set[Path]] = {}
        for p in (t.absolute() for t in targets):
            if p.is_file():
                names.setdefault(p.resolve(), set()).add(_walk_name(p, repo_root))
        candidates = set(names).union(*names.values())
        by_path = [n for n in candidates if _exclusion_below(repo_root, n) is None]
        passing = set(by_path) - repo_module.ignored(repo_root, by_path)
        skipped = frozenset(r for r, walk in names.items() if not walk & passing)
        dropped = sorted(skipped - passing)
    collected = list(
        dict.fromkeys(
            path
            for t in resolved
            if t.exists() and t not in skipped
            for path in _collect_files(t, on_error=walk_errors.append)
        )
    )
    for exc in walk_errors:
        stats.errors += 1
        # Warning: an unreadable directory silently shrinks `collected`, and
        # the purge below reads "missing from collected" as "deleted from the
        # repo" — so this is the difference between a partial index and a
        # wrongly-purged one.
        logger.warning("witan.code.index.walk_error", path=exc.filename, error=str(exc))

    # Every file the repo should have indexed, changed or not — the authority
    # for the purge below, which `touched_files` is not (an incremental run
    # touches only what changed).
    indexed_rel = {_relative_path(p, base) for p in collected}

    for path in collected:
        stats.scanned += 1
        try:
            result = _parse_for_index(
                path,
                base,
                slug,
                existing,
                force=force,
                check_version=_checks_index_version(branch, is_remote=client.is_remote),
            )
        except Exception as exc:  # one bad file must not abort
            stats.errors += 1
            logger.warning(
                "witan.code.index.file_failed",
                path=str(path),
                repo=slug,
                error=str(exc),
                exc_info=True,
            )
            continue
        if result is None:
            stats.skipped += 1
            continue
        parsed, was_existing = result
        if was_existing:
            reindexed_file_ids.append(parsed.file_id)
        parsed_files.append(parsed)
        records.extend(_file_records(parsed, slug, stats))
        bindings.extend(parsed.bindings)
        touched_files.append(parsed.path)
        stats.indexed += 1

    full_repo = any(t.is_dir() and t == base.resolve() for t in resolved)
    can_purge = _may_purge(
        full_repo=full_repo,
        repo_root=repo_root,
        walk_errors=walk_errors,
        client=client,
        branch=branch,
        cfg=cfg,
        actor=actor,
    )

    # Stale data for changed files (new files have nothing to delete) is dropped
    # in one delete phase next to one bulk load. The deletes are collected
    # rather than issued per file: two commits per changed file made a reindex
    # the single largest fragmentation source in the store, which is exactly
    # what the bulk load below exists to avoid on the insert side.
    #
    # A branch view deletes a changed file's rows before loading them again.
    # The default view loads first and prunes after (`_stale_row_steps`), since
    # everyone reads it: delete-first would leave each changed file's symbols
    # and edges missing until the load commits, which on a --force run or the
    # first CI run after an INDEX_VERSION bump is every file of the graph. It
    # costs six reads of the stored rows per 256 changed files, and three more
    # per 256 re-linked files, which a branch view's per-edit runs do not pay. A shared default view's only writer is
    # the CI indexer, which sends its own query text to omnigraph-server, so
    # the new queries never depend on a deployed store tier having them.
    prune_after_load = branch is None
    delete_steps: list[tuple[str, str, dict]] = []
    # Files whose rows the deletes remove for good, so no edge may point into them.
    purged_ids: set[str] = set()
    if not prune_after_load:
        for file_id in reindexed_file_ids:
            delete_steps += _delete_file_steps(file_id)

    # A full-repo run also drops files the repo no longer has. Membership is
    # decided by the collected set, NOT by whether the file still exists on
    # disk: a linked worktree's files are very much on disk, they simply
    # aren't this repo's to index (see `_is_nested_checkout`). Without this,
    # excluding a path stops adding rows but leaves every row already written
    # — which is how a store ends up majority stale copies of itself.
    # Subpath runs are exempt: everything outside the subpath is legitimately
    # absent from `indexed_rel` and must not be treated as stale.
    if can_purge:
        prefix = f"{slug}#"
        for file_id in sorted(existing):
            rel = file_id[len(prefix) :] if file_id.startswith(prefix) else None
            if rel is not None and rel not in indexed_rel:
                delete_steps += _delete_file_steps(file_id)
                purged_ids.add(file_id)
                stats.purged += 1

    # A vanished single file: the one id that file had, and its bindings, which
    # `write_bindings` clears for every touched file the batch has none for.
    # Only under a git root, for `_may_purge`'s reason: without one `base` is
    # just the nearest directory, and under a WITAN_REPO override the path
    # relative to it can name a different file that is still in the repo.
    # Skipped under `can_purge`: a batch holding the repo root as well already
    # purged every stored file missing from disk above.
    #
    # A file named directly that the rules exclude under every name the walk
    # could list it by is treated the same way: it is on disk, but its rows (written before the hook applied the walk's
    # rules) are no more the repo's than a deleted file's. A full run would
    # purge them, so dropping them here keeps the hook and the walk agreeing,
    # and an edit is the cheapest place to drop them on a view no full run
    # purges.
    for vanished in [*gone, *dropped]:
        if repo_root is None or not indexable(vanished):
            continue
        rel = _relative_path(vanished, base)
        if not can_purge and f"{slug}#{rel}" in existing:
            delete_steps += _delete_file_steps(f"{slug}#{rel}")
            purged_ids.add(f"{slug}#{rel}")
            stats.purged += 1
        touched_files.append(rel)

    cross_file, external_uses, relinked = _cross_file_records(
        client,
        parsed_files,
        base=base,
        slug=slug,
        existing=existing,
        dropped=purged_ids,
        relink=None if force and full_repo else repo_root,
        stats=stats,
    )
    records += cross_file
    relinked_ids = {p.file_id for p in relinked}
    deduped = _dedupe(records)

    prune_steps: list[tuple[str, str, dict]] = []
    if prune_after_load:
        with _write_phase(
            "read of rows to replace", stats, reindexed_files=len(reindexed_file_ids)
        ):
            prune_steps = _stale_row_steps(
                client, reindexed_file_ids, relinked_ids, deduped
            )
    # Purged files go before the load, as a branch view's reindexed files do:
    # nothing reads a file the repo no longer has, and a run that dies after
    # the load has already dropped them.
    if delete_steps:
        with _write_phase(
            "delete of stale rows",
            stats,
            statements=len(delete_steps),
            chunk_size=_DELETE_BATCH_SIZE,
            reindexed_files=len(reindexed_file_ids),
            purged_files=stats.purged,
        ):
            client.change_many(delete_steps, chunk_size=_DELETE_BATCH_SIZE)
    # A load that may commit in parts is followed by a second one that commits
    # the content hashes the first held back, so a load that dies part-way is
    # re-done rather than skipped forever (see `_defer_content_hashes`). A load
    # followed by a prune holds them back too: a run that dies between the two
    # leaves rows only the next parse of those files knows to delete.
    real_hash_rows = (
        _defer_content_hashes(deduped)
        if prune_steps or _hashes_need_deferring(client, deduped)
        else []
    )
    with _write_phase("load of nodes and edges", stats, records=len(deduped)):
        client.load(deduped, mode="merge")
    if prune_steps:
        with _write_phase(
            "prune of replaced rows",
            stats,
            statements=len(prune_steps),
            chunk_size=_DELETE_BATCH_SIZE,
            reindexed_files=len(reindexed_file_ids),
        ):
            client.change_many(prune_steps, chunk_size=_DELETE_BATCH_SIZE)
    if real_hash_rows:
        with _write_phase("load of content hashes", stats, records=len(real_hash_rows)):
            client.load(real_hash_rows, mode="merge")

    # Cross-repo bridge — a SEPARATE phase after the per-repo store write, so the
    # two stores' write locks never nest. A full-repo index (target is the repo
    # root) also runs the repo-level provider extractors and clears bindings for
    # files deleted from disk; all purging is per-file so unchanged (skipped)
    # files keep their bindings.
    #
    # A non-default branch targets its repo-qualified bridge branch overlay
    # (docs/BRANCH_INDEXING.md § Bridge store) rather than skipping the bridge
    # entirely: the shared main view still never sees in-flight bindings, but
    # they're no longer dropped on the floor either.
    client_bindings, rebound_paths = _client_bindings_for_run(
        relinked, parsed_files, base, slug, existing, purged_ids
    )
    bindings.extend(client_bindings)
    touched_files.extend(rebound_paths)
    identity = package_map.load(base, slug)
    if full_repo:
        repo_bindings, repo_sources = bridge_extractors.extract_repo_bindings(
            base, slug, package_map.client_packages(identity)
        )
        bindings.extend(repo_bindings)
        touched_files.extend(sorted(repo_sources))
    try:
        stats.bindings = bridge_module.write_bindings(
            bindings,
            slug,
            cfg,
            external_uses=external_uses,
            full_repo=full_repo,
            touched_files=tuple(touched_files),
            identity=identity,
            base=base,
            branch=git_branch,
            actor=actor,
            indexed_files=frozenset(indexed_rel) if can_purge else None,
        )
    except Exception as exc:  # bridge is best-effort, never fatal
        # ERROR, not warning, and the level is the whole mechanism. Sentry's
        # LoggingIntegration is installed with `event_level=ERROR` precisely so
        # a site like this needs no `capture_exception` call — but that also
        # means a warning here was, by that same contract, a declaration that
        # the failure is "expected and already handled". A bridge write that
        # throws is neither.
        #
        # It cost 15 hours of silently-frozen cross-repo bindings on production
        # to find that out: every CI cycle logged this line, reported
        # `bindings=0 errors=0`, exited 0, and raised nothing anywhere. See
        # witan_core.observability.telemetry.configure_sentry.
        #
        # Still not fatal — the per-repo index above IS written and is worth
        # keeping — but "non-fatal" and "unreported" are different claims, and
        # this only ever meant the first.
        stats.errors += 1
        stats.bridge_failed = True
        logger.exception("witan.code.index.bridge_failed", repo=slug, error=str(exc))
        if bridge_lost:
            # The view `write_bindings` forked from main may hold only part of
            # this run's bindings. Gone, it makes the next run full again.
            bridge_module.drop_view(cfg, slug, branch=git_branch, actor=actor)

    return stats


def _defer_content_hashes(records: list[dict]) -> list[dict]:
    """Hold every CodeFile's ``content_hash`` back until the load has landed.

    Mutates the CodeFile rows in ``records`` to carry ``_PENDING_CONTENT_HASH``
    and returns copies carrying the REAL hashes, to be loaded once the main load
    succeeds.

    WHY THIS EXISTS. On a branch view, ``index_path`` deletes a changed file's
    rows and reloads them. While that reload was one atomic ``load``, a failure left the file
    with no recorded hash at all, so the next run re-indexed it — failure was
    self-healing, for free. Chunking the load (``chunking.chunk_records``) takes
    that away: the nodes land, hash and all, in an early batch, and if a later
    batch fails then ``_parse_for_index``'s :func:`_unchanged` check SKIPS the
    file on every subsequent run. Its symbols
    would be present and its edges permanently missing, silently, until someone
    thought to force a full reindex. Chunking also raises the odds of a
    part-way failure, since it turns one request into several.

    The sentinel restores the old behaviour: it can never equal a real hash (a
    64-char sha256 hexdigest), so a file whose hashes were never committed is
    simply re-indexed. Nothing else reads ``content_hash`` — only this check and
    the informational ``get_file`` query — so a row briefly carrying the
    sentinel is accurate: that file does need re-indexing.
    """
    real_rows: list[dict] = []
    for record in records:
        if record.get("type") != "CodeFile":
            continue
        data = record["data"]
        real_rows.append({"type": "CodeFile", "data": dict(data)})
        data["content_hash"] = _PENDING_CONTENT_HASH
    return real_rows


def _hashes_need_deferring(client: object, records: list[dict]) -> bool:
    """Whether loading ``records`` through ``client`` can commit in parts.

    One batch through an ``OmnigraphClient`` (a local store, or omnigraph
    over HTTP) is one atomic commit: a failed load writes no CodeFile row, so
    the files are re-indexed without the sentinel's help and the hash load
    would only add a commit.

    A ``RemoteStoreClient`` cannot vouch for that. The store tier re-chunks
    what it receives (``ingest.load_records``), and one whose witan-core
    batches nodes and edges apart commits the nodes, real hashes included,
    before the edges. Nothing on the wire says which chunking it runs.

    Stops at the second batch rather than chunking the whole list: a
    repo-scale index is hundreds of batches, and only "more than one" matters.
    """
    from .remote.store import RemoteStoreClient

    if isinstance(client, RemoteStoreClient):
        return True
    batches = chunking.chunk_records(records, _ONE_LOAD_MAX_BYTES)
    next(batches, None)
    return next(batches, None) is not None


def _dedupe(records: list[dict]) -> list[dict]:
    """Drop duplicate node slugs / edges so one collision can't fail the load.

    Real code yields occasional duplicate qualified names (overloads, a def named
    after its file). Omnigraph's load rejects the whole batch on a single
    ``@unique`` violation, so keep the first occurrence of each node slug and edge.
    Keyed edges do not retire the edge half: two rows for one (from, to) in a
    single load are exactly such a violation.
    """
    seen_nodes: set[str] = set()
    seen_edges: set[tuple[str, str, str]] = set()
    out: list[dict] = []
    for record in records:
        if "type" in record:
            slug = record["data"]["slug"]
            if slug in seen_nodes:
                continue
            seen_nodes.add(slug)
        else:
            key = (record["edge"], record["from"], record["to"])
            if key in seen_edges:
                continue
            seen_edges.add(key)
        out.append(record)
    return out


def _may_purge(
    *,
    full_repo: bool,
    repo_root: Path | None,
    walk_errors: list[OSError],
    client: OmnigraphClient,
    branch: str | None,
    cfg: cfg_module.Config,
    actor: str | None,
) -> bool:
    """Whether this run is entitled to delete rows for files it did not collect.

    Purging is the one destructive thing an index does, so it asks for more
    than the run being a full-repo one. Every clause answers the same question
    — is this machine's file listing authoritative for the view being written?

    - ``full_repo``: a subpath run legitimately collects a fraction of the repo.
    - ``repo_root``: without a git root, ``base`` falls back to the target
      directory, making ``full_repo`` true for ANY directory — index a
      subdirectory then and every path stored relative to the real root looks
      stale.
    - ``walk_errors``: a directory the walk could not read is indistinguishable
      from one that was deleted, so its files would go while sitting on disk.
    - :func:`~witan_code.graph.owns_view`: the same predicate that decides
      whether this process may WRITE the view at all, because deleting from a
      view you do not own is the more destructive half of that. It answers
      "CI owns the shared default view" and "an actor owns its own branch
      views" in one place — the earlier "remote and not the designated writer"
      rule got the first right and the second wrong, refusing a developer the
      purge of their OWN branch view, where deleted files therefore lingered.
    """
    return (
        full_repo
        and repo_root is not None
        and not walk_errors
        and owns_view(is_remote=client.is_remote, branch=branch, cfg=cfg, actor=actor)
    )


def indexable(path: Path) -> bool:
    """Whether ``path`` is a file type the indexer parses, so can have rows."""
    return path.suffix in _EXT_TO_SPEC


def anchor_dir(target: Path) -> Path:
    """The directory to ask git about ``target``: itself, or its nearest
    existing parent. A file's own directory is not enough, because deleting or
    moving away the last file in a directory can take the directory with it.
    """
    if target.is_dir():
        return target
    return next(p for p in target.parents if p.is_dir())


def _relative_path(path: Path, base: Path) -> str:
    """A file's repo-relative path — the second half of its ``repo#rel`` id.

    Shared by the parse path and the stale-file purge so the two agree on what
    identifies a file; a mismatch there would purge rows that were just written.
    """
    try:
        return path.resolve().relative_to(base.resolve()).as_posix()
    except ValueError:
        return path.name


def _is_nested_checkout(path: Path) -> bool:
    """Whether ``path`` is the root of a *different* git checkout.

    A `.git` entry inside a subdirectory means that subtree belongs to another
    repository — a linked worktree (`.claude/worktrees/<name>/`, where `.git`
    is a *file* pointing back at the parent's `.git/worktrees/`), a submodule
    (also a `.git` file), or a plain clone someone dropped in. Its files are
    that repo's, and indexing them here attributes them to this one.
    """
    return (path / ".git").exists()


class Exclusion(StrEnum):
    """A rule by which the indexer leaves a file out of the code graph."""

    UNSUPPORTED_LANGUAGE = "unsupported language"
    EXCLUDED_PATH = "excluded path"
    NESTED_CHECKOUT = "nested checkout"
    SYMLINKED_DIRECTORY = "symlinked directory"
    GITIGNORED = "gitignored"


def _excluded_dir(path: Path) -> Exclusion | None:
    """Why the walk does not descend into directory ``path``, or ``None``.

    A symlinked directory is never descended into: ``os.walk`` does not
    follow it, and :func:`repo.unignored_files` drops what git lists below
    one. Checked here as well so :func:`why_excluded` can name it.
    """
    if path.is_symlink():
        return Exclusion.SYMLINKED_DIRECTORY
    if path.name in _SKIP_DIRS:
        return Exclusion.EXCLUDED_PATH
    if _is_nested_checkout(path):
        return Exclusion.NESTED_CHECKOUT
    return None


def _walk_name(path: Path, repo_root: Path) -> Path:
    """The name a full walk of ``repo_root`` would list file ``path`` by.

    The walk lists files by their path under the physical ``repo_root`` (what
    git reports), with every component below it as written, so a symlinked
    directory between the two stays visible to :func:`_exclusion_below`.
    ``path`` already under ``repo_root`` is that name. Otherwise it was reached
    through a link from outside (e.g. a symlinked home directory, or a link to
    a directory inside the repo): the topmost ancestor that resolves into the
    repo is replaced by its physical path and the rest is kept. Resolving
    ``path.parent`` whole instead would also erase a symlinked directory inside
    the repo. With no such ancestor ``path`` is itself a link from outside,
    which the walk never lists, so the file's own resolved path is its name.

    :param path: an absolute path to a file whose resolved path is under
        ``repo_root``.
    :param repo_root: the physical git root of the checkout.
    """
    if path.is_relative_to(repo_root):
        return path
    for top in reversed(path.parents):
        real = top.resolve()
        if real.is_relative_to(repo_root):
            return real / path.relative_to(top)
    return path.resolve()


def _exclusion_below(
    target: Path,
    path: Path,
    excluded_dir: Callable[[Path], Exclusion | None] = _excluded_dir,
) -> tuple[Exclusion, Path] | None:
    """The first rule that keeps a walk of ``target`` from collecting ``path``
    (a file under it), with the path the rule matched: the file itself for its
    language, else the directory between ``target`` and the file that is
    skipped. ``None`` when the walk collects it, git's ignore rules aside.
    """
    if not indexable(path):
        return Exclusion.UNSUPPORTED_LANGUAGE, path
    dirs = path.relative_to(target).parts[:-1]
    for i in range(len(dirs)):
        directory = target.joinpath(*dirs[: i + 1])
        rule = excluded_dir(directory)
        if rule is not None:
            return rule, directory
    return None


def why_excluded(path: Path, repo_root: Path) -> tuple[Exclusion, Path] | None:
    """The rule that keeps a full index of ``repo_root`` from collecting
    ``path``, with the path it matched, or ``None`` when the index collects it.

    The same checks :func:`_collect_files` makes, in the order that keeps git
    out of it until the path rules pass: ``git check-ignore`` refuses a path
    inside a nested repository, and answers nothing for the whole call when it
    does.

    :param path: an existing file under ``repo_root``, as the walk would name
        it: not resolved, since a symlinked directory between the two is one
        of the rules and a symlink to a file is collected under its own name.
    :param repo_root: the git root of the checkout ``path`` belongs to.
    """
    found = _exclusion_below(repo_root, path)
    if found is not None:
        return found
    if path in repo_module.ignored(repo_root, [path]):
        return Exclusion.GITIGNORED, path
    return None


def _collect_files(
    target: Path, *, on_error: Callable[[OSError], None] | None = None
) -> list[Path]:
    """Every indexable file under ``target``, sorted.

    Inside a git work tree that is git's own listing (tracked, plus untracked
    but not ignored), so whatever the repo or the user ignores never reaches
    the store. Skipping only a fixed set of directory names let a virtualenv
    under another name (``env/``, ``.direnv/``) in. A dry estimate of
    open-edx-plugins with a ``uv sync`` into ``env/`` came to 703,408 records
    in 108 2 MiB loads, against 14,661 in 5 with git's listing. Outside a work tree,
    or without a git binary, the disk is walked instead.

    ``on_error`` is handed any directory that could not be read. ``os.walk``
    and ``git ls-files`` both skip those without failing, which is fine for
    indexing (skip what you can't read) but NOT for the purge that consumes
    this list: an unreadable subtree would look like a set of deleted files
    and take their rows with it. ``index_path`` passes a collector and
    declines to purge when anything fired.
    """
    if target.is_file():
        return [target] if indexable(target) else []
    listed = repo_module.unignored_files(target, on_error=on_error)
    if listed is None:
        return _walk_files(target, on_error=on_error)
    return _filter_listed(target, listed)


def _filter_listed(target: Path, listed: list[Path]) -> list[Path]:
    """The indexable files among git's listing of ``target``, sorted.

    The walk's exclusions still apply on top of git's ignore rules: a tracked
    file under ``build/`` or ``dist/`` stays out, as before, and so does
    anything below a directory with its own ``.git``. git already declines to
    descend into a real nested repository or submodule (submodules belong to
    their own repo's graph); the check here covers a ``.git`` entry git cannot
    open, which it lists straight through. ``is_file`` drops what git lists
    but the disk does not hold: tracked files deleted from the work tree,
    submodule gitlinks, and symlinks to directories. A symlink to a file is
    kept, as the walk kept it.
    """
    excluded_dir = functools.cache(_excluded_dir)
    return sorted(
        path
        for path in listed
        if _exclusion_below(target, path, excluded_dir) is None and path.is_file()
    )


def _walk_files(
    target: Path, *, on_error: Callable[[OSError], None] | None = None
) -> list[Path]:
    """Every indexable file under ``target`` found by walking the disk, for a
    directory git cannot list (no git binary, or not a work tree)."""
    out: list[Path] = []
    for root, dirs, files in os.walk(target, onerror=on_error):
        root_path = Path(root)
        # Prune in place, so a skipped directory is never descended into at
        # all. The previous rglob("*") walked every file under node_modules/
        # .venv/.git and discarded them afterwards; this also makes the
        # nested-checkout test cheap, since it runs once per surviving
        # directory rather than once per file.
        #
        # `target` itself is never a pruning candidate (only entries in
        # `dirs` are), so indexing a repo root — or a path *inside* a
        # worktree, which is how the hooks index while an agent works there —
        # still works. Only descending into one from outside is refused.
        dirs[:] = [d for d in dirs if _excluded_dir(root_path / d) is None]
        for name in files:
            path = root_path / name
            if indexable(path):
                out.append(path)
    # os.walk's directory order is arbitrary; sort so a run is reproducible
    # and `_dedupe`'s first-wins tie-break is stable across runs.
    return sorted(out)


# ── Per-file indexing ─────────────────────────────────────────────


def _parse_for_index(
    path: Path,
    base: Path,
    slug: str,
    existing: dict[str, _StoredFile],
    *,
    force: bool,
    check_version: bool = False,
) -> tuple[ParsedFile, bool] | None:
    """Parse ``path`` unless unchanged. Returns (parsed, file_already_indexed).

    :param check_version: also count a file stored under another
        ``INDEX_VERSION`` as changed. The default view's writer sets it.
    """
    spec = _EXT_TO_SPEC[path.suffix]
    raw = path.read_bytes()
    content_hash = hashlib.sha256(raw).hexdigest()

    rel = _relative_path(path, base)
    file_id = f"{slug}#{rel}"

    if not force and _unchanged(
        existing.get(file_id), content_hash, check_version=check_version
    ):
        return None

    parsed = _parse_file(raw, path, spec, slug, file_id, rel, content_hash)
    if parsed is None:
        return None
    return parsed, (file_id in existing)


def _unchanged(
    stored: _StoredFile | None, content_hash: str, *, check_version: bool
) -> bool:
    """Whether a stored CodeFile row says the file needs no parse.

    A stored ``_PENDING_CONTENT_HASH`` matches no content, and a null
    ``index_version`` counts as version 1.
    """
    if stored is None or stored.content_hash != content_hash:
        return False
    return not check_version or (stored.index_version or 1) == INDEX_VERSION


def _checks_index_version(branch: str | None, *, is_remote: bool) -> bool:
    """Whether an index re-parses unchanged files stored under another version.

    Every write except a remote branch view's. That one goes through the MCP
    tier, so a version change would push the whole repo through it; such a
    view forked after CI's re-parse of main has the new rows already.
    """
    return branch is None or not is_remote


def _delete_file_steps(file_id: str) -> list[tuple[str, str, dict]]:
    """The two deletes that clear one file's rows, as batchable steps.

    Deletes must not be mixed with inserts — the engine rejects a body that is
    both constructive and destructive — which is why these stay separate from
    the ``load()`` that follows. They batch freely with OTHER deletes though, so
    every file's deletes go into one commit rather than two apiece.
    """
    return [
        ("delete.gq", "delete_symbols_in_file", {"file_id": file_id}),
        ("delete.gq", "delete_file", {"id": file_id}),
    ]


# Files per read of their stored rows, so one `in` list stays a modest request
# on a --force run of a 2,300-file graph.
_STALE_READ_FILES = 256

# Edge types read back for a reindexed file's prune: the read query, and the
# delete that takes one edge by its (src, dst) key. Defines is absent because
# its target id embeds the file's path, so it is stale only when its symbol is.
_PRUNED_EDGES = {
    "Calls": ("calls_from_files", "delete_calls_edge"),
    "References": ("references_from_files", "delete_references_edge"),
    "Contains": ("contains_from_files", "delete_contains_edge"),
    "Inherits": ("inherits_from_files", "delete_inherits_edge"),
    "Imports": ("imports_from_files", "delete_imports_edge"),
}
#: The cross-file edges a relink re-derives, and the read of each from the
#: re-linked files into the reindexed ones.
_RELINKED_EDGES = {
    "Calls": "calls_between_files",
    "References": "references_between_files",
    "Imports": "imports_between_files",
}


def _stale_row_steps(
    client: OmnigraphClient,
    file_ids: list[str],
    relinked: set[str],
    records: list[dict],
) -> list[tuple[str, str, dict]]:
    """Deletes for the rows ``file_ids`` hold that ``records`` no longer produce.

    The default view's prune, run after ``records`` are loaded (see
    ``index_paths``), so a reindexed file's symbols are never absent. A symbol
    goes by its id, which takes its incident edges with it; an edge between two
    surviving symbols goes by its key.

    The files' own rows and outgoing edges are read, and the Calls, References
    and Imports edges into their symbols from the ``relinked`` files.
    Resolution reads more than whether a target exists: a ``.py`` shadows its
    ``.pyi``, and a re-export reads the target module's ``__all__``. So an
    unchanged file can stop reaching a symbol that survives here, and a
    re-linked file's edges are checked against what the run re-derived. An
    edge from a file that was not re-linked is left alone, as nothing
    re-derived it.

    :param client: The default view's client.
    :param file_ids: The reindexed files, which held rows before this run.
    :param relinked: Stored files whose edges into ``file_ids`` this run
        re-derived (``_cross_file_records``).
    :param records: Every record the run loads, deduplicated.
    :returns: Steps for ``change_many``, symbols first.
    :rtype: list[tuple[str, str, dict]]
    """
    nodes = {r["data"]["slug"] for r in records if "type" in r}
    edges = {(r["edge"], r["from"], r["to"]) for r in records if "edge" in r}
    sources = sorted(relinked)
    stale_symbols: set[str] = set()
    stale_edges: set[tuple[str, str, str]] = set()
    for start in range(0, len(file_ids), _STALE_READ_FILES):
        params = {"file_ids": file_ids[start : start + _STALE_READ_FILES]}
        for row in client.read("code_read.gq", "symbol_ids_in_files", params):
            if row["slug"] not in nodes:
                stale_symbols.add(row["slug"])
        for edge, (read_query, _) in _PRUNED_EDGES.items():
            for row in client.read("code_read.gq", read_query, params):
                if (edge, row["src"], row["dst"]) not in edges:
                    stale_edges.add((edge, row["src"], row["dst"]))
        for src_start in range(0, len(sources), _STALE_READ_FILES):
            pair = {
                **params,
                "src_ids": sources[src_start : src_start + _STALE_READ_FILES],
            }
            for edge, read_query in _RELINKED_EDGES.items():
                for row in client.read("code_read.gq", read_query, pair):
                    if (edge, row["src"], row["dst"]) not in edges:
                        stale_edges.add((edge, row["src"], row["dst"]))
    steps = [("delete.gq", "delete_symbol", {"id": s}) for s in sorted(stale_symbols)]
    steps += [
        ("delete.gq", _PRUNED_EDGES[edge][1], {"from": src, "to": dst})
        for edge, src, dst in sorted(stale_edges)
        if src not in stale_symbols and dst not in stale_symbols
    ]
    return steps


def _edge(edge_type: str, from_id: str, to_id: str) -> dict:
    return {"edge": edge_type, "from": from_id, "to": to_id}


def _file_records(parsed: ParsedFile, slug: str, stats: IndexStats) -> list[dict]:
    """Build the load() records (node + edge JSONL dicts) for one parsed file."""
    now = now_iso()
    records: list[dict] = [
        {
            "type": "CodeFile",
            "data": {
                "slug": parsed.file_id,
                "repo": slug,
                "path": parsed.path,
                "language": parsed.language,
                "content_hash": parsed.content_hash,
                "index_version": INDEX_VERSION,
                "indexed_at": now,
            },
        }
    ]

    by_qualified: dict[str, ParsedSymbol] = {}
    by_name: dict[str, list[ParsedSymbol]] = {}
    for sym in parsed.symbols:
        records.append(
            {
                "type": "Symbol",
                "data": {
                    "slug": sym.id,
                    "repo": slug,
                    "file_id": parsed.file_id,
                    "name": sym.name,
                    "qualified_name": sym.qualified_name,
                    "kind": sym.kind,
                    "start_line": sym.start_line,
                    "end_line": sym.end_line,
                    "signature": sym.signature,
                    "docstring": sym.docstring,
                    "decorators": sym.decorators,
                    "indexed_at": now,
                },
            }
        )
        stats.symbols += 1
        records.append(_edge("Defines", parsed.file_id, sym.id))
        stats.edges += 1
        by_qualified[sym.qualified_name] = sym
        by_name.setdefault(sym.name, []).append(sym)

    # Contains: lexical nesting within this file.
    for container_qn, child_qn in parsed.contains:
        if container_qn and container_qn in by_qualified and child_qn in by_qualified:
            records.append(
                _edge(
                    "Contains", by_qualified[container_qn].id, by_qualified[child_qn].id
                )
            )
            stats.edges += 1

    # Heuristic Calls/References: each call identifier is attributed to the
    # qualified name of its nearest enclosing definition (computed at parse
    # time) and resolved to a same-file symbol by name. Falls back to a stable
    # file-level origin when the enclosing def isn't itself a known symbol.
    # Calls into other files are `_cross_file_records`' job.
    fallback = _reference_origin(parsed)
    seen_calls: set[tuple[str, str]] = set()
    for origin_qn, cname in parsed.calls:
        origin = by_qualified.get(origin_qn) or fallback
        if origin is None:
            continue
        target = _resolve_local(cname, by_name)
        if target is None or target.id == origin.id:
            continue
        if (origin.id, target.id) in seen_calls:
            continue
        seen_calls.add((origin.id, target.id))
        records.append(_edge("Calls", origin.id, target.id))
        records.append(_edge("References", origin.id, target.id))
        stats.edges += 2

    # Heuristic Inherits: resolve base class names to same-file class symbols.
    for class_qn, bases in parsed.inherits.items():
        child = by_qualified.get(class_qn)
        if child is None:
            continue
        for base_name in bases:
            target = _resolve_local(base_name, by_name)
            if target is not None and target.id != child.id:
                records.append(_edge("Inherits", child.id, target.id))
                stats.edges += 1

    # Heuristic Imports: resolve imported names to same-file symbols (best-effort;
    # an import of another file is `_cross_file_records`' job).
    for iname in parsed.imports:
        target = _resolve_local(iname, by_name)
        if target is not None:
            records.append(_edge("Imports", parsed.file_id, target.id))
            stats.edges += 1

    return records


def _reference_origin(parsed: ParsedFile) -> ParsedSymbol | None:
    """Pick a stable symbol to attribute file-level references to.

    Prefers the first top-level (non-nested) symbol; falls back to the first
    symbol overall. Returns None for empty files.
    """
    nested = {child for _, child in parsed.contains}
    for sym in parsed.symbols:
        if sym.qualified_name not in nested:
            return sym
    return parsed.symbols[0] if parsed.symbols else None


def _resolve_local(
    name: str, by_name: dict[str, list[ParsedSymbol]]
) -> ParsedSymbol | None:
    matches = by_name.get(name)
    return matches[0] if matches else None


def _module_index(
    slug: str,
    existing: dict[str, _StoredFile],
    dropped: set[str],
    parsed_paths: Iterable[str],
) -> xref.ModuleIndex:
    """Every file the store holds once this run lands: the stored ones it
    does not drop, plus the ones it parsed."""
    prefix = f"{slug}#"
    return xref.ModuleIndex(
        {fid.removeprefix(prefix) for fid in existing if fid not in dropped}
        | set(parsed_paths)
    )


def _client_importers(
    relinked: list[ParsedFile],
    parsed_files: list[ParsedFile],
    slug: str,
    existing: dict[str, _StoredFile],
    dropped: set[str],
) -> list[ParsedFile]:
    """The re-linked TypeScript/JavaScript files whose client calls may
    resolve differently after this run, for their bridge rows to be rebuilt.

    A file counts when a ``receiver.method()`` call's receiver is imported
    from a TypeScript/JavaScript file this run parsed or dropped: changing
    which package ``clients.ts`` builds an instance from, or deleting it,
    changes the operation an unchanged hook's call hits. The import relink
    (``_cross_file_records``) has already found and parsed these files.

    The bridge purges a touched file's bindings whole, so the caller writes
    each one's ``bindings`` back along with its client calls. Its stored
    external uses go too, which loses nothing: only a Python file has any.
    """
    changed = _client_module_paths(parsed_files, dropped, slug)
    if not changed:
        return []
    # The dropped files stay in this index, so an import of one still resolves.
    modules = _module_index(slug, existing, set(), (p.path for p in parsed_files))
    return [
        parsed
        for parsed in relinked
        if parsed.language in _CLIENT_LANGUAGES
        and _calls_into(parsed, changed, modules)
    ]


def _client_bindings_for_run(
    relinked: list[ParsedFile],
    parsed_files: list[ParsedFile],
    base: Path,
    slug: str,
    existing: dict[str, _StoredFile],
    dropped: set[str],
) -> tuple[list[ParsedBinding], list[str]]:
    """The client-call bindings this run writes, and the paths of the
    unchanged files it rewrites to get them.

    The parsed files' calls, plus those of the re-linked files whose client
    module this run changed or dropped (:func:`_client_importers`), each
    written back with its own bindings.
    """
    rebound = _client_importers(relinked, parsed_files, slug, existing, dropped)
    bindings = [b for parsed in rebound for b in parsed.bindings]
    bindings += _client_call_bindings(
        [*parsed_files, *rebound],
        base,
        _module_index(slug, existing, dropped, (p.path for p in parsed_files)),
    )
    return bindings, [p.path for p in rebound]


def _client_module_paths(
    parsed_files: list[ParsedFile], dropped: set[str], slug: str
) -> set[str]:
    """The TypeScript/JavaScript files this run parsed or dropped."""
    prefix = f"{slug}#"
    return {p.path for p in parsed_files if p.language in _CLIENT_LANGUAGES} | {
        fid.removeprefix(prefix)
        for fid in dropped
        if Path(fid).suffix in _CLIENT_EXTENSIONS
    }


def _imported_file(
    parsed: ParsedFile, name: str, modules: xref.ModuleIndex
) -> tuple[str, str] | None:
    """The repo file ``name`` is imported from by name, and its name there."""
    binding = parsed.import_bindings.get(name)
    if binding is None or binding.member is None:
        return None
    target = modules.find(parsed.language, binding.module, parsed.path)
    return None if target is None else (target, binding.member)


def _calls_into(parsed: ParsedFile, paths: set[str], modules: xref.ModuleIndex) -> bool:
    """Whether a ``receiver.method()`` call's receiver is imported from one of
    ``paths``."""
    for _, (receiver, _) in parsed.member_calls:
        found = _imported_file(parsed, receiver, modules)
        if found is not None and found[0] in paths:
            return True
    return False


class _ClientInstances:
    """The generated-client instances files build, each file read once."""

    def __init__(self, base: Path, modules: xref.ModuleIndex) -> None:
        self._base = base
        self._modules = modules
        self._texts: dict[str, str | None] = {}
        self._instances: dict[str, dict[str, str]] = {}

    def text(self, rel: str) -> str | None:
        if rel not in self._texts:
            try:
                self._texts[rel] = (self._base / rel).read_text(
                    encoding="utf-8", errors="replace"
                )
            except OSError:
                self._texts[rel] = None
        return self._texts[rel]

    def calls(self, parsed: ParsedFile) -> list[tuple[int, str, str, str]]:
        """``(line, receiver, method, package)`` for each of the file's calls
        through a client instance."""
        # A file builds an instance only after importing its class from an
        # `@mitodl/` package, which its package consumer rows already show,
        # so most files are never read again here.
        builds_own = any(
            b.kind == "package" and b.role == "consumer" for b in parsed.bindings
        )
        out = []
        for line, (receiver, method) in parsed.member_calls:
            package = self._package_of(parsed, receiver, builds_own=builds_own)
            if package is not None:
                out.append((line, receiver, method, package))
        return out

    def _package_of(
        self, parsed: ParsedFile, receiver: str, *, builds_own: bool
    ) -> str | None:
        if builds_own:
            package = self._built_in(parsed.path).get(receiver)
            if package is not None:
                return package
        found = _imported_file(parsed, receiver, self._modules)
        if found is None or found[0] == parsed.path:
            return None
        target, member = found
        return self._built_in(target).get(member)

    def _built_in(self, rel: str) -> dict[str, str]:
        if rel not in self._instances:
            text = self.text(rel)
            self._instances[rel] = (
                bridge_extractors.client_instances(text) if text else {}
            )
        return self._instances[rel]


def _client_call_bindings(
    parsed_files: list[ParsedFile], base: Path, modules: xref.ModuleIndex
) -> list[ParsedBinding]:
    """Endpoint consumers for the parsed files' calls through generated
    OpenAPI clients, keyed on the operation (``bridge_extractors.operation_key``).

    A ``receiver.method()`` call counts when ``receiver`` is a client instance
    (``bridge_extractors.client_instances``) made in the same file, or imported
    by name through a relative import from the file that makes it, which is
    how mit-learn's hooks reach the instances its ``clients.ts`` builds. The
    instance's file is read from disk, whether this run parsed it or not. A
    call whose receiver resolves to no client package gives no row, so a plain
    ``foo.bar()`` costs nothing.

    The confidence is the file's endpoint-consumer score plus 0.3: a call
    through a generated client names its operation exactly. The load-test and
    same-origin-helper penalties still apply, as ``adjust_confidence``'s
    self-provided penalty does later, which keeps a repo's calls to its own
    client under the edge cutoff.
    """
    clients = _ClientInstances(base, modules)
    out: list[ParsedBinding] = []
    for parsed in parsed_files:
        calls = clients.calls(parsed)
        if not calls:
            continue
        score = bridge_extractors._compute_file_confidence(
            parsed.path, clients.text(parsed.path) or ""
        )
        confidence = min(1.0, score + 0.3)
        for line, receiver, method, package in calls:
            consumer = bridge_extractors.operation_consumer(
                package,
                f"{receiver}.{method}",
                method,
                parsed.path,
                line=line,
                language=parsed.language,
                confidence=confidence,
            )
            consumer.symbol_id = _symbol_at_line(parsed, line)
            out.append(consumer)
    return out


def _cross_file_records(
    client: OmnigraphClient,
    parsed_files: list[ParsedFile],
    *,
    base: Path,
    slug: str,
    existing: dict[str, _StoredFile],
    dropped: set[str],
    relink: Path | None,
    stats: IndexStats,
) -> tuple[list[dict], list[bridge_module.ExternalUse], list[ParsedFile]]:
    """Calls/References edges from these files into other files of the repo,
    the uses these files make of another repo's names, and the stored files
    re-linked to them, as parsed again.

    Resolved through each file's imports (:mod:`witan_code.xref`) against
    every file the store holds once this run lands: the ones parsed here, plus
    the stored ones it does not drop. Both ends of each edge are checked
    against the symbols the load can see, because one edge to a missing node
    fails the whole load (see ``chunking.chunk_records``).

    WHY THE RELINK. On a branch view, re-indexing a file deletes its symbols,
    and with them every edge into them from files this run does not touch, so
    editing a module would silently drop all of its cross-file callers. The
    default view keeps a surviving symbol's edges, but a re-linked package
    entrypoint's re-exports depend on the parsed file's ``__all__``, so its
    edges into the parsed files are re-derived and the rest pruned
    (``_stale_row_steps``). A caller written before
    the module it calls has no edge to keep in the first place. With
    ``relink`` set to the git root, the stored files that mention a parsed
    file's module name as a word are parsed again and their edges into the
    parsed files written back, which covers both. A package entrypoint is
    reachable without its name (``from . import f``, ``from './index'``), so
    for one the names it defines count too (see :func:`_relink_words`). So
    does the name of each dropped TypeScript/JavaScript file, whose importers'
    client calls ``_client_importers`` rebuilds. Their own rows are left as
    stored. One
    that changed on disk since it was indexed is skipped: its stored symbols no
    longer match a fresh parse, and its own reindex links it. A forced
    full-repo run passes ``None``, since it parses every caller anyway.

    A use of another repo's name is a load of a name imported from a shared
    package namespace (``bridge_extractors.consumed_package``) whose module is
    no file of this repo, which is what tells a consumer's
    ``from mitol.common.utils import now_in_utc`` from ol-django's own. Only
    the parsed files' uses are returned, since only their stored uses are
    purged (``bridge.write_bindings``); a re-linked file keeps its own.
    """
    prefix = f"{slug}#"
    batch = {p.path: p for p in parsed_files}
    linking = list(parsed_files)
    if relink is not None:
        words = {
            word
            for p in parsed_files
            if p.language in xref.LANGUAGES
            for word in _relink_words(p)
        } | {
            word
            for fid in dropped
            if fid.startswith(prefix) and Path(fid).suffix in _CLIENT_EXTENSIONS
            for word in _module_path_words(fid.removeprefix(prefix))
        }
        for rel in repo_module.files_mentioning(relink, sorted(words), _XREF_GLOBS):
            file_id = prefix + rel
            if rel in batch or file_id not in existing or file_id in dropped:
                continue
            result = _parse_for_index(base / rel, base, slug, existing, force=True)
            if result is not None and _unchanged(
                existing[file_id], result[0].content_hash, check_version=False
            ):
                linking.append(result[0])

    modules = _module_index(slug, existing, dropped, batch.keys())
    batch_ids = {s.id for p in parsed_files for s in p.symbols}
    stored_ids: dict[str, set[str]] = {}

    def defined(rel: str, symbol_id: str) -> bool:
        if rel in batch:
            return symbol_id in batch_ids
        if rel not in stored_ids:
            rows = client.read(
                "code_read.gq", "symbol_ids_in_file", {"file_id": prefix + rel}
            )
            stored_ids[rel] = {row["slug"] for row in rows}
        return symbol_id in stored_ids[rel]

    records: list[dict] = []
    for parsed in linking:
        if not parsed.import_bindings:
            continue
        by_qualified = {s.qualified_name: s for s in parsed.symbols}
        # Only a module-level def can shadow an import for a bare-name call; a
        # method of the same name is never reached that way.
        top_level = _top_level_names(parsed)
        fallback = _reference_origin(parsed)
        for origin_qn, chain in parsed.call_chains:
            # A bare name defined in the file is the same-file pass's to link.
            if len(chain) == 1 and chain[0] in top_level:
                continue
            resolved = xref.resolve_call(
                chain, parsed.import_bindings, modules, parsed.language, parsed.path
            )
            origin = by_qualified.get(origin_qn) or fallback
            if resolved is None or resolved[0] == parsed.path or origin is None:
                continue
            # A re-linked file's edges into files outside the batch were never
            # deleted. Most word-search candidates stop here, before any read.
            if parsed.path not in batch and resolved[0] not in batch:
                continue
            target_id = f"{prefix}{resolved[0]}::{resolved[1]}"
            # A re-linked file's symbols are the stored ones, which an indexer
            # of another version may have extracted differently.
            if defined(resolved[0], target_id) and defined(parsed.path, origin.id):
                records.append(_edge("Calls", origin.id, target_id))
                records.append(_edge("References", origin.id, target_id))
    records += _reexport_edges(linking, batch, modules, defined, base, slug, existing)
    records = _dedupe(records)
    stats.edges += len(records)

    uses: list[bridge_module.ExternalUse] = []
    for parsed in parsed_files:
        top_level = _top_level_names(parsed)
        for line, chain in parsed.name_uses:
            if chain[0] in top_level:
                continue
            binding = parsed.import_bindings[chain[0]]
            uses.extend(
                bridge_module.ExternalUse(
                    file=parsed.path,
                    line=line,
                    symbol_id=_symbol_at_line(parsed, line),
                    target=target,
                    language=parsed.language,
                )
                for target in xref.external_names(chain, binding, modules)
            )
    relinked = [p for p in linking if p.path not in batch]
    return records, uses, relinked


def _reexport_edges(
    linking: list[ParsedFile],
    batch: dict[str, ParsedFile],
    modules: xref.ModuleIndex,
    defined: Callable[[str, str], bool],
    base: Path,
    slug: str,
    existing: dict[str, _StoredFile],
) -> list[dict]:
    """Imports edges from a Python package's ``__init__`` to the definitions
    it re-exports from its own submodules.

    A re-export is a module-level ``from .sub import name`` or
    ``from pkg.sub import name`` (``as`` the same name, since an edge cannot
    carry another), or a star import of the submodule, which takes the
    submodule's ``exports``. Only a direct submodule of the package counts:
    that is what makes ``pkg.name`` another name for ``pkg.sub.name``, which
    ``code_find_references`` matches uses in other repos by. As at runtime,
    whatever binds a name later wins: another import, a star import of any
    module of the repo (one outside the repo binds names nothing here knows),
    or a definition in the ``__init__`` itself. Same batch rule as the Calls
    edges: an edge between two files this run left alone was never deleted.
    """
    exports: dict[str, frozenset[str]] = {}

    def exports_of(rel: str) -> frozenset[str]:
        """From this run's parse, else from the checkout's copy of the file,
        whose names ``defined`` then holds to the stored symbols."""
        if rel not in exports:
            sub = batch.get(rel)
            if sub is None:
                result = _parse_for_index(base / rel, base, slug, existing, force=True)
                sub = result[0] if result else None
            exports[rel] = sub.exports if sub else frozenset()
        return exports[rel]

    prefix = f"{slug}#"
    edges: list[dict] = []
    for parsed in linking:
        if parsed.language != "python" or Path(parsed.path).stem != "__init__":
            continue
        package = posixpath.dirname(parsed.path)
        # Name on the package -> (submodule file, its name there), or None
        # once something that is not a sibling's definition took the name.
        bound: dict[str, tuple[str, str] | None] = {}
        definitions = [
            (s.start_line, s.name)
            for s in parsed.symbols
            if s.kind != "module" and "." not in s.qualified_name
        ]
        # Stable, so the names of one import statement keep their order.
        steps = sorted(
            [(i.line, i) for i in parsed.module_imports] + definitions,
            key=lambda step: step[0],
        )
        for _, step in steps:
            if isinstance(step, str):
                bound[step] = None
                continue
            target = modules.find("python", step.module, parsed.path)
            sibling = (
                target is not None
                and posixpath.dirname(target) == package
                and Path(target).stem != "__init__"
            )
            if step.member is None:
                if target is not None:
                    bound.update(
                        (name, (target, name) if sibling else None)
                        for name in exports_of(target)
                    )
            elif sibling and step.member == step.local:
                bound[step.local] = (target, step.member)
            else:
                bound[step.local] = None
        for target, name in sorted(filter(None, bound.values())):
            target_id = f"{prefix}{target}::{name}"
            if (parsed.path in batch or target in batch) and defined(target, target_id):
                edges.append(_edge("Imports", parsed.file_id, target_id))
    return edges


# The file types xref resolves imports in, for the relink's word search.
_XREF_GLOBS = tuple(
    f"*{ext}"
    for spec in _LANGUAGES
    if spec.name in xref.LANGUAGES
    for ext in spec.extensions
)


# The languages whose `receiver.method()` calls `_client_call_bindings` reads.
_CLIENT_LANGUAGES = ("typescript", "javascript")
_CLIENT_EXTENSIONS = frozenset(
    ext
    for spec in _LANGUAGES
    if spec.name in _CLIENT_LANGUAGES
    for ext in spec.extensions
)


def _relink_words(parsed: ParsedFile) -> set[str]:
    """Words one of a file's callers has to contain, for the relink's search.

    A module's own name, which a package's ``__init__.py`` or an
    ``index.ts`` takes from its directory. An entrypoint is also reached from
    beside it without that name (``from . import f``, ``from './index'``,
    ``from '.'``), and then the call names what it defines instead. The
    resolver drops the candidates these words over-select.
    """
    words = _module_path_words(parsed.path)
    if Path(parsed.path).stem in ("__init__", "index"):
        words |= _top_level_names(parsed)
    return words


def _module_path_words(rel: str) -> set[str]:
    """The words a module's path gives an importer: its name, or for an
    entrypoint its directory's name (and ``index``, which a TypeScript import
    may spell out). Not ``__init__``, which every class's constructor would
    match. This is all a dropped file has, since its defined names are gone."""
    path = Path(rel)
    if path.stem not in ("__init__", "index"):
        return {path.stem}
    words = {"index"} if path.stem == "index" else set()
    if path.parent.name:
        words.add(path.parent.name)
    return words


def _top_level_names(parsed: ParsedFile) -> set[str]:
    return {
        s.name
        for s in parsed.symbols
        if s.kind != "module" and "." not in s.qualified_name
    }


# ── Parsing ───────────────────────────────────────────────────────


def _parse_file(
    raw: bytes,
    path: Path,
    spec: LanguageSpec,
    slug: str,
    file_id: str,
    rel: str,
    content_hash: str,
) -> ParsedFile | None:
    from tree_sitter import Parser

    language = _ts_language(spec.grammar)
    # The Parser/Query/QueryCursor all come from the standalone `tree_sitter`
    # package bound to this Language. parse() wants bytes; _node_text slices into
    # the same bytes.
    parser = Parser(language)
    tree = parser.parse(raw)
    root = _root(tree)

    parsed = ParsedFile(
        file_id=file_id,
        path=rel,
        language=spec.name,
        content_hash=content_hash,
    )

    # Module-level symbol (the file itself as a module). Its qualified_name uses
    # a sentinel so a top-level def named after the file (e.g. `def foo` in
    # foo.py) doesn't collide with the module on `slug`.
    module_name = Path(rel).stem
    module = ParsedSymbol(
        id=f"{file_id}::<module>",
        name=module_name,
        qualified_name="<module>",
        kind="module",
        start_line=1,
        end_line=_end_line(root),
        signature=None,
        docstring=None,
    )
    parsed.symbols.append(module)

    # Definition nodes (functions/classes/methods/…): walk the tree so we can
    # compute lexical qualified names and Contains nesting.
    def_capture_nodes = _query_captures(language, spec, root)

    _walk_defs(root, raw, spec, file_id, module, parsed, def_capture_nodes)

    # Imports gathered flat. Calls are attributed to their enclosing def inside
    # _walk_defs (which has the qualified-name machinery); inherit.base likewise.
    for cap_name, node in def_capture_nodes:
        if cap_name.startswith("import."):
            parsed.imports.add(_node_text(node, raw))
    if spec.name in xref.LANGUAGES:
        parsed.import_bindings = xref.imports(spec.name, root, raw, rel)
    if spec.name == "python":
        # Filtered before the walk, which costs about a quarter of a parse and
        # finds nothing in a file with no import from the shared namespace.
        absolute = {
            name: binding
            for name, binding in parsed.import_bindings.items()
            if not binding.module.exact
            and bridge_extractors.shared_namespace(binding.module.path.split("/")[0])
        }
        parsed.name_uses = [
            (line, chain)
            for line, chain in xref.name_uses(root, raw, absolute)
            if bridge_extractors.consumed_package(
                xref.dotted_name(chain, absolute[chain[0]])
            )
        ]
        parsed.module_imports = xref.module_imports(root, raw, rel)
        # A star import takes `__all__` when the module declares one, else its
        # public names. Only defs are symbols here, which is all a reader asks
        # about; a public name the module itself imported is never one of them.
        declared = xref.declared_all(root, raw)
        parsed.exports = (
            declared
            if declared is not None
            else frozenset(n for n in _top_level_names(parsed) if not n.startswith("_"))
        )

    # Cross-repo interface bindings (env vars, packages, endpoint consumers).
    # Attribute each to its enclosing symbol by line containment.
    parsed.bindings = bridge_extractors.extract_file_bindings(
        raw.decode("utf-8", "replace"), spec.name, rel
    )
    for binding in parsed.bindings:
        binding.symbol_id = _symbol_at_line(parsed, binding.line)

    return parsed


def _symbol_at_line(parsed: ParsedFile, line: int | None) -> str | None:
    """The smallest non-module symbol whose range contains ``line``.

    Falls back to the module symbol so every binding has a stable owner.
    """
    if line is None:
        return parsed.symbols[0].id if parsed.symbols else None
    best: ParsedSymbol | None = None
    for sym in parsed.symbols:
        if sym.qualified_name == "<module>":
            continue
        if sym.start_line <= line <= sym.end_line and (
            best is None
            or (sym.end_line - sym.start_line) < (best.end_line - best.start_line)
        ):
            best = sym
    if best is not None:
        return best.id
    return parsed.symbols[0].id if parsed.symbols else None


def _walk_defs(
    root,
    raw: bytes,
    spec: LanguageSpec,
    file_id: str,
    module: ParsedSymbol,
    parsed: ParsedFile,
    captures: list[tuple[str, object]],
) -> None:
    # Map each captured definition-name node key → (kind, name_text). HCL's
    # captured name is the block's `string_lit` label node (quotes included,
    # since the label isn't a direct child otherwise reachable — see
    # queries_ts/hcl.scm); strip the quotes there only. No other language
    # captures a string_lit as its name, so this can't affect them.
    name_nodes: dict[tuple, tuple[str, str]] = {}
    for cap_name, node in captures:
        if cap_name.startswith("symbol."):
            kind = spec.kinds.get(cap_name.split(".", 1)[1])
            if kind:
                text = _node_text(node, raw)
                if spec.name == "hcl" and _kind(node) == "string_lit":
                    text = text.strip("\"'")
                name_nodes[_node_key(node)] = (kind, text)

    def enclosing_def(node):
        cur = _parent(node)
        while cur is not None:
            if _kind(cur) in spec.def_node_types:
                return cur
            cur = _parent(cur)
        return None

    def def_name_node(def_node):
        for child in _children(def_node):
            if _node_key(child) in name_nodes:
                return child
        # variable_declarator: name field
        nf = _child_by_field_name(def_node, "name")
        if nf is not None and _node_key(nf) in name_nodes:
            return nf
        return None

    # Build qualified names by ascending the def hierarchy.
    def qualified(def_node) -> tuple[str, str, str] | None:
        nn = def_name_node(def_node)
        if nn is None:
            return None
        kind, name = name_nodes[_node_key(nn)]
        parts = [name]
        parent_def = enclosing_def(def_node)
        while parent_def is not None:
            pnn = def_name_node(parent_def)
            if pnn is not None:
                parts.append(name_nodes[_node_key(pnn)][1])
            parent_def = enclosing_def(parent_def)
        parts.reverse()
        return kind, name, ".".join(parts)

    seen: set[str] = set()
    for cap_name, node in captures:
        if not cap_name.startswith("symbol."):
            continue
        def_node = _parent(node)
        while def_node is not None and _kind(def_node) not in spec.def_node_types:
            def_node = _parent(def_node)
        if def_node is None:
            continue
        q = qualified(def_node)
        if q is None:
            continue
        kind, name, qn = q
        if qn in seen:
            continue
        seen.add(qn)

        sym = ParsedSymbol(
            id=f"{file_id}::{qn}",
            name=name,
            qualified_name=qn,
            kind=kind,
            start_line=_start_line(def_node),
            end_line=_end_line(def_node),
            signature=_signature(def_node, raw),
            docstring=_docstring(def_node, raw, spec),
            decorators=_decorators(def_node, raw, spec),
        )
        parsed.symbols.append(sym)

        parent_def = enclosing_def(def_node)
        parent_q = qualified(parent_def) if parent_def is not None else None
        container_qn = parent_q[2] if parent_q else module.qualified_name
        parsed.contains.append((container_qn, qn))

        # Inherits: base identifiers within this class def.
        if kind == "class":
            bases = _class_bases(def_node, raw, captures)
            if bases:
                parsed.inherits[qn] = bases

    # Attribute each call to the qualified name of its nearest enclosing def
    # (falls back to the module symbol for top-level calls).
    for cap_name, node in captures:
        if not cap_name.startswith("call."):
            continue
        cname = _node_text(node, raw)
        parsed.call_names.add(cname)
        def_node = enclosing_def(node)
        origin_qn = module.qualified_name
        if def_node is not None:
            q = qualified(def_node)
            if q is not None:
                origin_qn = q[2]
        parsed.calls.append((origin_qn, cname))
        if spec.name in xref.LANGUAGES:
            chain = xref.callee_chain(node, raw)
            if chain is not None:
                parsed.call_chains.append((origin_qn, chain))
                if len(chain) == 2 and spec.name in ("typescript", "javascript"):
                    parsed.member_calls.append(
                        (_start_line(node), (chain[0], chain[1]))
                    )


def _class_bases(def_node, raw: bytes, captures) -> list[str]:
    bases: list[str] = []
    for cap_name, node in captures:
        if cap_name != "inherit.base":
            continue
        target_key = _node_key(def_node)
        cur = _parent(node)
        while cur is not None:
            if _node_key(cur) == target_key:
                bases.append(_node_text(node, raw))
                break
            cur = _parent(cur)
    return bases


# ── tree-sitter helpers ───────────────────────────────────────────


def _query_captures(language, spec: LanguageSpec, root) -> list[tuple[str, object]]:
    from tree_sitter import Query

    if spec.scm is not None:
        scm = (_QUERIES_TS_DIR / spec.scm).read_text()
        bootstrapped = False
    else:
        scm = _tags_query_text(spec)
        bootstrapped = True

    try:
        query = Query(language, scm)
    except Exception:  # noqa: BLE001 — fall back to Language.query
        query = language.query(scm)

    # The capture API moved across py-tree-sitter versions: 0.23+ exposes
    # QueryCursor whose captures() returns {name: [nodes]}; older versions had
    # Query.captures() returning [(node, name)] tuples. Support both.
    try:
        from tree_sitter import QueryCursor

        raw = QueryCursor(query).captures(root)
    except ImportError:
        raw = query.captures(root)

    out: list[tuple[str, object]] = []
    if isinstance(raw, dict):
        for cap_name, nodes in raw.items():
            out.extend((cap_name, node) for node in nodes)
    else:
        for node, cap_name in raw:
            out.append((cap_name, node))
    return _translate_tags_captures(out) if bootstrapped else out


def _tags_query_text(spec: LanguageSpec) -> str:
    """Query text for a language with no hand-written queries_ts/*.scm.

    Bootstrapped from the grammar wheel's own bundled ``tags.scm`` — the
    standard tree-sitter "code navigation" query convention (captures
    ``@definition.<kind>`` / ``@name`` / ``@reference.call``), shipped as
    package data and exposed as ``TAGS_QUERY`` by most tree-sitter-org
    grammars (see docs/LANGUAGE_SUPPORT.md). Not every grammar ships one —
    notably config/declarative grammars (sql, hcl, yaml, dockerfile) don't,
    so those still need a hand-written queries_ts/*.scm like python.scm.
    """
    module_name, _ = _GRAMMAR_MODULES[spec.grammar]
    module = importlib.import_module(module_name)
    tags_query = getattr(module, "TAGS_QUERY", None)
    if tags_query is None:
        raise ValueError(
            f"{spec.name}: no queries_ts/{spec.name}.scm and grammar module "
            f"{module_name!r} bundles no TAGS_QUERY — write a hand-written "
            f"query file instead of leaving LanguageSpec.scm=None"
        )
    return tags_query


def _translate_tags_captures(
    captures: list[tuple[str, object]],
) -> list[tuple[str, object]]:
    """Adapt the standard tags.scm convention onto witan's own captures.

    tags.scm wraps a name: ``(function_definition name: (identifier) @name)
    @definition.function`` — the kind lives on the outer definition/reference
    node, while ``@name`` sits on the identifier itself. witan's own
    hand-written queries instead put the kind directly on the identifier
    (``@symbol.function`` / ``@call.name``), which is what ``_walk_defs``
    expects. Reattach each ``@name`` node to its smallest enclosing
    ``@definition.*``/``@reference.call`` wrapper to bridge the two.

    A ``@name`` node with no enclosing wrapper (e.g. tags.scm's bare
    top-level `@name` on imports/package clauses/var decls) is dropped —
    those aren't modeled as witan Symbols today.
    """
    name_nodes = [node for cap, node in captures if cap == "name"]
    wrappers: list[tuple[str, object]] = []
    for cap, node in captures:
        if cap.startswith("definition."):
            wrappers.append((f"symbol.{cap.split('.', 1)[1]}", node))
        elif cap == "reference.call":
            wrappers.append(("call.name", node))

    out: list[tuple[str, object]] = []
    for name_node in name_nodes:
        best: tuple[str, int] | None = None
        for cap_name, wrapper in wrappers:
            if not _contains(wrapper, name_node):
                continue
            size = _end_byte(wrapper) - _start_byte(wrapper)
            if best is None or size < best[1]:
                best = (cap_name, size)
        if best is not None:
            out.append((best[0], name_node))
    return out


def _contains(container, node) -> bool:
    return _start_byte(container) <= _start_byte(node) and _end_byte(node) <= _end_byte(
        container
    )


def _a(obj, name, *args):
    """Resolve attribute-or-zero/one-arg-method, version-robustly.

    In tree-sitter 0.25 (Rust/pyo3) Node members (`kind`, `byte_range`,
    `start_byte`, `child`, `parent`, …) are zero/one-arg methods; in the
    classic C binding they were plain attributes. Call when callable.
    """
    val = getattr(obj, name)
    return val(*args) if callable(val) else val


def _root(tree):
    return _a(tree, "root_node")


def _kind(node) -> str:
    # tree_sitter 0.25 Node exposes `.type`; the pack binding exposes `.kind`.
    # Both attrs may exist but one returns None — prefer whichever is set.
    return _a(node, "type") or _a(node, "kind")


def _parent(node):
    return _a(node, "parent")


def _prev_sibling(node):
    return _a(node, "prev_sibling")


def _start_byte(node) -> int:
    return _a(node, "start_byte")


def _end_byte(node) -> int:
    return _a(node, "end_byte")


def _child_by_field_name(node, field: str):
    return _a(node, "child_by_field_name", field)


def _children(node) -> list:
    children = getattr(node, "children", None)
    if children is not None and not callable(children):
        return list(children)
    count = _a(node, "child_count")
    return [_a(node, "child", i) for i in range(count)]


def _node_key(node):
    """Hashable identity for a node (no `.id` in 0.25): use byte range."""
    return (_start_byte(node), _end_byte(node))


def _point(node, which: str):
    # tree_sitter 0.25 Node: `.start_point`/`.end_point` (Point attrs).
    # pack binding: `.start_position`/`.end_position` (callable).
    p = getattr(node, f"{which}_point", None)
    if p is None:
        p = _a(node, f"{which}_position")
    return p


def _start_line(node) -> int:
    return _point(node, "start").row + 1


def _end_line(node) -> int:
    return _point(node, "end").row + 1


def _node_text(node, raw: bytes) -> str:
    return raw[_start_byte(node) : _end_byte(node)].decode("utf-8", "replace")


def _signature(def_node, raw: bytes) -> str | None:
    """The definition header — name + full (multi-line) params + return type.

    Everything from the def start up to its body, whitespace-collapsed, with the
    trailing block opener (``:`` / ``{``) dropped. Falls back to the first line
    when there's no body field (e.g. arrow consts, yaml keys).
    """
    body = _child_by_field_name(def_node, "body")
    if body is not None:
        header = raw[_start_byte(def_node) : _start_byte(body)].decode(
            "utf-8", "replace"
        )
    else:
        lines = _node_text(def_node, raw).splitlines()
        header = lines[0] if lines else ""
    sig = " ".join(header.split()).rstrip()
    if sig.endswith(("{", ":")):
        sig = sig[:-1].rstrip()
    return sig[:300] or None


def _docstring(def_node, raw: bytes, spec: LanguageSpec) -> str | None:
    if spec.name == "python":
        body = _child_by_field_name(def_node, "body")
        if body is None:
            return None
        for child in _children(body):
            if _kind(child) == "expression_statement":
                grandchildren = _children(child)
                inner = grandchildren[0] if grandchildren else None
                if inner is not None and _kind(inner) == "string":
                    doc = _node_text(inner, raw).strip().strip("'\"")
                    return doc[:500] or None
            break
        return None
    if spec.name in ("typescript", "javascript"):
        return _jsdoc(def_node, raw)
    return None


def _jsdoc(def_node, raw: bytes) -> str | None:
    """The ``/** … */`` block immediately preceding a TS/JS def.

    Walks preceding siblings (skipping decorators) of the def and, when the def
    is wrapped (e.g. ``export_statement``), of its parent.
    """
    candidates = [def_node]
    parent = _parent(def_node)
    if parent is not None and _kind(parent) in ("export_statement",):
        candidates.append(parent)
    for node in candidates:
        prev = _prev_sibling(node)
        while prev is not None and _kind(prev) == "decorator":
            prev = _prev_sibling(prev)
        if prev is not None and _kind(prev) == "comment":
            text = _node_text(prev, raw).strip()
            if text.startswith("/**"):
                inner = text.removeprefix("/**").removesuffix("*/")
                lines = [ln.strip().lstrip("*").strip() for ln in inner.splitlines()]
                cleaned = " ".join(ln for ln in lines if ln)
                return cleaned[:500] or None
    return None


def _decorators(def_node, raw: bytes, spec: LanguageSpec) -> list[str] | None:
    """Decorator strings on a def (``@app.route(...)``, ``@Input()``, …)."""
    out: list[str] = []
    if spec.name == "python":
        parent = _parent(def_node)
        if parent is not None and _kind(parent) == "decorated_definition":
            out = [
                _node_text(c, raw).strip()
                for c in _children(parent)
                if _kind(c) == "decorator"
            ]
    elif spec.name in ("typescript", "javascript"):
        # class decorators are own children; method decorators are prev siblings
        own = [
            _node_text(c, raw).strip()
            for c in _children(def_node)
            if _kind(c) == "decorator"
        ]
        preceding: list[str] = []
        prev = _prev_sibling(def_node)
        while prev is not None and _kind(prev) == "decorator":
            preceding.append(_node_text(prev, raw).strip())
            prev = _prev_sibling(prev)
        out = list(reversed(preceding)) + own
    out = [d[:200] for d in out if d]
    return out or None
