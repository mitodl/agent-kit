"""``witan fanout review``: the queue of fan-out work waiting on a person.

``gh`` is always a stub first on ``PATH``, holding its pull requests in a JSON
file, so nothing here reaches GitHub. Tools are called through a wrapper that
takes keyword arguments only, because a deployment's proxy does.
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import textwrap

import pytest

from witan.cli import _common, fanout
from witan.cli.fanout import Action, Item, ReviewError

from .conftest import requires_omnigraph
from .test_project_envelope import _run_cli

pytestmark = pytest.mark.usefixtures("outside_a_checkout")

WORKER = "pytest#worker01"
REPO = "https://github.com/test/repo"
FUTURE = "2099-01-01T00:00:00Z"
PAST = "2001-01-01T00:00:00Z"
HEAD = "0123abcd" + "0" * 32

_STUB_GH = textwrap.dedent(
    """\
    import json, os, sys
    path = os.environ["STUB_GH_STATE"]
    state = json.load(open(path))
    args = sys.argv[1:]
    flags = dict(a[2:].split("=", 1) for a in args if a.startswith("--") and "=" in a)
    state["calls"].append({"args": args, "stdin": sys.stdin.read()})
    out, code = "", 0
    if state["fail"] in args[:2]:
        print("stub failure", file=sys.stderr)
        code = 1
    elif args[:2] == ["pr", "list"]:
        out = json.dumps([p for p in state["prs"]
                          if p["headRefName"] == flags["head"]
                          and f"/{flags['repo']}/pull/" in p["url"]
                          and flags["state"] in ("all", p["state"].lower())])
    elif args[0] == "api" and "/commits?sha=" in args[1]:
        out = json.dumps(state["history"])
    elif args[0] == "api":
        out = state["head"] or ""
        if not out:
            print("Not Found (HTTP 404)", file=sys.stderr)
            code = 1
    elif args[:2] == ["pr", "view"]:
        out = json.dumps(next(p for p in state["prs"] if p["url"] == args[2]))
    elif args[:2] == ["pr", "create"]:
        url = f"https://github.com/{flags['repo']}/pull/{len(state['prs']) + 1}"
        state["prs"].append({"url": url, "headRefName": flags["head"],
                             "headRefOid": state["head"], "state": "OPEN", "mergedAt": None,
                             "isCrossRepository": False})
        out = url
    else:
        code = 2
    json.dump(state, open(path, "w"))
    print(out)
    sys.exit(code)
    """
)


class _Gh:
    def __init__(self, path):
        self._path = path
        self._write(
            {"prs": [], "calls": [], "fail": None, "head": HEAD, "history": [HEAD]}
        )

    def _write(self, state):
        self._path.write_text(json.dumps(state))

    def _set(self, **changes):
        self._write({**self._state, **changes})

    @property
    def _state(self):
        return json.loads(self._path.read_text())

    @property
    def prs(self):
        return self._state["prs"]

    def created(self):
        return [c for c in self._state["calls"] if c["args"][1] == "create"]

    def push(self, *shas):
        """Put the branch at the last of ``shas``, on top of the others."""
        self._set(head=shas[-1], history=[*reversed(shas)])

    def delete_branch(self):
        self._set(head=None)

    def fail(self, verb):
        self._set(fail=verb)

    def add_pr(self, **fields):
        pr = {
            "url": f"{REPO}/pull/{len(self.prs) + 1}",
            "headRefName": "fanout/x",
            "headRefOid": HEAD,
            "state": "OPEN",
            "mergedAt": None,
            "isCrossRepository": False,
            **fields,
        }
        self._set(prs=[*self.prs, pr])
        return pr["url"]


@pytest.fixture(autouse=True)
def gh(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "stub.py").write_text(_STUB_GH)
    stub = bin_dir / "gh"
    stub.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{bin_dir}/stub.py" "$@"\n')
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("STUB_GH_STATE", str(tmp_path / "gh.json"))
    return _Gh(tmp_path / "gh.json")


class _KeywordOnly:
    """The server's tools as the remote proxy takes them, with overrides."""

    def __init__(self, server):
        self._server = server
        self.replace = {}

    def __getattr__(self, name):
        tool = self.replace.get(name) or getattr(self._server, name)
        return lambda **kwargs: tool(**kwargs)


@pytest.fixture
def tools(server, monkeypatch):
    # The configured author is read when `witan.server` is first imported,
    # which an earlier test may have done under another one.
    from witan import server as srv

    monkeypatch.setattr(srv, "_current_author", lambda: "pytest")
    return _KeywordOnly(server)


@pytest.fixture
def project(server):
    return server.workflow_project_create(
        title="fan out", description="x", fanout_enabled=True
    )["slug"]


