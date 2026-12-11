"""`witan acp`: the ACP agent an editor starts to launch witan work.

ADR 0012's launch mode 2. These drive the agent the way an editor does, over a
socket pair, against a scripted ACP harness (tests/fixtures/acp/fake_harness.py)
and fake graph tools. They cover what a client and the graph rely on: the
launch claims bare through the launch contract, the harness gets the spec's
env with every session id removed, the person's prompts and the harness's
updates and permission requests cross under the right session ids, a failed
start releases the claim fenced, and the session is recorded and ended.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import threading
from contextlib import nullcontext
from pathlib import Path

import pytest
from acp.connection import Connection
from acp.exceptions import RequestError

from witan.acp_agent import COMMANDS, USAGE, WitanAcpAgent, Workspace
from witan.harness.acp_client import for_log
from witan.session_state import SESSION_ID_ENV_VARS
from witan_core.lsp import Folder

FAKE_HARNESS = Path(__file__).parent / "fixtures" / "acp" / "fake_harness.py"
REPO = "https://github.com/test/repo"
CLAIMED_AT = "2026-12-07T21:19:14.706+00:00"


class _Cfg:
    agent = "opencode"
    model = None
    target_name = None


class _Tools:
    """The graph tools `witan acp` calls, recording each call."""

    def __init__(
        self,
        *,
        claimed=True,
        project_slug="wp-p",
        record_fails=False,
        release_refused=False,
    ):
        self.calls: list[tuple[str, dict]] = []
        self.claimed = claimed
        self.release_refused = release_refused
        self.project_slug = project_slug
        self.record_fails = record_fails
        self.claim_env: dict[str, str | None] = {}
        # Set `recording` and wait on `resume` inside workflow_session_start,
        # so a test can act while a launch is between its claim and its
        # first prompt.
        self.recording = threading.Event()
        self.resume = threading.Event()
        self.resume.set()

    def _log(self, name, kwargs):
        self.calls.append((name, kwargs))

    def named(self, name):
        return [kwargs for called, kwargs in self.calls if called == name]

    def task_get(self, slug):
        self._log("task_get", {"slug": slug})
        return {
            "slug": slug,
            "title": "Fix the *build*",
            "type": "bug",
            "repo": REPO,
            "project_slug": self.project_slug,
        }

    def workflow_project_get(self, slug):
        self._log("workflow_project_get", {"slug": slug})
        return {"slug": slug, "title": "P", "repos": [REPO], "phase": "implementation"}

    def task_claim(self, **kwargs):
        self._log("task_claim", kwargs)
        self.claim_env = {name: os.environ.get(name) for name in SESSION_ID_ENV_VARS}
        if not self.claimed:
            return {
                "slug": kwargs["slug"],
                "claimed": False,
                "reason": "held",
                "held_by": "someone",
            }
        return {
            "slug": kwargs["slug"],
            "claimed": True,
            "assignee": "pytest",
            "claimed_at": CLAIMED_AT,
            "lease_seconds": 3600,
            "overlaps": [],
        }

    def task_release(self, **kwargs):
        self._log("task_release", kwargs)
        if self.release_refused:
            return {
                "slug": kwargs["slug"],
                "released": False,
                "reason": "claim_changed",
                "remedy": f"{kwargs['slug']} is no longer the claim taken at "
                f"{kwargs['if_claimed_at']}: it was renewed, released or closed "
                "since, so it is left as it is.",
            }
        return {"released": True}

    def task_ready(self, **kwargs):
        self._log("task_ready", kwargs)
        return [{"slug": "tk-r", "priority": "p1", "title": "a [link](http://x)"}]

    def workflow_project_list(self, **kwargs):
        self._log("workflow_project_list", kwargs)
        return [{"slug": "wp-p", "phase": "implementation", "title": "P"}]

    def recall(self, **kwargs):
        return {"memories": []}

    def workflow_project_run_memories(self, **kwargs):
        return []

    def workflow_session_start(self, **kwargs):
        self._log("workflow_session_start", kwargs)
        self.recording.set()
        assert self.resume.wait(10)
        if self.record_fails:
            raise RuntimeError("graph unreachable")
        return {"session_slug": "ws-1"}

    def workflow_session_end(self, **kwargs):
        self._log("workflow_session_end", kwargs)
        return {"session_slug": kwargs["session_slug"]}


class _Editor:
    """The client side of the conversation: what an editor's agent panel sees."""

    def __init__(self):
        self.updates: list[dict] = []
        self.permission_requests: list[dict] = []

    async def handle(self, method, params, is_notification):
        if method == "session/update":
            self.updates.append(params)
            return None
        if method == "session/request_permission":
            self.permission_requests.append(params)
            return {"outcome": {"outcome": "selected", "optionId": "allow"}}
        raise AssertionError(f"unexpected {method}")

    def texts(self, session_id):
        return [
            u["update"]["content"]["text"]
            for u in self.updates
            if u["sessionId"] == session_id
            and u["update"]["sessionUpdate"] == "agent_message_chunk"
        ]


