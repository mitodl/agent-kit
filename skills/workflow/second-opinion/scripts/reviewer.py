#!/usr/bin/env python3
"""Start or resume a read-only reviewer through the codex, claude or pi CLI.

The second-opinion skill calls this for its plan and code reviews. The reviewer
comes from ``SECOND_OPINION_REVIEWER`` or ``$XDG_CONFIG_HOME/second-opinion/reviewers``
(``<caller family> <backend:model>`` per line, ``*`` as the catch-all), else
``DEFAULT_REVIEWERS``. ``diff`` writes the change to review to a patch file,
leaving out files whose names suggest secrets.

Exit codes: 0 ok, 1 failure, 2 config or usage error, 3 reviewer session not
found, 4 an earlier call on the session is still running.

Stdlib-only, for Python 3.11 or later, so plain ``python3`` runs it from an
installed skill directory; that is also why it uses argparse, not cyclopts.
"""

from __future__ import annotations

import argparse
import fcntl
import fnmatch
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import IO

DEFAULT_TIMEOUT_SECONDS = 30 * 60
BACKENDS = ("codex", "claude", "pi")
EXIT_FAIL, EXIT_CONFIG, EXIT_GONE, EXIT_BUSY = 1, 2, 3, 4
# No leading `-`: the id is passed to the CLI as an argument.
SAFE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\Z")
# Also an argument: no leading `-`, here or after a pi provider's `/`.
SAFE_MODEL = re.compile(r"(?!.*/-)[A-Za-z0-9][A-Za-z0-9._:/~@+\[\]-]*\Z")
# With no config: bare `codex` is codex's own default model, `opus` claude's
# alias for its latest Opus, so neither goes stale.
DEFAULT_REVIEWERS = {"claude": "codex", "*": "claude:opus"}
# What each CLI prints when asked to resume a session it does not have.
GONE_MESSAGES = {
    "claude": "No conversation found with session ID",
    "codex": "no rollout found for thread id",
    "pi": "No session found matching",
}
CLAUDE_TOOLS = ["Read", "Grep", "Glob"]
# Matched against a file's base name, case-insensitively.
SECRET_NAMES = (
    ".env*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore", "id_rsa*",
    "id_ed25519*", "credentials*", ".git-credentials", "secrets*", ".netrc",
    ".npmrc", ".pypirc", ".pgpass", "kubeconfig", "*.tfstate", "*.tfvars",
)  # fmt: skip
# Fixed so the repo's config cannot change the patch: paths from the root,
# renames and copies found, no color, external tool, textconv or submodule
# contents.
GIT_DIFF = [
    "git", "-c", "core.quotePath=false", "diff", "--no-relative", "--no-color",
    "--no-ext-diff", "--no-textconv", "--submodule=short", "--find-copies",
]  # fmt: skip

_child: list[subprocess.Popen] = []


