"""Task commands: list, show, create, run."""

from __future__ import annotations

from pathlib import Path

import cyclopts
from pydantic import ValidationError
from rich.prompt import Prompt

from witan_core.client_instance import CLIENT_INSTANCE_ENV, new_client_instance

from .. import config as cfg_module
from .. import live_pr
from ..outcome import DETAIL_LABEL, OutcomeKind, TaskOutcome
from ..tui.service import queued_message
from ._common import (
    _PRIORITY_STYLE,
    _STATUS_STYLE,
    TaskLinkKind,
    TaskOutcomeKind,
    TaskPriority,
    TaskStatus,
    TaskType,
    _detect_repo_for_display,
    _fn,
    _repo_arg,
    _short_repo,
    _split_csv,
    _srv,
    _styled,
    app,
    console,
    esc,
    print_error,
    print_live_pr,
    render_table,
)
from .output import dump_record, get_output_format
from .run_helpers import (
    _launch_agent,
    _lease_note,
    _merge_prompts,
    _overlap_lines,
    _pick_items,
    _prompt_memories,
    _run_prompt,
    _run_task_slug,
    agent_environ,
    bare_session_env,
    check_emit_spec_args,
    launch_env,
    launched_client_instance,
)
from .selected_target import selected_target

# task_ready truncates server-side. Anything filtered client-side afterwards (a
# search intersection, --status) needs every ready task, so the cap goes out of
# reach.
# The server's own ceiling on `task_list(limit=...)`; asking for more raises.
_MAX_TASK_LIMIT = 10000

_ALL_READY = 2**31 - 1


def _search_tasks(
    s,
    query: str,
    *,
    repo_arg: dict,
    status: str | None,
    project: str | None,
    assignee: str | None,
    ready: bool,
) -> list[dict]:
    """Search hits in relevance order, narrowed by the listing filters.

    Status, project and assignee are ``task_search``'s own filters. Readiness
    only resolves through ``task_ready``, so it still intersects with that.
    """
    hits = _fn(s.task_search)(
        query=query,
        status=status,
        project_slug=project,
        assignee=assignee,
        **repo_arg,
    )
    if status is None:
        hits = [h for h in hits if h.get("status") != "closed"]
    if not ready:
        return hits
    allowed_slugs = {
        r["slug"]
        for r in _fn(s.task_ready)(
            project_slug=project, assignee=assignee, limit=_ALL_READY, **repo_arg
        )
    }
    return [h for h in hits if h["slug"] in allowed_slugs]


