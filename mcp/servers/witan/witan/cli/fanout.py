"""``witan fanout review``: the queue of fan-out work that waits on a person.

The queue is a view over the graph, read through the same tools every other
command uses, so it is the same against a local store and a deployment: tasks
carrying an outcome (``witan.outcome``), plus tasks whose newest fan-out
session crashed. Each action writes to the graph and nothing else, except
approving, which opens the pull request with ``gh`` as the person running it.

What an action leaves behind:

- Answer, reject and requeue release the task, which clears its outcome. The
  outcome is the only record of the worker's question, branch and commits, so
  it is copied into a task comment first, and a comment that did not land stops
  the release.
- Approve keeps the ``ready_for_review`` outcome and points the task's
  ``external_uri`` at the pull request. The outcome keeps the task out of ready
  work, and closing it now would unblock dependents whose workers would start
  from a default branch without this code. The pull request is what tells an
  approved task from a waiting one (:func:`_pr_covers`).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Any

import cyclopts
from rich.prompt import Prompt

from witan_core.elicit import has_terminal
from witan_core.timeutil import parse_timestamp

from .. import live_pr
from ..outcome import DETAIL_LABEL, OutcomeKind
from ..tui.service import queued_message
from ._common import (
    _fn,
    _repo_arg,
    _srv,
    app,
    console,
    esc,
    print_error,
    print_notice,
)
from .output import dump_record, get_output_format

fanout_app = cyclopts.App(
    name="fanout",
    help="Review what fan-out workers left for a person.",
)
app.command(fanout_app)

CRASHED = "crashed"

REVIEW_MARKER = "fanout review:"
"""Starts every comment this command writes. A crash has no field to clear, so
one of these newer than the crashed session is what takes it off the queue."""

_MAX_TASKS = 10_000
_GH_TIMEOUT_SECONDS = 60
# GitHub refuses a pull request body over 65,536 characters.
_PR_CHECK_CHARS = 20_000
_COMMENT_CHECK_CHARS = 2_000
# The graph stores milliseconds, so this is the next instant after a stamp.
_NEXT_STAMP = timedelta(milliseconds=1)

_REPO = re.compile(r"https://github\.com/([^/\s]+/[^/\s]+?)(?:\.git)?/?")


class Action(StrEnum):
    ANSWER = "answer"
    APPROVE = "approve"
    REJECT = "reject"
    REQUEUE = "requeue"
    SKIP = "skip"
    QUIT = "quit"


_ACTIONS: dict[str, tuple[Action, ...]] = {
    OutcomeKind.NEEDS_HUMAN: (Action.ANSWER, Action.REQUEUE),
    OutcomeKind.READY_FOR_REVIEW: (Action.APPROVE, Action.REJECT, Action.REQUEUE),
    OutcomeKind.CANNOT_PROCEED: (Action.ANSWER, Action.REQUEUE),
    CRASHED: (Action.ANSWER, Action.REQUEUE),
}

_REPLY_PROMPT = {
    Action.ANSWER: "Answer",
    Action.REJECT: "What has to change",
    Action.REQUEUE: "Note for the next worker (optional)",
}
_REPLY_LABEL = {
    Action.ANSWER: "Answer",
    Action.REJECT: "Rejected because",
    Action.REQUEUE: "Note",
}
_REPLY_VERB = {
    Action.ANSWER: "answered",
    Action.REJECT: "rejected",
    Action.REQUEUE: "requeued",
}


class ReviewError(Exception):
    """An action that did not complete; the message says what was and was not done."""


@dataclass(frozen=True)
class Item:
    """One task waiting on a person.

    :param kind: The recorded outcome, or :data:`CRASHED`.
    :param task: The task as ``task_get`` returned it.
    :param session: The crashed session, for a crash.
    """

    kind: str
    task: dict[str, Any]
    session: dict[str, Any] | None = None

    @property
    def since(self) -> str:
        if self.session is not None:
            return self.session.get("ended_at") or self.session["started_at"]
        return self.task["outcome_set_at"]


@dataclass
class Queue:
    """What :func:`load_queue` found.

    :param items: What a person has to act on, most urgent first.
    :param approved: Approved tasks whose pull request is not merged yet or
        whose task is not closed yet, each with its pull request's ``state``.
    :param unknown: Tasks whose pull request could not be looked up, with why.
    """

    items: list[Item] = field(default_factory=list)
    approved: list[tuple[dict[str, Any], str]] = field(default_factory=list)
    unknown: list[tuple[dict[str, Any], str]] = field(default_factory=list)


# ── GitHub ──────────────────────────────────────────────────────────────────


def _gh(*args: str, stdin: str | None = None) -> str:
    gh = shutil.which("gh")
    if gh is None:
        raise ReviewError("gh is not on PATH")
    try:
        proc = subprocess.run(
            [gh, *args],
            input=stdin or "",
            capture_output=True,
            text=True,
            timeout=_GH_TIMEOUT_SECONDS,
            env={**os.environ, "GH_PROMPT_DISABLED": "1", "NO_COLOR": "1"},
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise ReviewError(
            f"gh {args[0]} {args[1]} timed out after {_GH_TIMEOUT_SECONDS}s"
        ) from None
    if proc.returncode != 0:
        raise ReviewError(
            f"gh {args[0]} {args[1]} failed: {proc.stderr.strip() or 'no output'}"
        )
    return proc.stdout


def _github_repo(task: dict[str, Any]) -> str:
    """``owner/name`` for ``gh --repo``, from the task and never the cwd."""
    match = _REPO.fullmatch(task.get("repo") or "")
    if match is None:
        raise ReviewError(
            f"{task['slug']} has no GitHub repo (repo: {task.get('repo')}), so "
            "there is nowhere to open a pull request"
        )
    return match.group(1)


def _pr_covers(task: dict[str, Any], pr: dict[str, Any]) -> bool:
    """Whether ``pr`` is this outcome's pull request, so it needs no approval.

    An open one from the same branch is: pushing to the branch updates it. A
    merged one is only if it merged after the outcome was recorded; before
    that, it carried an earlier attempt. One closed unmerged was turned down,
    which puts the task back in front of a person.
    """
    if pr["headRefName"] != task["outcome_branch"]:
        return False
    if pr["state"] == "OPEN":
        return True
    return pr["state"] == "MERGED" and parse_timestamp(
        pr["mergedAt"]
    ) >= parse_timestamp(task["outcome_set_at"])


def _linked_pr(task: dict[str, Any]) -> dict[str, Any] | None:
    """The pull request ``task`` references, or ``None`` when it references none."""
    parsed = live_pr.parse(task.get("external_uri") or "")
    if parsed is None or parsed[0] != "pr":
        return None
    return json.loads(
        _gh("pr", "view", parsed[1], "--json", "state,headRefName,mergedAt")
    )


def _open_pr(repo: str, branch: str) -> str | None:
    """The open pull request from ``branch`` in ``repo`` itself, not from a fork."""
    rows = json.loads(
        _gh(
            "pr",
            "list",
            f"--repo={repo}",
            f"--head={branch}",
            "--state=open",
            "--json=url,isCrossRepository",
        )
    )
    return next((r["url"] for r in rows if not r["isCrossRepository"]), None)


def _tail(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return f"[first {len(value) - limit} characters cut]\n{value[-limit:]}"


def _fenced(value: str) -> str:
    """``value`` in a code fence longer than any run of backticks inside it."""
    longest = max((len(run) for run in re.findall(r"`+", value)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{value}\n{fence}"


def pr_body(task: dict[str, Any]) -> str:
    """The pull request body: the worker's summary and the check it ran."""
    parts = []
    if task.get("outcome_detail"):
        parts.append(task["outcome_detail"])
    parts.append(
        "Output of the acceptance check:\n\n"
        + _fenced(_tail(task["outcome_check"], _PR_CHECK_CHARS))
    )
    if task.get("external_uri"):
        parts.append(f"Reference: {task['external_uri']}")
    parts.append(f"witan task: `{task['slug']}`")
    return "\n\n".join(parts)


