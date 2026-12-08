"""Witan's registration bundle plus its starter-config installer.

Per-agent MCP/skill/hook installation itself lives in ``agent_config_kit``
(``apply``/``apply_all``) — this module only builds witan's own
``RegistrationBundle`` and writes witan's starter ``config.toml``. The omnigraph
binary installer is shared with witan-code and lives in
``witan_core.omnigraph_install``.
"""

from __future__ import annotations

import shlex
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

_WITAN_ARGS = [
    "--from",
    "git+https://github.com/mitodl/agent-kit#subdirectory=mcp/servers/witan",
    "--with",
    "git+https://github.com/mitodl/agent-kit#subdirectory=mcp/servers/witan-code",
    "witan",
    "serve",
]


def cli_hook_platforms() -> list[str]:
    """The platforms whose MCP entry runs the installed ``witan`` CLI.

    Every hook witan registers shells out to the bare ``witan`` command, so on
    any platform agent-config-kit writes hooks for, the CLI is already a hard
    requirement (the setup command warns when it is missing). Pointing those
    platforms' MCP entry at that same CLI keeps both surfaces on one install:
    with the uvx form, the hooks run the PyPI release while the MCP server runs
    git `main`, and the two lineages skew silently — the agent's injected
    context and the tools it calls end up on different code with no error
    saying so. It also drops a cold-start `uvx` resolve (~90 packages) from
    server startup. The uvx form stays the default for MCP-only platforms,
    which have no persistent CLI to point at.

    Read from the registry rather than listed by hand: a hand-kept list looks
    equivalent but goes stale without any error when a platform gains hook
    support, leaving it with CLI hooks and a uvx server.

    `witan serve` mounts witan-code's `code_*` tools in-process whenever
    witan-code is importable, so the single entry still exposes everything the
    `--with`-bearing uvx form does.
    """
    return [name for name in known_platforms() if get_platform(name).hooks is not None]


# How long the prompt-path `witan inject-context` may run before its output is
# abandoned — the Claude `UserPromptSubmit` hook below AND the Pi extension's
# `before_agent_start` (`extensions/pi/workflow-context.ts`, which spells it
# `INJECT_CONTEXT_TIMEOUT_MS`; tests/test_setup.py asserts the two agree). Why
# 45s rather than something tighter is in `witan_bundle`'s hook comment.
INJECT_CONTEXT_TIMEOUT_SECONDS = 45


def witan_bundle(pkg_dir: Path, author: str) -> RegistrationBundle:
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
    # These hooks run on the prompt/stop critical path and do git + graph I/O, so
    # they carry a timeout: a hung git or graph read must degrade to no context,
    # never stall the agent. The first prompt in a cache window does several
    # full-store reads, which on a large graph can take ~10s — the timeout has
    # to give that cold path headroom to finish (and populate the on-disk cache)
    # instead of being killed, which leaves the cache empty and every prompt
    # cold.
    #
    # Both were 15s, which sat INSIDE the cost distribution of the work they
    # were timing rather than above it — so the hook was killed mid-read, the
    # user paid the full wait, and the output was discarded (agent-kit#349).
    # The two differ now because they are timing different things:
    #
    # inject-context is a read path, measured at 16-23s cold on a graph with 19
    # active projects and 184 ready tasks. The reads behind that are fixed, so
    # 45s (INJECT_CONTEXT_TIMEOUT_SECONDS) is headroom for a graph bigger than
    # the one measured, not a budget anything is expected to use. Pi's
    # workflow-context extension waits the same 45s for the same command.
    #
    # session-checkpoint is a WRITE path (`workflow_session_end`), and a single
    # write against a deployment has been measured at up to 51s — see the
    # credential-refresh note in `witan_core.remote.proxy._invoke`. Killing it
    # is not a dropped block but a session left open with no handoff summary,
    # which is invisible until someone resumes and finds nothing recorded. 60s
    # covers that recorded worst case. The reads that build the summary run
    # before the write and are capped at `SUMMARY_READ_BUDGET_SECONDS` (8s, in
    # `witan.cli.hooks`) so the two together still fit.
    hooks: list[Hook] = [
        DeclarativeHook(
            event=HookEvent.USER_PROMPT_SUBMIT,
            command="witan inject-context",
            timeout_seconds=INJECT_CONTEXT_TIMEOUT_SECONDS,
        ),
        DeclarativeHook(
            event=HookEvent.STOP,
            command="witan session-checkpoint",
            timeout_seconds=60,
        ),
    ]
    if pi_ext_dir.is_dir():
        hooks.extend(
            PluginRegistration(entry_path=f)
            for f in sorted(pi_ext_dir.iterdir())
            if f.suffix == ".ts"
        )

    return RegistrationBundle(
        mcp_servers={
            "witan": StdioServer(
                command="uvx", args=_WITAN_ARGS, env={"WITAN_AUTHOR": author}
            )
        },
        mcp_servers_by_platform={
            name: {
                "witan": StdioServer(
                    command="witan", args=["serve"], env={"WITAN_AUTHOR": author}
                )
            }
            for name in cli_hook_platforms()
        },
        skills=skills,
        hooks=hooks,
    )


