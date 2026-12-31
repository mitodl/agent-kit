"""The ``witan`` umbrella CLI.

Exposed as ``witan`` (see pyproject ``[project.scripts]``). Covers the
work-coordination graph (tasks, workflow projects, memory), starts the MCP
server (``witan serve``), and — when ``witan-code`` is installed — mounts the
code-graph tool as ``witan code …``.

It is a thin presentation layer: every query goes through the same
``witan.server`` tool functions the MCP server exposes, so behaviour
(repo scoping, ready-work computation, …) stays identical.
"""

from __future__ import annotations

import os
from typing import Annotated, Literal

import cyclopts

from .. import config as cfg_module

# Import submodules to trigger @app.command / @*_app.command registrations.
from . import (
    auth,  # noqa: F401
    fanout,  # noqa: F401
    graph,  # noqa: F401
    hooks,  # noqa: F401
    journal,  # noqa: F401
    lock,  # noqa: F401
    maintenance,  # noqa: F401
    memory,  # noqa: F401
    projects,  # noqa: F401
    scan,  # noqa: F401
    session,  # noqa: F401
    setup_cmd,  # noqa: F401
    targets,  # noqa: F401
    tasks,  # noqa: F401
    traces,  # noqa: F401
    ui,  # noqa: F401
)
from ._common import app, mount_witan_code, print_error, stderr_console
from .code_routing import warn_if_code_graph_is_local
from .migrate import migrate_app
from .output import OutputFormat, set_output_format
from .run_helpers import _run_task_slug, check_emit_spec_args
from .selected_target import selected_target, set_selected_target

# ── How long a shutting-down server waits for work already in flight ─────────
#
# ★ FASTMCP'S OWN DEFAULT IS 2 SECONDS, AND THAT SILENTLY TRUNCATES A ROLLOUT.
# `FastMCP.run_http_async` builds its uvicorn config with a hardcoded
# `timeout_graceful_shutdown: 2` (fastmcp 4.0.0b2), so on SIGTERM uvicorn stops
# accepting connections, gives in-flight requests two seconds, and drops the
# rest. A witan write has been measured at 27s under load, so every one of them
# is severed by a deploy, an eviction or a node drain — and a severed write is
# the indeterminate outcome the caller cannot safely retry, which is the exact
# failure class this deployment has spent weeks removing elsewhere.
#
# It also cannot be fixed from the deployment side alone. ol-infrastructure sets
# `terminationGracePeriodSeconds: 150` so the kubelet will wait; uvicorn declines
# to use it. Both halves are required, and the pod-side one is the half that
# looks sufficient — a comment there asserted exactly that until this was found.
#
# 120s matches the request budget the deployment enforces at APISIX
# (`WITAN_REQUEST_TIMEOUT`), on the principle that shutdown should be willing to
# wait as long as a request was allowed to take. Anything already past that
# budget is being cut off upstream anyway. Local stdio runs never reach this
# code, and a local HTTP run has nothing in flight worth waiting for, so the
# default is safe everywhere rather than only in the cluster.
DEFAULT_SHUTDOWN_GRACE_SECONDS = 120.0

# Mount `witan migrate …` (sub-app, not a flat command).
app.command(migrate_app, name="migrate")

# Mount the code-graph CLI as `witan code …` when witan-code is installed.
# Optional: the umbrella works standalone without it.
try:
    from witan_code.cli import app as _code_app

    app.command(_code_app, name="code")
except ImportError:
    pass