@app.command
def tasks(
    query: str | None = None,
    /,
    *,
    repo: str | None = None,
    status: str | None = None,
    project: str | None = None,
    assignee: str | None = None,
    ready: bool = False,
    all_repos: bool = False,
    limit: int = 50,
) -> None:
    """List tasks for the current repo (or filtered).

    Closed tasks are elided by default — the list is a working view of live work.
    Pass ``--status closed`` to see them (or any other status to filter to it).

    Parameters
    ----------
    query:
        Free-text search over title and description, ranked by relevance.
        A search returns at most 20 hits, counted after ``--status``,
        ``--project`` and ``--assignee`` apply, and before ``--ready`` and the
        default closed-task elision. ``--limit`` can trim those hits but
        cannot raise a search past 20 yet.
    repo:
        Scope to a specific repo URI (default: the current git repo).
    status:
        Filter by open | in_progress | blocked | closed. Omitted: all
        non-closed statuses.
    project:
        Scope to a WorkflowProject (``wp-`` slug).
    assignee:
        Filter by owner.
    ready:
        Show only ready-to-work tasks (open, all blockers closed).
    all_repos:
        Span every repo in the graph.
    limit:
        Max rows. A search (``QUERY``) is trimmed to it but not sent it yet,
        so it stays capped at 20: sending it would break against a server
        that predates ``task_search``'s ``limit``.
    """
    s = _srv()
    repo_arg = _repo_arg(repo, all_repos)
    detected_repo = (
        _detect_repo_for_display() if not all_repos and repo is None else repo
    )

    if query is not None:
        rows = _search_tasks(
            s,
            query,
            repo_arg=repo_arg,
            status=status,
            project=project,
            assignee=assignee,
            ready=ready,
        )
    elif ready:
        rows = _fn(s.task_ready)(
            project_slug=project,
            assignee=assignee,
            limit=limit if status is None else _ALL_READY,
            **repo_arg,
        )
        # task_ready takes no status, and "ready" spans open, blocked (all
        # blockers closed) and lapsed in_progress tasks.
        if status is not None:
            rows = [r for r in rows if r.get("status") == status]
    else:
        # Pass the limit through rather than only slicing below. Without it an
        # unscoped read is capped at 50 IN THE QUERY, so `--all-repos --limit
        # 200` returned 50 and the flag was a lie. Asked for more than the
        # server's ceiling, take the ceiling: the slice below still applies,
        # and `--limit 99999` should bound a listing rather than raise.
        rows = _fn(s.task_list)(
            status=status,
            project_slug=project,
            assignee=assignee,
            limit=min(limit, _MAX_TASK_LIMIT),
            **repo_arg,
        )
        # A bare `witan tasks` is a live-work view: drop closed tasks unless the
        # user explicitly asks for a status (including `--status closed`).
        if status is None:
            rows = [r for r in rows if r.get("status") != "closed"]
    rows = rows[:limit]

    if query is not None:
        empty = f"[dim]No tasks match '{esc(query)}'.[/dim]"
    elif detected_repo and not all_repos:
        empty = (
            f"[dim]No tasks scoped to {_short_repo(detected_repo)}.[/dim] "
            f"Tasks may have been created without repo context. "
            f"Try [bold]--all-repos[/bold] to see all tasks."
        )
    else:
        empty = "[dim]No tasks.[/dim]"

    if all_repos:
        scope = "all repos"
    elif detected_repo:
        scope = _short_repo(detected_repo)
    else:
        scope = "all repos (no git context)"
    base_title = "Ready tasks" if ready else "Tasks"
    if query is not None:
        base_title += f" matching '{query}'"
    rows_data = [
        {
            "priority": r.get("priority", ""),
            "status": r.get("status", ""),
            "type": r.get("type", ""),
            "slug": r["slug"],
            "title": r.get("title", ""),
            "repo": _short_repo(r.get("repo")) or "",
            "assignee": r.get("assignee") or "",
            "blocked_by": ", ".join(r.get("blocked_by") or []),
        }
        for r in rows
    ]
    columns = [
        "priority",
        "status",
        "type",
        "slug",
        "title",
        "repo",
        "assignee",
        "blocked_by",
    ]
    # Search rows don't carry blocked_by, and a blank cell would read as "no
    # blockers". The status column still flags a blocked task.
    if query is not None:
        columns.remove("blocked_by")
    render_table(
        title=f"{base_title} — {scope}",
        columns=columns,
        rows=rows_data,
        empty=empty,
        no_wrap={"priority", "status", "type"},
        styles={"priority": _PRIORITY_STYLE, "status": _STATUS_STYLE},
        placeholders={"repo": "(unscoped)"},
        records=rows,
    )


def _task_show(slug: str) -> None:
    """Show one task's details, its sub-tasks, and blocker status.

    Under ``--output-format json|toml|yaml`` this prints ``task_get``'s record
    as the tool returned it, every field included, and nothing else.
    """
    s = _srv()
    t = _fn(s.task_get)(slug=slug)
    if not t:
        print_error(f"No task {slug!r}.")
        raise SystemExit(1)
    t = live_pr.annotate(t, live_pr.LINKED_FIELDS["task_get"])

    fmt = get_output_format()
    if fmt != "txt":
        dump_record(t, fmt)
        return

    console.print(f"[bold]{t['slug']}[/bold]  {esc(t.get('title'))}")
    console.print(
        f"  type={t.get('type')}  "
        f"priority={_styled(t.get('priority', ''), _PRIORITY_STYLE)}  "
        f"status={_styled(t.get('status', ''), _STATUS_STYLE)}"
    )
    _print_screening(t)
    for label, key in (
        ("repo", "repo"),
        ("parent", "parent_slug"),
        ("assignee", "assignee"),
        ("reference", "external_uri"),
    ):
        if t.get(key):
            console.print(f"  {label}: {t[key]}")
    print_live_pr(t)
    if t.get("project_slug"):
        project = _fn(s.workflow_project_get)(slug=t["project_slug"])
        if project:
            console.print(
                f"  project: {project['slug']} — {esc(project.get('title'))} "
                f"({esc(project.get('phase'))})"
            )
        else:
            console.print(f"  project: {t['project_slug']}")
    if t.get("symbol_refs"):
        console.print(f"  code symbols: {', '.join(t['symbol_refs'])}")
    console.print(f"\n{esc(t.get('description') or '(no description)')}\n")

    for blocker in t.get("blocked_by") or []:
        b = _fn(s.task_get)(slug=blocker)
        st = b.get("status") if b else "missing"
        console.print(f"  blocked by {blocker} [{_styled(st, _STATUS_STYLE)}]")

    children = _fn(s.task_list)(parent=slug)
    for c in children:
        console.print(
            f"  ↳ {c['slug']} [{_styled(c.get('status', ''), _STATUS_STYLE)}] "
            f"{esc(c.get('title'))}"
        )
    if t.get("resolution"):
        console.print(f"\n  resolution: {esc(t['resolution'])}")
    _print_outcome(t)

    comments = t.get("comments") or []
    if comments:
        console.print(f"\n[bold]{len(comments)} comment(s)[/bold]")
        for c in comments:
            console.print(
                f"\n  [cyan]{esc(c.get('author'))}[/cyan] "
                f"[dim]{esc(c.get('created_at'))}[/dim]"
            )
            _print_screening(c)
            console.print(f"  {esc(c.get('body'))}")


