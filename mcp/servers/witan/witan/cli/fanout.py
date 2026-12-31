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
  the release. A crashed session's task is usually released already, and then
  the comment is all there is to write.
- Approve keeps the ``ready_for_review`` outcome and points the task's
  ``external_uri`` at the pull request. The outcome keeps the task out of ready
  work, and closing it now would unblock dependents whose workers would start
  from a default branch without this code. The pull request is what tells an
  approved task from a waiting one (:func:`_pr_covers`).

Agents wrote everything read here, and approving publishes under a person's
name. So records pass through :func:`_clean` as they are read, a pull request
opens only from the task's own branch in its own repo, and its body carries
agent text only inside code fences.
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
    plain,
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
_WAITING_STATUSES = ("open", "in_progress", "blocked")

REVIEW_MARKER = "fanout review:"
"""Starts every comment this command writes. A crash has no field to clear, so
one of these newer than the crashed session is what takes it off the queue."""

_MAX_TASKS = 10_000
_GH_TIMEOUT_SECONDS = 60
# GitHub refuses a pull request body over 65,536 characters.
_PR_CHECK_CHARS = 20_000
_PR_SUMMARY_CHARS = 10_000
_COMMENT_CHECK_CHARS = 2_000
# One page, GitHub's largest. A longer task asks the person to confirm.
_HISTORY_COMMITS = 100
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
    :param note: Something the person should know before acting on it.
    """

    kind: str
    task: dict[str, Any]
    session: dict[str, Any] | None = None
    note: str | None = None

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
    """

    items: list[Item] = field(default_factory=list)
    approved: list[tuple[dict[str, Any], str]] = field(default_factory=list)


# ── The graph ───────────────────────────────────────────────────────────────


def _clean(value: Any) -> Any:
    """A record with every string in it made :func:`~._common.plain`."""
    if isinstance(value, str):
        return plain(value)
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def _call(tool: Any, failed: str, **kwargs: Any) -> Any:
    """Call a tool, turning whatever it raises into a :class:`ReviewError`.

    :param failed: What the person should know did and did not happen.
    """
    try:
        return _fn(tool)(**kwargs)
    except Exception as exc:
        raise ReviewError(f"{failed}: {exc}") from exc


def _get(s: Any, slug: str) -> dict[str, Any] | None:
    return _clean(_fn(s.task_get)(slug=slug))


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


def _task_branch(task: dict[str, Any]) -> str:
    """The branch a fan-out worker pushes for ``task``."""
    return f"fanout/{task['slug']}"


def _approvable_branch(task: dict[str, Any]) -> str:
    """``task``'s recorded branch, refused unless it is the task's own.

    ``gh`` reads ``<user>:<branch>`` as a branch in that user's fork, and any
    other branch of this repo is someone else's work, so a recorded name is
    never passed on as it is.
    """
    expected = _task_branch(task)
    if task["outcome_branch"] != expected:
        raise ReviewError(
            f"{task['slug']} records the branch {task['outcome_branch']!r}, and "
            f"approving only opens a pull request from {expected}. Reject it, or "
            "open the pull request yourself"
        )
    return expected


def _pr_covers(task: dict[str, Any], pr: dict[str, Any]) -> bool:
    """Whether ``pr`` is this outcome's pull request, so it needs no approval.

    An open one from the same branch is: pushing to the branch updates it. A
    merged one is only if it merged after the outcome was recorded; before
    that, it carried an earlier attempt. One closed unmerged was turned down,
    which puts the task back in front of a person. One from a fork is not the
    worker's, whatever its branch is called.
    """
    if pr["isCrossRepository"] or pr["headRefName"] != task["outcome_branch"]:
        return False
    if pr["state"] == "OPEN":
        return True
    return pr["state"] == "MERGED" and parse_timestamp(
        pr["mergedAt"]
    ) >= parse_timestamp(task["outcome_set_at"])


def _covering_pr(task: dict[str, Any]) -> dict[str, Any] | None:
    """This outcome's pull request in the task's repo, linked on it or not.

    The linked one if there are several, then an open one.
    """
    rows = json.loads(
        _gh(
            "pr",
            "list",
            f"--repo={_github_repo(task)}",
            f"--head={task['outcome_branch']}",
            "--state=all",
            "--limit=100",
            "--json=url,state,headRefName,headRefOid,mergedAt,isCrossRepository",
        )
    )
    covering = [r for r in rows if _pr_covers(task, r)]
    return max(
        covering,
        key=lambda r: (_is_linked(task, r), r["state"] == "OPEN"),
        default=None,
    )


