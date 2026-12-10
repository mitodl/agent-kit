"""``witan acp``: an ACP agent an editor talks to, which starts witan work.

Launch mode 2 of ADR 0012 (``docs/adr/0012-editor-integration-architecture.md``,
"5. Launch modes and per-editor fallbacks"). An ACP client (Zed's agent panel,
JetBrains AI Assistant, CodeCompanion, agent-shell) starts ``witan acp`` and
opens a session in a folder. The person picks the work with a slash command:

- ``/task tk-…`` claims the task and starts the agent on it,
- ``/project wp-…`` starts the agent on the project's ready tasks, which it
  claims itself,
- ``/ready`` lists the folder's ready tasks and active projects.

The launch is the launch contract's (``build_launch_spec``, called in-process
the way the language server calls it), so the claim is bare and the agent gets
the spec's ``env`` and ``unset_env``. The agent is the harness's own ACP server
(:data:`witan.harness.acp_client.ACP_COMMANDS`), driven through
:mod:`witan.harness.acp_client`. From then on this process relays: the
person's prompts go to the harness, and its session updates, permission
requests and file and terminal requests come back to the editor, so the person
answers every permission prompt the harness raises. Nothing is auto-allowed.

The session is recorded in the graph (``workflow_session_start`` with
``runner="witan acp"``, ``mode="live"``) under the harness's own session id,
and ended when the harness exits.
"""

from __future__ import annotations

import asyncio
import os
import re
import uuid
from collections.abc import Callable, Coroutine, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from importlib.metadata import version
from pathlib import Path
from typing import Any

from acp.connection import Connection, StreamDirection, StreamEvent
from acp.exceptions import RequestError

from agent_config_kit.config import xdg_base_dir
from witan_core.lsp import Folder, escape_markdown
from witan_core.observability import get_logger

from .cli._common import _fn
from .cli.run_helpers import build_launch_spec
from .harness.acp import PROTOCOL_VERSION
from .harness.acp_client import (
    ACP_COMMANDS,
    STDIO_LIMIT_BYTES,
    AcpSession,
    AcpStartError,
    start_acp_session,
)
from .harness.base import SessionSpec

logger = get_logger("witan.acp_agent")

RUNNER = "witan acp"
"""What ``WorkflowSession.runner`` records for a session this agent started."""

READY_LIMIT = 20
"""How many ready tasks ``/ready`` lists, as ``task_ready``'s default does."""

COMMANDS = [
    {
        "name": "task",
        "description": "Claim a witan task and start the agent on it",
        "input": {"hint": "tk-… slug, then any instructions to add"},
    },
    {
        "name": "project",
        "description": "Start the agent on a witan project's ready tasks",
        "input": {"hint": "wp-… slug, then any instructions to add"},
    },
    {
        "name": "ready",
        "description": "List ready witan tasks and active projects for this folder",
    },
]

_COMMAND = re.compile(
    r"^/(?P<name>task|project|ready)\b\s*(?P<slug>\S*)\s*(?P<rest>.*)$", re.DOTALL
)

USAGE = (
    "Pick the work first: `/task tk-…` claims a task and starts the agent on "
    "it, `/project wp-…` starts it on a project's ready tasks, and `/ready` "
    "lists what is ready here. Anything after the slug is added to the prompt."
)

_SESSION_METHODS = frozenset(
    {"session/set_mode", "session/set_config_option", "session/set_model"}
)
"""Session requests passed to the harness once there is one."""

_WORK = frozenset(
    {
        "agent_message_chunk",
        "agent_thought_chunk",
        "tool_call",
        "tool_call_update",
        "plan",
    }
)
"""Session updates that show a harness acting on a prompt, as opposed to
reporting its state (usage, commands, config, mode)."""


@dataclass(frozen=True)
class Workspace:
    """The graph a session's folder routes to, as the language server routes it.

    :param tools: The tool provider: the local store or a deployment's proxy.
    :param calls: Wraps every tool call (prompts off, a refused local write
        raised as an error).
    """

    folder: Folder
    cfg: Any
    tools: Any
    calls: Callable[[], AbstractContextManager[None]]