def _serve_target(transport: str):
    """The FastMCP server to run: the deployment's surface, or the local store.

    Resolved the same way ``witan.cli._common._srv`` resolves the CLI's tool
    provider, which is the entire point — before this, ``serve`` was the one
    caller that ignored ``remote_url`` and opened the local store instead,
    silently splitting an agent's writes from its operator's commands.

    Refuses to start rather than falling back. An unreachable deployment or an
    expired session is a reason to stop and say so; it is not a reason to write
    somewhere else and let a merge nobody knew to run accumulate.

    ★ REMOTE RE-SERVING IS STDIO-ONLY, AND THAT IS A SECURITY BOUNDARY RATHER
    THAN A LIMITATION. Every forwarded call is authenticated with the cached
    OIDC token of the user who started the process, and this server has no
    inbound authentication of its own. Over stdio that is exactly right — the
    only client is the agent harness that spawned it, as that same user. Bound
    to a socket it becomes a credential-sharing proxy: anyone who can reach the
    listener acts as the token's owner, with none of the per-caller JWT->actor
    mapping (ADR-0004) the real deployment does. `--host 0.0.0.0` is documented
    on this command, so this is reachable by configuration, not just by
    mistake.

    The deployment's own `--transport streamable-http` is unaffected: it serves
    its own graph and has no `remote_url`, so it never reaches this branch.
    """
    import asyncio

    from .remote_errors import remote_serving_needs_stdio, remote_startup_failure

    try:
        remote = cfg_module.load_remote_config(target=selected_target())
    except ValueError as exc:
        print_error(exc)
        raise SystemExit(1) from None

    if remote is None:
        from ..server import mcp as witan_mcp

        return witan_mcp

    if transport != "stdio":
        print_error(remote_serving_needs_stdio(remote, transport))
        raise SystemExit(1) from None

    from ..remote.serve import build_remote_server

    try:
        server = asyncio.run(build_remote_server(remote))
    except Exception as exc:  # noqa: BLE001 — every failure mode is the same answer
        print_error(remote_startup_failure(remote, exc))
        raise SystemExit(1) from None
    warn_if_code_graph_is_local()
    return server