# ── The queue ───────────────────────────────────────────────────────────────


def _crash_is_waiting(task: dict[str, Any], session: dict[str, Any]) -> bool:
    """Whether nothing has happened to ``task`` since ``session`` crashed on it."""
    if task["status"] == "closed" or task.get("outcome"):
        return False
    if task["status"] == "in_progress" and not task.get("lease_expired"):
        return False
    crashed_at = parse_timestamp(session["started_at"])
    return not any(
        c["body"].startswith(REVIEW_MARKER)
        and parse_timestamp(c["created_at"]) > crashed_at
        for c in task.get("comments") or []
    )


def _crashed_sessions(s: Any, projects: list[str]) -> list[dict[str, Any]]:
    """The crashed fan-out sessions that are still their task's newest attempt."""
    newest: dict[str, dict[str, Any]] = {}
    for slug in projects:
        for row in _fn(s.workflow_session_list)(project_slug=slug):
            task_slug = row.get("task_slug")
            if task_slug and (
                task_slug not in newest
                or row["started_at"] > newest[task_slug]["started_at"]
            ):
                newest[task_slug] = row
    # A `live` session is `witan acp`'s, started by a person at an editor who
    # saw it end.
    return [
        r
        for r in newest.values()
        if r.get("state") == CRASHED and r.get("mode") != "live"
    ]


