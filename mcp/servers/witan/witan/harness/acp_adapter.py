"""Run one unattended prompt on a harness that speaks ACP over stdio.

The synchronous side of :mod:`.acp_client`, for a runner: it starts the
harness's ACP server, sends one prompt, answers the harness's permission
requests from :mod:`.permissions`, and stops the server when the turn ends.

A request the policy does not allow, and any question for the user, cancels the
turn. The text of the request comes back as :attr:`.Exit.parked`, so the runner
can hand the task to a person and use the slot for something else. A later
session picks the work up.

An ACP agent only asks about what its own configuration says to ask about.
OpenCode by default runs commands without asking, so :data:`PERMISSION_ENV`
turns the asking on for the session, through its environment.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import threading
from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import Future
from dataclasses import replace
from typing import Any, ClassVar

from acp.exceptions import RequestError

from .acp import Notice, SessionNotification, StopReason
from .acp_client import (
    ACP_COMMANDS,
    AcpSession,
    AcpStartError,
    option_values,
    start_acp_session,
)
from .base import (
    Capability,
    Exit,
    SessionRef,
    SessionSpec,
    Unsupported,
)
from .native import check_resumable, clip
from .permissions import ToolCallFacts, allow_once, refusal
from .transport import STDERR_TAIL_LINES

START_TIMEOUT_SECONDS = 120.0
"""For the server to answer the handshake. It starts its MCP servers first."""
CANCEL_TIMEOUT_SECONDS = 15.0
"""For a cancelled turn to end before the server is stopped anyway."""
EXIT_DRAIN_SECONDS = 1.0
"""For the last output of a harness that exited to be read."""
CLOSE_TIMEOUT_SECONDS = 5.0
LOCATION_WAIT_SECONDS = 2.0
"""For the update that names a call's locations, when the request came first:
OpenCode sends the two independently, in either order."""
STDERR_TAIL_CHARS = 16_000

CLIENT_CAPABILITIES: dict[str, Any] = {
    "fs": {"readTextFile": False, "writeTextFile": False},
    "terminal": False,
    # Advertised so that a question reaches the runner, which parks it.
    "elicitation": {"form": {}},
}

OPENCODE_PERMISSION = {
    "*": "ask",
    "read": "ask",
    "edit": "ask",
    "bash": "ask",
    "external_directory": "ask",
    "webfetch": "ask",
    "websearch": "ask",
    # These act on nothing outside the session. A search outside the worktree
    # still asks, as external_directory.
    "glob": "allow",
    "grep": "allow",
    "list": "allow",
    "todowrite": "allow",
    "skill": "allow",
    # How the worker reads its task and records its outcome. OpenCode names an
    # MCP tool <server>_<tool>.
    "witan_*": "allow",
    "witan-code_*": "allow",
}
"""OpenCode's rules for a worker. The last match wins, so ``*`` comes first.
The tools a rule is likely to exist for already are named one by one: OpenCode
merges these over the rules in its config files, where an existing ``edit``
would otherwise outlast ``*``."""


def _opencode_env(allowed_tools: Sequence[str]) -> dict[str, str]:
    rules = {**OPENCODE_PERMISSION, **dict.fromkeys(allowed_tools, "allow")}
    return {"OPENCODE_PERMISSION": json.dumps(rules)}


PERMISSION_ENV = {"opencode": _opencode_env}
"""Per harness, the environment that makes it ask, given the session's
``allowed_tools``. A harness without one is not run unattended."""


class _Client:
    """The ACP client's half of one session: it answers what the harness asks."""

    def __init__(self, harness: str, spec: SessionSpec) -> None:
        self._harness = harness
        self._worktree = spec.cwd.resolve()
        self._calls: dict[tuple[Any, Any], ToolCallFacts] = {}
        self._updated = asyncio.Condition()
        self.session: AcpSession | None = None
        self.parked = asyncio.Event()
        self.parked_text: str | None = None
        self.cost: Any = None

    async def handle(self, method: str, params: Any, is_notification: bool) -> Any:
        params = params or {}
        if method == "session/update":
            await self._update(params)
            return None
        if is_notification:
            return None
        if method == "session/request_permission":
            return await self._permission(params)
        if method == "elicitation/create":
            await self._park(
                f"{self._harness} asked a question: {params.get('message', '')}",
                {k: params[k] for k in ("requestedSchema", "url") if k in params},
            )
            return {"action": "cancel"}
        raise RequestError.method_not_found(method)

    async def _update(self, params: Mapping[str, Any]) -> None:
        update = params.get("update") or {}
        kind = update.get("sessionUpdate")
        if kind == "usage_update":
            self.cost = update.get("cost") or self.cost
        if kind in ("tool_call", "tool_call_update"):
            key = (params.get("sessionId"), update.get("toolCallId"))
            self._calls[key] = self._calls.get(key, ToolCallFacts()).updated(update)
            async with self._updated:
                self._updated.notify_all()

    async def _facts(self, params: Mapping[str, Any]) -> ToolCallFacts:
        call = params.get("toolCall") or {}
        key = (params.get("sessionId"), call.get("toolCallId"))

        def known() -> ToolCallFacts:
            return self._calls.get(key, ToolCallFacts()).with_request(call)

        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(LOCATION_WAIT_SECONDS), self._updated:
                await self._updated.wait_for(lambda: known().locations)
        return known()

    async def _permission(self, params: Mapping[str, Any]) -> dict[str, Any]:
        cancelled = {"outcome": {"outcome": "cancelled"}}
        facts = await self._facts(params)
        # Checked after the wait: another request may have parked meanwhile.
        if self.parked.is_set():
            return cancelled
        why = refusal(facts, self._worktree)
        option = allow_once(params.get("options") or ())
        if why is None and option is None:
            why = "the harness offers no way to allow this call alone"
        if why is None:
            return {"outcome": {"outcome": "selected", "optionId": option}}
        call = params.get("toolCall") or {}
        await self._park(
            f"{self._harness} asked for permission: {call.get('title', 'untitled')}\n"
            f"Not allowed unattended: {why}",
            call.get("rawInput"),
        )
        return cancelled

    async def _park(self, request: str, detail: Any) -> None:
        """Keep the first request that needs a person, and cancel the turn."""
        if self.parked.is_set():
            return
        if detail:
            request += "\n" + json.dumps(detail, ensure_ascii=False, default=str)
        self.parked_text = clip(request)
        self.parked.set()
        assert self.session is not None
        self.session.note(
            Notice(
                severity="warning",
                title="turn cancelled: a person has to decide",
                description=self.parked_text,
            )
        )
        await self.session.notify("session/cancel", None)