@app.command
def serve(
    *,
    transport: Annotated[
        Literal["stdio", "http", "streamable-http"],
        cyclopts.Parameter(env_var="WITAN_MCP_TRANSPORT"),
    ] = "stdio",
    host: Annotated[str, cyclopts.Parameter(env_var="WITAN_MCP_HOST")] = "127.0.0.1",
    port: Annotated[int, cyclopts.Parameter(env_var="WITAN_MCP_PORT")] = 8000,
    path: Annotated[str, cyclopts.Parameter(env_var="WITAN_MCP_PATH")] = "/mcp",
    shutdown_grace_seconds: Annotated[
        float, cyclopts.Parameter(env_var="WITAN_MCP_SHUTDOWN_GRACE_SECONDS")
    ] = DEFAULT_SHUTDOWN_GRACE_SECONDS,
) -> None:
    """Run the witan MCP server.

    Serves the work-coordination tools (memory_*, task_*, workflow_*) and, when
    witan-code is installed, mounts the code-graph tools (code_*) into the same
    server so a single MCP entry exposes everything.

    Defaults to ``stdio`` for local per-user use (Claude Desktop, ``uvx``). Pass
    ``--transport streamable-http`` (or set ``WITAN_MCP_TRANSPORT``) to expose an
    HTTP endpoint for a shared, deployed service — this is what the deployed
    witan tier runs, behind APISIX.

    The legacy HTTP+SSE transport is not offered: MCP 2026-07-28 deprecates it
    with a 12-month offramp, and witan has no deployment on it to carry over.

    HTTP transports run behind fastmcp's Host/Origin guard in ``"auto"`` mode.
    It validates the Host header when the server is bound to a loopback
    address, and the Origin header when either the server or the request's
    Host is loopback. A request carrying no Origin (the CLI, curl, an agent)
    always passes. A server bound to a non-loopback address, which is what the
    deployment runs, is unaffected by either check.

    No Host/Origin allowlist is configured, deliberately: setting one for the
    deployment would 403 every request from the browser UI. See the call to
    ``run`` in this function's body for the mechanism.

    Parameters
    ----------
    transport:
        MCP transport. ``stdio`` for local; ``streamable-http`` (or its
        ``http`` alias) binds a network listener. Env: ``WITAN_MCP_TRANSPORT``.
    host:
        Interface to bind for HTTP transports. ``0.0.0.0`` inside a container.
        Note that the Host/Origin guard above engages only on a LOOPBACK bind:
        serving on ``0.0.0.0`` from a workstation to reach a browser on another
        machine turns both checks off, and that endpoint has no authentication
        of its own. Env: ``WITAN_MCP_HOST``.
    port:
        Port to bind for HTTP transports. Env: ``WITAN_MCP_PORT``.
    shutdown_grace_seconds:
        How long uvicorn waits for in-flight requests after
        SIGTERM before dropping them. FastMCP's own default is **2 seconds**,
        which silently truncates any deployment that expects a rollout to drain
        — a witan write has been measured at 27s. Set this to the deployment's
        termination grace period. Env:
        ``WITAN_MCP_SHUTDOWN_GRACE_SECONDS``.
    path:
        URL path the MCP endpoint is served on (HTTP transports only).
        Env: ``WITAN_MCP_PATH``.
    """
    # Before the server import, so anything logged while the module initialises
    # (auth wiring, store resolution) lands in the configured pipeline rather
    # than on an unconfigured root logger.
    from witan_core.observability import configure_observability

    configure_observability()

    witan_mcp = _serve_target(transport)

    # Only stdio is certainly this user's own machine. The deployment serves
    # these same tool functions over HTTP, where a `gh` call would act as
    # whoever runs the pod. A remote target's forwarder annotates by itself.
    if transport == "stdio":
        from .. import live_pr

        live_pr.annotate_tool_results()

    mount_witan_code(witan_mcp)

    if transport == "stdio":
        witan_mcp.run()
    else:
        # Starlette routing asserts a leading slash; be forgiving of `mcp`.
        if not path.startswith("/"):
            path = f"/{path}"
        # The page has to POST where the protocol actually is: `/ui/` does not
        # move with `--path`, so without this a non-default path serves a UI
        # that reads nothing.
        from .. import ui_routes

        ui_routes.set_mcp_path(path)
        # ASGI, not FastMCP, middleware: FastMCP builds its span at the protocol
        # layer BEFORE its own middleware chain runs, so the caller's context
        # has to be attached further out or the span is already a rival root.
        # This is what joins witan's spans to ToolHive's trace — ToolHive
        # propagates over HTTP headers, which nothing else here reads. See
        # `witan_core.observability.asgi`.
        from witan_core.observability import trace_context_middleware

        witan_mcp.run(
            transport=transport,
            host=host,
            port=port,
            path=path,
            middleware=trace_context_middleware(),
            # Off by default in fastmcp (settings.py:280). Without it the
            # loopback endpoint is unauthenticated AND unguarded, so any page
            # the user visits can POST tool calls to 127.0.0.1 once `witan ui`
            # serves a bundle.
            #
            # What "auto" checks is keyed on the BIND address, not on the
            # request: Host is validated only when `scope["server"]` is
            # loopback (`_should_validate_host`, http.py:281-286), and Origin
            # when either that or the request's own Host is
            # (`_should_validate_origin`, http.py:288-298). So a loopback bind
            # gets DNS-rebinding and cross-site-POST protection, and the
            # 0.0.0.0-bound deployment is left exactly as it was. A non-loopback
            # LOCAL bind (`--host 0.0.0.0` on a workstation) gets nothing
            # either; see the `host` parameter's doc.
            #
            # We pass no allowlist, and that is load-bearing for the
            # deployment. Note this does NOT mean the middleware runs without
            # one: for a loopback bind fastmcp appends the bind host itself
            # (`_resolve_allowed_hosts_for_run`, mixins/transport.py:52-65), so
            # `has_explicit_allowed_hosts` is True locally. What must not
            # happen is an allowlist reaching the non-loopback bind, because
            # `allowed_hosts` switches Origin validation on unconditionally;
            # APISIX terminates TLS and uvicorn trusts forwarded headers only
            # from FORWARDED_ALLOW_IPS, so the server would compute the request
            # origin as http://<host> while the page sends
            # Origin: https://<host>, and every POST from the deployed page
            # would 403. Anyone adding one must pass None rather than []: an
            # empty list still counts as explicit (http.py:241).
            host_origin_protection="auto",
            # Overrides FastMCP's hardcoded 2s. See
            # DEFAULT_SHUTDOWN_GRACE_SECONDS — without this the deployment's
            # 150s termination grace buys time uvicorn refuses to use, and every
            # in-flight write is severed by a rollout.
            uvicorn_config={"timeout_graceful_shutdown": shutdown_grace_seconds},
        )


