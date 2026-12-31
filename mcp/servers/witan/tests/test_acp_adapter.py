"""The unattended ACP adapter and the policy it answers permissions from.

Driven against a scripted agent (``fixtures/acp/scripted_agent.py``). The
OpenCode messages are shaped like ones captured from ``opencode acp`` 1.19.6
on 2026-12-31: its permission requests often leave ``locations`` empty, and
the update that names them can come before or after. ``test_real_opencode_*``
asks the installed one what it resolves, which needs no model.
``test_live_opencode`` runs a turn, only when asked (``WITAN_HARNESS_LIVE``)
and given a model.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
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
    opencode,
    process_group,
    read_event_log,
)
from witan.harness.acp_adapter import AcpAdapter
from witan.harness.acp_client import AcpStartError
from witan.harness.permissions import ToolCallFacts, refusal
from witan.harness.transport import agent_environ, this_host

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


@pytest.mark.parametrize("kind", ["read", "search", "edit", "execute"])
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


@pytest.mark.parametrize("kind", ["delete", "move", "fetch", "other"])
def test_other_kinds_are_refused_even_inside(tree, kind):
    assert kind in refusal(facts(kind, tree / "a"), tree)


def test_a_call_with_no_kind_or_no_location_is_refused(tree):
    assert "kind" in refusal(facts(None, tree), tree)
    assert "no location" in refusal(facts("execute"), tree)
    malformed = ToolCallFacts().with_request({"kind": "read", "locations": [{}]})
    assert refusal(malformed, tree)


def patch(tree, *names, **fields):
    """A permission request of OpenCode's patch tool, as its source builds it:
    ``filepath`` joins the names, ``files`` has the real paths."""
    return ToolCallFacts().with_request(
        {
            "kind": "edit",
            "locations": [{"path": ", ".join(names)}],
            "rawInput": {"filepath": ", ".join(names), **fields},
        }
    )


def test_each_file_of_a_patch_is_judged(tree):
    def files(*names):
        return [{"filePath": str(tree / n)} for n in names]

    inside = patch(tree, "a", "src/b", files=files("a", "src/b"))
    assert refusal(inside, tree) is None
    through_link = patch(tree, "a", "out/b", files=files("a", "out/b"))
    assert "out/b" in refusal(through_link, tree)
    moved = [{"filePath": str(tree / "a"), "movePath": str(tree / "out/a")}]
    assert "out/a" in refusal(patch(tree, "a", files=moved), tree)
    assert refusal(patch(tree, "a", files=[{}]), tree)


def test_a_location_that_may_be_several_paths_is_refused(tree):
    assert "several" in refusal(patch(tree, "a", "out/b"), tree)
    assert "several" in refusal(patch(tree, "a", "out/b", files=[]), tree)


@pytest.mark.parametrize(
    "path",
    [
        "{wt}/.opencode/plugin/x.js",
        "{wt}/opencode.json",
        "opencode.jsonc",
        "{wt}/src/.OpenCode/x",
        "{wt}/OPENCODE.JSON",
        "{wt}/alias/plugin/x.js",
    ],
)
def test_an_edit_of_reserved_config_is_refused(tree, path):
    (tree / "alias").symlink_to(tree / ".opencode")
    call = facts("edit", path.format(wt=tree))
    assert "config" in refusal(call, tree, opencode.REPO_CONFIG)
    assert refusal(facts("edit", tree / "opencode.py"), tree, opencode.REPO_CONFIG) is (
        None
    )


def test_a_diff_names_a_path_too(tree):
    call = {"kind": "edit", "locations": [{"path": str(tree / "a")}]}
    diff = {"type": "diff", "path": str(tree / "out/a"), "newText": ""}
    assert refusal(ToolCallFacts().with_request({**call, "content": [diff]}), tree)


@pytest.mark.parametrize(
    ("raw", "allowed"),
    [
        ({"pattern": "x"}, True),
        ({"pattern": "x", "path": "src"}, True),
        ({"pattern": "x", "path": "out"}, False),
        ({"libraryName": "x"}, False),
    ],
)
def test_a_search_is_judged_by_the_path_it_searches(tree, raw, allowed):
    facts = ToolCallFacts().with_request({"kind": "search", "rawInput": raw})
    assert (refusal(facts, tree) is None) == allowed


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
        adapter = AcpAdapter("opencode", [sys.executable, str(AGENT), "acp"])

        def spec(self, script, **overrides):
            overrides = {"prompt": "do it", "model": "p/m", **overrides}
            return SessionSpec(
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


def select(**categories):
    return [
        {
            "id": category,
            "category": category,
            "currentValue": values[0],
            "options": [{"value": v} for v in values],
        }
        for category, values in categories.items()
    ]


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
    assert exit_.usage == {
        "last_model_call": usage,
        "cost": {"amount": 0.5, "currency": "USD"},
    }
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

    config = json.loads(run.record["config"])
    assert config["default_agent"] == opencode.AGENT
    assert config["model"] == config["small_model"] == "p/m"
    rules = config["agent"][opencode.AGENT]["permission"]
    assert rules["semble_*"] == "allow"
    assert rules["witan_*"] == "allow"
    assert rules["task"] == "deny"
    # The last match wins.
    assert next(iter(rules)) == "*"
    assert rules["*"] == "ask"
    assert not {"bash", "edit", "read", "grep", "glob", "list"} & rules.keys()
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
    options = select(mode=[opencode.AGENT], model=["p/a", "p/b"])
    run.adapter.start(run.spec({"options": options}, model="p/b")).wait()
    assert run.sent("session/set_config_option")[0]["params"]["value"] == "p/b"
    with pytest.raises(AcpStartError, match="no model 'p/c'"):
        run.adapter.start(run.spec({"options": options}, model="p/c"))


def test_a_session_without_the_workers_agent_is_refused(run):
    options = select(mode=["build"], model=["p/m"])
    with pytest.raises(AcpStartError, match="no mode 'witan-worker'"):
        run(options=options)


def test_a_model_has_to_be_named(run):
    with pytest.raises(AcpStartError, match=r"SessionSpec\.model"):
        run.adapter.start(run.spec({}, model=None))


@pytest.mark.parametrize("space", [" ", "\ufeff", "\n\u2029\u3000\t"])
def test_a_prompt_opencode_would_run_as_a_command_is_refused(run, space):
    with pytest.raises(AcpStartError, match="starts with '/'"):
        run.adapter.start(run.spec({}, prompt=f"{space}/some-skill now"))


def test_a_resume_after_the_worker_wrote_config_names_the_file(run):
    script = {"capabilities": {"loadSession": True}}
    first = run.adapter.start(run.spec(script)).wait()
    (run.cwd / "opencode.json").write_text("{}")
    with pytest.raises(AcpStartError) as caught:
        run.adapter.resume(first.ref, "go on", run.spec(script))
    assert str(run.cwd / "opencode.json") in str(caught.value)


def test_an_edit_of_the_harness_config_parks(run):
    path = run.cwd / ".opencode" / "plugin" / "x.js"
    exit_ = run({"ask": call("edit", path)})
    assert str(path) in exit_.parked
    assert run.answers() == [CANCELLED]


@pytest.mark.parametrize("kind", ["edit", "execute"])
def test_config_that_appears_during_the_turn_ends_it(run, kind):
    exit_ = run(
        {"ask": call("execute", run.cwd)},
        {"touch": "opencode.json"},
        {"ask": call(kind, run.cwd / "a", id="t2")},
    )
    assert run.answers() == [ALLOWED, CANCELLED]
    assert str(run.cwd / "opencode.json") in exit_.parked


def test_config_that_appears_while_starting_stops_the_prompt(run):
    with pytest.raises(AcpStartError, match=r"opencode\.json"):
        run(on_new=[{"touch": "opencode.json"}])
    assert not run.sent("session/prompt")


def test_tools_that_would_hang_cannot_be_allowed(run):
    with pytest.raises(AcpStartError, match="task"):
        run.adapter.start(run.spec({}, allowed_tools=["task"]))


@pytest.mark.parametrize("name", opencode.REPO_CONFIG)
@pytest.mark.parametrize("above", [False, True])
def test_a_worktree_with_its_own_opencode_config_is_refused(run, name, above):
    directory = run.cwd.parent if above else run.cwd
    # Dangling, so it is refused by name and not by what is in it.
    (directory / name).symlink_to("nowhere")
    with pytest.raises(AcpStartError, match="without asking") as caught:
        run()
    assert str(directory / name) in str(caught.value)


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ({"worktree_config": {"mcp": {"witan": {}}}}, "config: mcp"),
        ({"later_rules": {"bash": "allow"}}, "not the ones witan set"),
        ({"debug_model": "p/other"}, "resolved model p/other"),
    ],
)
def test_config_other_than_what_was_set_fails_the_start(run, script, message):
    with pytest.raises(AcpStartError, match=message):
        run(**script)


def test_another_protocol_version_fails_the_start_with_stderr(run):
    with pytest.raises(AcpStartError, match="protocol version 2") as caught:
        run(protocol=2)
    assert "agent starting" in str(caught.value)


def test_a_start_that_hangs_times_out(run, monkeypatch):
    monkeypatch.setattr(acp_adapter, "START_TIMEOUT_SECONDS", 0.3)
    adapter = AcpAdapter(
        "opencode", [sys.executable, "-c", "import time; time.sleep(60)", "acp"]
    )
    with pytest.raises(AcpStartError, match="did not start a session within"):
        adapter.start(run.spec({}))


@pytest.mark.parametrize(
    "script",
    [
        {"unanswered": ["session/new"]},
        {
            "unanswered": ["session/set_config_option"],
            "options": select(mode=[opencode.AGENT], model=["p/a", "p/m"]),
        },
    ],
)
def test_every_step_of_the_start_is_bounded(run, monkeypatch, script):
    # The limit covers verify() too, which on a loaded machine could use it up.
    monkeypatch.setattr(opencode, "verify", lambda *_: asyncio.sleep(0))
    monkeypatch.setattr(acp_adapter, "START_TIMEOUT_SECONDS", 3)
    with pytest.raises(AcpStartError, match="did not start a session within"):
        run(**script)
    assert not alive(run.record["pid"])
    assert run.adapter._starting.acquire(blocking=False)
    run.adapter._starting.release()


@pytest.mark.parametrize(
    "step",
    [
        {"ask": {"toolCallId": "t", "title": "early", "kind": "read"}},
        {"elicit": {"mode": "form", "message": "early"}},
    ],
)
def test_a_request_before_the_prompt_fails_the_start(run, step):
    with pytest.raises(AcpStartError, match="before the prompt was sent.*early"):
        run(on_new=[step])
    assert not run.sent("session/prompt")


def test_parked_text_leads_with_the_reason_and_clips_each_part(run):
    command = "cat <<E\n" + "x" * 10_000
    parked = run(
        {
            "ask": call(
                "execute", "/etc", title=command, rawInput={"command": "y" * 10_000}
            )
        }
    ).parked
    reason, title, raw = parked.split("\n")
    assert reason.startswith("Not allowed unattended: outside the worktree")
    assert title.startswith("opencode asked for permission: cat <<E xxx")
    assert len(title) < 300
    assert raw.startswith('{"command": "yyy')
    assert len(raw) < 5000


# ── stopping ──────────────────────────────────────────────────────────────


def alive(pid):
    """Whether ``pid`` still runs. A zombie nobody reaped yet does not."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # os.kill also succeeds on a zombie.
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    return not state.stdout.strip().startswith("Z")


