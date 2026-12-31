"""Shared state and utility functions for the witan CLI package."""

from __future__ import annotations

import asyncio
import inspect
import re
from typing import Literal

from rich.console import Console
from rich.markup import escape
from rich.table import Table

from witan_core.cli import make_app
from witan_core.elicit import with_console_ctx

from .. import live_pr, prompts
from .. import repo as repo_module
from .output import dump_record, get_output_format
from .selected_target import selected_target

# Enum literals mirrored from witan.server — drive CLI argument validation.
MemoryKind = Literal["pattern", "project_fact", "lesson", "agent_context"]
TaskType = Literal["bug", "feature", "task", "chore", "epic"]
TaskStatus = Literal["open", "in_progress", "blocked", "closed"]
TaskPriority = Literal["p0", "p1", "p2", "p3"]
TaskLinkKind = Literal["blocks", "parent", "discovered_from", "addresses"]
TaskOutcomeKind = Literal["ready_for_review", "needs_human", "cannot_proceed"]
WorkflowPhase = Literal["discovery", "spec", "implementation", "delivery"]
ProjectStatusFilter = Literal["active", "completed", "abandoned", "all"]

app = make_app(
    name="witan",
    help_text="witan — agent memory, planning, and collaboration graph.",
    version_dist="witan-council",
)
console = Console()

# ★ STARTUP DIAGNOSTICS MUST NOT GO TO STDOUT.
# Under `witan serve`'s default stdio transport, stdout IS the JSON-RPC
# channel — anything printed there is a non-protocol line in the middle of the
# stream, which can stop the client completing MCP initialization. That makes
# the ordinary `console` above unusable for exactly the messages that matter
# most: the ones explaining why the server is refusing to start.
stderr_console = Console(stderr=True)

_server = None


def mount_witan_code(server) -> None:
    """Mount witan-code's ``code_*`` tools on ``server``, if it is installed.

    ``mount`` carries tools, not instructions, and an agent only ever connects
    to witan, so the code tools' shared text is appended to witan's here.
    ``witan serve`` and ``witan ui`` both mount through this so neither serves
    the code tools without the guidance their descriptions point at.
    """
    from ..instructions import with_code_instructions

    try:
        from witan_code.server import mcp as code_mcp
    except ImportError:
        return
    server.mount(code_mcp)
    server.instructions = with_code_instructions(
        server.instructions, code_mcp.instructions
    )


def _srv():
    """Return the tool provider the CLI dispatches through.

    In-process ``witan.server`` by default; a network-dispatching
    ``RemoteServerProxy`` when ``WITAN_REMOTE_URL`` is set (ADR-0005). The
    proxy mirrors the server module's tool surface, so every call site is
    identical either way.

    The in-process branch goes through ``local_server``, which guards it when a
    deployment is configured but nothing routed this invocation to it — see
    ``witan.cli.local_dispatch``. Falling through to the local store there is
    how a task close reported success against a graph nobody was reading.

    ★ THE DIAGNOSIS RUNS BEFORE ``witan.server`` IS IMPORTED, and the order is
    load-bearing rather than tidy. That import calls ``_ensure_graph`` at module
    scope, which creates a missing local store and re-applies its schema — so
    importing first and refusing afterwards would have already written to the
    graph the refusal exists to protect. ``local_server`` receives the import as
    a callable and only runs it if a read is actually allowed.

    ★ AND IT RESOLVES THE LAUNCHER'S ``--target``, which is the difference
    between the flag working and the flag lying. This is the dispatch path for
    ``witan tasks``, ``witan memory``, ``witan projects`` and every other
    graph-reading command — the ones that never had a ``--target`` of their own
    and are the whole reason it moved to the launcher. Resolving the ambient
    target here instead left ``witan --target ci tasks`` reading production and
    saying nothing, and an unknown name raised no error either, because
    ``_select_target`` was never asked about one.
    """
    global _server
    if _server is None:
        from .. import config as cfg_module

        target = selected_target()
        # A misconfigured remote (e.g. WITAN_REMOTE_URL without WITAN_OIDC_ISSUER)
        # raises ValueError here; surface it as a clean CLI error rather than
        # letting a traceback escape every command that touches the graph.
        try:
            remote = cfg_module.load_remote_config(target=target)
        except ValueError as exc:
            print_error(exc)
            raise SystemExit(1) from None
        if remote is not None:
            _server = remote_proxy(remote)
        else:
            from .local_dispatch import local_server

            _server = local_server(cfg_module.diagnose_local_dispatch(target=target))
    return _server