def _print_outcome(task: dict) -> None:
    """Print the outcome a worker recorded on ``task``, if there is one."""
    if not task.get("outcome"):
        return
    kind = OutcomeKind(task["outcome"])
    console.print(
        f"\n  [bold]outcome: {kind.value}[/bold] "
        f"[dim](by {esc(task.get('outcome_set_by'))} at "
        f"{esc(task.get('outcome_set_at'))})[/dim]"
    )
    if task.get("outcome_detail"):
        console.print(f"  {DETAIL_LABEL[kind]}: {esc(task['outcome_detail'])}")
    if task.get("outcome_branch"):
        console.print(f"  branch: {esc(task['outcome_branch'])}")
    if task.get("outcome_commits"):
        console.print(f"  commits: {esc(', '.join(task['outcome_commits']))}")
    if task.get("outcome_check"):
        console.print(f"  check output:\n{esc(task['outcome_check'])}")


def _print_screening(record: dict) -> None:
    """Print ``record``'s screening notice, if it has one.

    A clean verdict has none, and a deployment older than screening returns no
    ``screening`` at all."""
    if notice := record.get("screening", {}).get("notice"):
        console.print(f"  [yellow]{esc(notice)}[/yellow]")


task_app = cyclopts.App(
    name="task",
    help="Manage tasks.",
    default_command=_task_show,
)
app.command(task_app)
task_app.command(_task_show, name="show")


def _queued(result: object) -> bool:
    """Report the proxy's "queued in the journal" answer, if that is what this is.

    A deployed witan that cannot be reached answers a task write with a
    ``buffered`` result instead of the tool's own (see ``witan journal``), so
    the usual rendering would misreport it as a failure or crash on a missing
    key.
    """
    message = queued_message(result)
    if message is None:
        return False
    head, _, rest = message.partition(" ")
    console.print(f"[yellow]{esc(head)}[/yellow] {esc(rest)}")
    return True


@task_app.command(name="create")
def task_create_cmd(
    title: str,
    *,
    description: str = "",
    type: TaskType = "task",
    priority: TaskPriority = "p2",
    repo: str | None = None,
    project: str | None = None,
    parent: str | None = None,
    blocked_by: list[str] | None = None,
    discovered_from: list[str] | None = None,
    external_uri: str | None = None,
    symbol_refs: list[str] | None = None,
    tags: list[str] | None = None,
) -> None:
    """Create a task in the work-coordination graph.

    Parameters
    ----------
    title:
        What the work is, readable on its own beside other repos' tasks. No
        prefix from a spec or plan (``A3:``, ``Phase 1:``).
    description:
        Full description of the task.
    type:
        bug | feature | task | chore | epic.
    priority:
        p0 (highest) … p3.
    repo:
        Repo URI (default: auto-detected from git remote).
    project:
        wp- slug of the WorkflowProject this task rolls up to.
    parent:
        tk- slug of the parent task/epic.
    blocked_by:
        tk- slugs that must close before this task is ready.
    discovered_from:
        tk- slugs of tasks during which this work was discovered.
    external_uri:
        Reference URI (e.g. a GitHub issue or PR).
    symbol_refs:
        Code-graph symbol ids (repo#path::Name) this task concerns.
    tags:
        Optional free-form tags.
    """
    s = _srv()
    result = _fn(s.task_create)(
        title=title,
        description=description,
        type=type,
        priority=priority,
        repo=repo,
        project_slug=project,
        parent=parent,
        blocked_by=_split_csv(blocked_by),
        discovered_from=_split_csv(discovered_from),
        external_uri=external_uri,
        symbol_refs=_split_csv(symbol_refs),
        tags=_split_csv(tags),
    )
    if _queued(result):
        return
    console.print(f"[green]Created task:[/green] [bold]{result['slug']}[/bold]")
    console.print(f"  status: {_styled(result['status'], _STATUS_STYLE)}")
    if result.get("repo"):
        console.print(f"  repo: {esc(_short_repo(result['repo']))}")
    for hit in result.get("similar") or []:
        repo_s = (
            f" [dim]{esc(_short_repo(hit['repo']))}[/dim]" if hit.get("repo") else ""
        )
        console.print(
            f"  [yellow]similar:[/yellow] {hit['slug']} "
            f"[{_styled(hit['status'], _STATUS_STYLE)}]{repo_s} {esc(hit['title'])}"
        )


