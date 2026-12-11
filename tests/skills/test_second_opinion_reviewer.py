"""Tests for skills/workflow/second-opinion/scripts/reviewer.py.

The script runs as a subprocess against stub ``codex``/``claude``/``pi``
binaries: PATH holds only the stub directory, and HOME and XDG_CONFIG_HOME are
throwaway, so no real CLI or config is ever reached. Stdlib-only
(``python3 -m unittest``) because the script itself is.
"""

from __future__ import annotations

import fcntl
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = (
    Path(__file__).resolve().parents[2]
    / "skills/workflow/second-opinion/scripts/reviewer.py"
)

# No __pycache__ beside the script: agent-kit copies the whole skill directory.
sys.dont_write_bytecode = True
_spec = importlib.util.spec_from_file_location("reviewer", SCRIPT)
reviewer = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reviewer)

# One stub serves all three CLIs; it branches on its own file name and
# STUB_MODE (see the `mode ==` checks below). STUB_TOOLS and STUB_MCP
# (JSON) override claude's tools and MCP servers. STUB_TID sets codex's thread
# id, STUB_STOP pi's stopReason, and STUB_GRANDLOCK makes the stub lock that
# file, fork a sleeping grandchild that inherits the lock, and write the
# grandchild's pid into the file.
STUB = r"""
import json, os, sys, time, uuid
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
mode = os.environ.get("STUB_MODE", "ok")
prompt = sys.stdin.read()
with open(os.path.join(os.environ["STUB_LOG"], name + ".jsonl"), "a") as f:
    f.write(json.dumps({"argv": args, "prompt": prompt}) + "\n")
if os.environ.get("STUB_PIDFILE"):
    with open(os.environ["STUB_PIDFILE"], "w") as f:
        f.write(str(os.getpid()))
if os.environ.get("STUB_GRANDLOCK"):
    import fcntl
    # Locked before the fork, so the grandchild holds it from its first moment.
    lfd = os.open(os.environ["STUB_GRANDLOCK"], os.O_RDWR | os.O_CREAT)
    fcntl.flock(lfd, fcntl.LOCK_EX)
    gpid = os.fork()
    if gpid == 0:
        # Off the pipes, so only a group kill can stop it.
        os.close(1)
        os.close(2)
        time.sleep(60)
        os._exit(0)
    os.write(lfd, str(gpid).encode())
    os.close(lfd)

def out(ev):
    print(json.dumps(ev), flush=True)

def flag(f):
    return args[args.index(f) + 1] if f in args else None

reply = "" if mode == "empty" else "LGTM from " + name
if mode == "gone":
    print({
        "claude": "No conversation found with session ID: x",
        "codex": "Error: thread/resume: thread/resume failed: no rollout found for thread id x",
        "pi": "No session found matching 'x'",
    }[name], file=sys.stderr)
    sys.exit(1)
if mode == "fail":
    print("not logged in", file=sys.stderr)
    sys.exit(1)
if mode == "closeout":
    sys.stdout.flush()
    os.close(1)
    time.sleep(60)
if name == "claude":
    sid = flag("--session-id") or flag("--resume")
    init = {"type": "system", "subtype": "init", "session_id": sid, "tools": json.loads(os.environ.get("STUB_TOOLS") or '["Glob", "Grep", "Read"]'), "mcp_servers": json.loads(os.environ.get("STUB_MCP") or "[]"), "model": os.environ.get("STUB_MODEL") or "stub-model"}
    if mode == "nomcp":
        del init["mcp_servers"]
    if mode != "noinit":
        out(init)
    if mode == "hang":
        time.sleep(60)
    if mode == "tokenlimit":
        out({"type": "user", "isSynthetic": True, "message": {"role": "user", "content": [{"type": "text", "text": "Output token limit hit. Resume directly."}]}})
    if mode == "toolresult":
        out({"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]}})
    out({"type": "result", "subtype": "success", "is_error": False, "result": reply})
elif name == "codex":
    tid = args[-2] if "resume" in args else os.environ.get("STUB_TID") or str(uuid.uuid4())
    out({"type": "thread.started", "thread_id": tid})
    if mode == "hang":
        time.sleep(60)
    if mode == "baditem":
        out({"type": "item.completed", "item": "not an object"})
        time.sleep(60)
    if mode == "reconnect":
        out({"type": "error", "message": "Reconnecting... 1/5"})
    out({"type": "item.completed", "item": {"type": "agent_message", "text": reply}})
    if mode == "turnfailed":
        out({"type": "turn.failed", "error": {"message": "stream ended"}})
    elif mode == "errorlast":
        out({"type": "error", "message": "stream ended"})
    else:
        out({"type": "turn.completed"})
else:
    if mode == "hangnofile":
        time.sleep(60)
    if flag("--session-id"):
        sid = flag("--session-id")
        path = os.path.join(flag("--session-dir"), "2026-11-10T00-00-00-000Z_" + sid + ".jsonl")
        with open(path, "w") as f:
            f.write("{}\n")
    else:
        sid = os.path.basename(flag("--session")).split("_", 1)[1][: -len(".jsonl")]
    out({"type": "session", "id": sid})
    if mode == "hang":
        time.sleep(60)
    out({"type": "agent_end", "messages": [
        {"role": "user", "content": prompt},
        {"role": "assistant", "content": [{"type": "text", "text": reply}], "stopReason": os.environ.get("STUB_STOP") or "stop"},
    ]})
if mode == "exitcode":
    sys.exit(3)
"""

