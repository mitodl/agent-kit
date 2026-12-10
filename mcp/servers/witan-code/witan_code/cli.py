"""The ``witan-code`` CLI (code graph + cross-repo bridge).

Exposed standalone as ``witan-code`` and mounted as ``witan code`` (see
pyproject ``[project.scripts]``).

Read commands (``symbols``, ``deps``, ``stitch``, ``repos``, ``branches``)
dispatch through :func:`_srv`, which is the ``witan_code.server`` module
in-process by default and a ``RemoteServerProxy`` when a deployed endpoint is
configured (ADR 0005, path a) — so the same command reads the local stores or a
deployment's without any call site knowing which. Write and maintenance
commands (``index``, ``reindex``, ``optimize``, ``cleanup``, ``checkpoint``,
the hooks) need the checkout and the store files on disk, so they stay local
unconditionally.
"""

import asyncio
import inspect
import os
import shlex
import shutil
import sys
from datetime import UTC
from pathlib import Path
from typing import Annotated, Literal

import cyclopts

from witan_core.cli import (
    AGENT_NAMES,
    AgentName,
    make_app,
    report_install,
    resolve_author,
)
from witan_core.elicit import with_console_ctx

from . import indexer
from .output import (
    OutputFormat,
    dump_payload,
    dump_structured,
    get_output_format,
    set_output_format,
)

app = make_app(
    name="witan-code",
    help_text="witan-code — tree-sitter code graph + cross-repo bridge.",
    version_dist="witan-code",
)

BindingKind = Literal["env_var", "endpoint", "package", "service"]

_server = None


def _srv():
    """Return the tool provider the read commands dispatch through.

    In-process ``witan_code.server`` by default; a network-dispatching
    ``RemoteServerProxy`` when ``WITAN_REMOTE_URL`` (or a matched target's
    ``remote_url``) is set. The proxy mirrors the server module's tool surface,
    so every call site is identical either way.

    Under ``witan code …`` the target comes from witan's launcher, which mounts
    this App without this package's launcher and forwards what it bound into
    :mod:`witan_code.selected_target`. ``witan code index`` writing a code graph
    to whichever deployment the checkout happened to match, while the flag said
    otherwise, is the failure this reaches back to prevent.
    """
    global _server
    if _server is None:
        from . import config as cfg_module
        from .selected_target import selected_target

        # A misconfigured remote (e.g. WITAN_REMOTE_URL without
        # WITAN_OIDC_ISSUER) raises ValueError here; surface it as a clean CLI
        # error rather than letting a traceback escape every read command.
        try:
            remote = cfg_module.load_remote_config(selected_target())
        except ValueError as exc:
            print(exc, file=sys.stderr)
            raise SystemExit(1) from None
        if remote is not None:
            _server = remote_proxy(remote)
        else:
            from . import server as server_module

            _server = server_module
    return _server


def remote_proxy(remote):
    """The network-dispatching proxy for one resolved ``RemoteConfig``.

    Separate from :func:`_srv` because the language server opens one per
    deployment its workspace folders route to (``witan_code.lsp_plugin``).
    """
    from .remote.oidc import default_token_provider, default_token_refresher
    from .remote.proxy import RemoteServerProxy

    return RemoteServerProxy(
        remote,
        default_token_provider(remote),
        default_token_refresher(remote),
    )


def _fn(tool):
    """Unwrap a FastMCP-decorated tool to a directly-callable function.

    Tools that gained MCP elicitation are ``async def`` (they take a
    ``ctx: Context`` FastMCP injects). The CLI calls them directly, not through
    an MCP client, so wrap a coroutine tool to run to completion via
    ``asyncio.run``, handing it a terminal-backed ``ctx`` so its elicitations
    reach the person running the command — see ``witan.cli._common._fn`` for
    why passing none made those prompts unreachable by construction, and
    ``witan_core.elicit.ConsoleContext`` for why this stays additive under
    automation (no tty, no prompt). The remote proxy's attributes are already
    plain callables, so this is a no-op against it.
    """
    fn = getattr(tool, "fn", tool)
    if inspect.iscoroutinefunction(fn):

        def runner(*args, **kwargs):
            return asyncio.run(fn(*args, **with_console_ctx(fn, kwargs)))

        return runner
    return fn


def _is_remote() -> bool:
    """Whether reads are currently dispatching to a deployment."""
    from . import server as server_module

    return _srv() is not server_module


def _local_server():
    """The in-process server module, reading the selected ``--target``'s stores.

    For commands that ask about this machine's code-graph config rather than
    dispatching through :func:`_srv` (``doctor``, ``why``).
    """
    from . import config as cfg_module
    from . import server as server_module
    from .selected_target import selected_target

    try:
        server_module.use_config(cfg_module.load(selected_target()))
    except ValueError as exc:
        print_error(exc, stderr=True)
        raise SystemExit(1) from None
    return server_module


def print_error(message: object, *, stderr: bool = False) -> None:
    """Print ``message`` in red, as plain text, soft-wrapped.

    ``markup=False`` because a target block is written ``[qa]`` and an
    omnigraph error quotes the query it choked on, both of which Rich would
    read as style tags and delete. Soft-wrapped because Rich otherwise
    hard-wraps at the console width, which is 80 when no standard stream is a
    terminal and ``COLUMNS`` is unset (an agent's shell, a CI job): a path
    longer than that is folded with a literal newline inside it, so the path
    copied out of the error is not the path on disk.
    """
    from rich.console import Console

    Console(stderr=stderr).print(
        str(message), style="red", markup=False, soft_wrap=True
    )


def _render_table(
    *,
    title: str,
    columns: list[str],
    rows: list[dict[str, object]],
    empty: str,
    no_wrap: set[str] | None = None,
) -> None:
    """Render ``rows`` as a rich table, or dump them per ``--output-format``.

    ``empty`` is the Rich markup ``txt`` mode prints instead of a table when
    there are no rows. It is a parameter rather than each caller's early
    return because an early return runs before the format is consulted, so
    ``--output-format json`` printed a prose sentence on an empty result.

    ``title`` and the cell values are plain text, escaped here for Rich in
    ``txt`` mode only, so structured output carries them as written.
    """
    rows = [{k: ("" if v is None else v) for k, v in r.items()} for r in rows]

    fmt = get_output_format()
    if fmt != "txt":
        dump_structured(rows, title, fmt)
        return

    from rich.console import Console
    from rich.markup import escape
    from rich.table import Table

    if not rows:
        Console().print(empty)
        return

    table = Table(title=escape(title), header_style="bold")
    no_wrap = no_wrap or set()
    for col in columns:
        if col in no_wrap:
            table.add_column(col, no_wrap=True)
        else:
            table.add_column(col, overflow="fold", no_wrap=False)
    for row in rows:
        table.add_row(*(escape(str(row.get(col, ""))) for col in columns))
    Console().print(table)


@app.command
def index(path: Path = Path("."), *, repo: str | None = None) -> None:
    """Incrementally index PATH (file or directory). Unchanged files are skipped.

    Parameters
    ----------
    repo:
        Canonical repo URI to key the code graph on. Required only when PATH
        has no git remote to detect one from, where indexing is refused rather
        than filed under a bare directory name.
    """
    _print_summary("index", path, _index(path, force=False, repo=repo))


@app.command
def reindex(
    path: Path = Path("."),
    *,
    rebuild: bool = False,
    yes: bool = False,
    repo: str | None = None,
) -> None:
    """Force re-index PATH, ignoring content hashes.

    Parameters
    ----------
    repo:
        Canonical repo URI to key the code graph on — see ``index``.
    rebuild:
        Delete this repo's code graph, and the shared bridge graph if it is
        also unreadable, before indexing — the recovery for a store the
        installed omnigraph cannot open (`witan-code doctor`), or a local one
        it opens but cannot search or branch (a full-text index built before
        omnigraph 0.18, or a branch 0.17 created). A code graph is
        derived from the checkout, so this rebuilds it from source and needs no
        pre-upgrade binary; the deleted store is not backed up, because a copy
        nothing installed can read is just disk. Dropping the bridge costs
        every OTHER repo's cross-repo bindings until each is reindexed too.
    yes:
        Skip the confirmation prompt for ``--rebuild``.
    """
    # ★ RESOLVE THE KEY BEFORE ANY DESTRUCTIVE WORK, and hand it to the rebuild.
    # Two things go wrong when the rebuild resolves its own: it used the
    # directory-name fallback, so `--rebuild --repo <uri>` on a remoteless
    # checkout checked and deleted the legacy bare-name graph rather than the
    # one it was told to use; and the refusal lived only inside `_index`, which
    # runs afterwards, so `--rebuild --yes` there could drop the shared bridge
    # graph and only then decline to index. A run that is going to be refused
    # must delete nothing.
    slug = _repo_key(path, repo)
    if rebuild:
        _rebuild_stores(path, yes=yes, slug=slug)
    _print_summary("reindex", path, _index(path, force=True, repo=repo))