def _run_task_editor(slug: str | None) -> None:
    """Open the compose editor and print how it ended; exit 1 on a failed save."""
    import sys

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print_error(
            "The task editor needs a terminal. For scripts and agents use "
            "`witan task create` / `witan task update`."
        )
        raise SystemExit(1)
    from ..tui.launch import run_editor

    try:
        result = run_editor(slug)
    except ImportError as exc:
        print_error(exc)
        raise SystemExit(1) from None
    if result is None:
        console.print("[dim]Cancelled; nothing saved.[/dim]")
        return
    if not result.ok:
        print_error(result.message)
        raise SystemExit(1)
    if result.kind == "queued":
        console.print(f"[yellow]{esc(result.message)}[/yellow]")
        for warning in result.warnings:
            console.print(f"  [yellow]{esc(warning)}[/yellow]")
        return
    verb = "Updated" if slug else "Created"
    console.print(f"[green]{verb} task:[/green] [bold]{result.slug}[/bold]")
    for warning in result.warnings:
        console.print(f"  [yellow]{esc(warning)}[/yellow]")
    for hit in result.similar:
        repo_s = (
            f" [dim]{esc(_short_repo(hit['repo']))}[/dim]" if hit.get("repo") else ""
        )
        console.print(
            f"  [yellow]similar:[/yellow] {hit['slug']} "
            f"[{_styled(hit['status'], _STATUS_STYLE)}]{repo_s} {esc(hit['title'])}"
        )


@task_app.command(name="new")
def task_new_cmd() -> None:
    """Compose a new task in a terminal editor.

    Metadata fields sit above a large description pane, like a mail client's
    compose window. Ctrl-S saves, F2 edits the description in $EDITOR, Esc
    cancels. Needs a terminal and the ``tui`` extra; scripts and agents should
    use ``task create``.
    """
    _run_task_editor(None)


@task_app.command(name="edit")
def task_edit_cmd(slug: str) -> None:
    """Edit an existing task in the terminal editor.

    Only the fields you change are written. If the task changed since you
    opened it you are asked whether to reload or overwrite. Setting the status
    here behaves as in ``task update``: ``in_progress`` stamps a fresh lease and
    fills a missing assignee with you, and ``closed`` runs the close path, so
    prefer ``task claim``, ``task release`` and ``task close`` for those.

    Parameters
    ----------
    slug:
        The ``tk-`` slug to edit.
    """
    _run_task_editor(slug)


@task_app.command(name="comment")
def task_comment_cmd(slug: str, body: str) -> None:
    """Leave an attributed, append-only comment on a task.

    For saying something *about* a task — typically someone else's in-flight
    one — without rewriting their description or filing a task that is not work.

    Parameters
    ----------
    slug:
        The ``tk-`` slug to comment on.
    body:
        The comment text.
    """
    result = _fn(_srv().task_comment)(slug=slug, body=body)
    if _queued(result):
        return
    if not result.get("commented"):
        print_error(result.get("reason") or "comment not recorded")
        raise SystemExit(1)
    console.print(
        f"[green]Commented on[/green] [bold]{slug}[/bold] "
        f"as {esc(result['author'])} ({result['slug']})"
    )


def _close_override(force: bool) -> dict:
    """``task_close``/``task_update``'s ``force``, sent only when set.

    A deployment older than that parameter rejects it as an unexpected
    argument, and the remote proxy keeps a ``False`` (it drops only ``None``),
    so an unforced close or update would fail there.
    """
    return {"force": True} if force else {}