CONFIG = """\
# family  reviewer
claude    codex:gpt-test
gpt       claude:opus-test   # trailing comment
*         pi:prov/model-test
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def _flag(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


def _lock_free(path: Path, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    fd = os.open(path, os.O_RDWR)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return True
            except BlockingIOError:
                if time.monotonic() > deadline:
                    return False
                time.sleep(0.05)
    finally:
        os.close(fd)


def _wait_dead(pid: int, seconds: float = 5.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not _alive(pid):
            return True
        time.sleep(0.05)
    return False


class ReviewerTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.xdg = self.root / "xdg"
        self.log = self.root / "log"
        self.log.mkdir()
        self.topic = self.root / "topic"
        self.prompt = self.root / "prompt.md"
        self.prompt.write_text("Review `plan.md` for $HOME-style problems.\n")
        for name in ("codex", "claude", "pi"):
            path = self.bin / name
            path.write_text(f"#!{sys.executable}\n{STUB}")
            path.chmod(0o755)

    def env(self, **extra: str) -> dict[str, str]:
        return {
            "PATH": str(self.bin),
            "HOME": str(self.root / "home"),
            "XDG_CONFIG_HOME": str(self.xdg),
            "STUB_LOG": str(self.log),
            **extra,
        }

    def write_config(self, text: str = CONFIG) -> None:
        path = self.xdg / "second-opinion" / "reviewers"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def run_script(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            env=self.env(**env),
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def start(self, *extra: str, **env: str) -> subprocess.CompletedProcess:
        return self.run_script(
            "start",
            "--caller",
            "glm",
            "--dir",
            str(self.topic),
            "--prompt-file",
            str(self.prompt),
            *extra,
            **env,
        )

    def resume(self, token: str, **env: str) -> subprocess.CompletedProcess:
        return self.run_script(
            "resume",
            "--session",
            token,
            "--dir",
            str(self.topic),
            "--prompt-file",
            str(self.prompt),
            **env,
        )

    def calls(self, name: str) -> list[dict]:
        path = self.log / f"{name}.jsonl"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def issue(self, backend: str, model: str, token: str) -> str:
        """Log a session as a start would, so resume accepts its token."""
        self.topic.mkdir(parents=True, exist_ok=True)
        with open(self.topic / "reviewer-sessions", "a") as log:
            log.write(f"2026-01-01T00:00:00Z {backend}:{model} {token}\n")
        return token

    def assert_failed(self, out: subprocess.CompletedProcess, message: str) -> None:
        """Exit 1 with the message, and no reply printed or left in a file."""
        self.assertEqual(out.returncode, 1, out.stdout)
        self.assertIn(message, out.stderr)
        self.assertNotIn("LGTM", out.stdout)
        self.assertEqual(list(self.topic.glob("reply-*")), [])
        self.assertEqual(list(self.topic.glob(".reply-*")), [])

    @staticmethod
    def token_of(out: str) -> str:
        for line in out.splitlines():
            if line.startswith("reviewer-session: "):
                return line.split(": ", 1)[1]
        raise AssertionError(f"no reviewer-session line in {out!r}")

    # --- config ---------------------------------------------------------

    def test_no_config_exits_2_with_example_lines(self) -> None:
        out = self.run_script("show", "--caller", "claude")
        self.assertEqual(out.returncode, 2)
        self.assertIn("claude    codex:", out.stderr)
        self.assertIn("SECOND_OPINION_REVIEWER", out.stderr)

    def test_show_picks_the_reviewer(self) -> None:
        brackets = (
            "claude claude:claude-opus-5-5[1m]\n"
            "gpt pi:openrouter/~anthropic/claude-haiku-latest:high\n"
        )
        for config, caller, env, expected in [
            # The family line wins, case-insensitively, then the catch-all.
            (CONFIG, "claude", {}, "codex:gpt-test"),
            (CONFIG, "GPT", {}, "claude:opus-test"),
            (CONFIG, "glm", {}, "pi:prov/model-test"),
            (
                CONFIG,
                "claude",
                {"SECOND_OPINION_REVIEWER": "codex:other"},
                "codex:other",
            ),
            # Real ids the model-id check must not reject.
            (brackets, "claude", {}, "claude:claude-opus-5-5[1m]"),
            (brackets, "gpt", {}, "pi:openrouter/~anthropic/claude-haiku-latest:high"),
        ]:
            with self.subTest(caller=caller, env=env, expected=expected):
                self.write_config(config)
                out = self.run_script("show", "--caller", caller, **env)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(out.stdout.splitlines()[0], f"reviewer: {expected}")

    def test_no_matching_line_and_no_catch_all_exits_2(self) -> None:
        self.write_config("claude codex:gpt-test\n")
        out = self.run_script("show", "--caller", "glm")
        self.assertEqual(out.returncode, 2)
        self.assertIn("'glm'", out.stderr)

    def test_same_provider_reviewer_is_allowed(self) -> None:
        self.write_config(
            "claude claude:claude-sonnet-5-5\ngpt pi:openai-codex/gpt-m\n"
        )
        for caller in ("claude", "gpt"):
            with self.subTest(caller=caller):
                out = self.run_script(
                    "show", "--caller", caller, "--caller-model", "other-model"
                )
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertNotIn("warning", out.stderr)

    def test_warns_only_when_the_reviewer_is_the_callers_exact_model(self) -> None:
        for caller_model, reviewer_value, warns in [
            ("claude-opus-5-5", "claude:claude-opus-5-5", True),
            ("Claude-Opus-5-5", "pi:openrouter/anthropic/claude-opus-5-5:high", True),
            ("gpt-6.1-sol", "codex:gpt-6.1-sol", True),
            ("gpt-6.1-sol", "pi:openai-codex/gpt-6.1-sol", True),
            ("claude-opus-5-5", "claude:claude-sonnet-5-5", False),
            ("gpt-6.1-sol", "codex:gpt-6-luna", False),
            # Claude Code's 1M-context variant is the same model.
            ("claude-opus-5-5", "claude:claude-opus-5-5[1m]", True),
            ("claude-opus-5-5", "pi:anthropic/claude-opus-5-5[1m]:high", True),
            (None, "claude:claude-opus-5-5", False),
        ]:
            with self.subTest(caller_model=caller_model, reviewer=reviewer_value):
                args = ["show", "--caller", "any"]
                if caller_model:
                    args += ["--caller-model", caller_model]
                out = self.run_script(*args, SECOND_OPINION_REVIEWER=reviewer_value)
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(
                    "same model as the main session" in out.stderr, warns, out.stderr
                )

    def test_same_model_reviewer_warns_once_and_still_runs(self) -> None:
        for caller_model, value, stub_model, warnings in [
            ("gpt-6.1-sol", "codex:gpt-6.1-sol", "", 1),
            ("claude-opus-5-5", "claude:claude-opus-5-5", "claude-opus-5-5", 1),
            # An alias is checked against the model claude reports at start.
            ("claude-opus-5-5", "claude:opus", "claude-opus-5-5", 1),
            ("claude-opus-5-5", "claude:opus", "claude-sonnet-5-5", 0),
        ]:
            with self.subTest(value=value, stub_model=stub_model):
                out = self.start(
                    "--caller-model",
                    caller_model,
                    SECOND_OPINION_REVIEWER=value,
                    STUB_MODEL=stub_model,
                )
                self.assertEqual(out.returncode, 0, out.stderr)
                self.assertEqual(
                    out.stderr.count("same model as the main session"), warnings
                )
                self.assertIn("reviewer-reply: ", out.stdout)

    def test_bad_config_lines_exit_2(self) -> None:
        for text in [
            "claude openrouter:x\n",
            "claude codex\n",
            "claude codex:\n",
            "claude pi:no-provider\n",
            "claude codex:a extra\n",
            "claude codex:a\nclaude claude:b\n",
            "claude codex:-m\n",
            "claude pi:prov/-m\n",
            "claude codex:a;b\n",
        ]:
            with self.subTest(config=text):
                self.write_config(text)
                out = self.run_script("show", "--caller", "claude")
                self.assertEqual(out.returncode, 2)

    def test_show_runs_nothing(self) -> None:
        self.write_config()
        out = self.run_script("show", "--caller", "claude")
        self.assertIn("codex exec resume", out.stdout)
        self.assertEqual(list(self.log.iterdir()), [])

    # --- argv and token -------------------------------------------------

    def test_start_and_resume_share_the_restrictions(self) -> None:
        topic = Path("/t")
        required = {
            "codex": ["--json", "--ignore-user-config", "--ignore-rules"],
            "claude": ["-p", "--restricted", "--strict-mcp-config"],
            "pi": ["-p", "--no-extensions", "--no-mcp", "--no-approve"],
        }
        # Flag and value together: a value alone proves nothing about its flag.
        pairs = {
            "codex": [("-m", "m"), ("-c", 'sandbox_mode="read-only"')],
            "claude": [
                ("--model", "m"),
                ("--permission-prompts", "none"),
                ("--output-format", "stream-json"),
            ],
            "pi": [
                ("--provider", "p"),
                ("--model", "m"),
                ("--tools", "read,grep,find,ls"),
                ("--mode", "json"),
            ],
        }
        models = {"codex": "m", "claude": "m", "pi": "p/m"}
        for backend, model in models.items():
            with self.subTest(backend=backend):
                flags = reviewer.restriction_flags(backend, model, topic)
                for flag in required[backend]:
                    self.assertIn(flag, flags)
                for flag, value in pairs[backend]:
                    self.assertEqual(_flag(flags, flag), value)
                for argv in (
                    reviewer.start_argv(backend, model, topic, "id"),
                    reviewer.resume_argv(backend, model, topic, "id", "/t/f.jsonl"),
                ):
                    n = len(flags)
                    self.assertTrue(
                        any(argv[i : i + n] == flags for i in range(len(argv))),
                        f"{argv} lacks {flags}",
                    )
        claude = reviewer.restriction_flags("claude", "m", topic)
        self.assertEqual(claude[claude.index("--tools") + 1], "Read,Grep,Glob")
        # The same reach as codex and pi, which cannot confine reads.
        self.assertEqual(claude.count("--add-dir"), 1)
        self.assertEqual(claude[claude.index("--add-dir") + 1], "/")
        # Checked live on codex 0.170.0: with it, a variable in the caller's
        # environment no longer reaches the reviewer's commands.
        codex = reviewer.restriction_flags("codex", "m", topic)
        self.assertIn('shell_environment_policy.inherit="core"', codex)
        self.assertEqual(
            codex[codex.index('shell_environment_policy.inherit="core"') - 1], "-c"
        )

    def test_resume_refuses_a_token_this_directory_never_issued(self) -> None:
        # A reply can print any token; only one a start logged here resumes.
        out = self.resume("abc-123")
        self.assertEqual(out.returncode, 2, out.stderr)
        self.assertIn("not issued", out.stderr)
        self.issue("codex", "m", "abc-1234")
        self.assertEqual(self.resume("abc-123").returncode, 2)
        self.assertEqual(self.calls("codex"), [])

    # --- runs -----------------------------------------------------------

    def assert_reply(self, out: subprocess.CompletedProcess, backend: str) -> Path:
        self.assertEqual(out.returncode, 0, out.stderr)
        lines = out.stdout.splitlines()
        self.assertTrue(lines[0].startswith(f"reviewer: {backend}:"), lines)
        self.assertTrue(lines[1].startswith("reviewer-session: "), lines)
        self.assertIn(f"LGTM from {backend}", lines)
        self.assertTrue(lines[-1].startswith("reviewer-reply: "), lines)
        reply = Path(lines[-1].split(": ", 1)[1])
        self.assertEqual(reply.read_text(), f"LGTM from {backend}\n")
        return reply

    def test_claude_start_then_resume(self) -> None:
        env = {"SECOND_OPINION_REVIEWER": "claude:opus-test"}
        first = self.start(**env)
        reply1 = self.assert_reply(first, "claude")
        sid = self.token_of(first.stdout)
        self.assertIn(sid, (self.topic / "reviewer-sessions").read_text())
        # Another reviewer set now: resume still takes the logged one.
        second = self.resume(sid, SECOND_OPINION_REVIEWER="codex:other")
        reply2 = self.assert_reply(second, "claude")
        self.assertNotEqual(reply1, reply2)
        self.assertTrue(reply1.exists())
        start_call, resume_call = self.calls("claude")
        self.assertEqual(start_call["argv"][-2:], ["--session-id", sid])
        self.assertEqual(resume_call["argv"][-2:], ["--resume", sid])
        self.assertEqual(_flag(resume_call["argv"], "--model"), "opus-test")
        self.assertEqual(start_call["prompt"], self.prompt.read_text())

    def test_codex_start_then_resume(self) -> None:
        env = {"SECOND_OPINION_REVIEWER": "codex:gpt-test"}
        first = self.start(**env)
        self.assert_reply(first, "codex")
        tid = self.token_of(first.stdout)
        self.assertTrue((self.topic / "locks" / f"{tid}.lock").exists())
        self.assert_reply(
            self.resume(tid, SECOND_OPINION_REVIEWER="claude:other"), "codex"
        )
        start_call, resume_call = self.calls("codex")
        self.assertEqual(start_call["argv"][:1], ["exec"])
        self.assertEqual(resume_call["argv"][:2], ["exec", "resume"])
        self.assertEqual(resume_call["argv"][-2:], [tid, "-"])
        self.assertEqual(_flag(resume_call["argv"], "-m"), "gpt-test")

    def test_pi_start_then_resume_by_file(self) -> None:
        env = {"SECOND_OPINION_REVIEWER": "pi:prov/model-test"}
        first = self.start(**env)
        self.assert_reply(first, "pi")
        token = self.token_of(first.stdout)
        self.assert_reply(
            self.resume(token, SECOND_OPINION_REVIEWER="pi:other/other"), "pi"
        )
        start_call, resume_call = self.calls("pi")
        self.assertIn("--session-id", start_call["argv"])
        session_file = resume_call["argv"][resume_call["argv"].index("--session") + 1]
        self.assertTrue(Path(session_file).is_file())
        for call in (start_call, resume_call):
            self.assertEqual(_flag(call["argv"], "--provider"), "prov")
            self.assertEqual(_flag(call["argv"], "--model"), "model-test")

    def test_session_gone_exits_3(self) -> None:
        sessions = self.topic / "pi-sessions"
        sessions.mkdir(parents=True)
        (sessions / "x_p-1.jsonl").write_text("{}\n")
        for backend, model, sid, env in [
            ("claude", "m", "c-1", {"STUB_MODE": "gone"}),
            ("codex", "m", "x-1", {"STUB_MODE": "gone"}),
            ("pi", "p/m", "p-1", {"STUB_MODE": "gone"}),
            # No session file: the script says so without running pi.
            ("pi", "p/m", "missing-id", {}),
        ]:
            with self.subTest(backend=backend, sid=sid):
                pi_calls = len(self.calls("pi"))
                out = self.resume(self.issue(backend, model, sid), **env)
                self.assertEqual(out.returncode, 3, out.stderr)
                if sid == "missing-id":
                    self.assertEqual(len(self.calls("pi")), pi_calls)

    def test_claude_bad_start_is_rejected(self) -> None:
        for name, env, message in [
            (
                "extra tool",
                {"STUB_TOOLS": '["Bash", "Glob", "Grep", "Read"]'},
                "'Bash'",
            ),
            # claude 2.1.322 had no Grep/Glob and reported only Read.
            ("missing tool", {"STUB_TOOLS": '["Read"]'}, "started with tools ['Read']"),
            ("no init event", {"STUB_MODE": "noinit"}, "never started"),
            ("no MCP field", {"STUB_MODE": "nomcp"}, "MCP servers None"),
            (
                "an MCP server",
                {"STUB_MCP": '[{"name": "x", "status": "connected"}]'},
                "MCP servers [{'name': 'x'",
            ),
        ]:
            with self.subTest(name):
                self.assert_failed(
                    self.start(SECOND_OPINION_REVIEWER="claude:m", **env), message
                )

    def start_until_killed(
        self, timeout: str, pidfile: Path, **env: str
    ) -> tuple[str, float]:
        """Run a start whose reviewer must be killed; return stderr and seconds."""
        began = time.monotonic()
        out = self.start("--timeout", timeout, STUB_PIDFILE=str(pidfile), **env)
        elapsed = time.monotonic() - began
        self.assertEqual(out.returncode, 1, out.stderr)
        self.assertNotIn("Traceback", out.stderr)
        self.assertTrue(_wait_dead(int(pidfile.read_text())))
        return out.stderr, elapsed

    def test_a_bad_event_kills_the_reviewer_at_once(self) -> None:
        # Each stub hangs after the bad event: one that exits by itself would
        # pass without the kill.
        for name, backend, env, message in [
            (
                "a tool list set() cannot hold",
                "claude",
                {"STUB_MODE": "hang", "STUB_TOOLS": '[["Read"], "Glob", "Grep"]'},
                "could not read the reviewer's output",
            ),
            (
                "an item that is not an object",
                "codex",
                {"STUB_MODE": "baditem"},
                "could not read the reviewer's output",
            ),
            (
                "a tool it must not have",
                "claude",
                {"STUB_MODE": "hang", "STUB_TOOLS": '["Bash", "Glob", "Grep", "Read"]'},
                "'Bash'",
            ),
        ]:
            with self.subTest(name):
                stderr, elapsed = self.start_until_killed(
                    "20",
                    self.root / f"pid-{len(name)}",
                    SECOND_OPINION_REVIEWER=f"{backend}:m",
                    **env,
                )
                self.assertIn(message, stderr)
                self.assertNotIn("did not finish", stderr)
                self.assertLess(elapsed, 10, "killed by the timeout, not at once")

    def test_any_other_exception_kills_the_reviewer_at_once(self) -> None:
        # The session log is a directory, so announce() raises an OSError in
        # the codex thread.started callback. The stub hangs after that event:
        # one that exits by itself would pass without the kill.
        (self.topic / "reviewer-sessions").mkdir(parents=True)
        stderr, elapsed = self.start_until_killed(
            "20",
            self.root / "pid",
            SECOND_OPINION_REVIEWER="codex:m",
            STUB_MODE="hang",
        )
        self.assertTrue(stderr.startswith("reviewer.py: "), stderr)
        self.assertIn("reviewer-sessions", stderr)
        self.assertLess(elapsed, 10, "killed by the timeout, not at once")

    def test_timeout_kills_the_reviewer_and_its_children(self) -> None:
        grand = self.root / "grand.lock"
        # A CLI that hangs with a child of its own, and one that closed stdout
        # and then hangs.
        for backend, env in [
            ("claude", {"STUB_MODE": "hang", "STUB_GRANDLOCK": str(grand)}),
            ("codex", {"STUB_MODE": "closeout"}),
        ]:
            with self.subTest(backend=backend):
                stderr, _ = self.start_until_killed(
                    "1",
                    self.root / f"pid-{backend}",
                    SECOND_OPINION_REVIEWER=f"{backend}:m",
                    **env,
                )
                self.assertIn("did not finish", stderr)
        gpid = int(grand.read_text())
        self.addCleanup(lambda: _alive(gpid) and os.kill(gpid, signal.SIGKILL))
        # The lock, not the pid: a killed grandchild nobody reaps stays a
        # zombie that os.kill(pid, 0) still finds, but it holds no files.
        self.assertTrue(_lock_free(grand), "grandchild survived")

    def test_cut_off_reply_fails(self) -> None:
        for reviewer, env, message in [
            ("pi:p/m", {"STUB_STOP": "length"}, "length"),
            ("pi:p/m", {"STUB_STOP": "aborted"}, "aborted"),
            ("claude:m", {"STUB_MODE": "tokenlimit"}, "output token limit"),
        ]:
            with self.subTest(message):
                out = self.start(SECOND_OPINION_REVIEWER=reviewer, **env)
                self.assert_failed(out, message)
        # An ordinary user event from claude is not a cut-off reply.
        out = self.start(SECOND_OPINION_REVIEWER="claude:m", STUB_MODE="toolresult")
        self.assert_reply(out, "claude")

    def test_unsafe_codex_thread_id_fails(self) -> None:
        out = self.start(SECOND_OPINION_REVIEWER="codex:m", STUB_TID="../x")
        self.assert_failed(out, "unusable thread id")
        self.assertFalse((self.topic / "x.lock").exists())
        self.assertNotIn("reviewer-session:", out.stdout)

    def test_codex_reconnect_before_a_completed_turn_is_not_a_failure(self) -> None:
        out = self.start(SECOND_OPINION_REVIEWER="codex:m", STUB_MODE="reconnect")
        self.assert_reply(out, "codex")

    def test_codex_error_without_a_completed_turn_fails(self) -> None:
        for mode in ("turnfailed", "errorlast"):
            with self.subTest(mode=mode):
                out = self.start(SECOND_OPINION_REVIEWER="codex:m", STUB_MODE=mode)
                self.assert_failed(out, "stream ended")

    def test_tilde_paths_expand_to_home(self) -> None:
        home = self.root / "home"
        home.mkdir()
        (home / "prompt.md").write_text("hi\n")
        out = self.run_script(
            "start",
            "--caller",
            "glm",
            "--dir",
            "~/topic",
            "--prompt-file",
            "~/prompt.md",
            SECOND_OPINION_REVIEWER="codex:m",
        )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertTrue((home / "topic" / "reviewer-sessions").exists())
        self.assertFalse((self.root / "~").exists())

    def test_no_reply_or_a_nonzero_exit_fails(self) -> None:
        for backend, model in [("claude", "m"), ("codex", "m"), ("pi", "p/m")]:
            for mode, message in [("empty", "without a reply"), ("exitcode", "exit 3")]:
                with self.subTest(backend=backend, mode=mode):
                    out = self.start(
                        SECOND_OPINION_REVIEWER=f"{backend}:{model}", STUB_MODE=mode
                    )
                    self.assert_failed(out, message)

    def test_working_files_are_private(self) -> None:
        # The skill has the agent create the directory before the first call.
        self.topic.mkdir()
        self.topic.chmod(0o755)
        self.assert_reply(self.start(SECOND_OPINION_REVIEWER="claude:m"), "claude")
        for path in [
            self.topic,
            self.topic / "reviewer-sessions",
            *self.topic.glob("reply-*"),
        ]:
            self.assertEqual(path.stat().st_mode & 0o077, 0, path)

    def test_failed_start_is_not_session_gone(self) -> None:
        out = self.start(SECOND_OPINION_REVIEWER="codex:m", STUB_MODE="fail")
        self.assert_failed(out, "never started")

    def test_cli_missing_exits_1(self) -> None:
        (self.bin / "codex").unlink()
        self.assert_failed(
            self.start(SECOND_OPINION_REVIEWER="codex:m"), "not installed"
        )

    @unittest.skipIf(os.geteuid() == 0, "root can write a read-only directory")
    def test_unwritable_dir_exits_1_before_running(self) -> None:
        self.topic.mkdir()
        self.topic.chmod(0o500)
        self.addCleanup(self.topic.chmod, 0o700)
        out = self.start(SECOND_OPINION_REVIEWER="claude:m")
        self.assertEqual(out.returncode, 1)
        self.assertIn("escalated permissions", out.stderr)
        self.assertEqual(self.calls("claude"), [])

    def _hanging(
        self, pidfile: Path, *args: str, **env: str
    ) -> tuple[subprocess.Popen, int]:
        """Run the script in the background and wait for its stub, which hangs."""
        proc = subprocess.Popen(
            [
                sys.executable,
                str(SCRIPT),
                *args,
                "--dir",
                str(self.topic),
                "--prompt-file",
                str(self.prompt),
            ],
            env=self.env(STUB_PIDFILE=str(pidfile), **{"STUB_MODE": "hang", **env}),
            cwd=self.root,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 10
        while not (pidfile.exists() and pidfile.read_text()):
            self.assertLess(time.monotonic(), deadline, "stub never started")
            time.sleep(0.05)
        child = int(pidfile.read_text())
        self.addCleanup(lambda: _alive(child) and os.kill(child, signal.SIGKILL))
        return proc, child

    def test_resume_of_a_pi_start_still_running_is_busy(self) -> None:
        # The pi start hangs before writing its session file.
        self._hanging(
            self.root / "pid",
            "start",
            "--caller",
            "glm",
            SECOND_OPINION_REVIEWER="pi:p/m",
            STUB_MODE="hangnofile",
        )
        token = (self.topic / "reviewer-sessions").read_text().split()[-1]
        out = self.resume(token)
        self.assertEqual(out.returncode, 4, out.stderr)
        self.assertEqual(len(self.calls("pi")), 1)

    def test_lock_outlives_a_killed_script(self) -> None:
        token = self.token_of(self.start(SECOND_OPINION_REVIEWER="claude:m").stdout)
        proc, child = self._hanging(self.root / "pid", "resume", "--session", token)
        # SIGKILL leaves the script no chance to clean up; only the child,
        # through the fd it inherited, still holds the lock.
        proc.send_signal(signal.SIGKILL)
        proc.wait(5)
        self.assertTrue(_alive(child))
        busy = self.resume(token)
        self.assertEqual(busy.returncode, 4, busy.stderr)
        os.kill(child, signal.SIGKILL)
        self.assertTrue(_wait_dead(child))
        self.assertEqual(self.resume(token).returncode, 0)

    def test_a_signal_kills_the_reviewer(self) -> None:
        # SIGHUP is what a closed terminal sends.
        for sig in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig=sig.name):
                token = self.token_of(
                    self.start(SECOND_OPINION_REVIEWER="claude:m").stdout
                )
                proc, child = self._hanging(
                    self.root / f"pid-{sig.name}", "resume", "--session", token
                )
                proc.send_signal(sig)
                self.assertEqual(proc.wait(5), 1)
                self.assertTrue(_wait_dead(child))
                self.assertEqual(list(self.topic.glob(".reply-*")), [])


if __name__ == "__main__":
    unittest.main()