class AcpAgentSession:
    """One prompt on a harness's ACP server, run on a thread of its own."""

    def __init__(
        self,
        harness: str,
        command: Sequence[str],
        spec: SessionSpec,
        resume: str | None,
    ) -> None:
        self._harness = harness
        self._command = command
        self._spec = spec
        self._resume = resume
        self._environ = dict(os.environ)
        self._stderr = ""
        self._opened: Future[AcpSession] = Future()
        self._exit: Exit | None = None
        self._failure: BaseException | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._main: asyncio.Task[None] | None = None
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()
        try:
            self._session = self._opened.result()
        except BaseException:
            # Interrupted while waiting: the harness must not outlive this.
            self._abandon()
            raise
        self.ref: SessionRef = self._session.ref

    @property
    def event_log(self):
        return self._session.event_log

    def events(self) -> Iterator[SessionNotification]:
        return self._session.events()

    def send(self, message: str) -> None:
        raise Unsupported(f"{self._harness} runs one prompt per session here")

    def wait(self) -> Exit:
        self._thread.join()
        if self._failure is not None:
            raise self._failure
        assert self._exit is not None
        return self._exit

    def _abandon(self) -> None:
        if self._loop is not None and self._main is not None:
            with contextlib.suppress(RuntimeError):  # the loop already closed
                self._loop.call_soon_threadsafe(self._main.cancel)
        self._thread.join()

    def _serve(self) -> None:
        try:
            asyncio.run(self._run())
        except BaseException as exc:  # noqa: BLE001 -- raised by start or wait()
            self._failure = exc
            if not self._opened.done():
                self._opened.set_exception(exc)

    def _keep_stderr(self, chunk: str) -> None:
        self._stderr = (self._stderr + chunk)[-STDERR_TAIL_CHARS:]

    @property
    def _stderr_tail(self) -> str:
        lines = self._stderr.splitlines(keepends=True)
        return "".join(lines[-STDERR_TAIL_LINES:])

    async def _run(self) -> None:
        self._loop, self._main = asyncio.get_running_loop(), asyncio.current_task()
        client = _Client(self._harness, self._spec)
        session = client.session = await self._start(client)
        outcome: dict[str, Any] = {}
        try:
            await self._select_model(session)
            self._opened.set_result(session)
            outcome = await self._turn(session, client)
        finally:
            returncode = await session.close(lambda: outcome)
        if not outcome["turn_ended"]:
            # The harness went away on its own, so its status means something.
            returncode = returncode if returncode is not None else -1
        else:
            # An ACP server runs until it is stopped, and how it takes that
            # says nothing about the turn. The log keeps the real status.
            returncode = 0
        self._exit = Exit(
            ref=session.ref,
            returncode=returncode,
            stop_reason=outcome["stop_reason"],
            error=outcome["error"],
            usage=outcome["usage"],
            stderr_tail=self._stderr_tail,
            parked=outcome["parked"],
        )

    async def _start(self, client: _Client) -> AcpSession:
        try:
            async with asyncio.timeout(START_TIMEOUT_SECONDS):
                return await start_acp_session(
                    self._command,
                    self._spec,
                    harness=self._harness,
                    handler=client.handle,
                    client_capabilities=CLIENT_CAPABILITIES,
                    environ=self._environ,
                    resume=self._resume,
                    on_stderr=self._keep_stderr,
                )
        except TimeoutError as exc:
            raise AcpStartError(
                f"{self._harness} did not start a session within "
                f"{START_TIMEOUT_SECONDS:.0f}s\n{self._stderr_tail}"
            ) from exc
        except AcpStartError as exc:
            raise AcpStartError(f"{exc}\n{self._stderr_tail}") from exc

    async def _select_model(self, session: AcpSession) -> None:
        wanted = self._spec.model
        if wanted is None:
            return
        options = session.new_session.get("configOptions") or []
        option = next((o for o in options if o.get("category") == "model"), None)
        if option is None or wanted not in option_values(option):
            raise AcpStartError(f"{self._harness} offers no model {wanted!r}")
        if option.get("currentValue") != wanted:
            try:
                await session.request(
                    "session/set_config_option",
                    {"configId": option["id"], "value": wanted},
                )
            except (RequestError, ConnectionError) as exc:
                raise AcpStartError(
                    f"{self._harness} did not select model {wanted!r}: {exc}"
                ) from exc

    async def _turn(self, session: AcpSession, client: _Client) -> dict[str, Any]:
        """Run the prompt; returns what the log's ``exited`` update records."""
        prompt = asyncio.create_task(
            session.prompt([{"type": "text", "text": self._spec.prompt}])
        )
        parked = asyncio.create_task(client.parked.wait())
        # Its stdout usually closes with it, which fails the prompt. A child
        # that inherited stdout keeps it open, so the exit is watched too.
        gone = asyncio.create_task(session.wait())
        result: Mapping[str, Any] = {}
        error: str | None = None
        ended = True
        try:
            await asyncio.wait(
                {prompt, parked, gone}, return_when=asyncio.FIRST_COMPLETED
            )
            if not prompt.done():
                # Parked or gone. Either way the turn is over soon or never.
                await asyncio.wait(
                    {prompt, gone},
                    timeout=CANCEL_TIMEOUT_SECONDS,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                await asyncio.wait({prompt}, timeout=EXIT_DRAIN_SECONDS)
            if prompt.done():
                result = prompt.result() or {}
            elif gone.done():
                raise ConnectionError
            else:
                error = (
                    "the cancelled turn did not end within "
                    f"{CANCEL_TIMEOUT_SECONDS:.0f}s"
                )
        except RequestError as exc:
            error = f"{exc} {exc.data}" if exc.data else str(exc)
        except ConnectionError:
            ended = False
            error = f"{self._harness} exited before the turn ended"
        finally:
            for task in (prompt, parked, gone):
                task.cancel()
        advertised = session.agent_capabilities.get("sessionCapabilities") or {}
        if ended and advertised.get("close") is not None:
            with contextlib.suppress(TimeoutError, RequestError, ConnectionError):
                async with asyncio.timeout(CLOSE_TIMEOUT_SECONDS):
                    await session.request("session/close", None)
        stop_reason: StopReason | None = result.get("stopReason")
        usage = dict(result.get("usage") or {})
        if client.cost is not None:
            usage["cost"] = client.cost
        return {
            "turn_ended": ended,
            "stop_reason": stop_reason,
            "error": error,
            "usage": usage,
            "parked": client.parked_text,
        }


class AcpAdapter:
    """Any agent that speaks ACP version 1 over stdio, one prompt per session.

    :param harness: The name ``WorkflowSession.harness`` records.
    :param command: The ACP server's argv, by default the harness's own from
        :data:`.acp_client.ACP_COMMANDS`.
    :raises Unsupported: for a harness with no entry in
        :data:`PERMISSION_ENV`.
    """

    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {Capability.ONESHOT, Capability.RESUME, Capability.EVENTS}
    )

    _starting: ClassVar[threading.Lock] = threading.Lock()
    """Held while a server starts. OpenCode's processes share one SQLite
    database, and two starting together can end with "database is locked"."""

    def __init__(self, harness: str, command: Sequence[str] | None = None) -> None:
        if harness not in PERMISSION_ENV:
            raise Unsupported(
                f"witan has no configuration that makes {harness} ask before it "
                "acts, so it is not run unattended"
            )
        self.name = harness
        self.command = tuple(command or ACP_COMMANDS[harness])

    def start(self, spec: SessionSpec) -> AcpAgentSession:
        """Start the harness and send ``spec.prompt``. Returns once the session
        is open.

        ``spec.session_id`` is not used: an ACP agent names its own sessions.

        :raises AcpStartError: when the harness opens no session, or does not
            offer ``spec.model``.
        """
        return self._launch(spec, None)

    def resume(
        self, ref: SessionRef, message: str, spec: SessionSpec
    ) -> AcpAgentSession:
        check_resumable(ref, self.name, spec)
        return self._launch(replace(spec, prompt=message), ref.harness_session_ref)

    def _launch(self, spec: SessionSpec, resume: str | None) -> AcpAgentSession:
        env = {**spec.env, **PERMISSION_ENV[self.name](spec.allowed_tools)}
        with self._starting:
            return AcpAgentSession(
                self.name, self.command, replace(spec, env=env), resume
            )