def remote_proxy(remote):
    """Build the network-dispatching proxy for one resolved ``RemoteConfig``.

    Separate from ``_srv()`` because the destination is not always the ambient
    one: ``witan migrate merge --to <name>`` names a deployment on the command
    line and builds its proxy directly.
    """
    from ..remote.oidc import default_token_provider, default_token_refresher
    from ..remote.proxy import RemoteServerProxy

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
    ``asyncio.run``.

    ★ AND HAND IT A TERMINAL-BACKED ``ctx``. Passing none meant every
    ``elicit.confirm``/``elicit.text`` in the server took its ``ctx is None``
    branch, so for a local CLI user the prompts were unreachable *by
    construction* — ``task_claim``'s steal offer, the supersede confirmation,
    the repo-URI ask, all dead code that read as supported. A remote CLI user
    has always reached them (``RemoteServerProxy`` hands its client
    ``console_elicitation_handler``), so this makes the two dispatch paths
    agree rather than adding a new interaction.

    Still additive for automation: ``ConsoleContext`` declines without
    prompting when stdin is not a tty, which is every hook, pipe and CI run.
    """
    fn = getattr(tool, "fn", tool)
    if inspect.iscoroutinefunction(fn):

        def runner(*args, **kwargs):
            if prompts.prompts_allowed():
                kwargs = with_console_ctx(fn, kwargs)
            return asyncio.run(fn(*args, **kwargs))

        return runner
    return fn


def _repo_arg(repo: str | None, all_repos: bool) -> dict:
    """Map --repo/--all-repos to the server tools' ``repo``/``all_repos`` keywords.

    ``--all-repos`` wins over ``--repo``; ``repo=None`` means detect the current
    repo.
    """
    return {"all_repos": True} if all_repos else {"repo": repo}


def _split_csv(items: list[str] | None) -> list[str] | None:
    if items is None:
        return None
    return [x.strip() for item in items for x in item.split(",") if x.strip()] or None


_PRIORITY_STYLE = {"p0": "bold red", "p1": "red", "p2": "yellow", "p3": "dim"}
_STATUS_STYLE = {
    "open": "green",
    "in_progress": "cyan",
    "blocked": "red",
    "closed": "dim",
    "active": "green",
    "completed": "blue",
    "abandoned": "dim",
}


# A colour or cursor sequence, or a complete OSC (window title, hyperlink). An
# OSC with no terminator is left to `_CONTROL`, which removes only its escape
# character: dropping the rest would hide text from the person reading it.
_ESCAPE_SEQUENCE = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b\n]*(?:\x07|\x1b\\)"
)
# C0 except tab and newline, DEL, C1, and the Unicode bidirectional controls,
# which reorder what is displayed without changing what is stored.
_CONTROL = re.compile(
    r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]"
)


def plain(value: str) -> str:
    """``value`` with nothing in it that can drive a terminal or hide text."""
    return _CONTROL.sub("", _ESCAPE_SEQUENCE.sub("", value))


def esc(value: object) -> str:
    """Escape stored graph content for interpolation into a markup string.

    Rich reads square brackets in ``Console.print`` as style tags, so text
    holding a TOML section (``[targets.production]``), a Python repr, or a
    markdown link renders with that substring silently dropped — a resolution
    that named which target was misconfigured turns into one that names none.
    Nothing indicates anything was removed.

    Every renderer that prints stored content goes through this or
    :func:`render_table`, which applies it per cell. Escape at the boundary
    where graph text meets markup, not at each call site: agent-kit#261 fixed
    two sites that way and every other one stayed broken.

    Control characters go too (:func:`plain`), for the same reason: any
    teammate's agent can write this text, and Rich passes escape sequences on
    to the terminal.
    """
    return escape(plain("" if value is None else str(value)))


def print_error(message: object) -> None:
    """Print ``message`` to stderr in red, escaped and soft-wrapped.

    Always stderr: an error is never the command's output, and under
    ``--output-format json|toml|yaml`` a consumer parsing stdout would get the
    error sentence where it expects a document.

    Error text is the worst place to drop a bracketed substring: witan's own
    refusals name the config section to fix (``[targets.production]``), and an
    omnigraph error quotes the query it choked on. Both are markup to Rich.

    Soft-wrapped because Rich otherwise hard-wraps at the console width, which
    is 80 when no standard stream is a terminal and ``COLUMNS`` is unset (an
    agent's shell, a CI job). A path longer than that is folded with a literal
    newline inside it, so the path a reader copies out of the error is not the
    path on disk.
    """
    stderr_console.print(f"[red]{esc(message)}[/red]", soft_wrap=True)


def print_live_pr(record: dict) -> None:
    """The ``live_pr`` line :func:`witan.live_pr.annotate` added, if any.

    An error is printed too, dimmed: a reader who sees no line cannot tell a
    record with no linked PR from a lookup that failed.
    """
    state = record.get("live_pr")
    if not state:
        return
    line = live_pr.describe(state)
    if line is None:
        console.print(f"  [dim]live state unavailable: {esc(state['error'])}[/dim]")
    else:
        console.print(f"  [green]{esc(line)}[/green]")


def notice_console() -> Console:
    """The console for prose printed alongside a command's table or record.

    ``console`` under ``txt``; ``stderr_console`` under a structured format,
    where stdout has to hold one parseable document and nothing else. A
    notice printed there ahead of the JSON makes the whole output unparseable.
    """
    return console if get_output_format() == "txt" else stderr_console


def print_notice(message: str) -> None:
    """Print ``message`` (Rich markup) on :func:`notice_console`, soft-wrapped.

    Soft-wrapped for the reason :func:`print_error` is: a notice names paths
    and URLs too, and a hard wrap folds them.
    """
    notice_console().print(message, soft_wrap=True)


def _styled(value: str, table: dict) -> str:
    style = table.get(value)
    return f"[{style}]{esc(value)}[/{style}]" if style else esc(value)


def _short_repo(uri: str | None) -> str:
    """Strip scheme+host from a repo URI for compact display."""
    if not uri:
        return ""
    m = re.match(r"https?://[^/]+/(.+)", uri)
    return m.group(1) if m else uri


def _detect_repo_for_display() -> str | None:
    """Detect current repo URI for CLI display/filtering."""
    return repo_module.detect()


def render_table(
    *,
    title: str,
    columns: list[str],
    rows: list[dict[str, object]],
    empty: str,
    no_wrap: set[str] | None = None,
    styles: dict[str, dict[str, str]] | None = None,
    dim_if_present: set[str] | None = None,
    placeholders: dict[str, str] | None = None,
    records: list[dict[str, object]] | None = None,
) -> None:
    """Render ``rows`` as a rich table, or dump ``records`` per ``--output-format``.

    Structured output is the data, ``txt`` is the view. ``rows`` are the
    display projection (repo URIs shortened, lists joined into one cell), so a
    caller whose rows lose anything passes the records it fetched as
    ``records``, and those are what JSON/TOML/YAML get, through
    :func:`~witan.cli.output.dump_record`: ``None`` stays ``null`` in JSON and
    YAML and is omitted in TOML. ``records`` defaults to ``rows`` for a table
    whose cells are already the data. In ``txt`` a ``None`` cell prints as
    ``""`` rather than the literal ``"None"``.
    ``styles``/``dim_if_present``/``placeholders`` are display-only concerns
    applied only in ``txt`` mode.

    ``empty`` is the Rich markup ``txt`` mode prints instead of a table when
    there are no rows. It is a parameter rather than each caller's early
    return because an early return there runs before the format is ever
    consulted, which is how ``--output-format json`` printed a prose sentence
    on an empty list and broke every consumer parsing it.

    ``title`` is plain text, not markup: it is escaped here, in ``txt`` mode
    only, so structured output carries it as written. A caller that escaped it
    itself put the backslashes into every JSON/TOML/YAML title.
    """
    fmt = get_output_format()
    if fmt != "txt":
        dump_record({"title": title, "rows": rows if records is None else records}, fmt)
        return
    if not rows:
        console.print(empty)
        return

    no_wrap = no_wrap or set()
    styles = styles or {}
    dim_if_present = dim_if_present or set()
    placeholders = placeholders or {}

    table = Table(title=esc(title), header_style="bold")
    for col in columns:
        if col in no_wrap:
            table.add_column(col, no_wrap=True)
        else:
            table.add_column(col, overflow="fold", no_wrap=False)

    for r in rows:
        cells = []
        for col in columns:
            value = "" if r.get(col) is None else str(r[col])
            if not value and col in placeholders:
                cells.append(f"[dim]{esc(placeholders[col])}[/dim]")
            elif col in styles:
                cells.append(_styled(value, styles[col]))
            elif value and col in dim_if_present:
                cells.append(f"[dim]{esc(value)}[/dim]")
            else:
                cells.append(esc(value))
        table.add_row(*cells)
    console.print(table)