@pytest.fixture
def folder(tmp_path, monkeypatch):
    from witan import repo as repo_module

    here = tmp_path / "checkout"
    here.mkdir()
    monkeypatch.setattr(
        repo_module, "detect_at", lambda path: REPO if path == here else None
    )
    monkeypatch.setattr(repo_module, "current_branch", lambda start=None: "main")
    for name in ("WITAN_TARGET", "CLAUDE_PROJECT_DIR", "WITAN_REPO"):
        monkeypatch.delenv(name, raising=False)
    # The launcher's own session, which must reach neither the claim nor the
    # harness.
    monkeypatch.setenv("CLAUDE_SESSION_ID", "outer-session")
    return here


def _run(
    tools, folder, tmp_path, *, command=None, model=None, harness_env=None, script
):
    """Serve a WitanAcpAgent to an in-process editor and run ``script`` as it.

    :param harness_env: ``FAKE_ACP_*`` settings for the scripted harness.
    """
    record = tmp_path / "harness.json"
    harness_env = {"FAKE_ACP_RECORD": str(record), **(harness_env or {})}
    os.environ.update(harness_env)
    os.environ["FAKE_ACP_WATCH"] = json.dumps(
        [
            *SESSION_ID_ENV_VARS,
            "WITAN_TARGET",
            "WITAN_CLIENT_INSTANCE",
            "CLAUDE_PROJECT_DIR",
        ]
    )
    workspace = Workspace(
        folder=Folder(
            uri=folder.as_uri(), path=folder, repo=REPO, branch="main", target=None
        ),
        cfg=_Cfg(),
        tools=tools,
        calls=nullcontext,
    )
    agent = WitanAcpAgent(
        open_workspace=lambda cwd: workspace,
        model=model,
        command=command or [sys.executable, str(FAKE_HARNESS)],
        log_dir=tmp_path / "logs",
    )
    editor = _Editor()

    async def main():
        agent_sock, editor_sock = socket.socketpair()
        agent_reader, agent_writer = await asyncio.open_connection(sock=agent_sock)
        editor_reader, editor_writer = await asyncio.open_connection(sock=editor_sock)
        serving = asyncio.create_task(agent.serve(agent_reader, agent_writer))
        conn = Connection(editor.handle, editor_writer, editor_reader)
        init = await conn.send_request(
            "initialize",
            {
                "protocolVersion": 1,
                "clientCapabilities": {"fs": {"readTextFile": False}},
            },
        )
        assert init["protocolVersion"] == 1
        new = await conn.send_request(
            "session/new", {"cwd": str(folder), "mcpServers": []}
        )
        result = await script(conn, new["sessionId"], editor)
        # The SDK's close leaves the socket open; an editor exiting closes
        # the agent's stdin, which is what ends `serve`.
        await conn.close()
        editor_writer.close()
        # Not wait_for: the SDK's receive loop swallows the cancellation a
        # timeout would send, so a hung serve would pass silently.
        done, _ = await asyncio.wait({serving}, timeout=10)
        assert done, "serve did not end when the editor disconnected"
        return result

    try:
        result = asyncio.run(main())
    finally:
        for name in [*harness_env, "FAKE_ACP_WATCH"]:
            os.environ.pop(name)
    harness = json.loads(record.read_text()) if record.exists() else None
    return result, editor, harness