def _exit_if_close_refused(slug: str, result: dict) -> None:
    """Print ``task_close``'s holder refusal and exit 1, if that is the answer."""
    if result.get("closed") is not False:
        return
    console.print(
        f"[yellow]Not closed[/yellow] ({esc(slug)} is held by "
        f"{esc(result['held_by'])})."
    )
    console.print(f"  {esc(result['remedy'])}")
    raise SystemExit(1)


@task_app.command(name="close")
def task_close_cmd(
    slug: str,
    *,
    resolution: str | None = None,
    assignee: str | None = None,
    force: bool = False,
) -> None:
    """Close a task, recording an optional resolution.

    Closing a blocker unblocks its dependents. A live claim held by someone
    else is refused unless ``--force`` is passed.

    Parameters
    ----------
    slug:
        The ``tk-`` slug to close.
    resolution:
        Short note on what was done.
    assignee:
        Holder identity closing the task (default: the author). A claim taken
        by another of your own sessions still matches, since the check is on
        identity, not session.
    force:
        Close even while another person's claim is live.
    """
    s = _srv()
    result = _fn(s.task_close)(
        slug=slug, resolution=resolution, assignee=assignee, **_close_override(force)
    )
    if _queued(result):
        return
    if not result:
        print_error(f"No task {slug!r}.")
        raise SystemExit(1)
    _exit_if_close_refused(slug, result)
    console.print(f"[green]Closed[/green] [bold]{slug}[/bold]")
    if resolution:
        console.print(f"  resolution: {esc(resolution)}")


@task_app.command(name="claim")
def task_claim_cmd(
    slug: str,
    *,
    assignee: str | None = None,
    force: bool = False,
) -> None:
    """Claim a task for work (status in_progress, with a lease).

    A live claim held by someone else is refused unless ``--force`` is passed
    (CLI has no interactive steal prompt).

    Parameters
    ----------
    slug:
        The ``tk-`` slug to claim.
    assignee:
        Holder identity (default: the author, qualified by this agent
        session so parallel sessions don't share one claim).
    force:
        Steal the task even if another holder's lease is still valid.
    """
    s = _srv()
    result = _fn(s.task_claim)(slug=slug, assignee=assignee, force=force)
    if result is None:
        print_error(f"No task {slug!r}.")
        raise SystemExit(1)
    if result.get("claimed"):
        console.print(
            f"[green]Claimed[/green] [bold]{slug}[/bold] "
            f"(assignee={result.get('assignee')}{_lease_note(result)})"
        )
        for line in _overlap_lines(result.get("overlaps") or []):
            console.print(line, markup=False, emoji=False, highlight=False)
        return
    reason = result.get("held_by") or result.get("reason") or "unavailable"
    console.print(f"[yellow]Not claimed[/yellow] ({esc(reason)}).")
    if result.get("remedy"):
        console.print(f"  {esc(result['remedy'])}")
    raise SystemExit(1)


@task_app.command(name="release")
def task_release_cmd(
    slug: str,
    *,
    assignee: str | None = None,
    status: TaskStatus = "open",
    force: bool = False,
    if_claimed_at: str | None = None,
) -> None:
    """Release a claim, returning the task to ``open`` (or another status).

    Parameters
    ----------
    slug:
        The ``tk-`` slug to release.
    assignee:
        Holder identity releasing the task (default: the author, qualified
        by this agent session — a claim taken by another of your own sessions
        still matches, since the check is on identity, not session).
    status:
        Status to return the task to (default ``open``).
    force:
        Release even if held by a different assignee.
    if_claimed_at:
        Release only the claim taken at this instant (a launch spec's
        ``claim.claimed_at``). A claim renewed since then is left alone, and
        ``--force`` does not lift this.
    """
    s = _srv()
    # Sent only when set: a deployment older than the parameter rejects it.
    fence = {"if_claimed_at": if_claimed_at} if if_claimed_at is not None else {}
    result = _fn(s.task_release)(
        slug=slug, assignee=assignee, status=status, force=force, **fence
    )
    if _queued(result):
        return
    if result is None:
        print_error(f"No task {slug!r}.")
        raise SystemExit(1)
    if result.get("released"):
        console.print(
            f"[green]Released[/green] [bold]{slug}[/bold] → "
            f"{_styled(result.get('status', status), _STATUS_STYLE)}"
        )
        if result.get("cleared_outcome"):
            console.print(f"  cleared outcome: {esc(result['cleared_outcome'])}")
        return
    if result.get("reason") == "claim_changed":
        console.print("[yellow]Not released[/yellow] (claim changed).")
    else:
        console.print(
            f"[yellow]Not released[/yellow] — held by {result.get('held_by')} "
            f"(pass --force)."
        )
    if result.get("remedy"):
        console.print(f"  {result['remedy']}")
    raise SystemExit(1)