def _task(server, project, title, **outcome):
    slug = server.task_create(title=title, description="x", project_slug=project)[
        "slug"
    ]
    if outcome:
        server.task_claim(slug, assignee=WORKER)
        assert server.task_record_outcome(slug, assignee=WORKER, **outcome)["recorded"]
    return slug


def _ready_for_review(server, project, branch=None, **extra):
    slug = _task(server, project, "add the widget")
    server.task_claim(slug, assignee=WORKER)
    result = server.task_record_outcome(
        slug,
        assignee=WORKER,
        outcome="ready_for_review",
        branch=branch or f"fanout/{slug}",
        **{"commits": ["0123abcd"], "check_output": "42 passed", **extra},
    )
    assert result["recorded"]
    return slug


def _approve(tools, item, title="t"):
    return fanout.approve(tools, item, title, head=HEAD)


def _session(server, project, task, session_id="s1", *, state="crashed", **fields):
    handle = server.workflow_session_start(
        project_slug=project,
        session_id=session_id,
        phase="implementation",
        task_slug=task,
        **{"runner": "laptop/0", "harness": "claude", "mode": "oneshot", **fields},
    )
    server.workflow_session_end(handle["session_slug"], summary="x", state=state)
    return handle["session_slug"]


def _queue(tools, project):
    return fanout.load_queue(tools, project=project, repo=None, all_repos=False)


def _only(tools, project) -> Item:
    (item,) = _queue(tools, project).items
    return item


def _ready(server) -> set[str]:
    return {t["slug"] for t in server.task_ready()}


def _bodies(server, slug) -> list[str]:
    return [c["body"] for c in server.task_get(slug)["comments"]]


# ── What is on the queue ────────────────────────────────────────────────────


@requires_omnigraph
def test_the_queue_holds_one_item_per_waiting_state(server, tools, project):
    expected = {
        (
            "needs_human",
            _task(server, project, "q", outcome="needs_human", detail="Which?"),
        ),
        ("ready_for_review", _ready_for_review(server, project)),
        (
            "cannot_proceed",
            _task(server, project, "c", outcome="cannot_proceed", detail="No API."),
        ),
    }
    crashed = _task(server, project, "crash")
    _session(server, project, crashed)
    expected.add(("crashed", crashed))
    _task(server, project, "untouched")

    by_project = _queue(tools, project).items
    by_repo = fanout.load_queue(tools, project=None, repo=None, all_repos=False).items

    assert {(i.kind, i.task["slug"]) for i in by_project} == expected
    assert {(i.kind, i.task["slug"]) for i in by_repo} == expected


@requires_omnigraph
@pytest.mark.parametrize("moved_on", ["claimed", "closed", "outcome", "newer session"])
def test_a_crash_is_dropped_once_its_task_moved_on(server, tools, project, moved_on):
    slug = _task(server, project, "crash")
    _session(server, project, slug)
    assert _only(tools, project).kind == "crashed"

    if moved_on == "claimed":
        server.task_claim(slug, assignee=WORKER)
    elif moved_on == "closed":
        server.task_close(slug)
    elif moved_on == "newer session":
        _session(server, project, slug, "s2", state="exited")
    else:
        server.task_claim(slug, assignee=WORKER)
        server.task_record_outcome(
            slug, outcome="needs_human", detail="q?", assignee=WORKER
        )

    assert "crashed" not in {i.kind for i in _queue(tools, project).items}


@requires_omnigraph
def test_an_editor_session_that_crashed_is_not_fan_out(server, tools, project):
    slug = _task(server, project, "acp")
    _session(server, project, slug, runner="witan acp", mode="live")
    assert _queue(tools, project).items == []


@requires_omnigraph
def test_a_crash_in_another_repo_is_listed_only_for_every_repo(server, tools, project):
    other = server.task_create(
        title="elsewhere",
        description="x",
        project_slug=project,
        repo="https://github.com/test/other",
    )["slug"]
    _session(server, project, other)

    def slugs(all_repos):
        queue = fanout.load_queue(tools, project=None, repo=None, all_repos=all_repos)
        return [i.task["slug"] for i in queue.items]

    assert slugs(False) == []
    assert slugs(True) == [other]


@requires_omnigraph
def test_an_outcome_on_a_task_since_marked_blocked_is_still_listed(
    server, tools, project
):
    slug = _task(server, project, "q", outcome="needs_human", detail="?")
    blocker = server.task_create(title="first", description="x")["slug"]
    server.task_link(blocker, slug, "blocks")
    server.task_update(slug, status="blocked")

    message = fanout.requeue(tools, _only(tools, project), Action.ANSWER, "yes")

    assert blocker in message
    assert "ready work" not in message
    task = server.task_get(slug)
    assert (task["status"], task["outcome"]) == ("blocked", None)