@app.command
def lsp() -> None:
    """Run the witan language server on stdio, for an editor to start.

    One server for every installed witan package: it loads the language-server
    plugins witan-council and witan-code register, and routes each workspace
    folder to its own target the way the CLI routes a checkout. ``--target``
    and ``WITAN_TARGET`` route every folder. ``witan-code lsp`` starts the same
    server. Needs the ``lsp`` extra: ``uv tool install 'witan-council[lsp]'``.
    """
    from witan_core.lsp import run_language_server

    run_language_server(selected_target(), package="witan-council")


@app.command
def acp(
    *,
    agent: str | None = None,
    model: str | None = None,
    agent_command: str | None = None,
) -> None:
    """Run witan's ACP agent on stdio, for an editor's agent panel to start.

    In a session, ``/task tk-…`` claims a task and starts the agent on it,
    ``/project wp-…`` starts it on a project's ready tasks, and ``/ready``
    lists what is ready in the session's folder. The agent is the harness's own
    ACP server (``opencode acp``, ``kilo acp``, ``copilot --acp``,
    ``claude-agent-acp``), and every permission request it makes goes to the
    editor. ``--target`` and ``WITAN_TARGET`` route every session; otherwise
    each session's folder is matched as the CLI matches a checkout. Needs the
    ``acp`` extra: ``uv tool install 'witan-council[acp]'``.

    Parameters
    ----------
    agent:
        Harness to start (opencode, kilo, copilot, claude). Overrides
        WITAN_AGENT and the target/config-file default.
    model:
        Model to select in the harness's model option once it starts, if it
        offers one by that id; the panel can change it after that.
    agent_command:
        The harness's ACP server command, for one witan does not know, e.g.
        ``"gemini --experimental-acp"``.
    """
    import shlex

    from witan_core.lsp.folders import explicit_target

    try:
        from ..acp_agent import run as run_acp_agent
    except ImportError as exc:
        print_error(
            f"witan acp needs the acp extra ({exc.name} is missing): "
            "uv tool install 'witan-council[acp]'"
        )
        raise SystemExit(1) from None
    try:
        target = explicit_target(selected_target())
    except ValueError as exc:
        print_error(exc)
        raise SystemExit(1) from None
    run_acp_agent(
        explicit_target=target,
        agent=agent,
        model=model,
        command=shlex.split(agent_command) if agent_command else None,
    )


@app.command
def run(
    slug: str,
    *,
    agent: str | None = None,
    model: str | None = None,
    claim: bool = True,
    force: bool = False,
    dry_run: bool = False,
    emit_spec: bool = False,
) -> None:
    """Claim a task and launch an agent to execute it.

    Claims the task (status in_progress, assignee = your author), then hands the
    terminal to ``<agent>`` seeded with a prompt describing the work. Run from
    the task's repo checkout so the agent has the right working directory.
    The single-slug form of ``witan task run``: same claim, same launch, same
    ``--emit-spec`` output.

    Parameters
    ----------
    agent:
        Agent CLI to launch (claude, pi, copilot, opencode, kilo). Overrides
        WITAN_AGENT env var and target/config-file default.
    model:
        Model passed to the agent's --model flag. Overrides WITAN_MODEL env
        var and target/config-file default.
    claim:
        Mark the task in_progress and assign it to you first.
    force:
        Take the claim even if someone else's lease is still live.
    dry_run:
        Print the prompt and exit without launching or claiming.
    emit_spec:
        Claim, then print the launch spec as JSON instead of launching, for an
        editor or other launcher to run. Exits non-zero, after printing the
        refusal spec, when there is nothing to launch.
    """
    check_emit_spec_args(emit_spec, slug=slug, dry_run=dry_run)
    try:
        cfg = cfg_module.load(target=selected_target())
    except ValueError as exc:
        print_error(exc)
        raise SystemExit(1) from None
    _run_task_slug(
        slug,
        cfg=cfg,
        agent=agent,
        model=model,
        claim=claim,
        force=force,
        dry_run=dry_run,
        emit_spec=emit_spec,
    )