def load_queue(s: Any, *, project: str | None, repo: str | None, all_repos: bool):
    """Read the queue from the graph.

    :param s: The tool provider (``_srv()``).
    :param project: Only this project's tasks.
    :param repo: Only this repo's; ``None`` detects it from the checkout.
    :param all_repos: Every repo's.
    :returns: The queue.
    :rtype: Queue
    """
    scope = {"project_slug": project} if project else _repo_arg(repo, all_repos)
    rows = _fn(s.task_list)(status="open", limit=_MAX_TASKS, **scope)
    queue = Queue()
    for row in rows:
        if not row.get("outcome"):
            continue
        task = _fn(s.task_get)(slug=row["slug"])
        if not task or not task.get("outcome"):
            continue
        if task["outcome"] == OutcomeKind.READY_FOR_REVIEW:
            try:
                pr = _linked_pr(task)
            except ReviewError as exc:
                queue.unknown.append((task, str(exc)))
                continue
            if pr is not None and _pr_covers(task, pr):
                queue.approved.append((task, pr["state"].lower()))
                continue
        queue.items.append(Item(task["outcome"], task))

    if project:
        projects = [project]
    else:
        projects = [
            p["slug"]
            for p in _fn(s.workflow_project_list)(**scope)
            if p.get("fanout_enabled") is not None
        ]
    for session in _crashed_sessions(s, projects):
        task = _fn(s.task_get)(slug=session["task_slug"])
        if task and _crash_is_waiting(task, session):
            queue.items.append(Item(CRASHED, task, session))

    queue.items.sort(key=lambda i: (i.task["priority"], parse_timestamp(i.since)))
    return queue


# ── Actions ─────────────────────────────────────────────────────────────────