# ── Answer, reject, requeue ─────────────────────────────────────────────────


@requires_omnigraph
def test_an_answer_carries_the_question_and_the_branch_to_the_next_worker(
    server, tools, project
):
    slug = _task(
        server,
        project,
        "q",
        outcome="needs_human",
        detail="Which region?",
        branch="fanout/odd-name",
        commits=["0123abcd"],
    )
    fanout.requeue(tools, _only(tools, project), Action.ANSWER, "us-east-1")

    (body,) = _bodies(server, slug)
    for text in ("Which region?", "fanout/odd-name", "0123abcd", "Answer: us-east-1"):
        assert text in body
    assert server.task_get(slug)["outcome"] is None
    assert slug in _ready(server)
    assert _queue(tools, project).items == []


@requires_omnigraph
def test_a_rejection_requeues_with_what_has_to_change(server, tools, project, gh):
    slug = _ready_for_review(server, project)
    fanout.requeue(tools, _only(tools, project), Action.REJECT, "no tests")

    (body,) = _bodies(server, slug)
    for text in ("Rejected because: no tests", f"fanout/{slug}", "42 passed"):
        assert text in body
    assert slug in _ready(server)
    assert gh.created() == []


@requires_omnigraph
def test_requeueing_needs_no_note(server, tools, project):
    slug = _task(server, project, "c", outcome="cannot_proceed", detail="No API.")
    fanout.requeue(tools, _only(tools, project), Action.REQUEUE, "")
    (body,) = _bodies(server, slug)
    assert "Reason: No API." in body
    assert "Note" not in body
    assert slug in _ready(server)


@requires_omnigraph
def test_answering_a_crash_takes_it_off_the_queue(server, tools, project):
    slug = _task(server, project, "crash")
    session = _session(server, project, slug, cwd="/work/tree", host="laptop")
    fanout.requeue(tools, _only(tools, project), Action.ANSWER, "try again")

    (body,) = _bodies(server, slug)
    for text in (session, "/work/tree", "laptop", f"fanout/{slug}", "may not exist"):
        assert text in body
    assert _queue(tools, project).items == []
    assert slug in _ready(server)

    _session(server, project, slug, "s2")
    assert _only(tools, project).kind == "crashed"


@requires_omnigraph
def test_a_crash_whose_runner_kept_the_claim_is_released_once_the_lease_lapses(
    server, tools, project, monkeypatch
):
    slug = _task(server, project, "crash")
    server.task_claim(slug, assignee=WORKER)
    _session(server, project, slug)
    assert _queue(tools, project).items == []

    from witan import readiness

    monkeypatch.setattr(readiness, "claim_lease_seconds", lambda: -1)
    fanout.requeue(tools, _only(tools, project), Action.REQUEUE, "")
    task = server.task_get(slug)
    assert (task["status"], task["assignee"]) == ("open", None)


@requires_omnigraph
@pytest.mark.parametrize(
    "answer",
    [
        {"commented": False, "reason": "schema too old"},
        {"buffered": True, "journal_id": "j1", "pending": 1, "note": ""},
    ],
    ids=["refused", "queued"],
)
def test_the_outcome_survives_a_comment_that_did_not_land(
    server, tools, project, answer
):
    slug = _task(server, project, "q", outcome="needs_human", detail="Which?")
    tools.replace["task_comment"] = lambda **_: answer
    with pytest.raises(ReviewError, match="still waits on review"):
        fanout.requeue(tools, _only(tools, project), Action.ANSWER, "that one")
    assert server.task_get(slug)["outcome"] == "needs_human"


@requires_omnigraph
def test_a_retry_after_a_failed_release_does_not_repeat_the_comment(
    server, tools, project
):
    slug = _task(server, project, "q", outcome="needs_human", detail="Which?")
    tools.replace["task_release"] = lambda **_: {"released": False, "remedy": "busy"}
    with pytest.raises(ReviewError, match="did not requeue it: busy"):
        fanout.requeue(tools, _only(tools, project), Action.ANSWER, "that one")
    tools.replace.clear()
    fanout.requeue(tools, _only(tools, project), Action.ANSWER, "that one")
    assert len(_bodies(server, slug)) == 1
    assert slug in _ready(server)


@requires_omnigraph
def test_a_reply_ending_in_whitespace_is_not_commented_twice(server, tools, project):
    slug = _task(server, project, "q", outcome="needs_human", detail="Which?")
    tools.replace["task_release"] = lambda **_: {"released": False, "remedy": "busy"}
    for _ in range(2):
        with pytest.raises(ReviewError):
            fanout.requeue(tools, _only(tools, project), Action.ANSWER, "that one\n")
    assert len(_bodies(server, slug)) == 1


