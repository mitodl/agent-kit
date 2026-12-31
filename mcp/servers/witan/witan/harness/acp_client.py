"""Drive a harness that speaks ACP v1 over stdio, as its client.

Several harnesses ship their own Agent Client Protocol server (``opencode
acp``, ``kilo acp``, ``copilot --acp``, and Claude Code through
``claude-agent-acp``). This module starts one, pins protocol version 1, opens
one session in a worktree and sends it prompts. Its ``session/update``
notifications are already the event model every adapter normalizes to, so they
are appended to the session's JSONL event log as they arrive and passed on.

Everything else the harness asks of its client (``session/request_permission``,
``fs/*``, ``terminal/*``) goes to a handler the caller supplies. ``witan acp``
relays those to the person's editor; :class:`.acp_adapter.AcpAdapter` answers
them from a runner's own policy instead. Unlike :class:`.native.CliAdapter`,
the session takes input while it runs (:attr:`.Capability.LIVE_INPUT`): each
:meth:`AcpSession.prompt` is one more turn.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from typing import Any

from acp.connection import Connection
from acp.transports import spawn_stdio_transport
from pydantic import TypeAdapter, ValidationError

from ..session_state import SESSION_ID_ENV_VARS
from .acp import (
    PROTOCOL_VERSION,
    Notice,
    SessionInfoUpdate,
    SessionNotification,
    SessionUpdate,
    UserMessageChunk,
    text,
    witan_meta,
)
from .base import Capability, ResumeUnavailable, SessionRef, SessionSpec
from .native import clip, clip_raw
from .process_group import spawn_in_group
from .transport import EventLog, agent_environ, this_host

ACP_COMMANDS: dict[str, tuple[str, ...]] = {
    "opencode": ("opencode", "acp"),
    "kilo": ("kilo", "acp"),
    "copilot": ("copilot", "--acp"),
    "claude": ("claude-agent-acp",),
}
"""The command that starts each harness's ACP server, keyed by the agent name
witan's config uses. Checked against ``--help`` on opencode 1.19.6, kilo
7.8.40 and Copilot CLI 1.0.122; ``claude-agent-acp`` is the binary of the npm
package ``@agentclientprotocol/claude-agent-acp``. Pi has no ACP mode."""

STDIO_LIMIT_BYTES = 50 * 1024 * 1024
"""The largest JSON-RPC line read from either side, as the ACP SDK's own
``run_agent`` sets it: a prompt with embedded files exceeds asyncio's 64 KiB."""

STDERR_CHUNK_BYTES = 8192
STDERR_DRAIN_SECONDS = 1.0

ClientHandler = Callable[[str, Any, bool], Awaitable[Any]]
"""Answers what the harness asks of its client: ``(method, params,
is_notification)``, with ``params`` as the harness sent them."""

_UPDATE = TypeAdapter(SessionUpdate)
_CHUNKS = frozenset(
    {"user_message_chunk", "agent_message_chunk", "agent_thought_chunk"}
)
_TOOL_CALLS = frozenset({"tool_call", "tool_call_update"})
_LOGGED = frozenset(
    {
        *_CHUNKS,
        *_TOOL_CALLS,
        "plan",
        "current_mode_update",
        "session_info_update",
        "usage_update",
        "notice",
    }
)
"""The update kinds the event log models (:data:`.acp.SessionUpdate`). Others
(e.g. ``available_commands_update``) are relayed but not logged."""


def session_environ(
    spec: SessionSpec, environ: Mapping[str, str] | None = None
) -> dict[str, str]:
    """The environment ``spec``'s harness runs in: ``environ`` (this process's
    by default) with every agent session id removed, so the harness's own witan
    names its own session, and ``spec``'s changes applied."""
    return agent_environ(spec.env, [*SESSION_ID_ENV_VARS, *spec.unset_env], environ)


@contextlib.asynccontextmanager
async def _shared_group(
    command: Sequence[str], *, env: Mapping[str, str], cwd: Path, stderr: int | None
) -> AsyncIterator[asyncio.subprocess.Process]:
    async with spawn_stdio_transport(
        command[0],
        *command[1:],
        env=env,
        cwd=cwd,
        stderr=stderr,
        limit=STDIO_LIMIT_BYTES,
    ) as (_, _, process):
        yield process