def _repo_key(path: Path, repo: str | None) -> str:
    """``indexer.resolve_repo_key``, reporting a refusal as a CLI error."""
    from . import repo as repo_module

    try:
        return indexer.resolve_repo_key(path.resolve(), repo)
    except repo_module.RepoNotDetected as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc


def _needs_rebuild(store_module, ref, cfg, *, bridge: bool) -> bool:
    """Whether ``reindex --rebuild`` should delete ``ref`` before indexing."""
    from witan_core.store_indexes import check_store_indexes

    if not store_module.store_health(ref, cfg, bridge=bridge).ok:
        return True
    if ref.is_remote:
        return False
    return not check_store_indexes(store_module._binary(), ref.uri).ok


def _rebuild_stores(path: Path, *, yes: bool, slug: str) -> None:
    """Delete the unreadable stores this reindex would otherwise write into.

    A local store counts as unreadable too when the installed omnigraph opens
    it but reports a full-text index it cannot search or a branch it cannot
    open (:func:`witan_core.store_indexes.check_store_indexes`), because
    reindexing is what rebuilds a code graph for a new omnigraph.

    Only the unreadable ones. ``--rebuild`` on a healthy store would throw away
    a working index and re-derive an identical one, and the bridge in
    particular carries every other repo's bindings — deleting it because THIS
    repo needed rebuilding would take 50 other repos' cross-repo resolution
    with it for no reason.
    """
    from rich.console import Console

    from . import config as cfg_module
    from . import repo as repo_module
    from . import store as store_module

    console = Console()
    cfg = cfg_module.load()
    # A rebuild deletes the WHOLE store, so the index that follows has to cover
    # the whole repo. `reindex --rebuild src/` would empty the store and then
    # refill only `src/`, leaving the rest of the repo silently unindexed — a
    # worse state than the unreadable store it started from, and one nothing
    # afterwards reports. Refuse rather than quietly widening the path the
    # caller asked for.
    #
    # Asked of git rather than by walking up to a `.git` directory: in a linked
    # worktree `.git` is a FILE, so the walk finds nothing and the guard would
    # silently not apply in exactly the checkout layout this repo works in.
    #
    # From the PARENT when `path` is a file, because `index`/`reindex` accept
    # one — and `git -C <file>` exits 128 ("Not a directory"), which this reads
    # as "no repo" and skips the guard entirely. That left
    # `reindex some_file.py --rebuild` deleting the whole store and refilling it
    # with one file: the exact outcome the guard exists to prevent, reachable by
    # the one argument shape most likely to be typed by accident.
    root = repo_module.git_toplevel(path if path.is_dir() else path.parent)
    if root is not None and path.resolve() != root.resolve():
        print_error(
            f"--rebuild deletes the whole store, so it has to reindex the "
            f"whole repo — but {path} is not the repo root. Re-run it as "
            f"`witan-code reindex {root} --rebuild`."
        )
        raise SystemExit(1)
    # `slug` comes from the caller (`reindex`), resolved with the same strict
    # rules the index itself uses — NOT re-detected here. Detecting again would
    # take the directory-name fallback and delete a different graph than the one
    # about to be written, which is the whole hazard `--rebuild` carries.
    ref = store_module.store_for_repo(slug, cfg)
    candidates = []
    if ref.exists(cfg) and _needs_rebuild(store_module, ref, cfg, bridge=False):
        candidates.append(("this repo's code graph", ref))
    bridge = store_module.bridge_store(cfg)
    if bridge.exists(cfg) and _needs_rebuild(store_module, bridge, cfg, bridge=True):
        candidates.append(("the shared cross-repo bridge graph", bridge))

    if not candidates:
        console.print(
            "[dim]Nothing to rebuild — every store this repo writes reads fine.[/dim]"
        )
        return

    for what, ref in candidates:
        console.print(f"[yellow]Will DELETE {what}: {ref}[/yellow]", soft_wrap=True)
    if any(ref == bridge for _, ref in candidates):
        console.print(
            "[yellow]The bridge holds every indexed repo's cross-repo bindings. "
            "Deleting it empties them all; each repo restores its own on its "
            "next index.[/yellow]",
            soft_wrap=True,
        )
    if not yes:
        try:
            answer = input("Continue? [y/N] ").strip().lower()
        except EOFError:
            print_error("Aborted (non-interactive; pass --yes to skip the prompt).")
            raise SystemExit(1) from None
        if answer not in ("y", "yes"):
            console.print("Aborted.")
            raise SystemExit(1)

    for what, ref in candidates:
        freed = store_module.discard_store(ref)
        console.print(f"[green]Deleted[/green] {what} ({_human_size(freed)} freed).")


@app.command
def doctor() -> None:
    """Check that every code graph — per-repo and the shared bridge — can be read.

    Exits non-zero when any store is unreadable, so it is usable as a check.
    """
    from rich.console import Console

    # Deliberately NOT through `_srv()`. This asks about the stores THIS
    # machine's `code_*` tools read, and the rebuild it recommends is a local
    # maintenance action on local files — the same side of the split as
    # `index`/`optimize`/`cleanup`. Dispatching to a deployment would report a
    # cluster's health and then advise a rebuild of stores that are fine.
    server_module = _local_server()

    # stderr under a structured format: stdout holds the table's document.
    console = Console(stderr=get_output_format() != "txt")
    report = _fn(server_module.code_store_health)()
    rows = [
        {
            # The short form, not the address: a local store path is
            # `<code_dir>/<sanitized repo>.omni` and a cluster graph's address
            # ends in the endpoint, so in both cases the shared part is
            # identical on every row — printed in full it wraps each store onto
            # three lines and buries the status column this table exists for.
            # Computed by StoreRef.label rather than here, because the three
            # address forms are that type's business and taking a basename of
            # the MCP one silently collapsed all 14 rows to `mcp)`.
            "store": s["label"],
            "kind": s["kind"],
            "status": "ok"
            if s["ok"]
            else ("stale schema" if s["stale_schema"] else "unreadable"),
            "files": "-" if s["files"] is None else str(s["files"]),
        }
        for s in report["stores"]
    ]
    _render_table(
        title="Code graph health",
        columns=["store", "kind", "status", "files"],
        rows=rows,
        empty="[dim]No code graphs.[/dim]",
        no_wrap={"kind", "status", "files"},
    )
    if report["ok"]:
        console.print("[green]Every code graph reads.[/green]")
        return

    broken = [s for s in report["stores"] if not s["ok"]]
    # One error body, not one per store: they are the same failure repeated,
    # and printing 53 identical omnigraph errors is what made this invisible.
    print_error(
        f"\n{len(broken)} of {len(report['stores'])} stores cannot be read.",
        stderr=get_output_format() != "txt",
    )
    # Drop the remediation paragraph the client appends to a stale-schema error
    # (`_friendly_storage_error` joins message and hint with a blank line): it
    # tells the reader to run `witan-code doctor`, which is what they are
    # reading the output of. The rebuild advice below replaces it.
    body = broken[0]["error"].strip().rsplit("\n\n", 1)[0]
    # markup=False, not just escaped: an omnigraph error is arbitrary text and
    # a bracketed fragment in it must render as itself, not vanish into Rich's
    # markup parser.
    console.print(body, markup=False, soft_wrap=True)
    if report["stale_schema"]:
        console.print(
            "\nRebuild each affected repo with `witan-code reindex --rebuild` "
            "from its checkout. The bridge graph is rebuilt alongside the "
            "first one and refills as the rest are reindexed."
        )
    raise SystemExit(1)