def council_workspaces(explicit_target: str | None) -> Callable[[Path], Workspace]:
    """Route a folder the way witan-council's language-server plugin does.

    One process serves one local store (ADR 0012, "Read path"), so a folder
    that routes to a second one is refused rather than read from the first.
    """
    from witan_core.lsp.folders import resolve_folder

    from . import config as cfg_module
    from .lsp_plugin import CouncilPlugin

    plugin = CouncilPlugin()
    providers: dict[Any, Any] = {}
    local_key: list[Any] = []

    def open_workspace(cwd: Path) -> Workspace:
        folder = resolve_folder(cwd.as_uri(), cwd, explicit_target)
        route = plugin.route(folder)
        if route.local:
            if local_key and local_key[0] != route.key:
                raise RequestError.invalid_params(
                    {
                        "details": f"{cwd} uses a different local witan store "
                        f"({route.key}) from this agent's first session "
                        f"({local_key[0]}); start another `witan acp` for it."
                    }
                )
            local_key[:] = [route.key]
        key = (route.key, route.guard)
        if key not in providers:
            if route.local and not any(k[0] == route.key for k in providers):
                # The local server resolves its store from the process cwd
                # when its module is imported, which happens in open() below,
                # so pin the cwd to this folder first, as the language-server
                # host does (witan_core.lsp.host.Host.context). A relative
                # WITAN_CONFIG named a file from the old cwd; keep it so.
                if config := os.environ.get("WITAN_CONFIG", "").strip():
                    os.environ["WITAN_CONFIG"] = str(
                        Path(config).expanduser().absolute()
                    )
                os.chdir(cwd)
            providers[key] = plugin.open(route, folder)
        return Workspace(
            folder=folder,
            cfg=cfg_module.load(target=folder.target, project_path=cwd),
            tools=providers[key],
            calls=plugin.tool_calls,
        )

    return open_workspace


@dataclass
class _Session:
    id: str
    cwd: Path
    mcp_servers: list[Any]
    workspace: Workspace
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    launch: asyncio.Task[dict[str, Any]] | None = None
    """The launch in progress, which outlives the request that started it so
    it can clean up its claim and harness when the session goes away."""
    starting: asyncio.Future[AcpSession] | None = None
    """The harness's start, while its handshake is in flight."""
    harness: AcpSession | None = None
    spec: Mapping[str, Any] | None = None
    record: str | None = None
    """The ``ws-`` slug of the graph's record of this session, until it ends."""
    watcher: asyncio.Task[None] | None = None
    prompted: bool = False
    """Whether the harness has been sent a prompt: until then a cancel stops
    the launch rather than going to the harness."""
    worked: bool = False
    """Whether the harness has acted on a prompt (said something, called a
    tool, asked the person): after that its work is not given back."""
    cancelled: bool = False
    closed: bool = False

    @property
    def aborted(self) -> bool:
        return self.closed or self.cancelled