async def _prompt(conn, session_id, text):
    return await conn.send_request(
        "session/prompt",
        {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
    )


def test_a_task_launch_claims_bare_relays_both_ways_and_is_recorded(folder, tmp_path):
    tools = _Tools()

    async def script(conn, sid, editor):
        first = await _prompt(conn, sid, "/task tk-a  keep the diff small")
        second = await _prompt(conn, sid, "and add a test")
        return sid, first, second

    (sid, first, second), editor, harness = _run(tools, folder, tmp_path, script=script)

    assert first == second == {"stopReason": "end_turn"}
    # The claim is the launch contract's, taken with no session id in sight.
    assert tools.named("task_claim")[0]["slug"] == "tk-a"
    assert all(value is None for value in tools.claim_env.values())
    # The harness runs in the folder with the spec's env: no inherited session
    # id, the local store's target unset, a fresh client instance.
    assert harness["cwd"] == str(folder)
    env = harness["env"]
    assert all(env[name] is None for name in SESSION_ID_ENV_VARS)
    assert env["WITAN_TARGET"] is None
    assert env["WITAN_CLIENT_INSTANCE"]
    # It got the witan task prompt with the person's addition, then the
    # person's next prompt as a second turn on the same session.
    assert "tk-a" in harness["prompts"][0]
    assert harness["prompts"][0].endswith("keep the diff small")
    assert harness["prompts"][1] == "and add a test"
    initialize = next(r for r in harness["requests"] if r["method"] == "initialize")
    assert initialize["params"]["clientCapabilities"] == {"fs": {"readTextFile": False}}
    # Everything the harness sent reached the editor under the editor's id.
    texts = editor.texts(sid)
    assert any(t.startswith("Claimed `tk-a`") for t in texts)
    assert "echo: and add a test" in texts
    assert [r["sessionId"] for r in editor.permission_requests] == [sid, sid]
    assert any('"optionId": "allow"' in t for t in texts)
    # Recorded under the harness's own session id, and ended when the editor
    # went away.
    (start,) = tools.named("workflow_session_start")
    assert start["project_slug"] == "wp-p"
    assert start["session_id"] == start["harness_session_ref"] == "h-1"
    assert (start["runner"], start["mode"], start["state"]) == (
        "witan acp",
        "live",
        "running",
    )
    assert start["task_slug"] == "tk-a"
    assert start["phase"] == "implementation"
    assert Path(start["event_log"]).exists()
    (end,) = tools.named("workflow_session_end")
    assert (end["session_slug"], end["state"]) == ("ws-1", "cancelled")
    assert tools.named("task_release") == []


def test_new_sessions_are_offered_the_witan_commands(folder, tmp_path):
    async def script(conn, sid, editor):
        await asyncio.sleep(0.2)
        return sid

    sid, editor, _ = _run(_Tools(), folder, tmp_path, script=script)

    (announce,) = editor.updates
    assert announce["sessionId"] == sid
    assert announce["update"] == {
        "sessionUpdate": "available_commands_update",
        "availableCommands": COMMANDS,
    }


def test_a_prompt_before_any_launch_gets_the_usage_and_ready_lists_the_repo(
    folder, tmp_path
):
    tools = _Tools()

    async def script(conn, sid, editor):
        await _prompt(conn, sid, "what can you do?")
        await _prompt(conn, sid, "/ready")
        return sid

    sid, editor, harness = _run(tools, folder, tmp_path, script=script)

    usage, ready = editor.texts(sid)
    assert usage == USAGE
    assert "`tk-r` [p1]" in ready
    # Teammate-written titles are escaped, so a title cannot plant a link.
    assert "[link](http://x)" not in ready
    assert "`wp-p` (implementation)" in ready
    assert tools.named("task_ready") == [{"repo": REPO, "limit": 20}]
    assert harness is None
    assert tools.named("task_claim") == []


def test_a_refused_claim_starts_nothing(folder, tmp_path):
    tools = _Tools(claimed=False)

    async def script(conn, sid, editor):
        return sid, await _prompt(conn, sid, "/task tk-a")

    (sid, result), editor, harness = _run(tools, folder, tmp_path, script=script)

    assert result == {"stopReason": "end_turn"}
    assert harness is None
    assert tools.named("workflow_session_start") == []
    assert editor.texts(sid) == ["Not started: Could not claim tk-a (someone)."]


def test_a_harness_that_does_not_start_releases_the_claim_fenced(folder, tmp_path):
    tools = _Tools()

    async def script(conn, sid, editor):
        return sid, await _prompt(conn, sid, "/task tk-a")

    (sid, result), editor, _ = _run(
        tools, folder, tmp_path, command=["/nonexistent/acp-server"], script=script
    )

    assert result == {"stopReason": "end_turn"}
    assert tools.named("task_release") == [
        {"slug": "tk-a", "if_claimed_at": CLAIMED_AT}
    ]
    assert any(t.startswith("Not started:") for t in editor.texts(sid))
    assert tools.named("workflow_session_start") == []


def test_a_project_launch_claims_nothing_and_records_the_project(folder, tmp_path):
    tools = _Tools()

    async def script(conn, sid, editor):
        return await _prompt(conn, sid, "/project wp-p")

    result, _, harness = _run(tools, folder, tmp_path, script=script)

    assert result == {"stopReason": "end_turn"}
    assert tools.named("task_claim") == []
    assert "wp-p" in harness["prompts"][0]
    (start,) = tools.named("workflow_session_start")
    assert (start["project_slug"], start["task_slug"]) == ("wp-p", None)


async def _mid_launch(conn, sid, tools, act):
    """Start ``/task tk-a``, run ``act`` while the launch is recording the
    session (the harness started, no prompt sent yet), then let it go on."""
    tools.resume.clear()
    launching = asyncio.create_task(_prompt(conn, sid, "/task tk-a"))
    assert await asyncio.to_thread(tools.recording.wait, 10)
    await act()
    tools.resume.set()
    return await launching


@pytest.mark.parametrize(
    ("how", "message"),
    [
        ("close", ("session/close", True)),
        ("cancel", ("session/cancel", False)),
    ],
)
def test_stopping_a_launch_midway_gives_the_work_back(folder, tmp_path, how, message):
    """A session closed or cancelled between the claim and the first prompt
    leaves no claim held, no harness running and no record open."""
    tools = _Tools()
    method, is_request = message

    async def script(conn, sid, editor):
        async def act():
            if is_request:
                await conn.send_request(method, {"sessionId": sid})
            else:
                await conn.send_notification(method, {"sessionId": sid})
                await asyncio.sleep(0.1)

        return await _mid_launch(conn, sid, tools, act)

    result, _, harness = _run(tools, folder, tmp_path, script=script)

    assert result == {"stopReason": "cancelled"}
    assert harness["prompts"] == []
    assert tools.named("task_release") == [
        {"slug": "tk-a", "if_claimed_at": CLAIMED_AT}
    ]
    (end,) = tools.named("workflow_session_end")
    assert (end["session_slug"], end["state"]) == ("ws-1", "cancelled")


def test_a_cancelled_launch_leaves_the_session_open_for_another(folder, tmp_path):
    tools = _Tools()

    async def script(conn, sid, editor):
        async def cancel():
            await conn.send_notification("session/cancel", {"sessionId": sid})
            await asyncio.sleep(0.1)

        await _mid_launch(conn, sid, tools, cancel)
        tools.recording.clear()
        return await _prompt(conn, sid, "/project wp-p")

    result, _, harness = _run(tools, folder, tmp_path, script=script)

    assert result == {"stopReason": "end_turn"}
    assert "wp-p" in harness["prompts"][0]
    assert len(tools.named("workflow_session_start")) == 2


def test_a_failed_record_does_not_stop_the_launch(folder, tmp_path):
    tools = _Tools(record_fails=True)

    async def script(conn, sid, editor):
        return sid, await _prompt(conn, sid, "/task tk-a")

    (sid, result), editor, harness = _run(tools, folder, tmp_path, script=script)

    assert result == {"stopReason": "end_turn"}
    assert "tk-a" in harness["prompts"][0]
    assert any(
        "not recorded in witan: graph unreachable" in t for t in editor.texts(sid)
    )
    assert tools.named("workflow_session_end") == []
    assert tools.named("task_release") == []


def test_a_harness_that_dies_mid_turn_ends_the_turn_and_the_record(folder, tmp_path):
    tools = _Tools()

    async def script(conn, sid, editor):
        result = await _prompt(conn, sid, "/task tk-a")
        # The watcher ends the record once it sees the exit.
        for _ in range(100):
            if tools.named("workflow_session_end"):
                break
            await asyncio.sleep(0.05)
        return sid, result

    (sid, result), editor, _ = _run(
        tools,
        folder,
        tmp_path,
        harness_env={"FAKE_ACP_EXIT_ON_PROMPT": "3"},
        script=script,
    )

    assert result == {"stopReason": "cancelled"}
    texts = editor.texts(sid)
    assert any("exited (3)" in t for t in texts)
    # It exited before doing anything, so the task goes back.
    assert tools.named("task_release") == [
        {"slug": "tk-a", "if_claimed_at": CLAIMED_AT}
    ]
    assert any("`tk-a` is released" in t for t in texts)
    # The record keeps how the harness stopped.
    (end,) = tools.named("workflow_session_end")
    assert end["state"] == "crashed"
    assert "exited with 3" in end["summary"]


@pytest.mark.parametrize("model", ["m2", "m9"])
def test_model_selects_the_harness_model_and_the_editor_gets_its_options(
    folder, tmp_path, model
):
    async def script(conn, sid, editor):
        return sid, await _prompt(conn, sid, "/task tk-a")

    (sid, _), editor, harness = _run(
        _Tools(),
        folder,
        tmp_path,
        model=model,
        harness_env={"FAKE_ACP_MODELS": json.dumps(["m1", "m2"])},
        script=script,
    )

    sets = [
        r for r in harness["requests"] if r["method"] == "session/set_config_option"
    ]
    (options,) = [
        u["update"]["configOptions"]
        for u in editor.updates
        if u["update"]["sessionUpdate"] == "config_option_update"
    ]
    assert options[0]["id"] == "model"
    if model == "m2":
        assert [s["params"] for s in sets] == [
            {"sessionId": "h-1", "configId": "model", "value": "m2"}
        ]
        assert options[0]["currentValue"] == "m2"
    else:
        assert sets == []
        assert options[0]["currentValue"] == "m1"
        assert any("offers no model 'm9'; it runs m1" in t for t in editor.texts(sid))


def test_a_refused_task_prompt_gives_the_work_back(folder, tmp_path):
    """A harness that refuses the task prompt (no provider or login) never got
    the task, so the claim is released and the next message is a command
    again, not a turn with no task behind it."""
    tools = _Tools()

    async def script(conn, sid, editor):
        first = await _prompt(conn, sid, "/task tk-a")
        second = await _prompt(conn, sid, "and add a test")
        return sid, first, second

    (sid, first, second), editor, harness = _run(
        tools,
        folder,
        tmp_path,
        harness_env={"FAKE_ACP_REFUSE_PROMPT": "1"},
        script=script,
    )

    assert first == second == {"stopReason": "end_turn"}
    assert tools.named("task_release") == [
        {"slug": "tk-a", "if_claimed_at": CLAIMED_AT}
    ]
    (end,) = tools.named("workflow_session_end")
    assert end["state"] == "cancelled"
    assert "opencode refused the task prompt" in end["summary"]
    texts = editor.texts(sid)
    assert any(
        t.startswith("Not started: opencode refused the task prompt") for t in texts
    )
    assert texts[-1] == USAGE
    assert harness["prompts"] == []


def test_a_release_the_fence_refuses_is_reported(folder, tmp_path):
    """The claim was renewed or taken over since the launch took it, so the
    release is refused and the person is told the task was not given back."""
    tools = _Tools(release_refused=True)

    async def script(conn, sid, editor):
        return sid, await _prompt(conn, sid, "/task tk-a")

    (sid, _), editor, _ = _run(
        tools,
        folder,
        tmp_path,
        harness_env={"FAKE_ACP_REFUSE_PROMPT": "1"},
        script=script,
    )

    assert any(
        "`tk-a` was not released: tk-a is no longer the claim" in t
        for t in editor.texts(sid)
    )


@pytest.mark.parametrize("stop", ["close", "cancel", "disconnect"])
def test_a_harness_stuck_in_its_handshake_is_stopped(folder, tmp_path, stop):
    """A harness that never answers session/new is killed when the person
    closes or cancels, or the editor goes away, and the claim goes back."""
    tools = _Tools()

    async def script(conn, sid, editor):
        launching = asyncio.create_task(_prompt(conn, sid, "/task tk-a"))
        record = tmp_path / "harness.json"
        for _ in range(200):
            if record.exists() and any(
                r["method"] == "session/new"
                for r in json.loads(record.read_text())["requests"]
            ):
                break
            await asyncio.sleep(0.05)
        if stop == "disconnect":
            launching.cancel()
            return None
        if stop == "close":
            await conn.send_request("session/close", {"sessionId": sid})
        else:
            await conn.send_notification("session/cancel", {"sessionId": sid})
        return await asyncio.wait_for(launching, 10)

    result, _, harness = _run(
        tools,
        folder,
        tmp_path,
        harness_env={"FAKE_ACP_HANG_ON_NEW": "1"},
        script=script,
    )

    if stop != "disconnect":
        assert result == {"stopReason": "cancelled"}
    assert tools.named("task_release") == [
        {"slug": "tk-a", "if_claimed_at": CLAIMED_AT}
    ]
    assert tools.named("workflow_session_start") == []
    with pytest.raises(ProcessLookupError):
        os.kill(harness["pid"], 0)


@pytest.mark.parametrize("stop", ["close", "cancel", "disconnect"])
def test_a_stop_just_before_the_harness_starts_is_not_missed(
    folder, tmp_path, monkeypatch, stop
):
    """A close, cancel or disconnect that lands after the launch's last check
    but before its starting harness is held on the session still stops the
    launch and gives the claim back, even against a harness that would never
    finish its handshake."""
    tools = _Tools()
    copying, stopped = threading.Event(), threading.Event()
    real_copy = os._Environ.copy

    def held_copy(self):
        # The launch copies the environment on the graph worker just before
        # it starts the harness; hold it there until the stop has landed.
        if (
            threading.current_thread() is not threading.main_thread()
            and not copying.is_set()
        ):
            copying.set()
            assert stopped.wait(10)
        return real_copy(self)

    real_stop = WitanAcpAgent._stop

    async def stop_then_go_on(self, *args, **kwargs):
        await real_stop(self, *args, **kwargs)
        stopped.set()

    monkeypatch.setattr(os._Environ, "copy", held_copy)
    monkeypatch.setattr(WitanAcpAgent, "_stop", stop_then_go_on)

    async def script(conn, sid, editor):
        launching = asyncio.create_task(_prompt(conn, sid, "/task tk-a"))
        assert await asyncio.to_thread(copying.wait, 10)
        if stop == "disconnect":
            launching.cancel()
            return None
        if stop == "close":
            await conn.send_request("session/close", {"sessionId": sid})
        else:
            await conn.send_notification("session/cancel", {"sessionId": sid})
            await asyncio.sleep(0.1)
            stopped.set()
        return await asyncio.wait_for(launching, 10)

    result, _, harness = _run(
        tools,
        folder,
        tmp_path,
        harness_env={"FAKE_ACP_HANG_ON_NEW": "1"},
        script=script,
    )

    if stop != "disconnect":
        assert result == {"stopReason": "cancelled"}
    assert harness is None
    assert tools.named("task_release") == [
        {"slug": "tk-a", "if_claimed_at": CLAIMED_AT}
    ]
    assert tools.named("workflow_session_start") == []


def test_an_error_after_the_harness_started_working_keeps_the_claim(folder, tmp_path):
    """A first turn that fails partway (a rate limit, a full context) may
    have done part of the task, so the claim and the harness stay and the
    person's next message goes to the harness."""
    tools = _Tools()

    async def script(conn, sid, editor):
        first = await _prompt(conn, sid, "/task tk-a")
        # The harness refuses this turn too; a later turn's error reaches
        # the editor as an error, as any relayed request's does.
        with pytest.raises(RequestError, match="no provider configured"):
            await _prompt(conn, sid, "carry on")
        return sid, first

    (sid, first), editor, harness = _run(
        tools,
        folder,
        tmp_path,
        harness_env={"FAKE_ACP_REFUSE_PROMPT": "after_work"},
        script=script,
    )

    assert first == {"stopReason": "end_turn"}
    assert tools.named("task_release") == []
    texts = editor.texts(sid)
    assert "working on it" in texts
    assert any("ended the turn with an error" in t for t in texts)
    assert any("`tk-a` is still claimed" in t for t in texts)
    # The second message was a turn on the same harness, not a command.
    assert harness["prompts"][1] == "carry on"
    assert USAGE not in texts
    # Ended only when the editor went away, as closed from the editor.
    (end,) = tools.named("workflow_session_end")
    assert end["state"] == "cancelled"


def test_a_harness_with_no_session_id_does_not_start(folder, tmp_path):
    tools = _Tools()

    async def script(conn, sid, editor):
        return sid, await _prompt(conn, sid, "/task tk-a")

    (sid, result), editor, _ = _run(
        tools,
        folder,
        tmp_path,
        harness_env={"FAKE_ACP_NO_SESSION_ID": "1"},
        script=script,
    )

    assert result == {"stopReason": "end_turn"}
    assert any("no session id" in t for t in editor.texts(sid))
    assert tools.named("task_release") == [
        {"slug": "tk-a", "if_claimed_at": CLAIMED_AT}
    ]
    assert tools.named("workflow_session_start") == []


def test_the_local_store_opens_from_the_sessions_folder(tmp_path, monkeypatch):
    """The local server picks its store from the process cwd when it is
    imported, so the first local open happens from the session's folder, not
    wherever the editor started `witan acp`."""
    from witan import acp_agent, config, lsp_plugin
    from witan_core.lsp import folders
    from witan_core.lsp.plugin import Route

    here, elsewhere = tmp_path / "checkout", tmp_path / "elsewhere"
    here.mkdir()
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("WITAN_CONFIG", "relative.toml")
    opened_in = []

    class _Plugin:
        tool_calls = staticmethod(nullcontext)

        def route(self, folder):
            return Route(key="local-store", local=True)

        def open(self, route, folder):
            opened_in.append(Path.cwd())
            return object()

    monkeypatch.setattr(lsp_plugin, "CouncilPlugin", _Plugin)
    monkeypatch.setattr(
        folders,
        "resolve_folder",
        lambda uri, path, explicit: Folder(
            uri=uri, path=path, repo=None, branch=None, target=None
        ),
    )
    monkeypatch.setattr(config, "load", lambda **kwargs: _Cfg())

    open_workspace = acp_agent.council_workspaces(None)
    open_workspace(here)
    open_workspace(here)

    assert opened_in == [here]
    assert os.environ["WITAN_CONFIG"] == str(elsewhere / "relative.toml")


def test_the_event_log_keeps_text_and_names_what_it_cannot_model():
    image = for_log(
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "image", "data": "..."},
        }
    )
    assert image.content.text == "[image]"

    diff = for_log(
        {
            "sessionUpdate": "tool_call",
            "toolCallId": "t1",
            "title": "edit",
            "content": [{"type": "diff", "path": "/a", "newText": "x"}],
            "rawInput": {"blob": "x" * 10_000},
        }
    )
    assert diff.content[0].content.text == "[diff]"
    assert list(diff.raw_input) == ["witan_clipped_chars"]

    assert (
        for_log({"sessionUpdate": "available_commands_update", "availableCommands": []})
        is None
    )