# ── Legacy hook migration ─────────────────────────────────────────────────────
# Older docs told users to register the workflow hooks as
# ``bash ~/.claude/hooks/workflow-context-inject.sh`` (a wrapper that just calls
# ``witan inject-context``). ``witan setup`` now registers the bare command, but
# Claude's hook dedup keys on the exact command string, so a pre-existing wrapper
# entry survives alongside the bare one and the context block prints twice. Prune
# any wrapper entry so the bare command is the single source of truth.

_LEGACY_HOOK_MARKERS = (
    "workflow-context-inject.sh",
    "workflow-session-checkpoint.sh",
)


def prune_legacy_hook_entries(settings: dict) -> bool:
    """Remove legacy ``.sh``-wrapper workflow-hook registrations from a Claude
    ``settings.json`` dict, in place. Returns ``True`` if anything changed.

    Matches on the wrapper script basename (an unambiguous witan-legacy marker),
    so it catches the ``bash ~/.claude/hooks/…`` and ``$REPO/configs/hooks/…``
    forms alike. Idempotent; leaves the bare ``witan …`` command entries and all
    non-witan hooks untouched. Drops a matcher entry entirely once it has no
    remaining hooks rather than leaving an empty ``"hooks": []`` behind.
    """
    hooks_section = settings.get("hooks")
    if not isinstance(hooks_section, dict):
        return False
    changed = False
    for event_name, entries in list(hooks_section.items()):
        if not isinstance(entries, list):
            continue
        kept: list = []
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
                kept.append(entry)
                continue
            remaining = [
                h
                for h in entry["hooks"]
                if not (
                    isinstance(h, dict)
                    and any(m in (h.get("command") or "") for m in _LEGACY_HOOK_MARKERS)
                )
            ]
            if len(remaining) != len(entry["hooks"]):
                changed = True
            if remaining:
                kept.append({**entry, "hooks": remaining})
        hooks_section[event_name] = kept
    return changed


def install_default_config(dry_run: bool) -> None:
    """Write a starter ``config.toml`` if one doesn't already exist.

    Unlike the omnigraph binary (always re-fetched to the current pin), a
    config file is user-owned once created — never overwritten by a re-run,
    so `witan setup` can't clobber edits the user has already made.
    """
    from rich.console import Console

    from . import config as cfg_module

    console = Console()
    dest = cfg_module.DEFAULT_CONFIG_PATH

    if dest.exists():
        console.print(f"  [dim]config.toml[/dim] — {dest} already exists, skipping")
        return
    if dry_run:
        console.print(f"  [green]config.toml[/green] → {dest} [dim](dry-run)[/dim]")
        return
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(cfg_module.default_config_toml())
    console.print(f"  [green]config.toml[/green] → {dest}")


def council_store_upgrade_notes(binary: Path) -> list[str]:
    """What each local memory store needs from ``binary``, one line per store
    that needs anything.

    Every target's store and the untargeted one, not only the store the
    current directory routes to. Read-only, so ``witan setup`` can run it over
    a store a ``witan serve`` has open; ``witan migrate storage`` makes the
    change. Remote stores and ones not created yet are skipped.

    Each note names the command for its own store, because a bare ``witan
    migrate storage`` acts on whatever store the current directory routes to:
    ``WITAN_TARGET=<name>`` for a target's store, and ``WITAN_MEMORY_URI`` for
    the untargeted one, which has no name to select it by. Not the launcher's
    ``--target``: the local server builds its client from the config at import,
    before that flag is applied, so ``witan --target <name> migrate storage``
    acts on the untargeted store.

    :param binary: the omnigraph binary ``witan setup`` just installed.
    :rtype: list[str]
    """
    from witan_core.omnigraph import SubstrateProfile
    from witan_core.store_indexes import upgrade_note

    from . import config as cfg_module

    stores: dict[str, str | None] = {}
    for name, cfg in cfg_module.every_target_config():
        stores.setdefault(cfg.graph_uri, name)
    notes = (
        upgrade_note(str(binary), store, f"Run `{_migrate_storage_for(store, name)}`.")
        for store, name in stores.items()
        if SubstrateProfile.for_uri(store).backend == "local" and Path(store).is_dir()
    )
    return [note for note in notes if note]


def _migrate_storage_for(store: str, target: str | None) -> str:
    """The ``witan migrate storage`` command line that acts on ``store``."""
    if target is not None:
        return f"WITAN_TARGET={shlex.quote(target)} witan migrate storage"
    return f"WITAN_MEMORY_URI={shlex.quote(store)} witan migrate storage"