@task_app.command(name="outcome")
def task_outcome_cmd(
    slug: str,
    outcome: TaskOutcomeKind,
    *,
    detail: str | None = None,
    branch: str | None = None,
    commits: list[str] | None = None,
    check_output: str | None = None,
    check_file: Path | None = None,
    assignee: str | None = None,
    force: bool = False,
) -> None:
    """Record how an attempt at a claimed task ended, and end the claim.

    The task returns to ``open`` and waits on a person until ``witan task
    release`` requeues it.

    Parameters
    ----------
    slug:
        The ``tk-`` slug the attempt was on.
    outcome:
        ready_for_review | needs_human | cannot_proceed.
    detail:
        The question (needs_human), the reason (cannot_proceed), or a summary
        (ready_for_review).
    branch:
        The pushed branch holding the work (required for ready_for_review).
    commits:
        Commits on the branch for this task (required for ready_for_review).
    check_output:
        Output of the acceptance check (required for ready_for_review).
    check_file:
        Read the acceptance check's output from this file instead.
    assignee:
        Holder identity the claim was taken under (default: the author,
        qualified by this agent session).
    force:
        Record it on a task you do not hold, or over an outcome already
        recorded.
    """
    if check_file is not None:
        if check_output is not None:
            print_error("Pass --check-output or --check-file, not both.")
            raise SystemExit(2)
        try:
            check_output = check_file.read_text()
        except OSError as exc:
            print_error(f"Cannot read --check-file {check_file}: {exc.strerror}")
            raise SystemExit(2) from exc
    # Validated here too, so a missing field reads the same whether the tool
    # runs in-process or on a deployment.
    try:
        TaskOutcome(
            outcome=outcome,
            detail=detail,
            branch=branch,
            commits=_split_csv(commits),
            check_output=check_output,
        )
    except ValidationError as exc:
        print_error("; ".join(e["msg"] for e in exc.errors()))
        raise SystemExit(2) from exc
    result = _fn(_srv().task_record_outcome)(
        slug=slug,
        outcome=outcome,
        detail=detail,
        branch=branch,
        commits=_split_csv(commits),
        check_output=check_output,
        assignee=assignee,
        **_close_override(force),
    )
    if result is None:
        print_error(f"No task {slug!r}.")
        raise SystemExit(1)
    if result.get("recorded"):
        console.print(
            f"[green]Recorded[/green] {esc(result['outcome'])} on [bold]{slug}[/bold] "
            f"(by {esc(result['outcome_set_by'])}); it waits on a person until "
            f"`witan task release {slug}` requeues it."
        )
        return
    reason = result.get("held_by") or result.get("reason") or "refused"
    console.print(f"[yellow]Not recorded[/yellow] ({esc(reason)}).")
    if result.get("remedy"):
        console.print(f"  {esc(result['remedy'])}")
    raise SystemExit(1)


@task_app.command(name="update")
def task_update_cmd(
    slug: str,
    *,
    title: str | None = None,
    description: str | None = None,
    type: TaskType | None = None,
    priority: TaskPriority | None = None,
    status: TaskStatus | None = None,
    repo: str | None = None,
    project: str | None = None,
    parent: str | None = None,
    assignee: str | None = None,
    external_uri: str | None = None,
    tags: list[str] | None = None,
    force: bool = False,
) -> None:
    """Update a task's mutable fields (only provided fields change).

    To *close* a task prefer ``task close``; to *claim* it prefer ``task claim``;
    to add dependencies use ``task link``.

    Parameters
    ----------
    slug:
        The ``tk-`` slug to update.
    title:
        New title, readable on its own. No prefix from a spec or plan.
    description:
        New full description.
    type:
        bug | feature | task | chore | epic.
    priority:
        p0 (highest) … p3.
    status:
        open | in_progress | blocked | closed.
    repo:
        Canonical repo URI to (re)assign this task to.
    project:
        ``wp-`` slug of the WorkflowProject this task rolls up to.
    parent:
        ``tk-`` slug of the parent task/epic.
    assignee:
        Owner identity.
    external_uri:
        Reference URI (e.g. a GitHub issue or PR).
    tags:
        Replacement free-form tags.
    force:
        With ``--status closed``, close even while another person's claim
        is live.
    """
    s = _srv()
    result = _fn(s.task_update)(
        slug=slug,
        title=title,
        description=description,
        type=type,
        priority=priority,
        status=status,
        repo=repo,
        project_slug=project,
        parent=parent,
        assignee=assignee,
        external_uri=external_uri,
        tags=_split_csv(tags),
        **_close_override(force),
    )
    if _queued(result):
        return
    if not result:
        print_error(f"No task {slug!r}.")
        raise SystemExit(1)
    _exit_if_close_refused(slug, result)
    console.print(f"[green]Updated[/green] [bold]{slug}[/bold]")
    console.print(
        f"  status={_styled(result.get('status', ''), _STATUS_STYLE)}  "
        f"priority={_styled(result.get('priority', ''), _PRIORITY_STYLE)}"
    )