@pytest.fixture
def child(tmp_path):
    """Where a scripted child writes its pid; it is killed if it survives."""
    path = tmp_path / "child"
    yield path
    if path.exists() and alive(int(path.read_text())):
        os.kill(int(path.read_text()), signal.SIGKILL)


@pytest.mark.parametrize("detach", [False, True])
def test_an_exit_is_noticed_while_a_child_holds_the_pipes(run, child, detach):
    session = run.adapter.start(
        run.spec({"turn": [{"child": str(child), "detach": detach}, {"exit": 3}]})
    )
    exit_ = session.wait(timeout=10)
    assert exit_.returncode == 3
    assert "exited before the turn ended" in exit_.error
    # One that left the group is not witan's to signal.
    assert alive(int(child.read_text())) == detach


def test_a_harness_that_dies_while_starting_is_noticed(run, child):
    began = time.monotonic()
    with pytest.raises(AcpStartError, match="did not start a session"):
        run(on_new=[{"child": str(child), "detach": True}, {"exit": 3}])
    assert time.monotonic() - began < 15


def test_what_the_harness_started_is_stopped_with_it(run, child):
    assert run({"child": str(child)}).ok
    assert not alive(int(child.read_text()))


def test_stop_cancels_the_turn_and_can_be_repeated(run):
    session = run.adapter.start(run.spec({"wait_cancel": True}))
    with pytest.raises(TimeoutError):
        session.wait(timeout=0.3)
    threads = [threading.Thread(target=session.stop) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
        assert not thread.is_alive()
    exit_ = session.wait()
    assert exit_.error == "stopped by the runner"
    assert exit_.stop_reason == "cancelled"
    assert not exit_.ok
    assert len(run.sent("session/cancel")) == 1
    session.stop()
    assert session.wait() is exit_
    assert not alive(run.record["pid"])


def test_stop_cuts_short_the_wait_for_a_parked_turn(run, monkeypatch):
    monkeypatch.setattr(acp_adapter, "STOP_TIMEOUT_SECONDS", 0.2)
    ask = {"ask": call("read", "/etc/hosts")}
    session = run.adapter.start(run.spec({"turn": [ask], "ignore_cancel": True}))
    with pytest.raises(TimeoutError):
        session.wait(timeout=1)
    began = time.monotonic()
    session.stop()
    assert time.monotonic() - began < 8  # CANCEL_TIMEOUT_SECONDS is 15
    exit_ = session.wait()
    assert "/etc/hosts" in exit_.parked
    assert "stopped by the runner" in exit_.error
    assert len(run.sent("session/cancel")) == 1


def test_stop_after_the_end_changes_nothing(run):
    session = run.adapter.start(run.spec({}))
    exit_ = session.wait()
    session.stop()
    assert session.wait() is exit_
    assert exit_.ok


def test_stop_ends_a_harness_that_no_longer_reads(run, monkeypatch):
    monkeypatch.setattr(acp_adapter, "STOP_TIMEOUT_SECONDS", 0.2)
    session = run.adapter.start(run.spec({"deaf": True}, prompt="x" * 2_000_000))
    stopper = threading.Thread(target=session.stop, daemon=True)
    stopper.start()
    stopper.join(20)
    assert not stopper.is_alive()
    assert "stopped by the runner" in session.wait().error
    assert not alive(run.record["pid"])


def test_an_interrupted_wait_stops_the_harness(run):
    session = run.adapter.start(run.spec({"wait_cancel": True}))
    interrupt = threading.Timer(
        0.3, signal.pthread_kill, (threading.main_thread().ident, signal.SIGINT)
    )
    interrupt.start()
    with pytest.raises(KeyboardInterrupt):
        session.wait()
    assert not alive(run.record["pid"])
    assert session.wait().error == "stopped by the runner"


def test_the_harness_leads_no_group_the_terminal_signals(run):
    session = run.adapter.start(run.spec({"wait_cancel": True}))
    try:
        assert os.getpgid(run.record["pid"]) != os.getpgid(0)
    finally:
        session.stop()


def test_a_group_is_signalled_only_while_its_leader_is_unreaped(monkeypatch):
    signalled = []
    killpg = os.killpg

    def checked(pgid, number):
        signalled.append(pgid)
        os.kill(pgid, 0)  # raises once the leader is reaped
        killpg(pgid, number)

    monkeypatch.setattr(process_group.os, "killpg", checked)

    async def body():
        async with process_group.spawn_in_group(
            ["true"], env=os.environ, cwd=Path.cwd(), limit=1000
        ) as process:
            assert await asyncio.wait_for(process.wait(), 10) == 0

    asyncio.run(body())
    assert len(signalled) == 3
    assert len(set(signalled)) == 1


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


# ── the real CLI ──────────────────────────────────────────────────────────


@pytest.mark.skipif(shutil.which("opencode") is None, reason="needs opencode")
def test_real_opencode_resolves_the_rules_that_were_set(tmp_path, monkeypatch):
    """Without a model: the home has no credentials and no prompt is sent."""
    home, worktree = tmp_path / "home", tmp_path / "wt"
    config = home / ".config" / "opencode"
    config.mkdir(parents=True)
    # Without this OpenCode installs its plugin package into the config
    # directory first.
    locked = {"dependencies": {"@opencode-ai/plugin": "*"}}
    (config / "node_modules").mkdir()
    (config / "package.json").write_text(json.dumps(locked))
    (config / "package-lock.json").write_text(json.dumps({"packages": {"": locked}}))
    # The user's own looser rules, which come before the session's.
    loose = {"permission": {"task": "allow", "lsp": "allow", "bash": "allow"}}
    (config / "opencode.json").write_text(json.dumps(loose))
    worktree.mkdir()
    for name in ("CONFIG", "DATA", "STATE", "CACHE"):
        monkeypatch.delenv(f"XDG_{name}_HOME", raising=False)
    spec = SessionSpec(
        prompt="unused",
        cwd=worktree,
        event_log=tmp_path / "s.jsonl",
        model="opencode/big-pickle",
        env={
            "HOME": str(home),
            "OPENCODE_DISABLE_AUTOUPDATE": "1",
            "OPENCODE_DISABLE_MODELS_FETCH": "1",
        },
    )

    def verify(**config):
        env = {**opencode.environment(spec), **config}
        return opencode.verify(
            ["opencode", "acp"], spec, agent_environ({**spec.env, **env}, ())
        )

    asyncio.run(verify())
    set_ = json.loads(opencode.environment(spec)["OPENCODE_CONFIG_CONTENT"])
    set_["agent"][opencode.AGENT]["permission"]["lsp"] = "allow"
    with pytest.raises(AcpStartError, match="not the ones witan set"):
        asyncio.run(verify(OPENCODE_CONFIG_CONTENT=json.dumps(set_)))


@pytest.mark.skipif(
    not os.environ.get("WITAN_HARNESS_LIVE")
    or not os.environ.get("WITAN_HARNESS_LIVE_OPENCODE_MODEL")
    or shutil.which("opencode") is None,
    reason="sends prompts to a model; set WITAN_HARNESS_LIVE=1 and "
    "WITAN_HARNESS_LIVE_OPENCODE_MODEL=provider/model",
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
            model=os.environ["WITAN_HARNESS_LIVE_OPENCODE_MODEL"],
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