class WitanAcpAgent:
    """The agent side facing the editor, and the relay to each harness.

    :param open_workspace: Routes a session's folder to its graph. Called on
        the graph worker thread.
    :param agent: The harness to start, overriding the folder's config.
    :param model: The model to select in the harness's ``model`` config
        option once it starts.
    :param command: The harness's ACP server argv, overriding
        :data:`ACP_COMMANDS`.
    :param started_with_target: Whether ``--target`` or ``WITAN_TARGET``
        chose the target for every folder.
    :param log_dir: Where each session's JSONL event log goes.
    """

    def __init__(
        self,
        *,
        open_workspace: Callable[[Path], Workspace],
        agent: str | None = None,
        model: str | None = None,
        command: Sequence[str] | None = None,
        started_with_target: bool = False,
        log_dir: Path | None = None,
    ) -> None:
        self._open_workspace = open_workspace
        self._agent = agent
        self._model = model
        self._command = tuple(command) if command else None
        self._started_with_target = started_with_target
        self._log_dir = (
            log_dir
            or xdg_base_dir("XDG_STATE_HOME", Path(".local") / "state")
            / "witan"
            / "acp"
        )
        # Every graph call runs here: the sync dispatch runs its own event
        # loop per call, which cannot nest inside this one, and one thread
        # keeps the local store's client single-threaded as the CLI has it.
        self._graph = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="witan-acp-graph"
        )
        self._sessions: dict[str, _Session] = {}
        self._announce: set[str] = set()
        self._client_capabilities: dict[str, Any] = {}
        self._client: Connection | None = None
        self._background: set[asyncio.Task[Any]] = set()
        """Launches and watchers still running, which shutdown waits for."""

    def _spawn(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    # ── serving ───────────────────────────────────────────────────────────

    async def serve(self, reader: asyncio.StreamReader, writer: Any) -> None:
        """Answer the editor on ``reader``/``writer`` until it disconnects."""
        client = self._client = Connection(
            self._from_client,
            writer,
            reader,
            observers=[self._after_send],
            listening=False,
        )
        try:
            await client.main_loop()
        finally:
            for session in list(self._sessions.values()):
                await self._stop(
                    session, state="cancelled", how="the editor disconnected"
                )
            # A launch still starting sees its session closed and releases
            # its own claim and harness, and a watcher may be ending a
            # record; both need the graph worker, so wait for them first.
            await asyncio.gather(*self._background, return_exceptions=True)
            await client.close()
            self._graph.shutdown(wait=True)

    async def _after_send(self, event: StreamEvent) -> None:
        # The available commands name a session the client only knows once
        # the session/new response has gone out.
        if event.direction is not StreamDirection.OUTGOING:
            return
        session_id = (event.message.get("result") or {}).get("sessionId")
        if session_id in self._announce:
            self._announce.discard(session_id)
            await self._update(
                session_id,
                {
                    "sessionUpdate": "available_commands_update",
                    "availableCommands": COMMANDS,
                },
            )

    async def _in_graph(
        self, workspace: Workspace | None, fn: Callable[..., Any], /, **kwargs: Any
    ) -> Any:
        def call() -> Any:
            if workspace is None:
                return fn(**kwargs)
            with workspace.calls():
                return _fn(fn)(**kwargs)

        return await asyncio.get_running_loop().run_in_executor(self._graph, call)

    async def _update(self, session_id: str, update: Mapping[str, Any]) -> None:
        assert self._client is not None
        try:
            await self._client.send_notification(
                "session/update", {"sessionId": session_id, "update": dict(update)}
            )
        except ConnectionError:
            # The editor is gone; a launch still cleaning up has nobody to tell.
            logger.info("acp.update_dropped", session=session_id)

    async def _say(self, session_id: str, message: str) -> None:
        await self._update(
            session_id,
            {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": message},
            },
        )

    # ── the editor's requests ─────────────────────────────────────────────

    async def _from_client(
        self, method: str, params: Any, is_notification: bool
    ) -> Any:
        params = params or {}
        if method == "initialize":
            self._client_capabilities = params.get("clientCapabilities") or {}
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "agentCapabilities": {
                    "loadSession": False,
                    # The harness is not chosen yet, so promise only what
                    # every ACP agent takes: text and resource links.
                    "promptCapabilities": {
                        "image": False,
                        "audio": False,
                        "embeddedContext": False,
                    },
                    "mcpCapabilities": {"http": False, "sse": False},
                },
                "agentInfo": {
                    "name": "witan",
                    "title": "witan",
                    "version": version("witan-council"),
                },
                "authMethods": [],
            }
        if method == "authenticate":
            return {}
        if method == "session/new":
            return await self._new_session(params)
        session = self._sessions.get(params.get("sessionId"))
        if session is None:
            if is_notification:
                return None
            raise RequestError.invalid_params(
                {"details": f"no session {params.get('sessionId')!r}"}
            )
        if method == "session/prompt":
            return await self._prompt(session, params)
        if method == "session/cancel":
            if session.prompted and session.harness is not None:
                await session.harness.notify(method, _without_session(params))
            elif session.launch is not None and not session.launch.done():
                session.cancelled = True
                if session.starting is not None:
                    session.starting.cancel()
            return None
        if method == "session/close":
            await self._stop(session, state="cancelled")
            return {}
        if method in _SESSION_METHODS and session.harness is not None:
            return await session.harness.request(method, _without_session(params))
        if is_notification:
            return None
        raise RequestError.method_not_found(method)

    async def _new_session(self, params: Mapping[str, Any]) -> dict[str, Any]:
        cwd = Path(params["cwd"])
        if not cwd.is_absolute():
            raise RequestError.invalid_params(
                {"details": "cwd must be an absolute path"}
            )
        workspace = await self._in_graph(None, self._open_workspace, cwd=cwd)
        session = _Session(
            id=str(uuid.uuid4()),
            cwd=cwd,
            mcp_servers=list(params.get("mcpServers") or []),
            workspace=workspace,
        )
        self._sessions[session.id] = session
        self._announce.add(session.id)
        return {"sessionId": session.id}

    async def _prompt(self, session: _Session, params: Mapping[str, Any]) -> Any:
        blocks = list(params.get("prompt") or [])
        async with session.lock:
            if session.harness is not None:
                return await self._turn(session, blocks)
            command_block = next((b for b in blocks if b.get("type") == "text"), {})
            match = _COMMAND.match(command_block.get("text", "").strip())
            if match is None:
                await self._say(session.id, USAGE)
            elif match["name"] == "ready":
                await self._say(session.id, await self._ready(session))
            elif not match["slug"]:
                await self._say(session.id, f"`/{match['name']}` needs a slug. {USAGE}")
            else:
                session.launch = self._spawn(
                    self._launch(
                        session,
                        match["name"],
                        match["slug"],
                        match["rest"].strip(),
                        # An attached file or link goes to the harness too.
                        [b for b in blocks if b is not command_block],
                    )
                )
                # Shielded: if the request is cancelled or the editor goes
                # away mid-launch, the launch still runs to the point where
                # it can release what it took.
                try:
                    return await asyncio.shield(session.launch)
                except asyncio.CancelledError:
                    session.cancelled = True
                    if session.starting is not None:
                        session.starting.cancel()
                    raise
            return {"stopReason": "end_turn"}

    async def _turn(
        self, session: _Session, blocks: Sequence[Mapping[str, Any]]
    ) -> dict[str, Any]:
        assert session.harness is not None
        session.prompted = True
        try:
            return await session.harness.prompt(blocks)
        except ConnectionError:
            # The harness exited mid-turn; the watcher says so and ends the
            # record.
            return {"stopReason": "cancelled"}

    # ── /ready ────────────────────────────────────────────────────────────

    async def _ready(self, session: _Session) -> str:
        ws = session.workspace
        repo = ws.folder.repo
        if repo is None:
            return f"{session.cwd} is not a git checkout with a remote, so witan has no repo to list work for."
        tasks = await self._in_graph(
            ws, ws.tools.task_ready, repo=repo, limit=READY_LIMIT
        )
        projects = await self._in_graph(ws, ws.tools.workflow_project_list, repo=repo)
        lines = [f"Ready tasks in {repo}:"] if tasks else [f"No ready tasks in {repo}."]
        lines += [
            f"- `{t['slug']}` [{t.get('priority', '')}] {escape_markdown(t.get('title', ''))}"
            for t in tasks
        ]
        if projects:
            lines += ["", "Active projects:"]
            lines += [
                f"- `{p['slug']}` ({p.get('phase', '')}) {escape_markdown(p.get('title', ''))}"
                for p in projects
            ]
        return "\n".join(lines)

    # ── launch ────────────────────────────────────────────────────────────

    async def _launch(
        self,
        session: _Session,
        kind: str,
        slug: str,
        extra: str,
        attachments: Sequence[Mapping[str, Any]],
    ) -> dict[str, Any]:
        """Claim (for a task), start the harness, record the session, and run
        the first turn.

        After every wait it checks whether the person cancelled or the session
        closed meanwhile, and if so releases the claim and stops whatever it
        started, so neither outlives a launch nobody is watching.
        """
        session.cancelled = False
        ws = session.workspace
        agent = self._agent or ws.cfg.agent
        # Before the claim, so an agent with no ACP server takes nothing.
        command = self._command or ACP_COMMANDS.get(agent)
        if command is None:
            await self._say(
                session.id,
                f"Not started: witan knows no ACP server for {agent!r} "
                f"(it knows {', '.join(sorted(ACP_COMMANDS))}). Pick one with "
                "`witan acp --agent`, or give its command with `--agent-command`.",
            )
            return {"stopReason": "end_turn"}
        spec = await self._in_graph(
            ws,
            build_launch_spec,
            kind=kind,
            slug=slug,
            server=ws.tools,
            cfg=ws.cfg,
            workspace_folders=[session.cwd],
            started_with_target=self._started_with_target,
            agent=agent,
            model=self._model,
        )
        if not spec["launchable"]:
            # The refusal can quote teammate-written text (a holder, a
            # project's repos), so it is shown as text, not markdown.
            await self._say(
                session.id, f"Not started: {escape_markdown(spec['message'])}"
            )
            return {"stopReason": "end_turn"}
        if session.aborted:
            await self._release(session, spec)
            return {"stopReason": "cancelled"}

        await self._say(
            session.id,
            (f"Claimed `{slug}`. " if spec["claim"] else "")
            + f"Starting {agent} (`{' '.join(command)}`) in {spec['cwd']}.\n\n",
        )
        start = asyncio.ensure_future(
            start_acp_session(
                command,
                SessionSpec(
                    prompt=spec["prompt"],
                    cwd=Path(spec["cwd"]),
                    event_log=self._log_dir / f"{session.id}.jsonl",
                    env=spec["env"],
                    unset_env=spec["unset_env"],
                    meta={"runner": RUNNER, kind: slug},
                ),
                harness=agent,
                handler=lambda method, params, note: self._from_harness(
                    session, method, params, note
                ),
                client_capabilities=self._client_capabilities,
                mcp_servers=session.mcp_servers,
                # Copied on the graph thread: another session's launch takes
                # its bare claim there by popping session ids from
                # os.environ, which reading it here could race.
                environ=await self._in_graph(None, os.environ.copy),
            )
        )
        # Held on the session so a close, cancel or disconnect stops a harness
        # that never finishes its handshake; start_acp_session stops the
        # process when cancelled.
        session.starting = start
        # A stop that landed during the "Claimed" message or the environment
        # copy above found nothing to cancel.
        if session.aborted:
            start.cancel()
        try:
            harness = await start
        except (AcpStartError, OSError) as exc:
            await self._release(session, spec)
            await self._say(session.id, f"Not started: {exc}")
            return {"stopReason": "end_turn"}
        except asyncio.CancelledError:
            await self._release(session, spec)
            if session.aborted:
                return {"stopReason": "cancelled"}
            raise
        finally:
            session.starting = None

        session.harness, session.spec = harness, spec
        if not session.aborted:
            await self._record(session, kind, slug)
        if not session.aborted:
            await self._configure(session)
        if session.aborted:
            await self._give_back(
                session, spec, "the launch was stopped before the first prompt"
            )
            return {"stopReason": "cancelled"}
        session.watcher = self._spawn(self._watch(session))
        prompt = spec["prompt"] + (
            f"\n\nFrom the person who started this session:\n{extra}" if extra else ""
        )
        session.prompted = True
        try:
            return await harness.prompt(
                [{"type": "text", "text": prompt}, *attachments]
            )
        except ConnectionError:
            # The harness exited, or the thread was closed, during the first
            # turn. The watcher or _stop ends the record with how it stopped;
            # a task the harness never started on goes back.
            if not session.worked and await self._release(session, spec):
                await self._say(
                    session.id,
                    f"\n\n`{slug}` is released: {agent} stopped before starting on it.",
                )
            return {"stopReason": "cancelled"}
        except Exception as exc:  # noqa: BLE001 -- reported, the work given back
            if session.worked:
                # Part of the task may be done (a rate limit or a full
                # context ended the turn), so the work stays with this
                # session for the person to carry on or close.
                await self._say(
                    session.id,
                    f"\n\n{agent} ended the turn with an error: {exc}. "
                    + (f"`{slug}` is still claimed: " if spec["claim"] else "")
                    + "send a message to carry on, or close the thread.",
                )
                return {"stopReason": "end_turn"}
            # The harness refused the task prompt before doing anything (no
            # provider or login, say), so it never took the task on; the
            # person's next message must not reach it without one.
            await self._give_back(session, spec, f"{agent} refused the task prompt")
            await self._say(
                session.id, f"Not started: {agent} refused the task prompt: {exc}"
            )
            return {"stopReason": "end_turn"}

    async def _give_back(
        self, session: _Session, spec: Mapping[str, Any], how: str
    ) -> None:
        """Stop a launch whose harness never got the task, end its record
        (saying ``how``) and release the claim, rather than hold the work for
        the lease."""
        await self._finish(session, "cancelled", how)
        await self._release(session, spec)
        if not session.closed:
            session.harness = session.spec = session.watcher = None
            session.prompted = session.worked = False

    async def _release(self, session: _Session, spec: Mapping[str, Any]) -> bool:
        """Release a launch's claim when nothing was started for it, fenced on
        the claim instant as ``witan.releaseTask`` is (ADR 0012, "Release after
        a failed launch").

        :returns: Whether a claim was released. When the fence refused it (the
            claim was renewed, taken over or closed since), the person is told.
        """
        if not spec.get("claim"):
            return False
        ws = session.workspace
        result = await self._in_graph(
            ws,
            ws.tools.task_release,
            slug=spec["slug"],
            if_claimed_at=spec["claim"]["claimed_at"],
        )
        if (result or {}).get("released"):
            return True
        why = (result or {}).get("remedy") or "the task no longer exists."
        await self._say(
            session.id,
            f"\n\n`{spec['slug']}` was not released: {escape_markdown(why)}\n\n",
        )
        return False

    async def _record(self, session: _Session, kind: str, slug: str) -> None:
        """Start the graph's record of the session, under the harness's id.

        A failure is reported and the launch goes on: the record is
        bookkeeping, and the person is already waiting on the harness.
        """
        ws = session.workspace
        assert session.harness is not None
        ref = session.harness.ref
        try:
            if kind == "project":
                project_slug = slug
            else:
                task = await self._in_graph(ws, ws.tools.task_get, slug=slug)
                project_slug = (task or {}).get("project_slug")
            project = (
                await self._in_graph(
                    ws, ws.tools.workflow_project_get, slug=project_slug
                )
                if project_slug
                else None
            )
            if project is None:
                await self._say(
                    session.id,
                    f"`{slug}` belongs to no project, so this session is not recorded in one.\n\n",
                )
                return
            handle = await self._in_graph(
                ws,
                ws.tools.workflow_session_start,
                project_slug=project_slug,
                session_id=ref.harness_session_ref,
                phase=project["phase"],
                repo=ws.folder.repo,
                branch=ws.folder.branch or "",
                task_slug=slug if kind == "task" else None,
                runner=RUNNER,
                harness=ref.harness,
                mode="live",
                harness_session_ref=ref.harness_session_ref,
                host=ref.host,
                cwd=str(ref.cwd),
                state="running",
                event_log=str(session.harness.event_log),
            )
        except Exception as exc:  # noqa: BLE001 -- reported, the launch goes on
            logger.warning("acp.record_failed", session=session.id, error=str(exc))
            await self._say(
                session.id, f"This session is not recorded in witan: {exc}\n\n"
            )
            return
        session.record = handle["session_slug"]

    async def _configure(self, session: _Session) -> None:
        """Pass the harness's config options (its model list among them) to
        the editor, after selecting the launch's model (``--model``, else the
        config's) in them when there is one.

        A failure is reported and the launch goes on, on the harness's own
        default.
        """
        assert session.harness is not None and session.spec is not None
        harness = session.harness
        wanted = session.spec["model"]
        options = list(harness.new_session.get("configOptions") or [])
        if wanted:
            model = next((o for o in options if o.get("category") == "model"), None)
            current = (model or {}).get("currentValue", "its default")
            if model is not None and wanted in _option_values(model):
                try:
                    result = await harness.request(
                        "session/set_config_option",
                        {"configId": model["id"], "value": wanted},
                    )
                    options = list((result or {}).get("configOptions") or options)
                except Exception as exc:  # noqa: BLE001 -- reported, the launch goes on
                    await self._say(
                        session.id,
                        f"Could not select model {wanted!r} in "
                        f"{harness.ref.harness} ({exc}); it runs {current}.\n\n",
                    )
            else:
                await self._say(
                    session.id,
                    f"{harness.ref.harness} offers no model {wanted!r}; "
                    f"it runs {current}.\n\n",
                )
        if options:
            await self._update(
                session.id,
                {"sessionUpdate": "config_option_update", "configOptions": options},
            )

    async def _watch(self, session: _Session) -> None:
        assert session.harness is not None
        returncode = await session.harness.wait()
        if not session.closed:
            await self._say(
                session.id,
                f"\n\n{session.harness.ref.harness} exited ({returncode}); start a new session to go on.",
            )
            await self._stop(session, state="exited" if returncode == 0 else "crashed")

    async def _stop(
        self, session: _Session, *, state: str, how: str | None = None
    ) -> None:
        """Close the session. A harness mid-handshake is stopped, and a launch
        still starting cleans up after itself when it next checks; otherwise
        this stops the harness and ends the record with ``state``:
        ``exited``/``crashed`` when the harness exited on its own,
        ``cancelled`` when this side stopped it."""
        session.closed = True
        self._sessions.pop(session.id, None)
        if session.starting is not None:
            session.starting.cancel()
        if session.harness is not None:
            await self._finish(session, state, how)

    async def _finish(
        self, session: _Session, state: str, how: str | None = None
    ) -> None:
        """Stop the harness and end the record, saying ``how`` it ended (by
        default, from ``state``). Safe to call twice: a launch that recorded
        the session after :meth:`_stop` ran ends it here."""
        assert session.harness is not None
        if (
            session.watcher is not None
            and session.watcher is not asyncio.current_task()
        ):
            session.watcher.cancel()
        harness = session.harness
        returncode = await harness.close()
        record, session.record = session.record, None
        if record is None:
            return
        spec = session.spec or {}
        ws = session.workspace
        how = how or (
            "the session was closed from the editor"
            if state == "cancelled"
            else f"the harness exited with {returncode}"
        )
        try:
            await self._in_graph(
                ws,
                ws.tools.workflow_session_end,
                session_slug=record,
                summary=(
                    f"{RUNNER} relayed {spec.get('kind')} {spec.get('slug')} to "
                    f"{harness.ref.harness} over ACP; {how}."
                ),
                state=state,
            )
        except Exception as exc:  # noqa: BLE001 -- the next session's sweep ends it
            logger.warning("acp.record_end_failed", record=record, error=str(exc))

    # ── the harness's requests ────────────────────────────────────────────

    async def _from_harness(
        self, session: _Session, method: str, params: Any, is_notification: bool
    ) -> Any:
        """Pass a harness's request or notification to the editor, under the
        editor's session id."""
        assert self._client is not None
        if session.prompted and (
            not is_notification
            or ((params or {}).get("update") or {}).get("sessionUpdate") in _WORK
        ):
            session.worked = True
        if isinstance(params, dict) and "sessionId" in params:
            params = {**params, "sessionId": session.id}
        if is_notification:
            await self._client.send_notification(method, params)
            return None
        return await self._client.send_request(method, params)