@app.meta.default
def _launcher(
    *tokens: Annotated[str, cyclopts.Parameter(show=False, allow_leading_hyphen=True)],
    output_format: Annotated[
        OutputFormat,
        cyclopts.Parameter(name="--output-format", env_var="WITAN_OUTPUT_FORMAT"),
    ] = "txt",
    target: Annotated[
        str | None,
        cyclopts.Parameter(name="--target", env_var="WITAN_TARGET"),
    ] = None,
) -> None:
    """witan — agent memory, planning, and collaboration graph.

    Parameters
    ----------
    output_format:
        txt | json | toml | yaml.
        Applies to tasks, task <slug>, projects, project status, project
        tasks, fanout review, session list, memory, memory import, traces, scan,
        target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT.
    target:
        Which deployment to talk to.
        Names a [targets.<name>] block, and applies to every command — `witan
        tasks`, `witan memory` and `witan code index` included, none of which
        could be pointed at one before. Overrides auto-detection by checkout
        path and repo org. Env: WITAN_TARGET.
    """
    set_output_format(output_format)
    # Bound HERE, before `app(tokens)`, which is the whole point: the routing
    # check below runs before a command's own arguments are bound, so a
    # per-command flag was invisible to it. See witan/cli/selected_target.py.
    set_selected_target(target)
    # And into the environment, for every reader that resolves the target
    # without asking `selected_target()`: `witan.server` builds its client from
    # `config.load()` at import, so a local command (`witan --target personal
    # migrate storage`) otherwise acts on the untargeted store.
    if target is not None:
        os.environ["WITAN_TARGET"] = target
    # ★ HERE TOO, AND THIS IS THE PATH THAT MATTERS. `witan code …` mounts
    # witan_code's cyclopts App (`app.command(_code_app, name="code")`) but NOT
    # its meta launcher, so dispatch runs through THIS function and witan-code's
    # own launcher never executes. The output-format forwarding just below is
    # the tell: it exists precisely because witan-code's launcher — which sets
    # that itself — is bypassed.
    #
    # The CI indexer runs `witan code index .` (docker/witan-ci-index.sh), so
    # configuring observability only in witan-code's launcher would have left
    # the exact incident this change exists to surface just as silent.
    # Idempotent, and no-ops without the env vars; see witan_code.cli._launcher.
    from witan_core.observability import configure_observability

    configure_observability(instrument=False)
    try:
        from witan_code.output import set_output_format as set_code_output_format

        set_code_output_format(output_format)
    except ImportError:
        pass
    # ★ A SEPARATE `try`, AND THE SEPARATION IS THE POINT. These two forwardings
    # have different minimum witan-code versions: `witan_code.output` has been
    # there for many releases, `witan_code.selected_target` only from 0.18.0.
    # witan-code is not a dependency of this package — it is an optional runtime
    # mount, installed alongside (`uv tool install --with witan-code
    # witan-council`) — so NOTHING constrains the pair, and an upgrade of one
    # without the other is an ordinary user state rather than a mistake.
    #
    # Sharing one block meant a witan-code too old for the second import sent
    # BOTH down `except ImportError`, silently taking `--output-format` with it:
    # a stale extension cost a feature that had nothing to do with it, with no
    # error either way. Split, a stale witan-code costs only the forwarding it
    # is actually too old for.
    try:
        from witan_code.selected_target import (
            set_selected_target as set_code_selected_target,
        )

        # The bigger prize: `witan code index` is the command that WRITES a code
        # graph, and this is the only way the launcher's --target reaches it.
        set_code_selected_target(target)
    except ImportError:
        pass
    _warn_about_routing(tokens)
    app(tokens)


