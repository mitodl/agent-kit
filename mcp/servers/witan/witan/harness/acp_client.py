"""Drive a harness that speaks ACP v1 over stdio, as its client.

Several harnesses ship their own Agent Client Protocol server (``opencode
acp``, ``kilo acp``, ``copilot --acp``, and Claude Code through
``claude-agent-acp``). This module starts one, pins protocol version 1, opens
one session in a worktree and sends it prompts. Its ``session/update``
notifications are already the event model every adapter normalizes to, so they
are appended to the session's JSONL event log as they arrive and passed on.

Everything else the harness asks of its client (``session/request_permission``,
``fs/*``, ``terminal/*``) goes to a handler the caller supplies. ``witan acp``
relays those to the person's editor; a runner would answer them from its own
policy instead. Unlike :class:`.native.CliAdapter`, the session takes input
while it runs (:attr:`.Capability.LIVE_INPUT`): each :meth:`AcpSession.prompt`
is one more turn.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any

from acp.connection import Connection
from acp.transports import spawn_stdio_transport
from pydantic import TypeAdapter, ValidationError

from ..session_state import SESSION_ID_ENV_VARS
from .acp import (
    PROTOCOL_VERSION,
    Notice,
    SessionInfoUpdate,
    SessionUpdate,
    UserMessageChunk,
    text,
    witan_meta,
)
from .base import Capability, SessionRef, SessionSpec
from .native import clip, clip_raw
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


class AcpStartError(RuntimeError):
    """The harness's ACP server did not start a session."""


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
    :param new_session: The harness's whole ``session/new`` result (modes,
        models, config options), for a caller that shows them.
    """

    capabilities = frozenset(
        {Capability.ONESHOT, Capability.EVENTS, Capability.LIVE_INPUT}
    )

    ref: SessionRef
    new_session: dict[str, Any]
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

    async def close(self) -> int | None:
        """Stop the harness (stdin closed, then terminated) and close the log.
        A second call returns the exit status and does nothing else."""
        if self._closed:
            return self._process.returncode
        self._closed = True
        try:
            await self._stack.aclose()
        finally:
            self._log.write(
                self.ref.harness_session_ref,
                SessionInfoUpdate(
                    meta=witan_meta(
                        lifecycle="exited", returncode=self._process.returncode
                    )
                ),
            )
            self._log.close()
        return self._process.returncode


async def start_acp_session(
    command: Sequence[str],
    spec: SessionSpec,
    *,
    harness: str,
    handler: ClientHandler,
    client_capabilities: Mapping[str, Any],
    mcp_servers: Sequence[Mapping[str, Any]] = (),
    environ: Mapping[str, str] | None = None,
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
    :raises AcpStartError: when the server answers ``initialize`` with a
        protocol version other than 1, or a request fails.
    """
    cwd = spec.cwd.resolve()
    log = EventLog(spec.event_log, meta={"harness": harness, **spec.meta})
    stack = contextlib.AsyncExitStack()
    session_box: dict[str, str] = {}

    async def from_harness(method: str, params: Any, is_notification: bool) -> Any:
        if method == "session/update" and isinstance(params, dict):
            update = params.get("update") or {}
            if (logged := for_log(update)) is not None:
                log.write(params.get("sessionId") or session_box.get("id", ""), logged)
        return await handler(method, params, is_notification)

    try:
        reader, writer, process = await stack.enter_async_context(
            spawn_stdio_transport(
                command[0],
                *command[1:],
                env=agent_environ(
                    spec.env, [*SESSION_ID_ENV_VARS, *spec.unset_env], environ
                ),
                cwd=cwd,
                # The harness's own diagnostics go where this process's do (an
                # editor's agent log); an undrained pipe would stall it.
                stderr=None,
                limit=STDIO_LIMIT_BYTES,
            )
        )
        conn = Connection(from_harness, writer, reader)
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
        new = await conn.send_request(
            "session/new", {"cwd": str(cwd), "mcpServers": list(mcp_servers)}
        )
        session_id = (new or {}).get("sessionId")
        if not isinstance(session_id, str) or not session_id:
            raise AcpStartError(
                f"{' '.join(command)} answered session/new with no session id"
            )
    except AcpStartError:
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
                resumed=False,
                pid=process.pid,
                agent_info=init.get("agentInfo"),
            )
        ),
    )
    return AcpSession(
        ref=ref,
        new_session=new,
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