def handoff_comment(item: Item, action: Action, reply: str) -> str:
    """What the next worker needs from this attempt, as a task comment.

    The release that follows clears the outcome, so everything in it that a
    fresh session could use is here.
    """
    task = item.task
    lines = [f"{REVIEW_MARKER} {_REPLY_VERB[action]}"]
    if item.session is not None:
        session = item.session
        lines.append(
            f"Previous attempt: {session.get('harness') or 'a harness'} session "
            f"{session['slug']} on {session.get('host') or 'an unknown host'} "
            f"crashed (started {session['started_at']})."
        )
        if session.get("cwd"):
            lines.append(f"Its worktree on that host: {session['cwd']}")
    else:
        kind = OutcomeKind(item.kind)
        lines.append(
            f"Previous attempt: {kind.value}, recorded by {task['outcome_set_by']} "
            f"at {task['outcome_set_at']}."
        )
        if task.get("outcome_detail"):
            lines.append(f"{DETAIL_LABEL[kind].capitalize()}: {task['outcome_detail']}")
        if task.get("outcome_branch"):
            lines.append(f"Branch (pushed): {task['outcome_branch']}")
        if task.get("outcome_commits"):
            lines.append(f"Commits: {', '.join(task['outcome_commits'])}")
        if task.get("outcome_check"):
            lines.append(
                f"Check output:\n{_tail(task['outcome_check'], _COMMENT_CHECK_CHARS)}"
            )
    if reply:
        lines.append(f"{_REPLY_LABEL[action]}: {reply}")
    return "\n".join(lines)


def _refresh(s: Any, item: Item) -> Item:
    """``item`` re-read, refusing if it is no longer what the person was shown."""
    slug = item.task["slug"]
    task = _fn(s.task_get)(slug=slug)
    if not task:
        raise ReviewError(f"{slug} no longer exists; nothing was written")
    if item.session is None:
        same = (task.get("outcome"), task.get("outcome_set_at")) == (
            item.task["outcome"],
            item.task["outcome_set_at"],
        ) and task["status"] == item.task["status"]
    else:
        same = _crash_is_waiting(task, item.session)
    if not same:
        raise ReviewError(
            f"{slug} changed since it was shown (now {task['status']}, outcome "
            f"{task.get('outcome') or 'none'}); nothing was written"
        )
    return Item(item.kind, task, item.session)


def _comment(s: Any, task: dict[str, Any], body: str) -> None:
    """Record ``body`` on ``task``, once: a retry finds the first one's text.

    :raises ReviewError: when it is not in the graph, a queued one included,
        because the caller is about to clear what it records.
    """
    if any(c["body"] == body for c in task.get("comments") or []):
        return
    result = _fn(s.task_comment)(slug=task["slug"], body=body)
    if (queued := queued_message(result)) is not None:
        raise ReviewError(
            f"{queued}\n{task['slug']} still waits on review. Run the review "
            "again once witan is reachable"
        )
    if not result.get("commented"):
        raise ReviewError(
            f"the comment on {task['slug']} was refused ({result.get('reason')}); "
            "the task still waits on review"
        )


def requeue(s: Any, item: Item, action: Action, reply: str) -> str:
    """Answer, reject or requeue: comment, then return the task to ready work.

    :returns: What happened, for the person.
    :rtype: str
    :raises ReviewError: when the comment or the release did not land.
    """
    item = _refresh(s, item)
    task = item.task
    slug = task["slug"]
    _comment(s, task, handoff_comment(item, action, reply))
    if item.session is None:
        # Clears this outcome only, not one recorded since the re-read above.
        after = parse_timestamp(task["outcome_set_at"]) + _NEXT_STAMP
        fence = {"if_no_outcome_since": after.isoformat()}
    elif task["status"] == "in_progress":
        # The runner died before it released its claim, and the lease is up.
        fence = {"if_claimed_at": task["claimed_at"]} if task.get("claimed_at") else {}
    else:
        return f"{_REPLY_VERB[action].capitalize()} {slug}: it was already ready work."
    result = _fn(s.task_release)(slug=slug, **fence)
    if (queued := queued_message(result)) is not None:
        return queued
    if not result or not result.get("released"):
        raise ReviewError(
            f"commented on {slug} but did not requeue it: "
            f"{(result or {}).get('remedy') or 'the task is gone'}"
        )
    return f"{_REPLY_VERB[action].capitalize()} {slug}: it is ready work again."