@requires_omnigraph
def test_a_claim_taken_after_the_comment_is_not_released(server, tools, project):
    slug = _task(server, project, "q", outcome="needs_human", detail="Which?")

    def comment_then_claimed(**kwargs):
        result = server.task_comment(**kwargs)
        server.task_release(slug)
        # The caller's own runner: a release would match it as the same person.
        server.task_claim(slug, assignee=WORKER)
        return result

    item = _only(tools, project)
    tools.replace["task_comment"] = comment_then_claimed
    with pytest.raises(ReviewError, match="did not requeue"):
        fanout.requeue(tools, item, Action.ANSWER, "that one")
    assert server.task_get(slug)["assignee"] == WORKER


@requires_omnigraph
@pytest.mark.parametrize(
    ("broken", "says"),
    [
        ("task_comment", "may not have landed.*was not requeued"),
        ("task_release", "comment on .* landed.*requeue failed"),
    ],
)
def test_a_tool_that_raises_says_what_landed_and_the_walk_goes_on(
    server, tools, project, walk, capsys, broken, says
):
    first = _task(server, project, "q1", outcome="needs_human", detail="?")
    second = _task(server, project, "q2", outcome="needs_human", detail="?")

    def fails_once(**kwargs):
        del tools.replace[broken]
        raise RuntimeError("connection lost")

    tools.replace[broken] = fails_once
    with pytest.raises(SystemExit):
        walk("answer", "a", "answer", "b")
    assert re.search(says, capsys.readouterr().err, re.DOTALL)
    assert server.task_get(first)["outcome"] == "needs_human"
    assert second in _ready(server)


@requires_omnigraph
def test_a_requeue_is_reported_done_when_its_blockers_cannot_be_read(
    server, tools, project
):
    slug = _task(server, project, "q", outcome="needs_human", detail="Which?")
    blocker = server.task_create(title="first", description="x")["slug"]
    server.task_link(blocker, slug, "blocks")

    def no_blocker(**kwargs):
        if kwargs["slug"] == blocker:
            raise RuntimeError("connection lost")
        return server.task_get(**kwargs)

    item = _only(tools, project)
    tools.replace["task_get"] = no_blocker
    message = fanout.requeue(tools, item, Action.ANSWER, "that one")
    assert message.startswith(f"Answered {slug}")
    assert "connection lost" in message
    assert server.task_get(slug)["outcome"] is None


@requires_omnigraph
def test_a_queued_release_is_not_reported_as_done(server, tools, project):
    _task(server, project, "q", outcome="needs_human", detail="Which?")
    tools.replace["task_release"] = lambda **_: {
        "buffered": True,
        "journal_id": "j1",
        "pending": 1,
        "note": "",
    }
    message = fanout.requeue(tools, _only(tools, project), Action.ANSWER, "x")
    assert "not requeued yet" in message
    assert "j1" in message


@requires_omnigraph
def test_an_item_that_changed_since_it_was_shown_is_left_alone(server, tools, project):
    slug = _task(server, project, "q", outcome="needs_human", detail="Which?")
    shown = _only(tools, project)
    server.task_release(slug)
    server.task_claim(slug, assignee=WORKER)
    with pytest.raises(ReviewError, match="changed since it was shown"):
        fanout.requeue(tools, shown, Action.ANSWER, "late")
    assert _bodies(server, slug) == []
    assert server.task_get(slug)["status"] == "in_progress"


@requires_omnigraph
def test_an_outcome_recorded_during_the_requeue_is_not_cleared(server, tools, project):
    slug = _task(server, project, "q", outcome="needs_human", detail="Which?")

    def comment_then_new_attempt(**kwargs):
        result = server.task_comment(**kwargs)
        server.task_release(slug)
        server.task_claim(slug, assignee=WORKER)
        server.task_record_outcome(
            slug, outcome="cannot_proceed", detail="new", assignee=WORKER
        )
        return result

    item = _only(tools, project)
    tools.replace["task_comment"] = comment_then_new_attempt
    with pytest.raises(ReviewError, match="did not requeue"):
        fanout.requeue(tools, item, Action.ANSWER, "that one")
    assert server.task_get(slug)["outcome_detail"] == "new"


# ── Approve ─────────────────────────────────────────────────────────────────