class Fail(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


# --- config ------------------------------------------------------------------


def config_path() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return Path(base) / "second-opinion" / "reviewers"


def parse_value(value: str, where: str) -> tuple[str, str]:
    if value == "codex":
        return "codex", ""
    backend, sep, model = value.partition(":")
    if not sep or backend not in BACKENDS or not model:
        raise Fail(
            EXIT_CONFIG,
            f"{where}: {value!r} is not <backend:model> with backend one of "
            f"{', '.join(BACKENDS)}",
        )
    if not SAFE_MODEL.match(model):
        raise Fail(EXIT_CONFIG, f"{where}: {model!r} is not a usable model id")
    if backend == "pi":
        provider, slash, name = model.partition("/")
        if not slash or not provider or not name:
            raise Fail(
                EXIT_CONFIG,
                f"{where}: a pi reviewer is pi:<provider>/<model>, got {value!r}",
            )
    return backend, model


def model_id(model: str) -> str:
    """The bare model id: no pi provider prefix, no `:thinking` or `[1m]` suffix."""
    bare = model.rsplit("/", 1)[-1].split(":", 1)[0]
    return re.sub(r"\[[^\]]*\]$", "", bare.strip()).lower()


def reviewer_name(backend: str, model: str) -> str:
    return f"{backend}:{model}" if model else backend


def warn_if_same_model(caller_model: str | None, model: str) -> None:
    """Warn when the reviewer is exactly the main session's model."""
    if not caller_model or model_id(caller_model) != model_id(model):
        return
    print(
        "reviewer.py: warning: the reviewer is the same model as the main "
        f"session ({model_id(model)})",
        file=sys.stderr,
        flush=True,
    )


def resolve(caller: str) -> tuple[str, str]:
    env = os.environ.get("SECOND_OPINION_REVIEWER", "").strip()
    if env:
        return parse_value(env, "SECOND_OPINION_REVIEWER")
    path = config_path()
    caller = caller.strip().lower()
    if not path.is_file():
        value = DEFAULT_REVIEWERS.get(caller, DEFAULT_REVIEWERS["*"])
        return parse_value(value, "DEFAULT_REVIEWERS")
    table: dict[str, str] = {}
    for n, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        if len(parts) != 2:
            raise Fail(
                EXIT_CONFIG,
                f"{path}:{n}: expected '<family> <backend:model>', got {raw.strip()!r}",
            )
        family, value = parts[0].lower(), parts[1]
        if family in table:
            raise Fail(EXIT_CONFIG, f"{path}:{n}: a second line for {family!r}")
        parse_value(value, f"{path}:{n}")
        table[family] = value
    value = table.get(caller) or table.get("*")
    if not value:
        raise Fail(
            EXIT_CONFIG,
            f"{path} has no line for model family {caller!r} and no '*' line. "
            f"Add one, for example:\n\n{caller}    <backend:model>",
        )
    return parse_value(value, str(path))


# --- argv --------------------------------------------------------------------


def pi_session_dir(topic_dir: Path) -> Path:
    return topic_dir / "pi-sessions"


def restriction_flags(backend: str, model: str, topic_dir: Path) -> list[str]:
    """The flags that keep a reviewer read-only; shared by start and resume."""
    if backend == "codex":
        return [
            "--json",
            *(["-m", model] if model else []),
            # `codex exec resume` has no -s, so the sandbox is set by config.
            "-c",
            'sandbox_mode="read-only"',
            # Drops the user's and a trusted repo's MCP servers.
            "--ignore-user-config",
            # An `allow` rule in a user or project .rules file runs its command
            # outside the sandbox.
            "--ignore-rules",
            "--skip-git-repo-check",
            # Commands it runs inherit only codex's core env vars, not all of ours.
            "-c",
            'shell_environment_policy.inherit="core"',
        ]
    if backend == "claude":
        return [
            "-p",
            "--model",
            model,
            # Ignores the user's, project's and local settings files.
            "--restricted",
            "--tools",
            ",".join(CLAUDE_TOOLS),
            "--strict-mcp-config",
            "--permission-prompts",
            "none",
            # --restricted keeps the file tools to the working directory and
            # --add-dir. `/` lets claude read what a codex or pi reviewer can:
            # neither CLI can confine reads.
            "--add-dir",
            "/",
            "--output-format",
            "stream-json",
            "--verbose",
        ]
    provider, name = model.split("/", 1)
    return [
        "-p",
        "--mode",
        "json",
        "--provider",
        provider,
        "--model",
        name,
        "--tools",
        "read,grep,find,ls",
        "--no-extensions",
        "--no-mcp",
        "--no-approve",
        "--session-dir",
        str(pi_session_dir(topic_dir)),
    ]


def start_argv(backend: str, model: str, topic_dir: Path, session_id: str) -> list[str]:
    flags = restriction_flags(backend, model, topic_dir)
    if backend == "codex":
        return ["codex", "exec", *flags, "-"]
    return [backend, *flags, "--session-id", session_id]


def resume_argv(
    backend: str, model: str, topic_dir: Path, session_id: str, pi_file: str = ""
) -> list[str]:
    flags = restriction_flags(backend, model, topic_dir)
    if backend == "codex":
        return ["codex", "exec", "resume", *flags, session_id, "-"]
    if backend == "claude":
        return ["claude", *flags, "--resume", session_id]
    # By file path: `--session-id` from another cwd silently makes a blank
    # session with the same id, and `--session <id>` may then pick either.
    return ["pi", *flags, "--session", pi_file]


# --- session token -----------------------------------------------------------


def issued_session(topic_dir: Path, token: str) -> tuple[str, str]:
    """The backend and model a start in this directory logged for the token.

    The token is the session id. Only a logged one resumes, so a token printed
    inside a reviewer's reply cannot pick another backend, model or id.
    """
    log = topic_dir / "reviewer-sessions"
    try:
        lines = log.read_text().splitlines()
    except FileNotFoundError:
        lines = []
    for line in lines:
        parts = line.split()
        if len(parts) == 3 and parts[2] == token:
            return parse_value(parts[1], str(log))
    raise Fail(
        EXIT_CONFIG,
        f"session token not issued in {topic_dir}: take it from the first "
        f"reviewer-session: line of a start, or from {log}",
    )


# --- files and lock ----------------------------------------------------------


def prepare_dir(topic_dir: Path, backend: str) -> None:
    """Make the working directory, or fail if it cannot be written."""
    try:
        (topic_dir / "locks").mkdir(parents=True, exist_ok=True)
        # The agent may have made it first, with its own umask.
        topic_dir.chmod(0o700)
        if backend == "pi":
            pi_session_dir(topic_dir).mkdir(exist_ok=True)
        # A sandbox can refuse the write even when the directory exists.
        with tempfile.TemporaryFile(dir=topic_dir):
            pass
    except OSError as exc:
        raise Fail(
            EXIT_FAIL,
            f"cannot write {topic_dir} ({exc.strerror}). In codex, run this call "
            "with escalated permissions; elsewhere check the directory.",
        ) from None


def write_reply(topic_dir: Path, reply: str) -> Path:
    """Write the reply, renaming it to reply-*.md only once it is whole."""
    fd, partial = tempfile.mkstemp(dir=topic_dir, prefix=".reply-", suffix=".partial")
    try:
        with os.fdopen(fd, "w") as out:
            out.write(reply if reply.endswith("\n") else reply + "\n")
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        unique = Path(partial).name[len(".reply-") : -len(".partial")]
        final = topic_dir / f"reply-{stamp}-{unique}.md"
        os.rename(partial, final)
        return final
    finally:
        Path(partial).unlink(missing_ok=True)


def acquire_lock(path: Path) -> int:
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        raise Fail(
            EXIT_BUSY,
            f"an earlier reviewer call on this session is still running (it "
            f"holds {path}). Wait for it to finish and retry, or stop it.",
        ) from None
    return fd


def announce(topic_dir: Path, backend: str, model: str, token: str) -> None:
    print(f"reviewer-session: {token}", flush=True)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    with open(topic_dir / "reviewer-sessions", "a") as log:
        log.write(f"{stamp} {reviewer_name(backend, model)} {token}\n")


# --- running -----------------------------------------------------------------


def _kill(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _on_signal(signum: int, _frame: object) -> None:
    for proc in _child:
        _kill(proc)
    sys.stderr.write(f"reviewer.py: stopped by signal {signum}; killed the reviewer\n")
    os._exit(EXIT_FAIL)


def run_child(
    argv: list[str],
    prompt_file: Path,
    lock_fd: int,
    timeout: float,
    on_event: Callable[[dict], None],
) -> tuple[int, str]:
    """Run the reviewer CLI, feeding each JSON stdout line to ``on_event``."""
    with open(prompt_file, "rb") as stdin:
        proc = subprocess.Popen(
            argv,
            stdin=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            # Own group so the timeout kills the CLI's children too.
            start_new_session=True,
            # The child holds the session lock for as long as it runs.
            pass_fds=(lock_fd,),
        )
    _child.append(proc)
    stderr: list[str] = []
    reader = threading.Thread(
        target=lambda: stderr.append(proc.stderr.read()), daemon=True
    )
    reader.start()
    timed_out = threading.Event()

    def expire() -> None:
        timed_out.set()
        _kill(proc)

    timer = threading.Timer(timeout, expire)
    timer.daemon = True
    timer.start()
    try:
        for line in proc.stdout:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                on_event(event)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        # An event of a shape the collector does not expect. Without the kill
        # the reviewer would run on, holding the session lock.
        _kill(proc)
        raise Fail(
            EXIT_FAIL,
            f"could not read the reviewer's output ({exc!r}); killed it. The CLI "
            "may have changed its JSON events.",
        ) from None
    except BaseException:
        # A Fail, or anything else (an OSError writing the session log, say),
        # must not leave the reviewer running to its timeout either.
        _kill(proc)
        raise
    finally:
        # The timer stays armed until the child is reaped: a CLI can close
        # stdout and still hang.
        proc.wait()
        timer.cancel()
        # A helper the CLI left running would still hold the session lock.
        _kill(proc)
        reader.join(5)
    if timed_out.is_set():
        raise Fail(
            EXIT_FAIL,
            f"the reviewer did not finish within {timeout:g}s and was killed. "
            "If this ran inside a sandbox (codex), rerun it with escalated permissions.",
        )
    return proc.returncode, "".join(stderr)


def _text_parts(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            p.get("text", "")
            for p in content
            if isinstance(p, dict) and p.get("type") == "text"
        )
    return ""


def _reply_text(value: object) -> str:
    """The reply field, which must be text."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise TypeError(f"the reply is a {type(value).__name__}, not text")
    return value


class Collector:
    """Pulls the session id, the reply and any error out of a backend's events."""

    def __init__(
        self,
        backend: str,
        on_session: Callable[[str], None] | None,
        caller_model: str | None = None,
    ) -> None:
        self.backend = backend
        self.on_session = on_session
        self.caller_model = caller_model
        self.reply = ""
        self.error = ""
        self.started = False

    def __call__(self, ev: dict) -> None:
        kind = ev.get("type")
        if self.backend == "claude":
            if kind == "system" and ev.get("subtype") == "init":
                tools, mcp = ev.get("tools"), ev.get("mcp_servers")
                # A missing field fails too: the check must not pass by absence.
                # claude lists the tools sorted, not in --tools order.
                if (
                    not isinstance(tools, list)
                    or set(tools) != set(CLAUDE_TOOLS)
                    or mcp != []
                ):
                    raise Fail(
                        EXIT_FAIL,
                        f"claude started with tools {tools} and MCP servers {mcp}, "
                        f"expected only {CLAUDE_TOOLS} and none; killed it. The "
                        "claude CLI may have changed how its flags apply.",
                    )
                self.started = True
                # The resolved model: an alias such as `opus` is known only here.
                if isinstance(ev.get("model"), str):
                    warn_if_same_model(self.caller_model, ev["model"])
            elif kind == "user" and ev.get("isSynthetic"):
                # claude continues a reply cut at the output token limit in a
                # new turn, and its result holds only the last one. Its other
                # limit notices ask for the whole answer again.
                text = _text_parts((ev.get("message") or {}).get("content"))
                if text.startswith("Output token limit hit. Resume directly"):
                    self.error = (
                        "claude hit its output token limit, so its result holds "
                        "only the last piece of the reply; ask for a shorter reply"
                    )
            elif kind == "result":
                self.reply = _reply_text(ev.get("result"))
                if ev.get("is_error"):
                    self.error = self.reply or str(ev.get("subtype"))
        elif self.backend == "codex":
            if kind == "thread.started":
                self.started = True
                if self.on_session:
                    self.on_session(str(ev.get("thread_id", "")))
            elif kind == "item.completed":
                item = ev.get("item") or {}
                if item.get("type") == "agent_message":
                    self.reply = _reply_text(item.get("text"))
            elif kind == "turn.completed":
                # An `error` before this was a retry codex recovered from
                # (it reports stream reconnects that way).
                self.error = ""
            elif kind in ("turn.failed", "error"):
                err = ev.get("error")
                self.error = (
                    err.get("message") if isinstance(err, dict) else None
                ) or (ev.get("message") or json.dumps(ev))
        else:
            if kind == "session":
                self.started = True
            elif kind == "agent_end":
                for msg in reversed(ev.get("messages") or []):
                    if isinstance(msg, dict) and msg.get("role") == "assistant":
                        self.reply = _text_parts(msg.get("content"))
                        self.error = msg.get("errorMessage") or ""
                        # Anything but "stop", or no field, is a cut-off reply.
                        stop = msg.get("stopReason")
                        if not self.error and stop != "stop":
                            self.error = f"pi stopped early (stopReason {stop!r})"
                        break


def review(
    backend: str,
    model: str,
    topic_dir: Path,
    prompt_file: Path,
    timeout: float,
    resume_id: str | None,
    caller_model: str | None = None,
) -> int:
    if not prompt_file.is_file():
        raise Fail(EXIT_CONFIG, f"prompt file not found: {prompt_file}")
    if not shutil.which(backend):
        raise Fail(
            EXIT_FAIL,
            f"{backend} is not installed or not on PATH: install it, or pick "
            f"another reviewer in {config_path()}",
        )
    topic_dir = topic_dir.resolve()
    prepare_dir(topic_dir, backend)
    locks = topic_dir / "locks"
    print(f"reviewer: {reviewer_name(backend, model)}", flush=True)
    if backend != "claude":  # claude checks the model it resolved, at start
        warn_if_same_model(caller_model, model)
    on_session = None
    if resume_id is not None:
        # Lock first: a pi start still running may not have written its
        # session file yet, and that is a busy session, not a gone one.
        lock_fd = acquire_lock(locks / f"{resume_id}.lock")
        pi_file = ""
        if backend == "pi":
            matches = sorted(pi_session_dir(topic_dir).glob(f"*_{resume_id}.jsonl"))
            if not matches:
                raise Fail(
                    EXIT_GONE,
                    f"no pi session {resume_id} in {pi_session_dir(topic_dir)}",
                )
            if len(matches) > 1:
                raise Fail(
                    EXIT_FAIL,
                    f"more than one pi session file for {resume_id}: {matches}",
                )
            pi_file = str(matches[0])
        print(f"reviewer-session: {resume_id}", flush=True)
        argv = resume_argv(backend, model, topic_dir, resume_id, pi_file)
    elif backend == "codex":
        # codex names the thread itself; the lock moves to that name once known.
        start_lock = locks / f"start-{uuid.uuid4()}.lock"
        lock_fd = acquire_lock(start_lock)

        def on_session(thread_id: str) -> None:
            if not SAFE_ID.match(thread_id):
                raise Fail(
                    EXIT_FAIL, f"codex reported an unusable thread id {thread_id!r}"
                )
            os.rename(start_lock, locks / f"{thread_id}.lock")
            announce(topic_dir, backend, model, thread_id)

        argv = start_argv(backend, model, topic_dir, "")
    else:
        session_id = str(uuid.uuid4())
        lock_fd = acquire_lock(locks / f"{session_id}.lock")
        announce(topic_dir, backend, model, session_id)
        argv = start_argv(backend, model, topic_dir, session_id)

    collect = Collector(backend, on_session, caller_model)
    returncode, stderr = run_child(argv, prompt_file, lock_fd, timeout, collect)
    # `started` is also what proves claude's restriction check ran.
    if returncode != 0 or collect.error or not collect.reply or not collect.started:
        if resume_id is not None and GONE_MESSAGES[backend] in stderr + collect.error:
            raise Fail(EXIT_GONE, f"{backend} has no session {resume_id}")
        lines = stderr.strip().splitlines()
        detail = collect.error or (lines[-1] if lines else f"exit {returncode}")
        if returncode == 0 and not collect.error and collect.started:
            detail = "it finished without a reply"
        if not collect.started:
            detail += " (the reviewer never started; is the CLI logged in?)"
        raise Fail(EXIT_FAIL, f"{backend} reviewer failed: {detail}")
    final = write_reply(topic_dir, collect.reply)
    print(collect.reply.rstrip("\n"))
    print(f"reviewer-reply: {final}", flush=True)
    return 0


def show(caller: str, caller_model: str | None = None) -> int:
    backend, model = resolve(caller)
    warn_if_same_model(caller_model, model)
    topic = Path("<dir>")
    sid = "<thread_id>" if backend == "codex" else "<uuid>"
    pi_file = "<dir>/pi-sessions/<file for uuid>.jsonl"
    print(f"reviewer: {reviewer_name(backend, model)}")
    for label, argv in (
        ("start:  ", start_argv(backend, model, topic, sid)),
        ("resume: ", resume_argv(backend, model, topic, sid, pi_file)),
    ):
        print(label + shlex.join(argv) + " < <prompt-file>")
    return 0


# --- diff --------------------------------------------------------------------


def secret_name(path: str) -> bool:
    name = path.rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_NAMES)


def shown(path: str) -> str:
    """The path on one line, with control characters escaped."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in path)


def run_git(argv: list[str], out: int | IO[bytes] = subprocess.PIPE) -> str:
    proc = subprocess.run(argv, stdout=out, stderr=subprocess.PIPE, check=False)
    if proc.returncode != 0:
        lines = os.fsdecode(proc.stderr).strip().splitlines()
        detail = lines[-1] if lines else f"exit {proc.returncode}"
        raise Fail(EXIT_FAIL, f"git failed: {detail}")
    return os.fsdecode(proc.stdout or b"")


def name_groups(limit: list[str]) -> list[list[str]]:
    """The changed files' names; a rename or copy is one group of two."""
    listing = run_git([*GIT_DIFF, "--name-status", "-z", *limit])
    fields = iter(listing.split("\0")[:-1])
    groups = []
    for status in fields:
        names = [next(fields)]
        if status[0] in "RC":
            names.append(next(fields))
        groups.append(names)
    return groups


def write_diff(
    topic_dir: Path, revs: list[str], paths: list[str], untracked: list[str]
) -> int:
    """Write the change to a patch in the directory, leaving out secret files."""
    for rev in revs:
        verify = ["git", "rev-parse", "--verify", "--quiet", f"{rev}^{{commit}}"]
        if subprocess.run(verify, capture_output=True, check=False).returncode:
            raise Fail(EXIT_CONFIG, f"not a commit in this repository: {shown(rev)}")
    if untracked and len(revs) == 2:
        raise Fail(EXIT_CONFIG, "--untracked needs one revision, not two")
    files = [os.path.abspath(path) for path in untracked]
    for path in files:
        # A symlink's name says nothing about the file the reviewer would open.
        if not os.path.isfile(path) or os.path.islink(path):
            raise Fail(EXIT_CONFIG, f"not a regular file: {shown(path)}")
    topic_dir = topic_dir.resolve()
    prepare_dir(topic_dir, "")

    # The whole repo, whatever paths were asked for: a rename whose
    # secret-named side is outside them would show as a plain added file.
    groups = name_groups([*revs, "--"])
    # Both names: leaving out one side shows the other as a whole file.
    leave = {n for names in groups if any(map(secret_name, names)) for n in names}
    # `:/`: the whole repo, not the current directory. `top`: the names are
    # from the repo root. `literal`: a `*` or `[` in a name is not a pattern.
    drop = [f":(top,literal,exclude){name}" for name in sorted(leave)]
    spec = [*revs, "--", *(paths or [":/"]), *drop]
    if paths:
        groups = name_groups([*revs, "--", *paths])
    in_scope = dict.fromkeys(name for names in groups for name in names)

    patch = "none"
    if any(name not in leave for name in in_scope):
        fd, patch = tempfile.mkstemp(dir=topic_dir, prefix="diff-", suffix=".patch")
        try:
            with os.fdopen(fd, "wb") as out:
                run_git([*GIT_DIFF, *spec], out)
        except BaseException:
            os.unlink(patch)
            raise
    print(f"diff: {shown(patch)}")
    for name in [*in_scope, *files]:
        if name in leave or secret_name(name):
            print(f"left-out: {shown(name)}")
    for path in files:
        if not secret_name(path):
            print(f"untracked: {shown(path)}")
    return 0


def _user_path(value: str) -> Path:
    return Path(value).expanduser()


def _timeout(value: str) -> float:
    seconds = float(value)
    # Past TIMEOUT_MAX the timer thread dies and nothing stops the reviewer.
    if not 0 < seconds <= threading.TIMEOUT_MAX:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a positive number of seconds"
        )
    return seconds


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    p_start = sub.add_parser("start", help="start a new reviewer session")
    p_resume = sub.add_parser("resume", help="send a prompt to an existing session")
    p_resume.add_argument(
        "--session", required=True, help="token from reviewer-session:"
    )
    p_diff = sub.add_parser(
        "diff",
        help="write the change to a patch file in --dir, leaving out secret files",
        usage="%(prog)s --dir DIR rev [rev] [--untracked PATH]... [-- PATH...]",
    )
    p_diff.add_argument("revs", nargs="+", metavar="rev")
    p_diff.add_argument(
        "--untracked",
        action="append",
        default=[],
        metavar="PATH",
        help="a new file to hand the reviewer by path",
    )
    for p in (p_start, p_resume, p_diff):
        # A quoted `~` reaches us unexpanded and would make a `~` directory
        # in the caller's working directory.
        p.add_argument(
            "--dir",
            required=True,
            type=_user_path,
            help="the review's working directory",
        )
    for p in (p_start, p_resume):
        p.add_argument("--prompt-file", required=True, type=_user_path)
        p.add_argument(
            "--timeout",
            type=_timeout,
            default=DEFAULT_TIMEOUT_SECONDS,
            help="seconds before the reviewer is killed (default: %(default)s, "
            "30 minutes)",
        )
    p_show = sub.add_parser(
        "show", help="print the reviewer and its argv; runs nothing"
    )
    for p in (p_start, p_show):
        p.add_argument(
            "--caller", required=True, help="the main session's model family"
        )
        p.add_argument(
            "--caller-model", help="the main session's exact model id, for a warning"
        )
    argv = sys.argv[1:] if argv is None else argv
    paths: list[str] = []
    # argparse would take the paths after `--` as more revs.
    if argv[:1] == ["diff"] and "--" in argv:
        paths = argv[argv.index("--") + 1 :]
        argv = argv[: argv.index("--")]
    args = parser.parse_args(argv)
    if args.command == "diff" and len(args.revs) > 2:
        p_diff.error("give one or two revisions")

    # Replies, the session log and the CLI's own session files hold what was
    # reviewed.
    os.umask(0o077)
    # SIGHUP too: a closed terminal must not leave the reviewer running.
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, _on_signal)
    try:
        if args.command == "show":
            return show(args.caller, args.caller_model)
        if args.command == "diff":
            return write_diff(args.dir, args.revs, paths, args.untracked)
        if args.command == "start":
            backend, model = resolve(args.caller)
            return review(
                backend,
                model,
                args.dir,
                args.prompt_file,
                args.timeout,
                None,
                args.caller_model,
            )
        backend, model = issued_session(args.dir, args.session)
        return review(
            backend, model, args.dir, args.prompt_file, args.timeout, args.session
        )
    except Fail as exc:
        print(f"reviewer.py: {exc}", file=sys.stderr)
        return exc.code
    except OSError as exc:
        print(f"reviewer.py: {exc}", file=sys.stderr)
        return EXIT_FAIL


if __name__ == "__main__":
    sys.exit(main())