class AcpStartError(RuntimeError):
    """The harness's ACP server did not start a session."""


def option_values(option: Mapping[str, Any]) -> list[Any]:
    """A select config option's values, its groups' included."""
    values = []
    for item in option.get("options") or []:
        if "value" in item:
            values.append(item["value"])
        values += [o["value"] for o in item.get("options") or [] if "value" in o]
    return values


class _StderrDrain:
    """Hands a harness's stderr to ``sink`` as it arrives, so a full pipe
    can't stall it."""

    def __init__(self, sink: Callable[[str], None]) -> None:
        self._sink = sink
        self._task: asyncio.Task[None] | None = None

    def start(self, stream: asyncio.StreamReader) -> None:
        self._task = asyncio.create_task(self._drain(stream))

    async def _drain(self, stream: asyncio.StreamReader) -> None:
        while chunk := await stream.read(STDERR_CHUNK_BYTES):
            self._sink(chunk.decode("utf-8", "replace"))

    async def stop(self) -> None:
        """Read what is left. Bounded, because a child the harness left
        running can hold the pipe open after it exits."""
        if self._task is not None:
            await asyncio.wait({self._task}, timeout=STDERR_DRAIN_SECONDS)
            self._task.cancel()


def _logged_content(item: Mapping[str, Any]) -> dict[str, Any]:
    """A tool call's content item as text: its text clipped, anything else (a
    diff, a terminal) named by its type."""
    inner: Mapping[str, Any] = item.get("content") or {}
    if item.get("type") == "content" and inner.get("type") == "text":
        return {"type": "content", "content": text(clip(inner["text"])).wire()}
    return {"type": "content", "content": text(f"[{item.get('type')}]").wire()}


def for_log(update: Mapping[str, Any]) -> SessionUpdate | None:
    """``update`` as the event log records it, or ``None`` for a kind it skips.

    Clipped like a native adapter's events, and narrowed to the text content
    the log models: an image chunk or a diff in a tool call is named, not kept.
    """
    kind = update.get("sessionUpdate")
    if kind not in _LOGGED:
        return None
    record: dict[str, Any] = dict(update)
    if kind in _CHUNKS:
        content: Mapping[str, Any] = record.get("content") or {}
        if content.get("type") != "text":
            record["content"] = text(f"[{content.get('type')}]").wire()
    if kind in _TOOL_CALLS:
        if isinstance(record.get("content"), list):
            record["content"] = [_logged_content(item) for item in record["content"]]
        for key in ("rawInput", "rawOutput"):
            if key in record:
                record[key] = clip_raw(record[key])
    try:
        return _UPDATE.validate_python(record)
    except ValidationError as exc:
        return Notice(
            severity="warning",
            title=f"{kind} the event log could not record",
            description=clip(str(exc)),
        )