def approve(s: Any, item: Item, title: str) -> str:
    """Open the pull request for ``item``'s branch and point the task at it.

    Safe to repeat after a failure at any step: an open pull request from the
    branch is reused, and the comment is written once.

    :returns: What happened, for the person.
    :rtype: str
    :raises ReviewError: when a step did not complete.
    """
    item = _refresh(s, item)
    task = item.task
    slug, branch = task["slug"], task["outcome_branch"]
    repo = _github_repo(task)
    url = _open_pr(repo, branch)
    verb = "Reused the open pull request"
    if url is None:
        verb = "Opened"
        out = _gh(
            "pr",
            "create",
            f"--repo={repo}",
            f"--head={branch}",
            f"--title={title}",
            "--body-file=-",
            stdin=pr_body(task),
        )
        url = next(
            (
                line
                for line in reversed(out.split())
                if (p := live_pr.parse(line)) and p[0] == "pr"
            ),
            None,
        )
        if url is None:
            raise ReviewError(
                f"gh pr create printed no pull request URL for {slug}: {out.strip()!r}. "
                "Approve it again to pick up the pull request if it was opened"
            )
    try:
        note = f"{REVIEW_MARKER} approved\nPull request: {url}"
        previous = task.get("external_uri")
        if previous and previous != url:
            note += f"\nReference it replaces on the task: {previous}"
        _comment(s, task, note)
        result = _fn(s.task_update)(slug=slug, external_uri=url)
    except Exception as exc:
        raise ReviewError(
            f"{url} is open, but {slug} does not point at it yet: {exc}. Approve "
            "the task again to finish; that reuses the pull request"
        ) from exc
    if (queued := queued_message(result)) is not None:
        return f"{verb}: {url}\n{queued}"
    if not result or result.get("updated") is False:
        raise ReviewError(
            f"{url} is open, but {slug} was not updated to point at it: "
            f"{(result or {}).get('remedy') or 'the task is gone'}"
        )
    return f"{verb}: {url}\nClose {slug} once it merges."


# ── The command ─────────────────────────────────────────────────────────────


def _print_item(item: Item, position: str) -> None:
    # Commands are listed in the order their modules are imported, and importing
    # this one at the top would move every task command up to here.
    from .tasks import _print_outcome

    task = item.task
    console.rule(f"{position} {esc(item.kind)}", align="left")
    console.print(f"[bold]{esc(task['slug'])}[/bold]  {esc(task['title'])}")
    console.print(
        f"  priority={esc(task['priority'])}  repo={esc(task.get('repo'))}  "
        f"project={esc(task.get('project_slug'))}"
    )
    if task.get("external_uri"):
        console.print(f"  reference: {esc(task['external_uri'])}", soft_wrap=True)
    _print_outcome(task)
    if item.session is not None:
        for label in ("runner", "harness", "host", "cwd", "event_log", "started_at"):
            if item.session.get(label):
                console.print(f"  {label}: {esc(item.session[label])}", soft_wrap=True)
        for comment in (task.get("comments") or [])[-1:]:
            console.print(f"  last comment: {esc(comment['body'])}")


def _ask_action(kind: str) -> Action:
    actions = (*_ACTIONS[kind], Action.SKIP, Action.QUIT)
    return Action(
        Prompt.ask(
            "Action",
            choices=[a.value for a in actions],
            default=Action.SKIP.value,
            console=console,
        )
    )


def _ask_reply(action: Action) -> str:
    """The person's text; asked again until given where the action needs it."""
    while True:
        reply = Prompt.ask(_REPLY_PROMPT[action], default="", console=console).strip()
        if reply or action is Action.REQUEUE:
            return reply
        console.print("[yellow]This needs some text (Ctrl-C to stop).[/yellow]")