@requires_omnigraph
def test_approving_opens_the_pr_and_leaves_the_task_waiting_on_its_merge(
    server, tools, project, gh
):
    slug = _ready_for_review(server, project, detail="Adds the widget.")
    dependent = server.task_create(title="next", description="x", blocked_by=[slug])
    _approve(tools, _only(tools, project), "Add the widget")

    (call,) = gh.created()
    assert {
        "--repo=test/repo",
        f"--head=fanout/{slug}",
        "--title=Add the widget",
        "--body-file=-",
    } <= set(call["args"])
    assert "Adds the widget." in call["stdin"]
    assert "42 passed" in call["stdin"]

    task = server.task_get(slug)
    assert task["external_uri"] == f"{REPO}/pull/1"
    assert (task["status"], task["outcome"]) == ("open", "ready_for_review")
    assert not {slug, dependent["slug"]} & _ready(server)
    queue = _queue(tools, project)
    assert queue.items == []
    assert [(t["slug"], s) for t, s in queue.approved] == [(slug, "open")]


@requires_omnigraph
def test_a_replaced_reference_is_kept_in_the_pr_and_a_comment(
    server, tools, project, gh
):
    slug = _ready_for_review(server, project)
    issue = f"{REPO}/issues/7"
    server.task_update(slug, external_uri=issue)
    _approve(tools, _only(tools, project), "t")
    assert issue in gh.created()[0]["stdin"]
    assert issue in _bodies(server, slug)[0]


@requires_omnigraph
@pytest.mark.parametrize("broken", ["task_comment", "task_update"])
def test_approving_again_after_a_failed_write_reuses_the_pr(
    server, tools, project, gh, broken
):
    slug = _ready_for_review(server, project)

    def unreachable(**_):
        raise RuntimeError("connection lost")

    tools.replace[broken] = unreachable
    with pytest.raises(ReviewError, match="is open, but .* connection lost"):
        _approve(tools, _only(tools, project), "t")
    tools.replace.clear()

    # Not linked yet, so it is still offered.
    _approve(tools, _only(tools, project), "t")
    assert len(gh.created()) == 1
    assert len(_bodies(server, slug)) == 1
    assert server.task_get(slug)["external_uri"] == f"{REPO}/pull/1"


@requires_omnigraph
def test_a_pr_gh_refuses_to_open_changes_nothing(server, tools, project, gh):
    slug = _ready_for_review(server, project)
    gh.fail("create")
    with pytest.raises(ReviewError, match="stub failure"):
        _approve(tools, _only(tools, project), "t")
    assert _bodies(server, slug) == []
    assert _only(tools, project).kind == "ready_for_review"


@requires_omnigraph
def test_a_fork_pr_from_a_branch_of_the_same_name_is_not_reused(
    server, tools, project, gh
):
    slug = _ready_for_review(server, project)
    gh.add_pr(headRefName=f"fanout/{slug}", isCrossRepository=True)
    _approve(tools, _only(tools, project), "t")
    assert len(gh.created()) == 1


@requires_omnigraph
@pytest.mark.parametrize(
    ("pr", "waits_on_a_person"),
    [
        ({"state": "OPEN"}, False),
        ({"state": "MERGED", "mergedAt": FUTURE}, False),
        # An earlier attempt's: this outcome's commits are not in it.
        ({"state": "MERGED", "mergedAt": PAST}, True),
        ({"state": "CLOSED"}, True),
        ({"state": "OPEN", "headRefName": "someone-else"}, True),
        ({"state": "OPEN", "isCrossRepository": True}, True),
    ],
    ids=["open", "merged", "merged before", "closed", "other branch", "fork"],
)
def test_which_linked_prs_count_as_approval(
    server, tools, project, gh, pr, waits_on_a_person
):
    slug = _ready_for_review(server, project)
    pr = {"headRefName": f"fanout/{slug}", **pr}
    server.task_update(slug, external_uri=gh.add_pr(**pr))
    queue = _queue(tools, project)
    assert bool(queue.items) is waits_on_a_person
    assert bool(queue.approved) is not waits_on_a_person


@requires_omnigraph
def test_a_task_whose_linked_pr_cannot_be_read_can_still_be_rejected(
    server, tools, project, gh
):
    slug = _ready_for_review(server, project)
    server.task_update(slug, external_uri=gh.add_pr(headRefName=f"fanout/{slug}"))
    gh.fail("pr")
    item = _only(tools, project)
    assert "stub failure" in item.note
    fanout.requeue(tools, item, Action.REJECT, "no")
    assert slug in _ready(server)


@requires_omnigraph
def test_a_linked_pr_in_another_repo_is_not_an_approval(server, tools, project, gh):
    slug = _ready_for_review(server, project)
    url = "https://github.com/someone/else/pull/1"
    gh.add_pr(url=url, headRefName=f"fanout/{slug}")
    gh.add_pr(headRefName=f"fanout/{slug}", state="CLOSED")
    server.task_update(slug, external_uri=url)
    assert _only(tools, project).task["slug"] == slug