def _exclusion_detail(rule: indexer.Exclusion, matched: str) -> str:
    """What ``rule`` means for the file, and how to get it indexed if it can be."""
    if rule is indexer.Exclusion.UNSUPPORTED_LANGUAGE:
        suffix = Path(matched).suffix or "a file with no extension"
        return (
            f"The indexer has no grammar for {suffix}. It parses "
            f"{', '.join(sorted(indexer._EXT_TO_SPEC))}."
        )
    if rule is indexer.Exclusion.EXCLUDED_PATH:
        return (
            f"{matched}/ is a directory name the indexer always skips "
            f"({', '.join(sorted(indexer._SKIP_DIRS))})."
        )
    if rule is indexer.Exclusion.NESTED_CHECKOUT:
        return (
            f"{matched}/ has its own .git, so its files belong to that "
            "checkout's graph. Index it from there: "
            f"`witan code index {shlex.quote(matched)}`."
        )
    if rule is indexer.Exclusion.SYMLINKED_DIRECTORY:
        return (
            f"{matched}/ is a symlink, and the indexer does not follow a "
            "symlinked directory, so files outside the repository are not "
            "indexed as its own. Index the directory it points to from its own "
            "checkout."
        )
    return (
        f"git ignores it (`git check-ignore -v {shlex.quote(matched)}` names the "
        "pattern). A tracked file is indexed whatever the patterns say, so "
        "`git add -f` it or drop the pattern."
    )


@app.command
def why(path: Path, *, repo: str | None = None) -> None:
    """Say whether a file is in the code graph and, if not, which rule left it out.

    An empty `code_*` result reads the same for an unused symbol and for a file
    the indexer never wrote. This replays the indexer's own file filter on
    PATH (unsupported language, skipped directory, nested checkout, symlinked
    directory, gitignored) and looks the file up in the view the `code_*` tools read from its
    checkout.

    Parameters
    ----------
    path:
        The file to explain, as part of the checkout this runs from when it is
        inside it, else as part of its own.
    repo:
        Canonical repo URI, when the checkout has no remote to detect it from.
    """
    from rich.console import Console
    from rich.markup import escape

    from . import config as cfg_module
    from . import repo as repo_module
    from . import store as store_module
    from .selected_target import selected_target

    server_module = _local_server()
    # The `code_*` read commands dispatch to a deployment whenever a remote
    # URL is configured, but the code-graph stores come from `code_transport`
    # and `code_server`. With only the first set, this would explain a local
    # graph the reads never look at.
    try:
        remote = cfg_module.load_remote_config(selected_target())
    except ValueError as exc:
        print_error(exc, stderr=True)
        raise SystemExit(1) from None
    if remote is not None and not server_module.cfg.is_cluster:
        print_error(
            f"The code_* reads go to the deployment at {remote.url} (remote_url "
            "or WITAN_REMOTE_URL), but the code-graph config points at the local "
            f"stores in {server_module.cfg.code_dir}, so `witan code why` would "
            "explain a graph those reads do not use. Set code_transport = "
            '"mcp" on the target (or WITAN_CODE_TRANSPORT=mcp) to read the '
            "deployment's code graphs, or unset remote_url to read local ones.",
            stderr=True,
        )
        raise SystemExit(1)

    # Not resolved: the walk names a file by its path in the checkout, so a
    # symlinked directory on the way is a rule to report, and a symlink to a
    # file is collected under its own name.
    target = Path(os.path.abspath(path))
    if not target.is_file():
        print_error(
            f"{path} is not a file. `witan code why` explains one file.", stderr=True
        )
        raise SystemExit(1)
    # The checkout run from, when PATH is under it: a file in a nested
    # checkout is the case the nested-checkout rule exists for, and asked from
    # its own root it is simply that checkout's file.
    root = repo_module.root(Path.cwd())
    if root is None or not target.is_relative_to(root.resolve()):
        # Outside that checkout, or named through a symlink to it: git
        # answers with the physical path, so compare against that.
        target = target.parent.resolve() / target.name
        root = repo_module.root(target.parent)
    if root is None:
        print_error(
            f"{path} is not inside a git checkout, so there is no full index of "
            "it to explain.",
            stderr=True,
        )
        raise SystemExit(1)
    root = root.resolve()
    try:
        slug = indexer.resolve_repo_key(root, repo)
    except repo_module.RepoNotDetected as exc:
        print_error(exc, stderr=True)
        raise SystemExit(1) from exc

    rel = target.relative_to(root).as_posix()
    excluded = indexer.why_excluded(target, root)
    try:
        # Looked up under the id the indexer writes, which resolves symlinks.
        found = server_module.indexed_file(
            slug, indexer._relative_path(target, root), root
        )
    except store_module.ClusterUnreachable as exc:
        print_error(exc, stderr=True)
        raise SystemExit(1) from exc
    row = found["file"]
    rule, matched = (
        (excluded[0], excluded[1].relative_to(root).as_posix())
        if excluded
        else (None, None)
    )

    # The commands in the advice run from the cwd, which may be below `root`.
    # relpath raises on Windows across drives; the absolute path still works.
    def here(p: Path) -> str:
        try:
            return Path(os.path.relpath(p)).as_posix()
        except ValueError:
            return str(p)

    # A checkout with no remote indexes only with the same `--repo`.
    def index_command(p: Path) -> str:
        command = f"witan code index {shlex.quote(here(p))}"
        return f"{command} --repo {shlex.quote(repo)}" if repo else command

    if rule is not None:
        explained = _exclusion_detail(rule, here(excluded[1]))
        if row is None:
            state = f"not indexed: {rule}"
            detail = explained
        else:
            state = f"in the graph, but excluded: {rule}"
            # Not "indexing the file": below a real nested repository that
            # indexes into the nested repository's graph, not this one.
            detail = (
                f"{explained} Its rows were written before the rule applied to "
                f"it; a full index of the repo drops them: `{index_command(root)}`."
            )
    elif found["store"] is None:
        state = f"not indexed: {slug} has no code graph"
        detail = f"Index the repo with `{index_command(root)}`."
    elif row is not None:
        state = f"indexed ({row.get('language')}, at {row.get('indexed_at')})"
        detail = ""
    else:
        state = "not indexed yet"
        detail = (
            "No indexer rule excludes it, so the next index writes it: "
            f"`{index_command(target)}`."
        )

    record = {
        "path": rel,
        "repo": slug,
        "store": found["store"] or "",
        "view": found["view"] or ("main" if found["store"] else ""),
        "indexed": row is not None,
        "rule": str(rule or ""),
        "matched": matched or "",
        "state": state,
        "detail": detail,
    }
    fmt = get_output_format()
    if fmt != "txt":
        dump_structured([record], f"why {rel}", fmt)
        return
    console = Console(soft_wrap=True)
    where = (
        f" (store {record['store']}, view {record['view']})" if found["store"] else ""
    )
    console.print(f"{escape(rel)}: {escape(state)}{escape(where)}")
    if detail:
        console.print(escape(detail))


def _index(path: Path, *, force: bool, repo: str | None = None) -> indexer.IndexStats:
    """``index_path``, but a failure still prints what the run got through.

    The parse phase's counts are the same numbers a success prints, and they are
    what says whether a write failure is a big-repo problem or not — so losing
    them to the traceback is losing the diagnosis. Printed here rather than
    swallowed: the exception still propagates, so the exit code and the
    traceback are unchanged.
    """
    from . import repo as repo_module

    try:
        return indexer.index_path(path, force=force, repo_override=repo)
    except repo_module.RepoNotDetected as exc:
        # A refusal, not a crash: the message says what to pass, and a
        # traceback on top of it would only bury that.
        print(str(exc), file=sys.stderr)
        raise SystemExit(1) from exc
    except indexer.IndexFailed as exc:
        _print_summary("partial", path, exc.stats)
        print(f"failed in {exc.phase}: {exc}", file=sys.stderr)
        raise


@app.command
def deps(
    kind: BindingKind | None = None,
    repo: str | None = None,
    html: Path | None = None,
    open_browser: bool = False,
    min_precision: Literal["precise", "heuristic", "fuzzy"] = "heuristic",
) -> None:
    """Visualize cross-repo dependencies from the shared bridge store.

    Prints a Rich summary of "repo A depends on repo B" links (A consumes a
    contract B provides). Pass --html PATH to also emit an interactive graph.

    Parameters
    ----------
    kind:
        Filter to one contract kind (env_var/package/service/endpoint).
    repo:
        Keep only links touching a repo whose slug contains this substring.
    html:
        Write a self-contained interactive HTML graph to this path.
    open_browser:
        Open the generated HTML in the default browser.
    min_precision:
        Minimum edge precision tier (docs/EDGE_PRECISION_TIERS.md). Default
        `heuristic` preserves prior behavior (every consumer/provider link
        this command has always shown). `precise` keeps only edges also
        covered by a Stage-2 canonical-symbol join — see `witan code stitch`.
    """
    from . import visualize

    payload = _fn(_srv().code_repo_dependencies)(
        kind=kind, repo=repo, min_precision=min_precision
    )
    graph = visualize.from_payload(payload)
    visualize.render_rich(graph)

    if html is not None:
        out = visualize.render_html(graph, html)
        print(f"\nwrote {out}")
        if open_browser:
            import webbrowser

            webbrowser.open(out.resolve().as_uri())