@task_app.command(name="link")
def task_link_cmd(from_slug: str, to_slug: str, kind: TaskLinkKind) -> None:
    """Link two tasks (or a task to a memory).

    ``from``/``to`` meaning depends on ``kind``:
    blocks — from blocks to; parent — from is parent of to;
    discovered_from — from was discovered from to; addresses — from addresses
    memory to.

    Parameters
    ----------
    from_slug:
        Source ``tk-`` slug.
    to_slug:
        Target ``tk-`` (or memory) slug.
    kind:
        blocks | parent | discovered_from | addresses.
    """
    s = _srv()
    _fn(s.task_link)(from_slug=from_slug, to_slug=to_slug, kind=kind)
    console.print(f"[green]Linked[/green] {from_slug} —[{kind}]→ {to_slug}")


@task_app.command(name="unlink")
def task_unlink_cmd(from_slug: str, to_slug: str, kind: TaskLinkKind) -> None:
    """Remove a link between two tasks (or a task and a memory).

    The inverse of ``link``, with the same ``from``/``to`` meanings. Use it
    when a link was recorded backwards or against the wrong slug; removing a
    ``blocks`` link is how a wrongly-blocked task becomes ready again.

    Reports plainly when there was no such link — that is a no-op, not an
    error, so re-running is safe.

    Parameters
    ----------
    from_slug:
        Source ``tk-`` slug.
    to_slug:
        Target ``tk-`` (or memory) slug.
    kind:
        blocks | parent | discovered_from | addresses.
    """
    s = _srv()
    result = _fn(s.task_link)(
        from_slug=from_slug, to_slug=to_slug, kind=kind, remove=True
    )
    if result.get("removed"):
        console.print(f"[green]Unlinked[/green] {from_slug} —[{kind}]→ {to_slug}")
    else:
        console.print(
            f"[yellow]No {kind} link[/yellow] {from_slug} → {to_slug}; nothing to do."
        )


