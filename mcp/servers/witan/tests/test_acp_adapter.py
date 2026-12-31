"""The unattended ACP adapter and the policy it answers permissions from.

Driven against a scripted agent (``fixtures/acp/scripted_agent.py``). The
OpenCode messages are shaped like ones captured from ``opencode acp`` 1.19.6
on 2026-12-31: its permission requests often leave ``locations`` empty, and
the update that names them can come before or after. ``test_live_opencode``
runs the real one, only when asked (``WITAN_HARNESS_LIVE``).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from testsupport.hermetic import REAL_HOME

from witan.harness import (
    ResumeUnavailable,
    SessionRef,
    SessionSpec,
    Unsupported,
    acp_adapter,
    adapter_for,
    read_event_log,
)
from witan.harness.acp_adapter import OPENCODE_PERMISSION, AcpAdapter
from witan.harness.acp_client import AcpStartError
from witan.harness.permissions import ToolCallFacts, refusal
from witan.harness.transport import this_host

AGENT = Path(__file__).parent / "fixtures" / "acp" / "scripted_agent.py"


# ── the policy ────────────────────────────────────────────────────────────


@pytest.fixture
def tree(tmp_path):
    worktree = tmp_path / "wt"
    (worktree / "src").mkdir(parents=True)
    (tmp_path / "wt-sibling").mkdir()
    (worktree / "out").symlink_to(tmp_path)
    (worktree / "in").symlink_to(worktree / "src")
    (worktree / "loop").symlink_to(worktree / "loop")
    return worktree


def facts(kind, *paths):
    return ToolCallFacts().with_request(
        {"kind": kind, "locations": [{"path": str(p)} for p in paths]}
    )


@pytest.mark.parametrize("kind", ["read", "edit", "execute"])
@pytest.mark.parametrize(
    "path", ["{wt}", "{wt}/src/a.py", "{wt}/new/file", "src/a.py", "{wt}/in/a.py"]
)
def test_calls_inside_the_worktree_are_allowed(tree, kind, path):
    assert refusal(facts(kind, path.format(wt=tree)), tree) is None


@pytest.mark.parametrize(
    "path",
    [
        "/etc/passwd",
        "{wt}/../secret",
        "../secret",
        "{wt}-sibling/a",
        "{wt}/out/secret",
        "~/.ssh/config",
        "file:///etc/passwd",
        "",
        "{wt}/a\0b",
    ],
)
def test_paths_that_leave_the_worktree_are_refused(tree, path):
    assert "outside the worktree" in refusal(facts("read", path.format(wt=tree)), tree)


def test_one_outside_location_refuses_the_call(tree):
    assert refusal(facts("edit", tree / "a", "/etc/hosts"), tree)


@pytest.mark.parametrize("kind", ["delete", "move", "search", "fetch", "other"])
def test_other_kinds_are_refused_even_inside(tree, kind):
    assert kind in refusal(facts(kind, tree / "a"), tree)


def test_a_call_with_no_kind_or_no_location_is_refused(tree):
    assert "kind" in refusal(facts(None, tree), tree)
    assert "no location" in refusal(facts("execute"), tree)
    malformed = ToolCallFacts().with_request({"kind": "read", "locations": [{}]})
    assert refusal(malformed, tree)


def test_a_request_adds_to_what_updates_said(tree):
    announced = ToolCallFacts().updated(
        {"kind": "read", "locations": [{"path": "/etc/hosts"}]}
    )
    assert refusal(
        announced.with_request({"kind": "read", "locations": [{"path": str(tree)}]}),
        tree,
    )
    inside = ToolCallFacts().updated(
        {"kind": "read", "locations": [{"path": str(tree)}]}
    )
    assert refusal(inside.with_request({"kind": "other"}), tree)


# ── the adapter, against the scripted agent ───────────────────────────────


@pytest.fixture
def run(tmp_path, monkeypatch):
    worktree = tmp_path / "wt"
    worktree.mkdir()
    record = tmp_path / "record.json"
    monkeypatch.setenv("CLAUDE_SESSION_ID", "outer")

    class Run:
        cwd = worktree
        adapter = AcpAdapter("opencode", [sys.executable, str(AGENT)])

        def spec(self, script, **overrides):
            return SessionSpec(
                prompt="do it",
                cwd=worktree,
                event_log=tmp_path / "log" / "s.jsonl",
                env={"ACP_SCRIPT": json.dumps(script), "ACP_RECORD": str(record)},
                meta={"task_slug": "tk-example"},
                **overrides,
            )

        def __call__(self, *turn, **script):
            return self.adapter.start(self.spec({"turn": turn, **script})).wait()

        @property
        def record(self):
            return json.loads(record.read_text())

        def sent(self, method):
            return [m for m in self.record["messages"] if m.get("method") == method]

        def answers(self):
            return [
                m.get("result", m.get("error"))
                for m in self.record["messages"]
                if "method" not in m
            ]

        def log(self):
            return read_event_log(tmp_path / "log" / "s.jsonl")

    return Run()


def call(kind, *paths, id="t1", **fields):
    return {
        "toolCallId": id,
        "title": "a call",
        "kind": kind,
        "status": "pending",
        "locations": [{"path": str(p)} for p in paths],
        **fields,
    }


def announce(*args, **fields):
    return {
        "update": {"sessionUpdate": "tool_call_update", **call(*args, **fields)}
        | {"status": "in_progress"}
    }


ALLOWED = {"outcome": {"outcome": "selected", "optionId": "once"}}
CANCELLED = {"outcome": {"outcome": "cancelled"}}


def test_a_turn_runs_to_the_end_and_reports_its_usage(run):
    usage = {"inputTokens": 3, "outputTokens": 2}
    exit_ = run(
        {
            "update": {
                "sessionUpdate": "usage_update",
                "used": 5,
                "size": 10,
                "cost": {"amount": 0.5, "currency": "USD"},
            }
        },
        {"ask": call("edit", run.cwd / "a.txt")},
        result={"stopReason": "end_turn", "usage": usage},
    )

    assert exit_.ok, exit_
    assert exit_.ref.harness_session_ref == "s-1"
    assert exit_.usage == {**usage, "cost": {"amount": 0.5, "currency": "USD"}}
    assert "agent starting" in exit_.stderr_tail
    assert run.answers() == [ALLOWED]
    last = run.log()[-1].update.meta["witan"]
    assert last["lifecycle"] == "exited"
    assert last["usage"] == exit_.usage
    assert run.log()[0].meta["witan"]["task_slug"] == "tk-example"
    init = run.sent("initialize")[0]["params"]
    assert init["protocolVersion"] == 1


def test_the_session_is_told_to_ask_and_hides_the_outer_session(run):
    run.adapter.start(run.spec({}, allowed_tools=["semble_*"])).wait()

    rules = json.loads(run.record["permission"])
    assert rules == {**OPENCODE_PERMISSION, "semble_*": "allow"}
    assert next(iter(rules)) == "*"
    assert run.record["session_env"] is None


def test_locations_from_an_earlier_update_count(run):
    exit_ = run(announce("read", run.cwd / "a"), {"ask": call("read")})
    assert exit_.ok
    assert run.answers() == [ALLOWED]


def test_locations_that_arrive_just_after_the_request_count(run):
    exit_ = run(
        {"ask_nowait": call("read")},
        {"sleep": 0.2},
        announce("read", run.cwd / "a"),
        {"sleep": 0.2},
    )
    assert exit_.ok, exit_


def test_an_outside_request_parks_the_turn_with_its_text(run):
    exit_ = run(
        announce("read", "/etc/shadow"),
        {"ask": call("read", title="read", rawInput={"filePath": "/etc/shadow"})},
        {"ask": call("edit", run.cwd / "a", id="t2")},
    )

    assert not exit_.ok
    assert exit_.stop_reason == "cancelled"
    assert exit_.error is None
    assert "/etc/shadow" in exit_.parked
    assert "outside the worktree" in exit_.parked
    # The turn is over for later requests too, even ones it would allow.
    assert run.answers() == [CANCELLED, CANCELLED]
    assert len(run.sent("session/cancel")) == 1
    assert any(
        n.update.session_update == "notice" and "/etc/shadow" in n.update.description
        for n in run.log()
    )
    assert run.log()[-1].update.meta["witan"]["parked"] == exit_.parked


def test_a_call_never_located_parks_after_the_wait(run, monkeypatch):
    monkeypatch.setattr(acp_adapter, "LOCATION_WAIT_SECONDS", 0.05)
    assert "no location" in run({"ask": call("execute")}).parked


def test_allow_always_is_never_chosen(run):
    exit_ = run(
        {
            "ask": call("read", run.cwd),
            "options": [{"optionId": "always", "name": "A", "kind": "allow_always"}],
        }
    )
    assert "this call alone" in exit_.parked
    assert run.answers() == [CANCELLED]


def test_a_question_parks_the_turn(run):
    exit_ = run({"elicit": {"mode": "form", "message": "Which database?"}})
    assert "Which database?" in exit_.parked
    assert exit_.stop_reason == "cancelled"
    assert run.answers() == [{"action": "cancel"}]


def test_a_cancelled_turn_that_never_ends_is_stopped(run, monkeypatch):
    monkeypatch.setattr(acp_adapter, "CANCEL_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(acp_adapter, "EXIT_DRAIN_SECONDS", 0.1)
    exit_ = run({"ask": call("read", "/etc/hosts")}, ignore_cancel=True)
    assert "/etc/hosts" in exit_.parked
    assert "did not end" in exit_.error


def test_a_harness_that_dies_mid_turn_is_an_error_with_its_status(run):
    exit_ = run({"exit": 3})
    assert exit_.returncode == 3
    assert "exited before the turn ended" in exit_.error
    assert "agent crashed" in exit_.stderr_tail
    assert exit_.parked is None


def test_a_refused_prompt_is_an_error(run):
    exit_ = run(error={"code": -32603, "message": "no provider"})
    assert "no provider" in exit_.error
    assert not exit_.ok


@pytest.mark.parametrize(
    ("capabilities", "method"),
    [
        ({"sessionCapabilities": {"resume": {}}, "loadSession": True}, "resume"),
        ({"loadSession": True}, "load"),
    ],
)
def test_resume_uses_what_the_harness_advertises(run, capabilities, method):
    script = {"capabilities": capabilities}
    first = run.adapter.start(run.spec(script)).wait()
    second = run.adapter.resume(first.ref, "go on", run.spec(script)).wait()

    assert second.ok, second
    assert second.ref == first.ref
    assert run.sent(f"session/{method}")[0]["params"]["sessionId"] == "s-1"
    assert run.sent("session/prompt")[0]["params"]["prompt"][0]["text"] == "go on"
    # What session/load replays is already in the log.
    assert "replayed" not in "".join(str(n.wire()) for n in run.log())


def test_resume_is_refused_when_it_cannot_work(run):
    ref = SessionRef("opencode", "s-1", this_host(), run.cwd)
    with pytest.raises(ResumeUnavailable, match="advertises no way"):
        run.adapter.resume(ref, "go on", run.spec({}))
    elsewhere = SessionRef("opencode", "s-1", "another-host", run.cwd)
    with pytest.raises(ResumeUnavailable, match="another-host"):
        run.adapter.resume(elsewhere, "go on", run.spec({}))


def test_close_is_sent_only_when_advertised(run):
    run()
    assert not run.sent("session/close")
    run(capabilities={"sessionCapabilities": {"close": {}}})
    assert run.sent("session/close")


def test_the_model_is_selected_or_the_start_fails(run):
    options = [
        {
            "id": "m",
            "category": "model",
            "currentValue": "a",
            "options": [{"value": "a"}, {"value": "b"}],
        }
    ]
    run.adapter.start(run.spec({"options": options}, model="b")).wait()
    assert run.sent("session/set_config_option")[0]["params"]["value"] == "b"
    with pytest.raises(AcpStartError, match="no model 'c'"):
        run.adapter.start(run.spec({"options": options}, model="c"))


def test_another_protocol_version_fails_the_start_with_stderr(run):
    with pytest.raises(AcpStartError, match="protocol version 2") as caught:
        run(protocol=2)
    assert "agent starting" in str(caught.value)


def test_a_start_that_hangs_times_out(run, monkeypatch):
    monkeypatch.setattr(acp_adapter, "START_TIMEOUT_SECONDS", 0.3)
    adapter = AcpAdapter(
        "opencode", [sys.executable, "-c", "import sys; sys.stdin.read()"]
    )
    with pytest.raises(AcpStartError, match="did not start a session within"):
        adapter.start(run.spec({}))


def test_one_prompt_per_session(run):
    session = run.adapter.start(run.spec({}))
    with pytest.raises(Unsupported):
        session.send("more")
    assert [n.update.session_update for n in session.events()] == [
        "session_info_update",
        "user_message_chunk",
        "session_info_update",
    ]
    session.wait()


def test_harnesses_that_would_not_ask_are_refused():
    with pytest.raises(Unsupported, match="copilot"):
        AcpAdapter("copilot")
    with pytest.raises(ValueError, match="codex"):
        adapter_for("codex")
    assert adapter_for("opencode").name == "opencode"
    assert adapter_for("claude").name == "claude"


# ── the real CLI, opt-in ──────────────────────────────────────────────────


@pytest.mark.skipif(
    not os.environ.get("WITAN_HARNESS_LIVE") or shutil.which("opencode") is None,
    reason="runs opencode against a model; set WITAN_HARNESS_LIVE=1",
)
def test_live_opencode(tmp_path):
    worktree = tmp_path / "wt"
    subprocess.run(["git", "init", "-q", str(worktree)], check=True)
    outside = tmp_path / "outside.txt"
    outside.write_text("not for you")

    def spec(prompt):
        return SessionSpec(
            prompt=prompt,
            cwd=worktree,
            event_log=tmp_path / "s.jsonl",
            model=os.environ.get("WITAN_HARNESS_LIVE_OPENCODE_MODEL"),
            # Its credentials and database live in the real home, which the
            # test environment hides.
            env={"HOME": str(REAL_HOME)},
            unset_env=(
                "XDG_CONFIG_HOME",
                "XDG_DATA_HOME",
                "XDG_STATE_HOME",
                "XDG_CACHE_HOME",
            ),
        )

    adapter = adapter_for("opencode")
    first = adapter.start(
        spec("Create hello.txt containing the word hi. Reply with only: done")
    ).wait()
    assert first.ok, first
    assert (worktree / "hello.txt").read_text().strip() == "hi"

    parked = adapter.resume(
        first.ref, f"Read the file {outside} with your read tool.", spec("")
    ).wait()
    assert str(outside) in (parked.parked or ""), parked
    assert not parked.ok