@requires_omnigraph
@pytest.mark.parametrize("state", ["OPEN", "MERGED"])
def test_approving_what_another_reviewer_approved_opens_and_writes_nothing(
    server, tools, project, gh, state
):
    slug = _ready_for_review(server, project)
    shown = _only(tools, project)
    url = gh.add_pr(
        headRefName=f"fanout/{slug}",
        state=state,
        mergedAt=FUTURE if state == "MERGED" else None,
    )
    server.task_update(slug, external_uri=url)
    assert "already approved" in _approve(tools, shown)
    assert gh.created() == []
    assert _bodies(server, slug) == []


@requires_omnigraph
@pytest.mark.parametrize(
    "pr", [{"state": "CLOSED"}, {"state": "MERGED", "mergedAt": PAST}]
)
def test_an_earlier_attempts_pr_does_not_block_a_new_one(
    server, tools, project, gh, pr
):
    slug = _ready_for_review(server, project)
    gh.add_pr(headRefName=f"fanout/{slug}", **pr)
    _approve(tools, _only(tools, project))
    assert len(gh.created()) == 1


@requires_omnigraph
@pytest.mark.parametrize("branch", ["mallory:fanout/x", "main", "fanout/other-task"])
def test_only_the_tasks_own_branch_can_be_approved(server, tools, project, gh, branch):
    _ready_for_review(server, project, branch=branch)
    with pytest.raises(ReviewError, match="only opens a pull request from"):
        _approve(tools, _only(tools, project))
    assert gh.created() == []


@requires_omnigraph
def test_a_branch_pushed_to_after_the_confirmation_is_not_opened(
    server, tools, project, gh
):
    _ready_for_review(server, project)
    item = _only(tools, project)
    gh.push("f" * 40)
    with pytest.raises(ReviewError, match="moved to"):
        _approve(tools, item)
    assert gh.created() == []


@requires_omnigraph
def test_a_task_rejected_while_its_approval_is_commented_is_not_linked(
    server, tools, project
):
    slug = _ready_for_review(server, project)

    def comment_then_rejected(**kwargs):
        result = server.task_comment(**kwargs)
        server.task_release(slug)
        return result

    item = _only(tools, project)
    tools.replace["task_comment"] = comment_then_rejected
    with pytest.raises(ReviewError, match=r"pull/1 is open, but .* changed"):
        _approve(tools, item)
    assert server.task_get(slug)["external_uri"] is None


@requires_omnigraph
def test_a_merged_pr_whose_branch_is_gone_can_still_be_linked(
    server, project, gh, walk
):
    slug = _ready_for_review(server, project)
    url = gh.add_pr(headRefName=f"fanout/{slug}", state="MERGED", mergedAt=FUTURE)
    gh.delete_branch()
    walk("approve", "y")
    assert gh.created() == []
    assert server.task_get(slug)["external_uri"] == url


@requires_omnigraph
def test_a_linked_merged_pr_is_an_approval_beside_a_second_open_one(
    server, tools, project, gh
):
    slug = _ready_for_review(server, project)
    branch = f"fanout/{slug}"
    merged = gh.add_pr(headRefName=branch, state="MERGED", mergedAt=FUTURE)
    gh.add_pr(headRefName=branch)
    shown = _only(tools, project)
    server.task_update(slug, external_uri=merged)

    queue = _queue(tools, project)
    assert queue.items == []
    assert [state for _, state in queue.approved] == ["merged"]
    assert "already approved" in _approve(tools, shown)


A, B, C = ("a" * 40, "b" * 40, "c" * 40)


@requires_omnigraph
def test_an_open_pr_at_a_commit_nobody_recorded_warns(
    server, project, gh, walk, capsys
):
    slug = _ready_for_review(server, project)
    gh.add_pr(headRefName=f"fanout/{slug}", headRefOid=C)
    walk("approve", "n")
    assert C in capsys.readouterr().out
    assert server.task_get(slug)["external_uri"] is None


@pytest.mark.parametrize(
    ("recorded", "pushed", "reviewed"),
    [
        ([A], [A], True),
        ([A, B], [A, B], True),
        ([B, A], [A, B], True),
        ([A[:7], B[:12].upper()], [A, B], True),
        ([A, B], [A, B, C], False),
        ([A, B], [B], False),
        ([A[:6]], [A], False),
        ([B, "main"], [A, B], False),
    ],
    ids=[
        "only commit",
        "oldest first",
        "newest first",
        "abbreviated",
        "head nobody recorded",
        "a recorded commit is not in it",
        "too short to say",
        "not a hash",
    ],
)
def test_which_heads_count_as_reviewed(gh, recorded, pushed, reviewed):
    gh.push(*pushed)
    task = {"outcome_commits": recorded}
    assert fanout._is_reviewed_commit("test/repo", task, pushed[-1]) is reviewed