def _warn_about_routing(tokens: tuple[str, ...]) -> None:
    """Surface the local-code-graph warning on the path a person actually reads.

    ★ TWO GATES, AND BOTH ARE THE DIFFERENCE BETWEEN A SIGNAL AND NOISE.

    A tty, because everything else that runs this CLI is a machine: the Stop
    and context hooks, the CI indexer (``witan code index .``), a shell
    pipeline. None of them has a reader, and worse, any of them firing the
    warning would consume the throttle window below and buy the silence for the
    human who was supposed to get it — the same defect this call site exists to
    fix, one layer down.

    Not ``serve``, because ``_serve_target`` warns for itself, unthrottled, and
    a serve run must not spend the window either. Positional 0 is the whole
    test: cyclopts has already bound this function's own options by the time it
    is called, so the command name is the first token that survives.

    An explicit ``--target`` is now HONOURED rather than dodged. It used to be
    declared per command, so it was bound by ``app(tokens)`` — the line after
    this one — and invisible here; the check resolved the ambient target,
    warned about a target nobody had asked about, and stamped that target's
    throttle file, silencing the next ambient run for a day. The workaround was
    to skip the warning entirely whenever ``--target`` appeared in argv. Now
    the launcher binds it, so the check answers for the target the command will
    actually use, and its throttle is keyed to that same target.
    """
    if not stderr_console.is_terminal:
        return
    if tokens[:1] == ("serve",):
        return
    warn_if_code_graph_is_local(throttle=True, target=selected_target())


def main() -> None:
    from witan_core.refusal import Refusal

    from ..remote.oidc import RemoteAuthError
    from ..remote.proxy import (
        RemoteCredentialRejected,
        RemotePayloadTooLarge,
        RemoteToolFailed,
        RemoteToolUnavailable,
        RemoteUnreachable,
        RemoteWriteIndeterminate,
    )

    try:
        app.meta()
    # The seven ways a deployed witan fails a command, each already carrying its
    # own actionable wording: misconfigured or not logged in (RemoteAuthError),
    # reached but offering no such tool (RemoteToolUnavailable), not reached at
    # all (RemoteUnreachable), answering that the body is too big
    # (RemotePayloadTooLarge), cut off mid-write so that nobody can say whether
    # it landed (RemoteWriteIndeterminate), reached and refusing the credential
    # after a refresh already failed (RemoteCredentialRejected), and running the
    # tool only for the tool to refuse (RemoteToolFailed). All but the first
    # used to escape as a traceback.
    #
    # RemoteToolFailed is the wide one: only `migrate` has its own
    # `except RuntimeError`, so for every other command — memory, tasks,
    # projects, traces — this net is the entire difference between a Cedar
    # denial reading as a sentence and reading as a crash.
    except (
        RemoteAuthError,
        RemoteCredentialRejected,
        RemotePayloadTooLarge,
        RemoteToolFailed,
        RemoteToolUnavailable,
        RemoteUnreachable,
        RemoteWriteIndeterminate,
        # A local CLI calls the tool function directly, so a refusal arrives
        # as itself rather than as RemoteToolFailed.
        Refusal,
    ) as exc:
        # markup=False: these messages name config keys, and a target block is
        # written `[qa]` — which rich parses as a style tag and swallows, so
        # "unset `remote_url` on target [qa]" reached the user as "on target".
        # The one part of the sentence that identifies what to unset is exactly
        # the part markup ate. soft_wrap for the reason print_error has it.
        #
        # stderr, because under --output-format json|toml|yaml stdout holds the
        # document a consumer parses. That includes `witan code …`, whose own
        # cli() handler never runs under this launcher.
        stderr_console.print(str(exc), style="red", markup=False, soft_wrap=True)
        raise SystemExit(1) from None