@app.command
def symbols(
    repo: str | None = None,
    role: Literal["exported", "external"] | None = None,
    scheme: str | None = None,
) -> None:
    """Print a repo's symbol table from the bridge store (docs/SYMBOL_TABLE.md).

    One row per (role, symbol): `exported` rows are the repo's public contract
    surface; `external` rows are unresolved references Stage 2 joins against
    other repos' exports.

    Parameters
    ----------
    repo:
        Canonical repo URI. Defaults to the repo detected from the CWD.
    role:
        Filter to exported or external rows.
    scheme:
        Filter to one symbol scheme (http/env/pkg/svc).
    """
    from rich.markup import escape

    repo = _current_repo(repo)
    rows = _fn(_srv().code_repo_symbols)(repo=repo, role=role, scheme=scheme)
    table_rows: list[dict[str, object]] = []
    for r in rows:
        conf = r.get("confidence")
        where = (
            f"{r.get('file') or ''}:{r.get('line')}"
            if r.get("line")
            else (r.get("file") or "")
        )
        table_rows.append(
            {
                "role": r.get("role", ""),
                "symbol": r.get("symbol", ""),
                "kind": r.get("kind", ""),
                "refs": r.get("n_refs", ""),
                "conf": round(float(conf), 2) if isinstance(conf, (int, float)) else "",
                "where": where,
            }
        )
    _render_table(
        title=f"Symbol table — {repo}",
        columns=["role", "symbol", "kind", "refs", "conf", "where"],
        rows=table_rows,
        empty=f"[dim]No symbol table rows for {escape(repo)}.[/dim]",
    )


def _current_repo(repo: str | None) -> str:
    """``repo`` if given, else the checkout's canonical URI; exit if neither."""
    from . import repo as repo_module
    from . import store as store_module

    # Resolved here, not server-side: a deployment has no checkout to detect
    # from. A remote dispatch reads deployed graphs, none keyed by a directory
    # name, even when this machine's own code store is local (a target with
    # only `remote_url`).
    repo = repo or (
        repo_module.detect(dirname_fallback=False)
        if _is_remote()
        else store_module.detect_repo()
    )
    if not repo:
        print("No repo detected — pass --repo <canonical URI>.", file=sys.stderr)
        raise SystemExit(1)
    return repo


def _work_tool():
    """witan (council)'s tool lookup, or ``None`` when witan is not installed.

    witan-code does not depend on witan; under ``witan code …`` both are
    installed and witan's launcher has already bound its target, so this
    dispatches to the same deployment as ``witan tasks``.
    """
    try:
        from witan.cli._common import _fn as work_fn
        from witan.cli._common import _srv as work_srv
    except ImportError:
        return None
    srv = work_srv()
    if hasattr(srv, "prime_tool_schema"):  # a deployment, not the local module
        srv.prime_tool_schema()
    return lambda name: work_fn(getattr(srv, name))


@app.command(name="diff-impact")
def diff_impact(
    base: str = "origin/main",
    head: str = "HEAD",
    *,
    repo: str | None = None,
    limit: int = 25,
    max_items: int = 10,
) -> None:
    """What a branch's diff touches: changed symbols, callers, consumers, work.

    Maps the diff between ``head`` and its merge base with ``base`` to the
    symbols it changes, by parsing both sides of each changed file with the
    indexer's parser. For each changed symbol it lists callers (two levels,
    from the default branch's index), the test files among those callers
    (plus, for a method, a TS/JS class or type, or a language without import
    resolution, test files naming it), bindings in other repos that share
    its env vars, endpoints and packages, and the witan tasks and memories
    that cite it, plus the tasks claimed on the head branch. Changed test
    files are listed by file, not looked up. Every list carries its total, and the notes say what the
    answer cannot see (an unindexed repo, symbols missing from the index,
    callers the indexer cannot resolve or that exist only on this branch).
    Tasks and memories need witan (council) installed alongside.

    Parameters
    ----------
    base:
        The ref the branch merges into.
    head:
        The ref under review.
    repo:
        Canonical repo URI. Defaults to the repo detected from the CWD.
    limit:
        Most changed symbols to look up; the rest are counted, not listed.
    max_items:
        Most callers, tests, consumers, tasks or memories listed per symbol.
    """
    import subprocess

    from . import diff_impact as diff_module

    repo = _current_repo(repo)
    cwd = Path.cwd()
    try:
        merge_base, files = diff_module.git_diff_files(base, head, cwd)
        symbols, unparsed = diff_module.changed_symbols(
            files,
            repo=repo,
            read_blob=diff_module.git_blob_reader(cwd, merge_base, head),
        )
    except subprocess.CalledProcessError as exc:
        # `git show` runs in bytes mode (blobs are not text); the rest in text.
        err = exc.stderr.decode() if isinstance(exc.stderr, bytes) else exc.stderr
        print_error(f"git {' '.join(exc.cmd[1:])} failed: {err.strip()}", stderr=True)
        raise SystemExit(1) from None
    remote = _is_remote()
    if remote:
        # Lookups fan out across threads; list the deployment's tools once
        # first rather than once per thread.
        _srv().prime_tool_schema()
    report = diff_module.build_report(
        symbols,
        unparsed,
        renamed=[f"{f.old_path} -> {f.new_path}" for f in files if f.renamed],
        repo=repo,
        branch=diff_module.branch_name(head, cwd),
        code=lambda name: _fn(getattr(_srv(), name)),
        work=_work_tool(),
        test_mentions=diff_module.git_test_mentions(cwd, head),
        # In-process reads follow the checkout's branch view once it is
        # indexed, where a symbol this branch removed is gone, so they are
        # pinned to the base's view. A deployment has no checkout to follow
        # and already reads its default view; sending nothing there also keeps
        # this working against one older than the `branch` parameters.
        view=None if remote else diff_module.base_branch(base, cwd),
        limit=limit,
        max_items=max_items,
    )
    report["base"], report["head"], report["merge_base"] = base, head, merge_base
    fmt = get_output_format()
    if fmt != "txt":
        dump_payload(report, fmt)
        return
    header = (
        f"diff-impact {base}...{head} (merge base {merge_base[:12]}, "
        f"{len(files)} files changed)"
    )
    print(diff_module.render_text(report, header=header), end="")


@app.command
def stitch(repo: str | None = None, *, unresolved: bool = False) -> None:
    """Print Stage-2 precise cross-repo edges from the bridge store (docs/SYMBOL_TABLE.md).

    Joins every repo's unresolved external symbols against other repos'
    exported symbols by canonical symbol string — distinct from the coarser
    `witan code deps` heuristic (kind, key_norm) grouping.

    Parameters
    ----------
    repo:
        Keep only edges/gaps touching this repo. Omit to see the whole store.
    unresolved:
        Print external references with no precise match instead of edges —
        gaps in indexing coverage (a provider isn't indexed yet, or none
        exists in this SOA).
    """
    if unresolved:
        unresolved_rows = _fn(_srv().code_unresolved_symbols)(repo=repo)
        table_rows: list[dict[str, object]] = [
            {
                "repo": r["repo"] or "",
                "symbol": r["symbol"] or "",
                "kind": r["kind"] or "",
                "refs": r.get("n_refs"),
            }
            for r in sorted(
                unresolved_rows, key=lambda r: (r["repo"] or "", r["symbol"] or "")
            )
        ]
        _render_table(
            title="Unresolved external symbols",
            columns=["repo", "symbol", "kind", "refs"],
            rows=table_rows,
            empty="[dim]No unresolved external symbols.[/dim]",
        )
        return

    edges = _fn(_srv().code_precise_edges)(repo=repo)
    table_rows = [
        {
            "consumer": e["consumer_repo"] or "",
            "provider": e["provider_repo"] or "",
            "kind": e["kind"] or "",
            "matches": e["match_count"],
            "preferred": "yes" if e["preferred"] else "",
            "ambiguous": "yes" if e["ambiguous_version"] else "",
        }
        for e in sorted(
            edges,
            key=lambda e: (
                e["consumer_repo"] or "",
                e["provider_repo"] or "",
                e["kind"] or "",
            ),
        )
    ]
    _render_table(
        title="Precise cross-repo edges (Stage 2)",
        columns=["consumer", "provider", "kind", "matches", "preferred", "ambiguous"],
        rows=table_rows,
        empty="[dim]No precise cross-repo edges.[/dim]",
    )