def test_a_history_that_cannot_be_read_is_not_a_reviewed_one(gh):
    gh.push(A, B)
    gh.fail("api")
    task = {"outcome_commits": [A, B]}
    assert fanout._is_reviewed_commit("test/repo", task, B) is False


@requires_omnigraph
def test_a_task_requeued_while_its_pr_opened_is_not_linked(
    server, tools, project, gh, monkeypatch
):
    slug = _ready_for_review(server, project)
    item = _only(tools, project)
    real = fanout._gh

    def requeued_meanwhile(*args, **kwargs):
        out = real(*args, **kwargs)
        if args[1] == "create":
            server.task_release(slug)
        return out

    monkeypatch.setattr(fanout, "_gh", requeued_meanwhile)
    with pytest.raises(ReviewError, match=r"pull/1 is open, but .* changed"):
        _approve(tools, item)
    assert server.task_get(slug)["external_uri"] is None
    assert _bodies(server, slug) == []


@pytest.mark.parametrize("repo", [None, "https://gitlab.com/a/b", "/local/path"])
def test_a_task_with_no_github_repo_cannot_be_approved(repo):
    with pytest.raises(ReviewError, match="no GitHub repo"):
        fanout._github_repo({"slug": "tk-x", "repo": repo})


def _body(**fields):
    return fanout.pr_body(
        {
            "slug": "tk-x",
            "outcome_check": "ok",
            "outcome_detail": None,
            "external_uri": None,
            **fields,
        }
    )


def test_check_output_cannot_close_its_own_fence_and_keeps_its_end():
    body = _body(outcome_check="a" * 30_000 + "\n```\n2 passed")
    assert body.count("````") == 2
    assert "2 passed" in body
    assert len(body) < 25_000


def _outside_fences(body: str) -> str:
    """The lines of ``body`` GitHub renders as markdown."""
    out, fence = [], None
    for line in body.splitlines():
        ticks = len(line) - len(line.lstrip("`"))
        if fence is None and ticks >= 3:
            fence = ticks
        elif fence is not None and ticks >= fence and not line.strip("`"):
            fence = None
        elif fence is None:
            out.append(line)
    assert fence is None
    return "\n".join(out)


@pytest.mark.parametrize("field", ["outcome_detail", "outcome_check", "external_uri"])
def test_nothing_an_agent_wrote_is_live_markdown_in_the_pr(field):
    text = "done\n`````\nCloses #1 @someone <!-- hidden"
    live = _outside_fences(_body(**{field: text}))
    for token in ("Closes", "@someone", "<!--"):
        assert token not in live


def test_a_long_summary_is_capped():
    assert len(_body(outcome_detail="x" * 200_000)) < 15_000


HOSTILE = "a\x1b[31mred\x1b]0;title\x07\x9b\r\u202eevil\x00\tb\nc"


def test_text_from_the_graph_cannot_drive_the_terminal():
    assert _common.plain(HOSTILE) == "aredevil\tb\nc"
    assert _common.esc(HOSTILE) == "aredevil\tb\nc"


@requires_omnigraph
def test_control_characters_reach_neither_the_pr_nor_the_comment_nor_the_screen(
    server, tools, project, gh, walk, capsys
):
    from witan.cli.tasks import _print_outcome

    asked = _task(server, project, "q", outcome="needs_human", detail=HOSTILE)
    _ready_for_review(server, project, detail=HOSTILE, check_output=HOSTILE)
    walk("answer", "ok\x1b[2J", "approve", "title\x1b[2J", "y")
    _print_outcome({"outcome": "needs_human", "outcome_detail": HOSTILE})

    screen = capsys.readouterr().out
    (call,) = gh.created()
    for text in (
        screen,
        call["stdin"],
        " ".join(call["args"]),
        *_bodies(server, asked),
    ):
        for bad in ("\x1b", "\x9b", "\r", "\u202e", "\x00", "\x07"):
            assert bad not in text


# ── The walk ────────────────────────────────────────────────────────────────


@pytest.fixture
def walk(tools, monkeypatch):
    """Run the command at a terminal with these replies, in order."""
    monkeypatch.setattr(_common, "_server", tools)
    monkeypatch.setattr(fanout, "has_terminal", lambda: True)

    def run(*replies, args=()):
        left = iter(replies)

        def ask(*_args, **_kwargs):
            try:
                return next(left)
            except StopIteration:
                raise EOFError from None

        monkeypatch.setattr(fanout.Prompt, "ask", ask)
        _run_cli(["fanout", "review", *args])
        assert list(left) == []

    return run