@dataclass
class AcpSession:
    """One session on a harness's ACP server, which runs until :meth:`close`.

    :param ref: Where the session lives; ``harness_session_ref`` is the id the
        harness's ACP server gave the session.
    :param new_session: The harness's whole result for the request that opened
        the session (modes, models, config options), for a caller that shows
        them.
    :param agent_capabilities: What the harness advertised at ``initialize``.
    """

    capabilities = frozenset(
        {Capability.ONESHOT, Capability.EVENTS, Capability.LIVE_INPUT}
    )

    ref: SessionRef
    new_session: dict[str, Any]
    agent_capabilities: dict[str, Any]
    _conn: Connection
    _process: asyncio.subprocess.Process
    _stack: contextlib.AsyncExitStack
    _log: EventLog
    _closed: bool = False

    @property
    def event_log(self):
        return self._log.path

    @property
    def returncode(self) -> int | None:
        return self._process.returncode

    def _params(self, params: Mapping[str, Any] | None) -> dict[str, Any]:
        return {**(params or {}), "sessionId": self.ref.harness_session_ref}

    async def prompt(self, blocks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """Run one turn; returns the harness's ``session/prompt`` result."""
        for block in blocks:
            if block.get("type") == "text":
                self._log.write(
                    self.ref.harness_session_ref,
                    UserMessageChunk(content=text(block["text"])),
                )
        return await self._conn.send_request(
            "session/prompt", self._params({"prompt": list(blocks)})
        )

    async def request(self, method: str, params: Mapping[str, Any] | None) -> Any:
        """Send any other session request (e.g. ``session/set_mode``)."""
        return await self._conn.send_request(method, self._params(params))

    async def notify(self, method: str, params: Mapping[str, Any] | None) -> None:
        """Send a session notification (``session/cancel``)."""
        await self._conn.send_notification(method, self._params(params))

    async def wait(self) -> int:
        """The harness's exit status, once it exits."""
        return await self._process.wait()

    def events(self) -> Iterator[SessionNotification]:
        """This run's notifications, read back from the log until it closes."""
        return self._log.follow()

    def note(self, update: SessionUpdate) -> None:
        """Record an update of this side's own in the event log."""
        self._log.write(self.ref.harness_session_ref, update)

    async def close(
        self, meta: Callable[[], Mapping[str, Any]] | None = None
    ) -> int | None:
        """Stop the harness (stdin closed, then terminated) and close the log.
        A second call returns the exit status and does nothing else.

        :param meta: Called once the harness has stopped, for witan fields to
            add to the log's ``exited`` update.
        """
        if self._closed:
            return self._process.returncode
        self._closed = True
        try:
            await self._stack.aclose()
        finally:
            try:
                self.note(
                    SessionInfoUpdate(
                        meta=witan_meta(
                            lifecycle="exited",
                            returncode=self._process.returncode,
                            **(meta() if meta else {}),
                        )
                    )
                )
            finally:
                self._log.close()
        return self._process.returncode


async def _open_session(
    conn: Connection,
    capabilities: Mapping[str, Any],
    params: Mapping[str, Any],
    resume: str | None,
    replaying: Callable[[bool], None],
) -> dict[str, Any]:
    """Open a new session, or ``resume`` one by the means the harness
    advertises: ``session/resume``, else ``session/load``.

    ``session/load`` replays the whole conversation as updates. The event log
    a resume appends to already has them, so they are dropped.
    """
    if resume is None:
        return await conn.send_request("session/new", params) or {}
    params = {**params, "sessionId": resume}
    if (capabilities.get("sessionCapabilities") or {}).get("resume") is not None:
        opened = await conn.send_request("session/resume", params)
    elif capabilities.get("loadSession"):
        replaying(True)
        try:
            opened = await conn.send_request("session/load", params)
        finally:
            replaying(False)
    else:
        raise ResumeUnavailable("the harness advertises no way to resume a session")
    # Neither result names the session: it is the one that was asked for.
    return {**(opened or {}), "sessionId": resume}


async def start_acp_session(
    command: Sequence[str],
    spec: SessionSpec,
    *,
    harness: str,
    handler: ClientHandler,
    client_capabilities: Mapping[str, Any],
    mcp_servers: Sequence[Mapping[str, Any]] = (),
    environ: Mapping[str, str] | None = None,
    resume: str | None = None,
    on_stderr: Callable[[str], None] | None = None,
    own_group: bool = False,
) -> AcpSession:
    """Start ``command``'s ACP server in ``spec.cwd`` and open one session.

    Sends no prompt: the caller sends ``spec.prompt`` (or anything else) with
    :meth:`AcpSession.prompt`. ``spec.env`` and ``spec.unset_env`` apply as
    they do for a native adapter, and every agent session id variable is
    removed, so the harness's own witan names its own session.

    :param command: The ACP server's argv, e.g. ``ACP_COMMANDS["opencode"]``.
    :param harness: The name ``WorkflowSession.harness`` records.
    :param handler: Answers the harness's client-side requests and receives
        its ``session/update`` notifications, after they are logged.
    :param client_capabilities: What to tell the harness its client can do.
        A relay passes its own client's, so the harness asks only for what
        that client serves.
    :param mcp_servers: ``session/new``'s MCP servers, in ACP's shape.
    :param environ: The environment the harness starts from, this
        process's by default. A caller whose other threads change
        ``os.environ`` passes a copy taken on the thread that changes it.
    :param resume: The harness's id for an earlier session to continue,
        instead of opening a new one.
    :param on_stderr: Receives the harness's stderr. Without it, stderr goes
        where this process's does.
    :param own_group: Run the harness in a process group of its own, which is
        stopped whole, and notice its exit even while a child holds its stdio.
        Needs ``on_stderr``. Otherwise the harness shares this process's group,
        so a terminal's Ctrl-C reaches both, and only the harness is stopped.
    :raises ResumeUnavailable: when ``resume`` is set and the harness
        advertises neither ``session/resume`` nor ``session/load``.
    :raises AcpStartError: when the server answers ``initialize`` with a
        protocol version other than 1, or a request fails.
    """
    cwd = spec.cwd.resolve()
    log = EventLog(spec.event_log, meta={"harness": harness, **spec.meta})
    stack = contextlib.AsyncExitStack()
    session_box: dict[str, str] = {}
    replay = False

    def replaying(value: bool) -> None:
        nonlocal replay
        replay = value

    async def from_harness(method: str, params: Any, is_notification: bool) -> Any:
        if method == "session/update" and replay:
            return None
        if method == "session/update" and isinstance(params, dict):
            update = params.get("update") or {}
            if (logged := for_log(update)) is not None:
                log.write(params.get("sessionId") or session_box.get("id", ""), logged)
        return await handler(method, params, is_notification)

    drain = _StderrDrain(on_stderr) if on_stderr else None
    try:
        if drain is not None:
            # Pushed before the transport, so it stops after the harness has.
            stack.push_async_callback(drain.stop)
        env = session_environ(spec, environ)
        if own_group:
            assert drain is not None
            transport = spawn_in_group(
                command, env=env, cwd=cwd, limit=STDIO_LIMIT_BYTES
            )
        else:
            # The harness's own diagnostics go where this process's do (an
            # editor's agent log); an undrained pipe would stall it.
            transport = _shared_group(
                command,
                env=env,
                cwd=cwd,
                stderr=asyncio.subprocess.PIPE if drain else None,
            )
        process = await stack.enter_async_context(transport)
        assert process.stdin is not None and process.stdout is not None
        if drain is not None:
            assert process.stderr is not None
            drain.start(process.stderr)
        conn = Connection(from_harness, process.stdin, process.stdout)
        stack.push_async_callback(conn.close)
        init = await conn.send_request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "clientCapabilities": dict(client_capabilities),
                "clientInfo": {"name": "witan", "version": version("witan-council")},
            },
        )
        if (init or {}).get("protocolVersion") != PROTOCOL_VERSION:
            raise AcpStartError(
                f"{' '.join(command)} answered protocol version "
                f"{(init or {}).get('protocolVersion')!r}; witan speaks ACP "
                f"{PROTOCOL_VERSION}"
            )
        capabilities = init.get("agentCapabilities") or {}
        new = await _open_session(
            conn,
            capabilities,
            {"cwd": str(cwd), "mcpServers": list(mcp_servers)},
            resume,
            replaying,
        )
        session_id = new.get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise AcpStartError(
                f"{' '.join(command)} answered session/new with no session id"
            )
    except (AcpStartError, ResumeUnavailable):
        await _abandon(stack, log)
        raise
    except Exception as exc:
        await _abandon(stack, log)
        raise AcpStartError(
            f"{' '.join(command)} did not start a session: {exc}"
        ) from exc
    except BaseException:
        # Cancelled mid-start: the subprocess must not outlive the caller.
        await _abandon(stack, log)
        raise

    session_box["id"] = session_id
    ref = SessionRef(
        harness=harness, harness_session_ref=session_id, host=this_host(), cwd=cwd
    )
    log.write(
        session_id,
        SessionInfoUpdate(
            meta=witan_meta(
                lifecycle="started",
                protocol_version=PROTOCOL_VERSION,
                host=ref.host,
                cwd=str(cwd),
                resumed=resume is not None,
                pid=process.pid,
                agent_info=init.get("agentInfo"),
            )
        ),
    )
    return AcpSession(
        ref=ref,
        new_session=new,
        agent_capabilities=capabilities,
        _conn=conn,
        _process=process,
        _stack=stack,
        _log=log,
    )


async def _abandon(stack: contextlib.AsyncExitStack, log: EventLog) -> None:
    try:
        await stack.aclose()
    finally:
        log.close()