@app.command(name="inject-context")
def inject_context_cmd(
    *, client: Literal["claude", "codex", "pi", "pi-builtin"] | None = None
) -> None:
    """Print a short code-graph status block for the UserPromptSubmit hook.

    Registered as the bare ``UserPromptSubmit`` hook command; always exits 0
    and prints nothing when there's no store or in-flight index for the
    current repo.

    Parameters
    ----------
    client
        Which agent the block's tool-discovery instructions are written for:
        ``claude`` (``ToolSearch``), ``codex`` (``tool_search``),
        ``pi-builtin`` (a ``codemode`` script, for Pi's built-in MCP), or
        ``pi`` (pi-mcp-adapter's ``mcp`` proxy). The Pi extension passes
        ``--client pi`` when the adapter's ``mcp`` tool is registered and
        ``--client pi-builtin`` otherwise. Omitted, as in the hook Claude
        Code and Codex share, it is read off the hook's stdin payload:
        ``codex`` for a Codex payload, ``claude`` for anything else. Nothing
        is inferred from the environment.
    """
    import sys

    from . import context as context_module

    try:
        if client is None:
            client = context_module.client_from_payload(_hook_stdin())
        text = context_module.inject_context(client=client)
    except Exception:  # noqa: BLE001 — must never fail the hook
        return
    if text:
        sys.stdout.write(text)  # inject_context() already ends with "\n"


def _hook_stdin() -> str:
    """The hook's stdin payload, or "" when there isn't one to read.

    Empty for a terminal (the command run by hand) and for a stdin that
    cannot be read, so the block falls back to Claude's rather than going
    blank. Claude Code and Codex write the payload and close the pipe, so the
    read can't block.
    """
    stdin = sys.stdin
    if stdin is None:
        return ""
    try:
        return "" if stdin.isatty() else stdin.read()
    except (OSError, ValueError):
        return ""


@app.command
def serve() -> None:
    """Run the code-graph MCP server standalone (code_* tools only).

    When witan-code is mounted into the umbrella ``witan serve`` instead, that
    command has already configured observability; the call here is idempotent so
    the standalone path gets it too without double-configuring the combined one.
    """
    from witan_core.observability import configure_observability

    configure_observability()

    from .server import mcp

    mcp.run()


@app.command
def lsp() -> None:
    """Run the witan language server on stdio, for an editor to start.

    The same server as ``witan lsp``: it loads every installed witan
    language-server plugin, so with only witan-code installed it serves the
    code features alone. Each workspace folder routes to its own target, and
    ``WITAN_TARGET`` routes every folder. Needs the ``lsp`` extra:
    ``uv tool install 'witan-code[lsp]'``.
    """
    from witan_core.lsp import run_language_server

    from .selected_target import selected_target

    run_language_server(selected_target(), package="witan-code")


def _resolve_store(store: str | None, *, bridge: bool = False):
    """Resolve a store to compact — explicit, the shared bridge, or the current
    repo's — printing and returning ``None`` if there is nothing to compact.
    Expands ``~`` in an explicit path so ``--store ~/…`` isn't treated as
    missing.

    A cluster graph is refused rather than resolved: ``optimize``/``cleanup``
    are direct-storage commands (they reject ``--server``) and compacting the
    shared store is the cluster's own job, run against the S3 root by a
    maintenance CronJob, not by whichever client happened to finish a session.

    An explicit ``--store`` is only run through ``Path`` when it is NOT a URL:
    ``Path("https://host").expanduser()`` collapses the ``//`` to ``/``, which
    left ``https:/host`` failing the http(s) test and being refused as a
    missing local directory — the one input the cluster refusal above exists
    to catch.
    """
    from . import config as cfg_module
    from . import repo as repo_module
    from . import store as store_module

    cfg = cfg_module.load()
    if store is not None:
        raw = (
            store
            if store.startswith(("http://", "https://"))
            else str(Path(store).expanduser())
        )
        ref = store_module.StoreRef(raw)
    elif bridge:
        ref = store_module.bridge_store(cfg)
    else:
        slug = repo_module.detect()
        if slug is None:
            print("No repo detected — pass --store PATH or --bridge.")
            return None
        ref = store_module.store_for_repo(slug, cfg)
    if ref.is_remote:
        print(
            f"{ref} is a shared cluster graph — compaction runs server-side "
            "against the storage root, not from a client. From omnigraph 0.12 "
            "it is also refused while the server holds the cluster's `serve` "
            "lock, so the data tier's maintenance job runs it in a stop "
            "window. Nothing to do here."
        )
        return None
    if not ref.exists():
        print(f"No store at {ref} — nothing to do.")
        return None
    return ref


def _maintenance_client(ref):
    from . import config as cfg_module

    return ref.client(cfg_module.load())


@app.command
def optimize(
    *,
    store: str | None = None,
    bridge: bool = False,
    cleanup_older_than: str | None = None,
) -> None:
    """Compact a code-graph store's Lance fragments, optionally then cleaning up.

    Collapses the many tiny fragments that accrue from every index/reindex so
    opening the store stays cheap. Safe to run repeatedly; takes the store's
    write lock.

    Non-destructive on its own. ``--cleanup-older-than`` adds a destructive
    ``cleanup`` with no ``--yes`` prompt, because the Stop hook is what passes
    it. The cleanup only runs if the optimize succeeded, and the hook has
    already stamped both throttles, so a failing optimize also defers the
    cleanup to the next cleanup window.

    Parameters
    ----------
    store
        Store path to optimize (default: the current repo's store).
    bridge
        Optimize the shared cross-repo bridge store instead.
    cleanup_older_than
        Then run ``cleanup`` removing versions older than this
        Go-style duration (e.g. 30d). Destructive; the Stop hook passes it on a
        slower cadence than optimize itself.
    """
    ref = _resolve_store(store, bridge=bridge)
    if ref is None:
        return
    print(f"Optimizing {ref} …")
    client = _maintenance_client(ref)
    client.optimize()
    if cleanup_older_than is None:
        print("Optimized. (run `witan-code cleanup` to reclaim disk)")
        return
    print(f"Cleaning up versions older than {cleanup_older_than} …")
    client.cleanup(older_than=cleanup_older_than)
    print("Optimized and cleaned up.")


@app.command
def cleanup(
    *,
    store: str | None = None,
    bridge: bool = False,
    keep: int | None = None,
    older_than: str | None = None,
    yes: bool = False,
) -> None:
    """Remove old Lance versions from a code-graph store (**destructive**).

    ``optimize`` compacts fragments but leaves old versions behind; this GCs
    the ones no retained graph commit pins. A commit is retained when either
    bound keeps it. From omnigraph 0.11 it is also the only thing that
    reclaims the storage of deleted branches (``branches --prune``,
    ``reap-views --apply``). Irreversible, so it requires ``--yes``.

    With neither bound given it keeps the last 2 days, the same policy the
    Stop hook and the deployed maintenance job use.

    Parameters
    ----------
    store
        Store path to clean (default: the current repo's store).
    bridge
        Clean the shared cross-repo bridge store instead.
    keep
        Keep the newest N graph commits of every live branch, whatever
        their age. (omnigraph 0.11 counted versions per table instead.)
    older_than
        Keep every graph commit newer than this Go-style duration (e.g. 7d).
    yes
        Confirm the destructive operation (required to actually run).
    """
    from . import maintenance

    ref = _resolve_store(store, bridge=bridge)
    if ref is None:
        return
    if keep is None and older_than is None:
        older_than = maintenance.CLEANUP_OLDER_THAN
    kept = []
    if keep is not None:
        kept.append(
            f"the {keep} newest graph commit(s) of every live branch "
            "(version(s) per table on omnigraph 0.11)"
        )
    if older_than is not None:
        kept.append(f"every graph commit newer than {older_than}")
    policy = " and ".join(kept)
    if not yes:
        print(
            f"cleanup is destructive — would keep {policy} in {ref}.\n"
            "Re-run with --yes to proceed."
        )
        return
    print(f"Cleaning up {ref} (keeping {policy}) …")
    _maintenance_client(ref).cleanup(keep=keep, older_than=older_than)
    print("Cleaned up.")