def _act(s: Any, item: Item) -> bool:
    """Ask about one item and do it; ``False`` when the person quits."""
    action = _ask_action(item.kind)
    if action is Action.QUIT:
        return False
    if action is Action.SKIP:
        return True
    if action is Action.APPROVE:
        repo = _github_repo(item.task)
        console.print("\n[bold]Pull request body[/bold]")
        console.print(pr_body(item.task), markup=False, highlight=False)
        title = Prompt.ask("\nTitle", default=item.task["title"], console=console)
        confirmed = Prompt.ask(
            f"Open it in {esc(repo)}?",
            choices=["y", "n"],
            default="n",
            console=console,
        )
        if confirmed != "y":
            return True
        done = approve(s, item, title.strip())
    else:
        done = requeue(s, item, action, _ask_reply(action))
    console.print(f"[green]{esc(done)}[/green]", soft_wrap=True)
    return True


def _record(item: Item) -> dict[str, Any]:
    return {
        "kind": item.kind,
        "since": item.since,
        "task": item.task,
        "session": item.session,
    }


def _print_list(queue: Queue) -> None:
    fmt = get_output_format()
    if fmt != "txt":
        rows = [_record(i) for i in queue.items]
        dump_record({"title": "Waiting on review", "rows": rows}, fmt)
        return
    if not queue.items:
        console.print("[dim]Nothing waits on review.[/dim]")
    # Lines, not a table: a slug column alone leaves an 80-column terminal no
    # room for the title.
    for item in queue.items:
        task = item.task
        console.print(
            f"[bold]{esc(item.kind)}[/bold]  {esc(task['slug'])}  "
            f"[dim]({esc(task['priority'])}, since {esc(item.since)})[/dim]\n"
            f"  {esc(task['title'])}",
            soft_wrap=True,
        )


def _print_elsewhere(queue: Queue) -> None:
    """The tasks left out of the queue because of their pull request."""
    for task, state in queue.approved:
        then = "close the task" if state == "merged" else "waiting on its merge"
        print_notice(
            f"[dim]Approved: {esc(task['slug'])} {esc(task['external_uri'])} is "
            f"{state}, {then}.[/dim]"
        )
    for task, reason in queue.unknown:
        print_notice(
            f"[yellow]Left out: {esc(task['slug'])} is ready for review and "
            f"references {esc(task['external_uri'])}, which could not be looked "
            f"up ({esc(reason)}).[/yellow]"
        )


@fanout_app.command(name="review")
def fanout_review(
    *,
    project: str | None = None,
    repo: str | None = None,
    all_repos: bool = False,
    list_only: bool = False,
) -> None:
    """Walk the fan-out tasks waiting on a person, one at a time.

    The queue holds tasks a worker ended with ``needs_human``,
    ``ready_for_review`` or ``cannot_proceed``, and tasks whose newest fan-out
    session crashed. Each item offers the actions that fit it:

    - answer: record your reply and requeue the task.
    - approve: open the pull request from the worker's branch with ``gh``, as
      you, after showing its body. The task stays out of ready work until it is
      closed.
    - reject: record what has to change and requeue the task.
    - requeue: requeue it with an optional note.

    A requeued task carries a comment with the worker's question or reason, its
    branch and commits, and your reply. Without a terminal, or under
    ``--output-format json|toml|yaml``, it prints the queue and changes
    nothing.

    Parameters
    ----------
    project:
        Only this ``wp-`` project's tasks.
    repo:
        Only this repo's tasks (default: auto-detected).
    all_repos:
        Every repo's tasks.
    list_only:
        Print the queue without asking about each item.
    """
    s = _srv()
    queue = load_queue(s, project=project, repo=repo, all_repos=all_repos)
    if list_only or get_output_format() != "txt" or not has_terminal():
        _print_list(queue)
        _print_elsewhere(queue)
        return
    if not queue.items:
        console.print("[dim]Nothing waits on review.[/dim]")
    failed = False
    for n, item in enumerate(queue.items, 1):
        _print_item(item, f"{n}/{len(queue.items)}")
        try:
            if not _act(s, item):
                break
        except ReviewError as exc:
            # The next item does not depend on this one.
            print_error(exc)
            failed = True
        except (EOFError, KeyboardInterrupt):
            console.print("\nStopped. Run the review again to see what is left.")
            break
    _print_elsewhere(queue)
    if failed:
        raise SystemExit(1)
