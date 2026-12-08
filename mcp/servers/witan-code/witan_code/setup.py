"""Witan-code's registration bundle.

Per-agent MCP/skill/hook installation itself lives in ``agent_config_kit``
(``apply``/``apply_all``) — this module only builds witan-code's own
``RegistrationBundle``. The omnigraph binary installer is shared with witan and
lives in ``witan_core.omnigraph_install``.
"""

from __future__ import annotations

from pathlib import Path

from agent_config_kit import (
    DeclarativeHook,
    Hook,
    HookEvent,
    PluginRegistration,
    RegistrationBundle,
    SkillSource,
    StdioServer,
    get_platform,
    known_platforms,
)

_WITAN_CODE_ARGS = [
    "--from",
    "git+https://github.com/mitodl/agent-kit#subdirectory=mcp/servers/witan-code",
    "witan-code",
    "serve",
]


def cli_hook_platforms() -> list[str]:
    """The platforms whose MCP entry runs ``binary`` rather than uvx.

    Every platform agent-config-kit writes hooks for gets this bundle's hooks,
    which invoke ``binary`` directly, so their MCP entry runs that same install
    instead of a second one resolved from git `main`. Same reasoning and same
    registry lookup as ``witan.setup.cli_hook_platforms``; witan-code can't
    import witan, so the lookup is repeated here.
    """
    return [name for name in known_platforms() if get_platform(name).hooks is not None]


# How long the prompt-path `witan-code inject-context` may run before its
# output is abandoned — the Claude `UserPromptSubmit` hook below AND the Pi
# extension's `before_agent_start` (`extensions/pi/codegraph.ts`, which spells
# it `INJECT_CONTEXT_TIMEOUT_MS`; tests/test_setup.py asserts the two agree).
# The first prompt in a cache window can pay a cold store read of ~10s, and it
# has to finish once to populate the on-disk cache: a timeout inside that cold
# path kills the read, discards the block, and leaves every later prompt cold
# too. 15s gives that path headroom while still degrading a hung git/store
# read to "no context" rather than a stalled turn.
INJECT_CONTEXT_TIMEOUT_SECONDS = 15


def witan_code_bundle(
    pkg_dir: Path, author: str, *, binary: str = "witan-code"
) -> RegistrationBundle:
    """Build witan-code's ``RegistrationBundle``: MCP server, skill, hooks.

    Independent of ``witan``'s own bundle (``witan.setup.witan_bundle``) — a
    witan-code-only install (no witan) still gets the skill, hooks, and Pi
    extension via standalone ``witan-code setup``. When both packages are
    installed together and witan-code is importable, ``witan setup`` also
    folds this bundle in automatically (see ``witan.cli.setup_cmd``), so a
    single ``witan setup`` covers both; running ``witan-code setup``
    separately afterwards is harmless (each `apply()` call is an idempotent
    read-merge-write) but not required in that case.

    Parameters
    ----------
    binary: The command name hook entries invoke — ``"witan-code"`` for a
        standalone install (this function's default), or ``"witan code"``
        when ``witan.cli.setup_cmd`` folds this bundle into witan's own (the
        hooks then only need `witan` — with witan-code bundled in via
        ``--with`` — on PATH, not a separately installed `witan-code`).
    """
    skills_dir = pkg_dir / "skills"
    skills = (
        [
            SkillSource(name=d.name, skill_md_path=d / "SKILL.md")
            for d in sorted(skills_dir.iterdir())
            if (d / "SKILL.md").exists()
        ]
        if skills_dir.is_dir()
        else []
    )

    pi_ext_dir = pkg_dir / "extensions" / "pi"
    # Bare CLI commands, no wrapper script — portable everywhere `binary`
    # installs (Windows included, where bash/setsid don't exist), matching
    # witan's own `witan inject-context`/`session-checkpoint` hooks. The
    # prompt-path timeouts exist for the same reason as witan's: a hung git or
    # store read must degrade to no context/no compaction, never stall the
    # agent (INJECT_CONTEXT_TIMEOUT_SECONDS says why inject-context gets 15s).
    hooks: list[Hook] = [
        DeclarativeHook(
            event=HookEvent.SESSION_START,
            command=f"{binary} session-init",
        ),
        DeclarativeHook(
            event=HookEvent.POST_TOOL_USE,
            matcher="Edit|Write",
            command=f"{binary} reindex-hook",
        ),
        DeclarativeHook(
            event=HookEvent.USER_PROMPT_SUBMIT,
            command=f"{binary} inject-context",
            timeout_seconds=INJECT_CONTEXT_TIMEOUT_SECONDS,
        ),
        DeclarativeHook(
            event=HookEvent.STOP,
            command=f"{binary} checkpoint",
            timeout_seconds=15,
        ),
    ]
    if pi_ext_dir.is_dir():
        hooks.extend(
            PluginRegistration(entry_path=f)
            for f in sorted(pi_ext_dir.iterdir())
            if f.suffix == ".ts"
        )

    cli_command, *cli_args = binary.split()
    return RegistrationBundle(
        mcp_servers={
            "witan-code": StdioServer(
                command="uvx", args=_WITAN_CODE_ARGS, env={"WITAN_AUTHOR": author}
            )
        },
        mcp_servers_by_platform={
            name: {
                "witan-code": StdioServer(
                    command=cli_command,
                    args=[*cli_args, "serve"],
                    env={"WITAN_AUTHOR": author},
                )
            }
            for name in cli_hook_platforms()
        },
        skills=skills,
        hooks=hooks,
    )


def code_store_upgrade_notes(binary: Path, command: str) -> list[str]:
    """What each local code graph needs from ``binary``, one line per graph
    that needs anything.

    Every target's code graphs and the untargeted ones, not only those the
    current directory routes to. Read-only, like
    ``witan.setup.council_store_upgrade_notes``. Every finding is fixed by
    reindexing from the graph's checkout, which re-derives it, and the bridge
    graph is rebuilt along with the first one.

    :param binary: the omnigraph binary setup just installed.
    :param command: how this install invokes witan-code (``witan-code`` or
        ``witan code``).
    :rtype: list[str]
    """
    from witan_core.store_indexes import upgrade_note

    from . import config as cfg_module
    from . import store as store_module

    checkouts: dict[str, str] = {}
    for cfg in cfg_module.every_target_config():
        # A cluster config holds no local graph. Skipped before anything is
        # resolved: its stores are the server's, listing them is a call to it,
        # and an `mcp` config with no endpoint raises on the first lookup.
        if cfg.is_cluster:
            continue
        bridge = store_module.bridge_store(cfg)
        for ref in store_module.per_repo_stores(cfg):
            checkouts.setdefault(ref.uri, "its checkout")
        checkouts.setdefault(bridge.uri, "any indexed checkout")
    notes = (
        upgrade_note(str(binary), uri, f"Run `{command} reindex --rebuild` in {where}.")
        for uri, where in checkouts.items()
        if Path(uri).is_dir()
    )
    return [note for note in notes if note]