@app.command(name="reap-views")
def reap_views(
    *,
    store: str | None = None,
    graph: str | None = None,
    max_idle_days: float | None = None,
    apply: bool = False,
) -> None:
    """Delete branch views nobody has written in a long time (**destructive**).

    On a shared cluster graph every developer's every git branch gets a view of
    its own, and nothing ever removes one — this is what bounds that. Views are
    re-derivable caches, so a reaped view costs its owner a reindex, not work.

    Distinct from ``branches --prune``, which asks whether *this checkout* still
    has the git branch and so only makes sense against a store this machine
    alone writes. This asks how long ago a view was last written, which a shared
    graph can answer for every writer. A view with no writes of its own is never
    reaped: it holds nothing, and there is no creation timestamp to age it by.

    Reports by default; ``--apply`` is what deletes. On a shared graph deleting
    requires ``WITAN_CODE_INDEX_ROLE=ci`` — Cedar grants ``branch_delete`` to
    the CI indexer alone, and refusing here makes that a clear local error
    rather than a server denial.

    Parameters
    ----------
    store:
        Graph to sweep — a store path, or an ``http(s)://`` omnigraph-server
        URL. Default: every store this config resolves to (cluster graphs when
        ``code_server`` is set, else the local ones), the shared bridge
        included.
    graph:
        Cluster graph id, when ``--store`` is a server URL that doesn't
        encode one as ``.../graphs/<id>``.
    max_idle_days:
        Reap views idle at least this long (default: 14, or
        ``WITAN_CODE_VIEW_MAX_IDLE_DAYS``). ``0`` disables reaping.
    apply:
        Actually delete. Without it, nothing is written.
    """
    from . import config as cfg_module
    from . import reaper as reaper_module
    from . import store as store_module
    from .graph import OmnigraphClient

    cfg = cfg_module.load()
    if store is None and cfg.code_transport == cfg_module.CODE_TRANSPORT_MCP:
        # Same shape as optimize/cleanup's refusal: reaping reads each view's
        # commit log and deletes branches, neither of which the MCP tier serves
        # — it is the cluster's own scheduled job, run with the CI role.
        print(
            "Code graphs are reached through the deployed witan endpoint "
            f"({cfg.target_name or 'code_transport = mcp'}), which does not "
            "serve view reaping — it runs in-cluster, as the CI indexer. "
            "Nothing to do here."
        )
        return
    try:
        idle = reaper_module.max_idle_days() if max_idle_days is None else max_idle_days
        workers = reaper_module.survey_workers()
    except ValueError as exc:
        print(exc)
        raise SystemExit(1) from None

    if store is not None:
        targets = [(store, OmnigraphClient(store, cfg.queries_dir, graph_id=graph))]
    else:
        refs = [
            *store_module.per_repo_stores(cfg),
            store_module.bridge_store(cfg),
        ]
        targets = [(str(r), r.client(cfg)) for r in refs if r.exists(cfg)]
    if not targets:
        print("No code-graph stores — nothing to reap.")
        return
    if idle <= 0:
        print(
            f"Reaping is disabled ({reaper_module.MAX_IDLE_ENV_VAR}=0) — "
            f"{len(targets)} store(s) left untouched."
        )
        return

    failed_graphs = 0
    for name, client in targets:
        # Before the survey, not after: the report only prints once a graph is
        # done, so a job killed mid-survey otherwise leaves no trace of which
        # graph it was on.
        print(f"{name}: surveying views", flush=True)
        try:
            report = reaper_module.reap(
                client,
                graph=name,
                max_idle=idle,
                apply=apply,
                cfg=cfg,
                workers=workers,
            )
        except PermissionError as exc:
            print(exc)
            raise SystemExit(1) from None
        except RuntimeError as exc:
            # A graph that can't be surveyed (unreadable store, unexpected
            # omnigraph output) must not strand the others — but it must not
            # pass for a clean sweep either, so it shows up in the exit code.
            print(f"{name}: FAILED to survey — {exc}")
            failed_graphs += 1
            continue
        _print_reap_report(report, idle=idle)

    if not apply:
        print("\n(report only — re-run with --apply to delete)")
    if failed_graphs:
        raise SystemExit(1)


def _print_reap_report(report, *, idle: float) -> None:
    torn = sum(age.torn is not None for age in report.stale)
    print(
        f"{report.graph}: {report.scanned} view(s), "
        f"{len(report.stale) - torn} idle ≥{idle:g}d"
        + (f", {torn} left half made" if torn else "")
    )
    deleted, spared = set(report.deleted), set(report.spared)
    for age in report.stale:
        verb = (
            "reaped"
            if age.view in deleted
            else "spared"
            if age.view in spared
            else "stale "
        )
        why = (
            f"left half made, {age.torn}"
            if age.torn is not None
            else f"idle {age.idle_days(report.now):.1f}d"
        )
        print(f"  {verb} {age.view} (owner {age.owner or 'nobody'}, {why})")
    for view, err in report.failed:
        print(f"  FAILED {view}: {err}")


@app.command
def checkpoint() -> None:
    """Opportunistically compact the current repo's store(s) (Stop hook).

    Spawns a throttled, detached ``witan-code optimize`` for the current
    repo's store and the shared bridge store, each at most once per
    ``WITAN_CODE_OPTIMIZE_INTERVAL``, if either exists and is due; every
    ``WITAN_CODE_CLEANUP_INTERVAL`` that run also cleans up. Best-effort
    and non-blocking: always exits 0 and never raises, so a maintenance
    failure can't fail the Stop hook. Registered as the bare ``Stop`` hook
    command; not usually run by hand.

    A no-op against cluster graphs — ``maintenance.due()`` never fires for a
    remote store, since compacting the shared storage root is the cluster's
    job rather than every client's at the end of every session.
    """
    from . import config as cfg_module
    from . import maintenance as maintenance_module
    from . import repo as repo_module
    from . import store as store_module

    cfg = cfg_module.load()
    slug = repo_module.detect()
    refs = [store_module.bridge_store(cfg)]
    if slug is not None:
        refs.insert(0, store_module.store_for_repo(slug, cfg))
    for ref in refs:
        try:
            maintenance_module.spawn_background_optimize(ref.uri)
        except Exception:  # noqa: BLE001, S110 — maintenance must never fail the hook
            pass


@app.command(name="session-init")
def session_init_cmd() -> None:
    """Seed/refresh the whole repo's code graph in the background (SessionStart hook).

    Detached and non-blocking — returns immediately regardless of repo size.
    The refresh goes on the same per-checkout queue as ``reindex-hook``'s
    edits, so one drainer at a time writes the checkout's code graph.
    Registered as the bare ``SessionStart`` hook command; not usually run by
    hand.
    """
    from . import hooks as hooks_module

    try:
        hooks_module.session_init()
    except Exception:  # noqa: BLE001, S110 — must never fail the hook
        pass


@app.command(name="_drain-pending", show=False)
def _drain_pending_cmd(checkout: Path, lock_fd: int | None = None) -> None:
    """Internal — run only by the detached drainer the two hooks spawn.

    ``lock_fd`` is the inherited lock on POSIX. Windows spawns without one and
    the drainer takes the lock itself.
    """
    from . import hooks as hooks_module

    hooks_module.drain_pending(checkout, lock_fd)


@app.command(name="reindex-hook")
def reindex_hook_cmd() -> None:
    """Incrementally reindex the file named in stdin's hook JSON (PostToolUse hook).

    Reads the hook payload from stdin, extracts ``tool_input.file_path`` (or
    ``path``/``filename``) from Claude Code's, or every file a Codex
    ``apply_patch`` names, and queues each: one still on disk is reindexed,
    and one the patch deleted or moved away has its rows purged. One detached
    drainer per checkout applies the
    queue, so parallel agents editing one worktree do not race each other's
    writes to its branch view. Logs from the last drainer are kept in
    ``$TMPDIR/witan-code-<uid>/``. Best-effort: a missing or
    malformed payload is a silent no-op. Registered as the bare
    ``PostToolUse`` (matcher ``Edit|Write``) hook command; not usually run by
    hand.
    """
    import sys

    from . import hooks as hooks_module

    try:
        hooks_module.reindex_hook(sys.stdin.read())
    except Exception:  # noqa: BLE001, S110 — must never fail the hook
        pass