def _pr_url(value: str | None) -> str | None:
    """``value`` as a canonical pull request URL, or ``None`` if it is not one."""
    parsed = live_pr.parse(value or "")
    return parsed[1].lower() if parsed and parsed[0] == "pr" else None


def _is_linked(task: dict[str, Any], pr: dict[str, Any]) -> bool:
    return _pr_url(task.get("external_uri")) == _pr_url(pr["url"])


def _remote_head(repo: str, branch: str) -> str:
    """The commit ``branch`` is at on GitHub now."""
    return _gh(
        "api", f"repos/{repo}/git/ref/heads/{branch}", "--jq=.object.sha"
    ).strip()


def _is_reviewed_commit(repo: str, task: dict[str, Any], head: str) -> bool:
    """Whether ``head`` is a commit the outcome recorded, on top of all the others.

    Nothing says which order a worker records them in. A name that is not at
    least seven hex digits does not say which commit it meant, and neither does
    a history that cannot be read.
    """
    recorded = [c.lower() for c in task["outcome_commits"]]
    if not all(re.fullmatch(r"[0-9a-f]{7,40}", c) for c in recorded):
        return False
    others = [c for c in recorded if not head.startswith(c)]
    if len(others) == len(recorded):
        return False
    if not others:
        return True
    try:
        history = json.loads(
            _gh(
                "api",
                f"repos/{repo}/commits?sha={head}&per_page={_HISTORY_COMMITS}",
                "--jq=[.[].sha]",
            )
        )
    except ReviewError:
        return False
    return all(any(sha.startswith(c) for sha in history) for c in others)