def _without_session(params: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in params.items() if k != "sessionId"}


def _option_values(option: Mapping[str, Any]) -> list[Any]:
    """A select config option's values, its groups' included."""
    values = []
    for item in option.get("options") or []:
        if "value" in item:
            values.append(item["value"])
        values += [o["value"] for o in item.get("options") or [] if "value" in o]
    return values


def run(
    *,
    explicit_target: str | None,
    agent: str | None,
    model: str | None,
    command: Sequence[str] | None,
) -> None:
    """Serve ACP on this process's stdio until the editor closes it."""
    import io
    import sys

    from acp.stdio import stdio_streams

    if explicit_target is not None:
        # The local server reads WITAN_TARGET, not the flag, when its module
        # is imported and configures its store; `witan lsp` sets it the same
        # way (witan_core.lsp.server.serve).
        os.environ["WITAN_TARGET"] = explicit_target
    agent_impl = WitanAcpAgent(
        open_workspace=council_workspaces(explicit_target),
        agent=agent,
        model=model,
        command=command,
        started_with_target=explicit_target is not None,
    )

    async def main() -> None:
        reader, writer = await stdio_streams(limit=STDIO_LIMIT_BYTES)
        # stdin and stdout are the JSON-RPC channel, held by the streams
        # above. As `witan lsp` does (witan_core.lsp.server.serve), anything
        # the graph code prints lands on stderr, and stdin reads as an empty
        # non-terminal so no prompt takes a request as its answer.
        originals = sys.stdin, sys.stdout
        sys.stdin, sys.stdout = io.TextIOWrapper(io.BytesIO()), sys.stderr
        try:
            await agent_impl.serve(reader, writer)
        finally:
            sys.stdin, sys.stdout = originals

    os.environ.setdefault("NO_COLOR", "1")
    asyncio.run(main())