@app.command
def setup(
    *,
    agent: AgentName = "claude",
    author: str | None = None,
    dry_run: bool = False,
    force: bool = False,
) -> None:
    """Install witan-code for one or all supported coding agents.

    Installs the omnigraph binary to ~/.local/bin/, copies the bundled skill
    and Pi extension to the agent's config directories, registers the four
    hooks (bare CLI commands — no wrapper scripts to copy), and merges the
    witan-code MCP server entry into the agent's config file. Independent of
    `witan setup` — running both is fine (each only touches its own entries);
    running just this one is enough for a witan-code-only install.

    Pi reads the witan-code entry written to ``~/.pi/agent/mcp.json`` with
    its built-in MCP support (Pi 0.99 or later), or with the pi-mcp-adapter
    Pi package when that is installed. The install report warns when Pi's
    settings show neither one would load it (the built-in turned off with
    ``-builtin:mcp``, or a Pi older than 0.99, and no adapter declared).

    Re-run after every upgrade to refresh installed files.

    Parameters
    ----------
    agent:
        Target agent — claude | pi | copilot | opencode | codex | all.
    author:
        Name written to graph nodes (default: git config user.name or $USER).
    dry_run:
        Print what would happen without writing anything.
    force:
        Replace a symlink or non-directory occupying a destination path.
    """
    from agent_config_kit import (
        apply,
        apply_all,
        detect_installed_platforms,
        known_platforms,
    )
    from agent_config_kit.installers import ConflictingPathError
    from witan_core import install_omnigraph
    from witan_core.omnigraph_install import default_install_path

    from .setup import code_store_upgrade_notes, witan_code_bundle

    pkg_dir = Path(__file__).parent

    author = resolve_author(author)

    if not shutil.which("witan-code") and not dry_run:
        print(
            "Warning: witan-code not on PATH. Hooks calling "
            "`witan-code inject-context`, and the `witan-code serve` MCP "
            "server registered alongside them, will fail until:\n"
            "  uv tool install git+https://github.com/mitodl/agent-kit"
            "#subdirectory=mcp/servers/witan-code"
        )

    print("omnigraph binary")
    # strict=False, same reasoning as `witan setup`: a refused binary must not
    # cost the user the agent bundles this command also installs. The installer
    # prints the refusal regardless.
    install_omnigraph(dry_run, strict=False)
    # Only reported, as `witan setup` does: a rebuild is a write, and an
    # agent's MCP server may have the store open.
    if not dry_run and default_install_path().exists():
        for note in code_store_upgrade_notes(default_install_path(), "witan-code"):
            print(f"Store needs a rebuild: {note}")

    bundle = witan_code_bundle(pkg_dir, author)

    try:
        if agent == "all":
            for name, result in apply_all(bundle, dry_run=dry_run, force=force).items():
                report_install(name, result, dry_run=dry_run)
            for name in sorted(
                set(known_platforms()) - set(detect_installed_platforms())
            ):
                print(f"\n{AGENT_NAMES.get(name, name)} — not detected, skipping")
        else:
            report_install(
                agent,
                apply(agent, bundle, dry_run=dry_run, force=force),
                dry_run=dry_run,
            )
    except ConflictingPathError as exc:
        print(exc)
        raise SystemExit(2) from exc

    if dry_run:
        print("\n(dry-run — no files written)")
    else:
        print("\nDone. Restart your agent(s) to pick up the new MCP server and hooks.")


def _print_summary(action: str, path: Path, stats: indexer.IndexStats) -> None:
    # ★ WHERE THE SYMBOLS WENT, UNCONDITIONALLY. Memory and code graphs are
    # routed by separate settings, so a target whose memory is deployed can
    # still index onto this laptop — and this command, whose entire output is
    # about where symbols went, used to be silent about which graph it wrote.
    # Printed for local and shared alike: a line that appears only in the bad
    # case is a line nobody has learned to look for.
    if stats.store:
        print(
            f"store: {stats.store}"
            + (f" branch={stats.branch}" if stats.branch else "")
        )
    print(
        f"{action} {path}: "
        f"scanned={stats.scanned} indexed={stats.indexed} "
        f"skipped={stats.skipped} symbols={stats.symbols} "
        f"edges={stats.edges} bindings={stats.bindings} errors={stats.errors}"
        # Only when it happened: a purge is newsworthy (rows were deleted),
        # but printing purged=0 on every routine index is noise.
        + (f" purged={stats.purged}" if stats.purged else "")
        # Same rule, opposite reason: `bindings=0` is unremarkable on a run
        # with nothing to write and alarming on one whose bridge write threw,
        # and the number alone cannot tell you which. Say so in the one line
        # anybody reads.
        + (" bridge=FAILED" if stats.bridge_failed else "")
    )


@app.command
def branches(*, branch: str | None = None, prune: bool = False) -> None:
    """List the in-flight branch views per indexed repo store, and who owns each.

    A non-default git branch is indexed onto its own view, named for its
    writer as well as the branch (docs/BRANCH_INDEXING.md), so two checkouts
    of the same branch do not overwrite each other. Views are re-derivable
    caches, so lifecycle is deletion, not merge.

    Parameters
    ----------
    branch:
        Show only views of this git branch — every writer's, which is how you
        find a teammate's in-flight work. Pass a listed view name to
        ``--branch`` on the read commands to query it.
    prune:
        Delete the CURRENT repo's views whose git branch no longer exists
        locally, plus the ``_detached`` scratch view. Other repos' stores are
        only listed (their git refs aren't visible from here). Local stores
        only, on both counts below: pruning reads this machine's git refs as
        the authority, which is true of a store only this machine writes and
        false of a shared cluster graph.
    """
    from . import repo as repo_module

    # Listing works against a deployment; pruning does not. It compares store
    # branches against this machine's git refs and then deletes — neither of
    # which a deployed replica's stores have any business following.
    if prune and _is_remote():
        print(
            "--prune deletes branches from the LOCAL stores, which a deployed "
            "witan service does not share. Unset WITAN_REMOTE_URL to prune.",
            file=sys.stderr,
        )
        raise SystemExit(1)

    rows = _fn(_srv().code_indexed_branches)(branch=branch)
    fmt = get_output_format()
    if fmt != "txt":
        dump_structured(
            [
                {
                    "repo": row["repo"],
                    "views": ""
                    if row["views"] is None
                    else ",".join(["main", *(v["view"] for v in row["views"])]),
                    "error": "store could not be listed"
                    if row["views"] is None
                    else "",
                }
                for row in rows
            ],
            "Indexed branches",
            fmt,
        )
    # Under a structured format stdout holds the document above; prune's
    # progress lines go to stderr.
    out = sys.stdout if fmt == "txt" else sys.stderr
    if not rows:
        if fmt == "txt":
            print("No indexed repositories.")
        return

    current_slug = repo_module.detect()
    git_branches = repo_module.local_branches() if prune else None

    for row in rows:
        repo_uri, found = row["repo"], row["views"]
        if found is None:
            if fmt == "txt":
                print(f"{repo_uri}: <error: store could not be listed>")
            continue
        names = [v["view"] for v in found]
        if fmt == "txt":
            print(f"{repo_uri}: main" + ("," + ",".join(names) if names else ""))

        if not (prune and repo_uri == current_slug and git_branches is not None):
            continue
        client = _branch_client(repo_uri)
        # A shared cluster graph's branches are not this machine's git refs to
        # follow. "This checkout doesn't have that branch" and "that branch is
        # gone" are indistinguishable from here, so one user pruning would
        # delete another user's in-flight branch view. Distinct from the
        # `_is_remote()` check above: that one is about where the READ tools
        # dispatch, this one about where the STORE lives — either can be remote
        # without the other.
        if client.is_remote:
            print(
                f"{repo_uri}: refusing to prune a shared graph — its branches "
                "belong to every user of it, not to this checkout's git refs.",
                file=out,
            )
            continue
        # Match on the branch component, not the view name: a view carries its
        # writer as well, and `git_branches` only knows about branches.
        for view in found:
            gone = view["branch"] not in git_branches
            if view["branch"] == repo_module.DETACHED_BRANCH or gone:
                client.delete_branch(view["view"])
                print(f"  pruned {view['view']}", file=out)