def _tail(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return f"[first {len(value) - limit} characters cut]\n{value[-limit:]}"


def _head(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return f"{value[:limit]}\n[last {len(value) - limit} characters cut]"


def _fenced(value: str) -> str:
    """``value`` in a code fence longer than any run of backticks inside it."""
    longest = max((len(run) for run in re.findall(r"`+", value)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}\n{value}\n{fence}"


def pr_body(task: dict[str, Any]) -> str:
    """The pull request body: the worker's summary and the check it ran.

    Agent text goes in code fences, where GitHub ignores closing keywords and
    mentions and shows an HTML comment instead of hiding what follows it.
    """
    parts = []
    if task.get("outcome_detail"):
        parts.append(
            "The worker's summary:\n\n"
            + _fenced(_head(task["outcome_detail"], _PR_SUMMARY_CHARS))
        )
    parts.append(
        "Output of the acceptance check:\n\n"
        + _fenced(_tail(task["outcome_check"], _PR_CHECK_CHARS))
    )
    if reference := task.get("external_uri"):
        parsed = live_pr.parse(reference)
        # The parsed URL, not the stored text, which can carry more than a URL.
        parts.append(
            f"Reference: {parsed[1]}"
            if parsed
            else f"Reference:\n\n{_fenced(_head(reference, _PR_SUMMARY_CHARS))}"
        )
    parts.append(f"witan task: `{task['slug']}`")
    return _clean("\n\n".join(parts))


# ── The queue ───────────────────────────────────────────────────────────────


def _crash_moved_on(task: dict[str, Any]) -> bool:
    """Whether a crashed session's task was closed, claimed again or finished."""
    return bool(
        task["status"] == "closed"
        or task.get("outcome")
        or (task["status"] == "in_progress" and not task.get("lease_expired"))
    )


def _crash_is_waiting(task: dict[str, Any], session: dict[str, Any]) -> bool:
    """Whether nothing has happened to ``task`` since ``session`` crashed on it."""
    if _crash_moved_on(task):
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
        _clean(r)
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
    # Any status but closed: an outcome outlives `task_update(status="blocked")`.
    rows = [
        row
        for status in _WAITING_STATUSES
        for row in _fn(s.task_list)(status=status, limit=_MAX_TASKS, **scope)
    ]
    queue = Queue()
    for row in rows:
        if not row.get("outcome"):
            continue
        task = _get(s, row["slug"])
        if not task or not task.get("outcome"):
            continue
        note = None
        if task["outcome"] == OutcomeKind.READY_FOR_REVIEW and _pr_url(
            task.get("external_uri")
        ):
            try:
                pr = _covering_pr(task)
            except ReviewError as exc:
                note = (
                    f"It references {task['external_uri']}, which may already be "
                    f"its pull request, but that could not be checked: {exc}"
                )
            else:
                if pr is not None and _is_linked(task, pr):
                    queue.approved.append((task, pr["state"].lower()))
                    continue
        queue.items.append(Item(task["outcome"], task, note=note))

    if project:
        projects = [project]
    else:
        projects = [
            p["slug"]
            for p in _fn(s.workflow_project_list)(**scope)
            if p.get("fanout_enabled") is not None
        ]
    # A project spans repos, so its sessions are held to the same scope as rows.
    in_scope = {row["slug"] for row in rows}
    for session in _crashed_sessions(s, projects):
        if session["task_slug"] not in in_scope:
            continue
        task = _get(s, session["task_slug"])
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
        lines.append(
            f"Branch to look for on origin: {_task_branch(task)} (it may not "
            "exist: the session ended without saying whether it pushed)"
        )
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
    return _clean("\n".join(lines)).strip()


def _changed(item: Item, task: dict[str, Any] | None) -> str | None:
    """How ``task`` differs from the ``item`` a person was shown, if it does.

    A crash's own review comment does not count, so this answers the same way
    before and after one is written.
    """
    slug = item.task["slug"]
    if not task:
        return f"{slug} no longer exists"
    if item.session is not None:
        same = not _crash_moved_on(task) and (
            task.get("claimed_at") == item.task.get("claimed_at")
        )
    else:
        same = task["status"] in ("open", "blocked") and (
            task.get("outcome"),
            task.get("outcome_set_at"),
        ) == (item.task["outcome"], item.task["outcome_set_at"])
    if same:
        return None
    return (
        f"{slug} changed since it was shown (now {task['status']}, held by "
        f"{task.get('assignee') or 'nobody'}, outcome {task.get('outcome') or 'none'})"
    )


def _refresh(s: Any, item: Item) -> Item:
    """``item`` re-read, refusing if it is no longer what the person was shown."""
    slug = item.task["slug"]
    task = _clean(_call(s.task_get, f"could not re-read {slug}", slug=slug))
    changed = _changed(item, task)
    if (
        changed is None
        and item.session is not None
        and not _crash_is_waiting(task, item.session)
    ):
        changed = f"someone else already reviewed the crash on {slug}"
    if changed is not None:
        raise ReviewError(f"{changed}; nothing was written")
    return Item(item.kind, task, item.session, item.note)


def _comment(s: Any, task: dict[str, Any], body: str) -> None:
    """Record ``body`` on ``task``, unless the task already carries that text.

    :raises ReviewError: when it is not known to be in the graph, a queued one
        included, because the caller is about to clear what it records.
    """
    slug = task["slug"]
    # The server stores a comment stripped.
    body = body.strip()
    if any(c["body"] == body for c in task.get("comments") or []):
        return
    result = _call(
        s.task_comment,
        f"the comment on {slug} may not have landed, and the task was left as it was",
        slug=slug,
        body=body,
    )
    if (queued := queued_message(result)) is not None:
        raise ReviewError(
            f"{queued}\n{slug} still waits on review. Run the review "
            "again once witan is reachable"
        )
    if not result.get("commented"):
        raise ReviewError(
            f"the comment on {slug} was refused ({result.get('reason')}); "
            "the task still waits on review"
        )


def _availability(s: Any, task: dict[str, Any]) -> str:
    """Whether a released ``task`` can be picked up, or what still holds it.

    A failed read is part of the answer: the release has landed by now.
    """
    try:
        waiting_on = [
            slug
            for slug in task.get("blocked_by") or []
            if (blocker := _call(s.task_get, f"could not read {slug}", slug=slug))
            and blocker["status"] != "closed"
        ]
    except ReviewError as exc:
        return f"done, but whether anything still blocks it is unknown ({exc})"
    if waiting_on:
        return f"it still waits on {', '.join(waiting_on)}"
    return "it is ready work"


def requeue(s: Any, item: Item, action: Action, reply: str) -> str:
    """Answer, reject or requeue: comment, then release the task.

    :returns: What happened, for the person.
    :rtype: str
    :raises ReviewError: when the comment or the release did not land.
    """
    item = _refresh(s, item)
    task = item.task
    slug = task["slug"]
    verb = _REPLY_VERB[action].capitalize()
    try:
        _comment(s, task, handoff_comment(item, action, reply))
    except ReviewError as exc:
        raise ReviewError(f"{exc}\n{slug} was not requeued") from exc

    landed = f"the comment on {slug} landed"
    if item.session is not None and task["status"] != "in_progress":
        # Its runner released it when the session crashed.
        return f"{verb} {slug}: {_availability(s, task)}."

    # `task_release` treats every session of one person as the same holder, so
    # it would drop a claim the caller's own runner took after the comment. For
    # a task that was in progress `if_claimed_at` rules that out on the server.
    # It refuses any other status, so an outcome's release rests on this
    # re-read. A window remains: someone else requeues the task and a runner of
    # the caller's claims it, both between this read and the release's own.
    current = _clean(_call(s.task_get, f"{landed}, but the requeue failed", slug=slug))
    if (changed := _changed(item, current)) is not None:
        raise ReviewError(f"{landed}, but did not requeue it: {changed}")
    if item.session is None:
        # Clears this outcome only, not one recorded since.
        after = parse_timestamp(task["outcome_set_at"]) + _NEXT_STAMP
        fence = {"if_no_outcome_since": after.isoformat(), "status": current["status"]}
    else:
        fence = {"if_claimed_at": task["claimed_at"]} if task.get("claimed_at") else {}
    result = _call(
        s.task_release, f"{landed}, but the requeue failed", slug=slug, **fence
    )
    if (queued := queued_message(result)) is not None:
        return f"{landed}, but the task is not requeued yet. {queued}"
    if not result or not result.get("released"):
        raise ReviewError(
            f"{landed}, but did not requeue it: "
            f"{(result or {}).get('remedy') or 'the task is gone'}"
        )
    return f"{verb} {slug}: {_availability(s, current)}."


def _create_pr(task: dict[str, Any], repo: str, branch: str, title: str) -> str:
    out = _gh(
        "pr",
        "create",
        f"--repo={repo}",
        f"--head={branch}",
        f"--title={title}",
        "--body-file=-",
        stdin=pr_body(task),
    )
    for word in reversed(out.split()):
        if _pr_url(word):
            return word
    raise ReviewError(
        f"gh printed no pull request URL for {task['slug']}: {out.strip()!r}. "
        "Approve it again to pick up the pull request if it was opened"
    )


def approve(s: Any, item: Item, title: str, *, head: str | None) -> str:
    """Open the pull request for ``item``'s branch and point the task at it.

    Approving again after a failure picks up where it stopped: this outcome's
    pull request is reused if there is one, and its comment is not repeated.

    :param title: The pull request's title.
    :param head: The commit the person agreed to open. The branch still has to
        be at it. ``None`` when they agreed to link an existing pull request.
    :returns: What happened, for the person.
    :rtype: str
    :raises ReviewError: when a step did not complete.
    """
    item = _refresh(s, item)
    task = item.task
    slug, repo, branch = task["slug"], _github_repo(task), _approvable_branch(task)
    pr = _covering_pr(task)
    if pr is not None and _is_linked(task, pr):
        return f"{slug} was already approved: {pr['url']} ({pr['state'].lower()})."
    if pr is not None:
        url, verb = pr["url"], "Reused the pull request"
    elif head is None:
        raise ReviewError(
            f"the pull request you agreed to link on {slug} no longer covers it; "
            "nothing was written"
        )
    else:
        now = _remote_head(repo, branch)
        if now != head:
            raise ReviewError(
                f"{branch} moved to {now} since you confirmed {head}; no pull "
                "request was opened"
            )
        url, verb = (
            _create_pr(task, repo, branch, " ".join(plain(title).split())),
            "Opened",
        )

    unlinked = f"{url} is open, but {slug} does not point at it"
    if pr is not None:
        unlinked = f"{url} is {pr['state'].lower()}, but {slug} does not point at it"
    current = _clean(_call(s.task_get, unlinked, slug=slug))
    if (changed := _changed(item, current)) is not None:
        raise ReviewError(f"{unlinked}: {changed}. Close the pull request if unwanted")
    note = f"{REVIEW_MARKER} approved\nPull request: {url}"
    previous = task.get("external_uri")
    if previous and previous != url:
        note += f"\nReference it replaces on the task: {previous}"
    again = "Approve the task again to finish; that reuses the pull request"
    try:
        _comment(s, current, note)
    except ReviewError as exc:
        raise ReviewError(f"{unlinked}: {exc}. {again}") from exc

    # `if_no_outcome_since` refuses a newer outcome, but a reject leaves none,
    # so noticing one rests on this re-read, with nothing between it and the
    # update. A window remains: a reject that lands between this read and the
    # update's own leaves the requeued task pointing at the pull request.
    current = _clean(_call(s.task_get, f"{unlinked}. {again}", slug=slug))
    if (changed := _changed(item, current)) is not None:
        raise ReviewError(f"{unlinked}: {changed}. Close the pull request if unwanted")
    after = parse_timestamp(task["outcome_set_at"]) + _NEXT_STAMP
    try:
        result = _fn(s.task_update)(
            slug=slug, external_uri=url, if_no_outcome_since=after.isoformat()
        )
    except Exception as exc:
        raise ReviewError(f"{unlinked}: {exc}. {again}") from exc
    if (queued := queued_message(result)) is not None:
        return f"{verb}: {url}\nLinking it on {slug} is not done yet. {queued}"
    if not result or result.get("updated") is False:
        raise ReviewError(
            f"{unlinked}: {(result or {}).get('remedy') or 'the task is gone'}"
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
    if item.note:
        console.print(f"  [yellow]{esc(item.note)}[/yellow]", soft_wrap=True)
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
        done = _confirm_and_approve(s, item)
        if done is None:
            return True
    else:
        done = requeue(s, item, action, _ask_reply(action))
    console.print(esc(done), soft_wrap=True)
    return True


def _yes(question: str) -> bool:
    return Prompt.ask(question, choices=["y", "n"], default="n", console=console) == "y"


def _confirm_and_approve(s: Any, item: Item) -> str | None:
    """Show what would be published and do it; ``None`` when the person declines."""
    task = item.task
    repo, branch = _github_repo(task), _approvable_branch(task)
    # Before the branch, which is often deleted once its pull request merges.
    pr = _covering_pr(task)
    head = pr["headRefOid"] if pr else _remote_head(repo, branch)
    if not _is_reviewed_commit(repo, task, head):
        console.print(
            f"[yellow]{esc(branch)} is at {esc(head)}, which is not confirmed to be "
            f"the commits the worker recorded ({esc(', '.join(task['outcome_commits']))}"
            "). The check output above may not describe what would be opened."
            "[/yellow]",
            soft_wrap=True,
        )
        if not _yes(f"Go on with {esc(head)} anyway?"):
            return None
    if pr is not None:
        if not _yes(
            f"{esc(pr['url'])} is already {esc(pr['state'].lower())} from "
            f"{esc(branch)}. Link it on the task?"
        ):
            return None
        return approve(s, item, task["title"], head=None)
    console.print("\n[bold]Pull request body[/bold]")
    console.print(pr_body(task), markup=False, highlight=False)
    title = Prompt.ask("\nTitle", default=task["title"], console=console)
    if not _yes(f"Open it in {esc(repo)} from {esc(branch)} at {esc(head)}?"):
        return None
    return approve(s, item, title, head=head)


def _record(item: Item) -> dict[str, Any]:
    return {
        "kind": item.kind,
        "since": item.since,
        "task": item.task,
        "session": item.session,
        "note": item.note,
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
            f"  {esc(task['title'])}"
            + (f"\n  [yellow]{esc(item.note)}[/yellow]" if item.note else ""),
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
    - approve: open the pull request from the task's ``fanout/<slug>`` branch
      with ``gh``, as you, after showing its body and the commit it opens. The
      task stays out of ready work until it is closed.
    - reject: record what has to change and requeue the task.
    - requeue: requeue it with an optional note.

    Requeueing writes a task comment with the worker's question or reason, its
    branch and commits, and your reply, then releases the task. Workers can
    pick it up once nothing blocks it. Without a terminal, or under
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