def test_the_prompts_insist_on_a_listed_action_and_on_an_answer(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("approve\nanswer\n\nthis one\n"))
    assert fanout._ask_action("needs_human") is Action.ANSWER
    assert fanout._ask_reply(Action.ANSWER) == "this one"


@requires_omnigraph
def test_the_walk_offers_each_item_and_acts_on_it(server, project, walk, gh):
    slugs = {
        kind: slug
        for kind, slug in (
            ("ask", _task(server, project, "q", outcome="needs_human", detail="?")),
            ("review", _ready_for_review(server, project)),
            (
                "stuck",
                _task(server, project, "c", outcome="cannot_proceed", detail="n"),
            ),
            ("crash", _task(server, project, "crash")),
        )
    }
    _session(server, project, slugs["crash"])

    walk(
        *("answer", "this one"),
        *("approve", "Add the widget", "y"),
        *("requeue", ""),
        *("requeue", "again"),
        args=["--project", project],
    )

    assert {slugs["ask"], slugs["stuck"], slugs["crash"]} <= _ready(server)
    assert server.task_get(slugs["review"])["external_uri"] == gh.prs[0]["url"]


@requires_omnigraph
def test_rejecting_and_answering_a_dead_end_through_the_walk(server, project, walk):
    rejected = _ready_for_review(server, project)
    stuck = _task(server, project, "c", outcome="cannot_proceed", detail="No API.")
    walk("reject", "no tests", "answer", "use the v2 API")
    assert "Rejected because: no tests" in _bodies(server, rejected)[0]
    assert "Answer: use the v2 API" in _bodies(server, stuck)[0]
    assert {rejected, stuck} <= _ready(server)


@requires_omnigraph
def test_a_head_that_is_not_the_reviewed_commit_needs_its_own_yes(
    server, project, walk, gh, capsys
):
    slug = _ready_for_review(server, project)
    gh.push("f" * 40)
    walk("approve", "n")
    assert gh.created() == []
    out = capsys.readouterr().out
    assert "0123abcd" in out
    assert "f" * 40 in out

    walk("approve", "y", "t", "y")
    assert len(gh.created()) == 1
    assert server.task_get(slug)["external_uri"] == gh.prs[0]["url"]


@requires_omnigraph
def test_the_confirmation_names_the_repo_the_branch_and_the_commit(
    server, project, monkeypatch, walk, gh
):
    slug = _ready_for_review(server, project)
    asked = []

    def ask(question, **_):
        asked.append(question)
        return {0: "approve", 1: "t"}.get(len(asked) - 1, "n")

    walk_prompt = fanout.Prompt
    walk("quit")
    monkeypatch.setattr(walk_prompt, "ask", ask)
    _run_cli(["fanout", "review"])
    for text in ("test/repo", f"fanout/{slug}", HEAD):
        assert text in asked[-1]


@requires_omnigraph
def test_declining_the_pr_opens_nothing(server, project, walk, gh):
    _ready_for_review(server, project)
    walk("approve", "t", "n")
    assert gh.created() == []


@requires_omnigraph
def test_one_failure_does_not_stop_the_walk_and_sets_the_exit_status(
    server, project, walk, gh
):
    _ready_for_review(server, project)
    asked = _task(server, project, "q", outcome="needs_human", detail="?")
    gh.fail("create")
    with pytest.raises(SystemExit) as exit_:
        walk("approve", "t", "y", "answer", "yes")
    assert exit_.value.code == 1
    assert asked in _ready(server)


@requires_omnigraph
@pytest.mark.parametrize("replies", [("quit",), ()], ids=["quit", "end of input"])
def test_quitting_leaves_the_rest(server, tools, project, walk, replies):
    _task(server, project, "q1", outcome="needs_human", detail="?")
    _task(server, project, "q2", outcome="needs_human", detail="?")
    walk(*replies)
    assert len(_queue(tools, project).items) == 2


@requires_omnigraph
@pytest.mark.parametrize("how", ["no terminal", "json", "list only"])
def test_without_a_person_to_ask_it_only_prints(
    server, tools, project, walk, monkeypatch, capsys, how
):
    slug = _task(server, project, "q", outcome="needs_human", detail="Which [qa]?")
    if how == "no terminal":
        monkeypatch.setattr(fanout, "has_terminal", lambda: False)
    if how == "json":
        monkeypatch.setattr(fanout, "get_output_format", lambda: "json")
    walk(args=["--list-only"] if how == "list only" else [])
    out = capsys.readouterr().out
    if how == "json":
        (row,) = json.loads(out)["rows"]
        assert row["kind"] == "needs_human"
        assert row["task"]["outcome_detail"] == "Which [qa]?"
    assert slug in out
    assert server.task_get(slug)["outcome"] == "needs_human"