def _branch_client(repo_uri: str):
    """A client on ``repo_uri``'s store, for branch listing/deletion."""
    from . import config as cfg_module
    from . import store as store_module

    cfg = cfg_module.load()
    return store_module.store_for_repo(repo_uri, cfg).client(cfg)


# ── Indexed repositories ─────────────────────────────────────────────────────


@app.command
def repos() -> None:
    """List the repositories that have a code graph indexed."""
    rows = _fn(_srv().code_indexed_repos)()
    table_rows: list[dict[str, object]] = [
        {
            "repo": r["repo"],
            # "?" meant both "empty-ish" and "this store cannot be opened",
            # which is how 53 dead stores read as a normal listing. `.get`,
            # not `[]`: a deployment older than the field still answers this
            # listing, and it must degrade to the old rendering, not raise.
            "files": ("ERROR" if r.get("unreadable") else "?")
            if r["files"] is None
            else str(r["files"]),
            # Both are null for a cluster graph — they describe a store
            # directory, which a client of a shared graph does not have.
            "size": _human_size(r["bytes"]),
            # The tool returns an epoch, so a remote deployment's stores render
            # in the reader's timezone rather than the server's.
            "last indexed": _human_time(r["last_indexed"]),
        }
        for r in rows
    ]
    _render_table(
        title="Indexed repositories",
        columns=["repo", "files", "size", "last indexed"],
        rows=table_rows,
        empty="[dim]No indexed repositories.[/dim]",
        no_wrap={"files", "size", "last indexed"},
    )
    if any(r.get("unreadable") for r in rows):
        # stderr under a structured format: stdout holds one parseable document.
        print_error(
            "Some stores could not be read — `witan-code doctor` for "
            "why. Their `code_*` tools do not return empty, they fail.",
            stderr=get_output_format() != "txt",
        )


# ── Remote auth (ADR 0005, path a) ───────────────────────────────────────────


def _remote_or_exit():
    from . import config as cfg_module
    from .selected_target import selected_target

    try:
        remote = cfg_module.load_remote_config(selected_target())
    except ValueError as exc:
        print(exc)
        raise SystemExit(1) from None
    if remote is None:
        print(
            "Remote mode is not configured. Set WITAN_REMOTE_URL (and "
            "WITAN_OIDC_ISSUER) to point the CLI at a deployed witan service."
        )
        raise SystemExit(1)
    return remote


@app.command
def login() -> None:
    """Authenticate to the deployed witan service via the OIDC device grant.

    Prints a verification URL and a user code; approve it in a browser, and the
    resulting token is cached (mode 0600) and refreshed automatically for
    subsequent `witan-code …` commands.

    The cache is shared with the `witan` CLI and keyed by (issuer, client id),
    so if you already ran `witan login` against the same deployment you do not
    need this at all — and running it here also logs `witan` in.
    """
    from rich.console import Console

    from .remote import oidc

    console = Console()
    remote = _remote_or_exit()

    def _prompt(device: dict) -> None:
        complete = device.get("verification_uri_complete")
        uri = device.get("verification_uri", "")
        code = device.get("user_code", "")
        console.print("\n[bold]Authenticate witan-code CLI[/bold]")
        if complete:
            console.print(f"  Open: [cyan underline]{complete}[/cyan underline]")
        console.print(
            f"  Or go to [cyan underline]{uri}[/cyan underline] and enter "
            f"code [bold]{code}[/bold]\n  Waiting for approval…"
        )

    try:
        claims = oidc.login(remote, on_prompt=_prompt)
    except oidc.RemoteAuthError as exc:
        print_error(f"Login failed: {exc}")
        raise SystemExit(1) from None
    who = claims.get("preferred_username") or claims.get("sub", "?")
    console.print(f"[green]Logged in[/green] as [bold]{who}[/bold] → {remote.url}")


@app.command
def logout() -> None:
    """Forget the cached token for the configured deployment.

    The cache is shared with the `witan` CLI, so this logs both out.
    """
    from rich.console import Console

    from .remote import oidc

    console = Console()
    remote = _remote_or_exit()
    if oidc.logout(remote):
        console.print(f"[green]Logged out[/green] of {remote.url}")
    else:
        console.print("[yellow]No cached session to clear.[/yellow]")


@app.command
def whoami() -> None:
    """Show the identity the CLI presents to the deployed witan service."""
    from datetime import datetime

    from rich.console import Console

    from .remote import oidc

    console = Console()
    remote = _remote_or_exit()
    try:
        token = oidc.get_valid_token(remote)
    except oidc.NeedsLogin as exc:
        console.print(f"[yellow]{exc}[/yellow]")
        raise SystemExit(1) from None
    claims = oidc.decode_claims(token)
    if remote.target_name:
        console.print(f"[bold]Target[/bold]    {remote.target_name}")
    console.print(f"[bold]Endpoint[/bold]  {remote.url}")
    console.print(f"[bold]User[/bold]      {claims.get('preferred_username', '?')}")
    if claims.get("email"):
        console.print(f"[bold]Email[/bold]     {claims['email']}")
    console.print(f"[bold]sub[/bold]       {claims.get('sub', '')}")
    exp = claims.get("exp")
    if exp:
        when = datetime.fromtimestamp(exp, tz=UTC).isoformat()
        console.print(f"[bold]Expires[/bold]   {when}")


def _human_time(epoch: float | None) -> str:
    import datetime

    if epoch is None:
        return "?"
    return (
        datetime.datetime.fromtimestamp(epoch, tz=datetime.UTC)
        .astimezone()
        .strftime("%Y-%m-%d %H:%M")
    )


def _human_size(n: int | None) -> str:
    if n is None:
        return "?"
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}GB"


@app.meta.default
def _launcher(
    *tokens: Annotated[str, cyclopts.Parameter(show=False, allow_leading_hyphen=True)],
    output_format: Annotated[
        OutputFormat,
        cyclopts.Parameter(name="--output-format", env_var="WITAN_OUTPUT_FORMAT"),
    ] = "txt",
) -> None:
    """witan-code — tree-sitter code graph + cross-repo bridge.

    Parameters
    ----------
    output_format:
        Output format for table commands. Commands: repos, symbols,
        stitch. Values: txt | json | toml | yaml. Env: WITAN_OUTPUT_FORMAT.
    """
    set_output_format(output_format)
    # ★ EVERY command, not just `serve`. Until this was here, `serve` was the
    # only entry point that configured observability — so the CI indexer, which
    # runs `witan code index`, had no Sentry client at all and no amount of
    # log-level correctness at a call site could have reported anything.
    #
    # It also puts structlog on the stdlib pipeline (`stdlib.LoggerFactory`),
    # which is what Sentry's LoggingIntegration hooks; the unconfigured fallback
    # writes straight to stderr and is invisible to it.
    #
    # `instrument=False` because this is a short-lived CLI: the OTel
    # auto-instrumentors are worth their startup cost in a server process and
    # not in `witan code repos`. Everything here no-ops without its env var —
    # no SENTRY_DSN, no client — so a developer pays nothing.
    from witan_core.observability import configure_observability

    configure_observability(instrument=False)
    app(tokens)


def cli() -> None:
    from .remote.oidc import RemoteAuthError
    from .remote.proxy import (
        RemoteCredentialRejected,
        RemoteToolFailed,
        RemoteToolUnavailable,
        RemoteUnreachable,
    )
    from .remote.store import RemotePayloadTooLarge

    try:
        app.meta()
    # Same remote failures the `witan` entrypoint classifies. This CLI had no
    # guard at all, so a deployment that was down, or a token the server
    # rejected, printed a traceback out of `witan-code symbols`.
    # RemotePayloadTooLarge comes from the store session rather than the proxy:
    # this CLI's oversized bodies are index batches, not tool arguments.
    # RemoteToolFailed covers the tool running and refusing — a Cedar denial on
    # a code graph the caller may not read, or a branch the cluster does not
    # have.
    except (
        RemoteAuthError,
        RemoteCredentialRejected,
        RemotePayloadTooLarge,
        RemoteToolFailed,
        RemoteToolUnavailable,
        RemoteUnreachable,
    ) as exc:
        # stderr, because stdout under a structured format holds the document
        # a consumer parses.
        print_error(exc, stderr=True)
        raise SystemExit(1) from None


if __name__ == "__main__":
    cli()