@task_app.command(name="run")
def task_run(
    slug: str | None = None,
    *,
    agent: str | None = None,
    model: str | None = None,
    claim: bool = True,
    force: bool = False,
    dry_run: bool = False,
    emit_spec: bool = False,
    repo: str | None = None,
    all_repos: bool = False,
    project: str | None = None,
) -> None:
    """Claim one or more tasks and launch an agent to execute them.

    Without a slug, shows an interactive picker of ready tasks. Multiple
    selections offer a choice between a consolidated single-session prompt or
    running each task sequentially in separate agent invocations.

    The claim is always bare: any agent-session id in the environment is
    dropped first, so the launched agent's own renewal qualifies it. The task
    must belong to the repo checked out in the current directory, or have
    none. Using the local store, it refuses before claiming when the agent,
    started here, would match a named target instead.

    Parameters
    ----------
    slug:
        Task slug to run directly (skips the picker).
    agent:
        Agent CLI to launch (claude, pi, copilot, opencode, kilo).
    model:
        Model flag passed to the agent.
    claim:
        Mark each task in_progress before launching.
    force:
        Take the claim even if someone else's lease is still live. A launch
        never offers to steal a held task (the question would land on stdout,
        ahead of ``--emit-spec``'s JSON), so this is the way past one.
    dry_run:
        Print the prompt(s) without launching or claiming.
    emit_spec:
        Claim, then print the launch spec as JSON instead of launching, for an
        editor or other launcher to run. Needs a slug. Exits non-zero, after
        printing the refusal spec, when there is nothing to launch.
    repo:
        Scope the picker to a specific repo URI.
    all_repos:
        Span all repos in the picker.
    project:
        Scope the picker to a specific wp- project slug.
    """
    check_emit_spec_args(emit_spec, slug=slug, dry_run=dry_run)
    try:
        cfg = cfg_module.load(target=selected_target())
    except ValueError as exc:
        print_error(exc)
        raise SystemExit(1) from None

    if slug:
        _run_task_slug(
            slug,
            cfg=cfg,
            agent=agent,
            model=model,
            claim=claim,
            force=force,
            dry_run=dry_run,
            emit_spec=emit_spec,
        )
        return

    s = _srv()
    repo_arg = _repo_arg(repo, all_repos)
    ready = _fn(s.task_ready)(project_slug=project, limit=50, **repo_arg)
    if not ready:
        console.print("[dim]No ready tasks.[/dim]")
        return

    console.print(f"[bold]Ready tasks[/bold] ({len(ready)} available):\n")

    def _render_task(t: dict) -> str:
        pri = _styled(t.get("priority", ""), _PRIORITY_STYLE)
        repo_s = f"  [dim]{_short_repo(t.get('repo'))}[/dim]" if t.get("repo") else ""
        return f"{t['slug']}  {pri}  {esc(t.get('title'))}{repo_s}"

    selected = _pick_items(ready, _render_task)
    if not selected:
        console.print("[dim]Nothing selected.[/dim]")
        return

    resolved_agent = agent or cfg.agent
    resolved_model = model or cfg.model

    if len(selected) == 1:
        _run_task_slug(
            selected[0]["slug"],
            cfg=cfg,
            agent=agent,
            model=model,
            claim=claim,
            force=force,
            dry_run=dry_run,
        )
        return

    console.print(f"\n[bold]{len(selected)} tasks selected.[/bold]")
    console.print("  [1] Consolidate: one agent session covering all tasks")
    console.print("  [2] Sequential: a separate agent invocation per task")
    try:
        choice = Prompt.ask("Choice", choices=["1", "2"], default="1", console=console)
    except (EOFError, KeyboardInterrupt):
        console.print("\n[yellow]Cancelled.[/yellow]")
        raise SystemExit(0)
    mode = "c" if choice == "1" else "s"

    if mode == "c":
        # One agent for every task, so one client instance its reads join on,
        # and the claims below are made under it (`launched_client_instance`).
        instance = new_client_instance()
        claimable = list(selected)
        claims: dict[str, dict] = {}
        if claim and not dry_run:
            claimable = []
            for t in selected:
                # No explicit assignee, and bare (the session env is hidden): a
                # task one of this person's sessions holds reads as held, and
                # the launched agent may renew the bare claim as its own.
                with bare_session_env(), launched_client_instance(instance):
                    res = _fn(s.task_claim)(slug=t["slug"], force=force) or {}
                if res.get("claimed"):
                    console.print(
                        f"[cyan]Claimed {t['slug']}{_lease_note(res)}.[/cyan]"
                    )
                    claimable.append(t)
                    claims[t["slug"]] = res
                else:
                    reason = res.get("held_by") or res.get("reason") or "unavailable"
                    console.print(
                        f"[yellow]Could not claim {t['slug']} ({reason}), skipping.[/yellow]"
                    )
                    if res.get("remedy"):
                        console.print(f"  [yellow]{res['remedy']}[/yellow]")
        if not claimable:
            print_error("No tasks could be claimed.")
            raise SystemExit(1)
        merged = _merge_prompts(
            [
                _run_prompt(
                    t,
                    claimed=claim,
                    lease_seconds=claims.get(t["slug"], {}).get("lease_seconds"),
                    memories=_prompt_memories(s, t["slug"], claims.get(t["slug"])),
                    overlaps=claims.get(t["slug"], {}).get("overlaps"),
                )
                for t in claimable
            ],
            "task",
        )
        # The same environment a launch spec gives its agent, so it neither
        # inherits a session id nor a location override that outranks its cwd.
        env, unset_env = launch_env(cfg)
        env[CLIENT_INSTANCE_ENV] = instance
        _launch_agent(
            cfg,
            resolved_agent,
            resolved_model,
            merged,
            dry_run,
            env=agent_environ(env, unset_env),
        )
    else:
        for t in selected:
            console.print(f"\n[bold]── {t['slug']}: {t.get('title', '')} ──[/bold]")
            _run_task_slug(
                t["slug"],
                cfg=cfg,
                agent=agent,
                model=model,
                claim=claim,
                force=force,
                dry_run=dry_run,
            )
