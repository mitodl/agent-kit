"""Setup command: install witan for supported coding agents."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from rich.markup import escape

from agent_config_kit import (
    apply,
    apply_all,
    detect_installed_platforms,
    known_platforms,
    load_json_object,
    write_json,
)
from agent_config_kit.installers import ConflictingPathError, install_files
from witan_core import install_omnigraph
from witan_core.cli import AGENT_NAMES, AgentName, report_install, resolve_author

from ._common import app, console, print_error


def _witan_code_mounted() -> bool:
    """Whether the `witan` binary actually on PATH has `witan code` mounted.

    Checked by invoking it directly rather than trusting "witan_code is
    importable in this process" alone: `witan setup` can run inside a
    different environment than the persistent `witan` binary hooks will
    later invoke (e.g. an ephemeral ``uvx --from witan --with witan-code
    witan setup`` versus a plain ``uv tool install witan`` with no
    ``--with``) — only actually running the installed binary tells us
    whether *that one* has the subcommand.
    """
    witan_bin = shutil.which("witan")
    if witan_bin is None:
        return False
    try:
        result = subprocess.run(
            [witan_bin, "code", "--help"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _report_store_upgrades() -> None:
    """Print what each local store needs from the omnigraph just installed.

    Only prints: a rebuild is a write, and a running ``witan serve`` may have
    the store open. omnigraph 0.18 searches no full-text index an older release
    built, and opens no branch 0.17 created, until the store is rebuilt.
    """
    from witan_core.omnigraph_install import default_install_path

    from .. import setup as su

    binary = default_install_path()
    if not binary.exists():
        return
    notes = [su.council_store_upgrade_note(binary)]
    try:
        from witan_code.setup import code_store_upgrade_notes
    except ImportError:
        pass
    else:
        notes.extend(code_store_upgrade_notes(binary, "witan code"))
    for note in filter(None, notes):
        console.print(
            f"[yellow]Store needs a rebuild:[/yellow] {escape(note)}", soft_wrap=True
        )


@app.command
def setup(
    *,
    agent: AgentName = "claude",
    author: str | None = None,
    dry_run: bool = False,
    force: bool = False,
) -> None:
    """Install witan for one or all supported coding agents.

    Installs the omnigraph binary to ``~/.local/bin/``, writes a starter
    ``config.toml`` if one doesn't exist yet, copies bundled skills and
    hooks/extensions to the agent's config directories, and merges the witan
    MCP server entry into the agent's config file. When witan-code is also
    installed (importable in this environment — e.g. via ``--with`` in the
    MCP server's uvx invocation), its skill and hooks (registered as
    ``witan code …``, not a separate ``witan-code`` binary) are folded into
    the same install pass — no separate MCP entry, since ``witan serve``
    already mounts witan-code's tools in-process. A single ``witan setup``
    then covers both packages; otherwise install witan-code separately with
    ``witan-code setup`` (or the mounted ``witan code setup``).

    Pi reads the witan entry written to ``~/.pi/agent/mcp.json`` with its
    built-in MCP support (Pi 0.99 or later), or with the pi-mcp-adapter Pi
    package when that is installed. The install report warns when Pi's
    settings show neither one would load it (the built-in turned off with
    ``-builtin:mcp``, or a Pi older than 0.99, and no adapter declared).

    Re-run after every upgrade to refresh installed files.

    Parameters
    ----------
    agent:
        Target agent — claude | pi | copilot | opencode | codex | all. (Kilo Code is
        pending a config-path verification fix — tracked separately.)
    author:
        Name written to graph nodes (default: git config user.name or $USER).
    dry_run:
        Print what would happen without writing anything.
    force:
        Replace a symlink or non-directory occupying a destination path.
    """
    from .. import setup as su

    pkg_dir = Path(__file__).parent.parent

    author = resolve_author(author)

    if not shutil.which("witan") and not dry_run:
        console.print(
            "[yellow]Warning:[/yellow] witan not on PATH. "
            "Hooks calling [bold]witan inject-context[/bold], and the "
            "[bold]witan serve[/bold] MCP server registered alongside them, "
            "will fail until:\n"
            "  [bold]uv tool install "
            "git+https://github.com/mitodl/agent-kit"
            "#subdirectory=mcp/servers/witan[/bold]"
        )

    console.print("[bold]omnigraph binary[/bold]")
    # strict=False: this command asks for several unrelated things in one run,
    # and a refused binary must not cost the user config.toml and their agent
    # bundles — those are useful on their own, and the binary can be installed
    # separately. The refusal is printed by the installer either way. CI
    # callers take the strict default, where a swallowed refusal is exactly the
    # problem (witan_core.omnigraph_install.OmnigraphInstallFailed).
    install_omnigraph(dry_run, strict=False)
    if not dry_run:
        _report_store_upgrades()

    console.print("\n[bold]config.toml[/bold]")
    su.install_default_config(dry_run)

    bundle = su.witan_bundle(pkg_dir, author)

    # When witan-code is installed alongside witan (e.g. via `--with` in the
    # MCP server's uvx invocation), fold its bundle in too, so one `witan
    # setup` installs both packages' skill/hooks entries — the same
    # optional-import pattern already used to mount `witan code …` and the
    # code_* MCP tools (cli/__init__.py). Standalone `witan-code setup` (or
    # the mounted `witan code setup`) still works on its own; this just saves
    # a second invocation when both are present. No cross-package import of
    # witan-code's *logic* — only its bundle-building entry point.
    #
    # Hooks register as `witan code …` (not `witan-code …`) here, so only
    # `witan` needs to be on PATH — not a second, separately installed
    # `witan-code` binary — as long as *that* `witan` was itself installed
    # with witan-code bundled in (`uv tool install --with .../witan-code
    # .../witan`; see the README's Quick Start). The MCP server entry is
    # skipped entirely: `witan serve` already mounts witan-code's code_*
    # tools in-process (cli/__init__.py's `serve` command) whenever
    # witan-code is importable — the same condition gating this whole
    # branch — so a second, standalone `witan-code` MCP server would just be
    # a redundant duplicate process exposing the same tools twice.
    try:
        import witan_code
        from witan_code.setup import witan_code_bundle
    except ImportError:
        pass
    else:
        code_pkg_dir = Path(witan_code.__file__).parent
        code_bundle = witan_code_bundle(code_pkg_dir, author, binary="witan code")
        bundle.hooks.extend(code_bundle.hooks)
        bundle.skills.extend(code_bundle.skills)

        if not dry_run and shutil.which("witan") and not _witan_code_mounted():
            console.print(
                "[yellow]Warning:[/yellow] `witan code` isn't available from "
                "the `witan` on PATH, so the hooks just registered "
                "([bold]witan code inject-context[/bold]/[bold]checkpoint[/bold]/"
                "[bold]session-init[/bold]/[bold]reindex-hook[/bold]) will "
                "fail until that `witan` has witan-code bundled in:\n"
                "  [bold]uv tool install --with "
                "git+https://github.com/mitodl/agent-kit"
                "#subdirectory=mcp/servers/witan-code "
                "git+https://github.com/mitodl/agent-kit"
                "#subdirectory=mcp/servers/witan[/bold]"
            )

    try:
        if agent == "all":
            for name, result in apply_all(bundle, dry_run=dry_run, force=force).items():
                report_install(name, result, dry_run=dry_run, console=console)
            for name in sorted(
                set(known_platforms()) - set(detect_installed_platforms())
            ):
                console.print(
                    f"\n[dim]{AGENT_NAMES.get(name, name)} — not detected, skipping[/dim]"
                )
        else:
            report_install(
                agent,
                apply(agent, bundle, dry_run=dry_run, force=force),
                dry_run=dry_run,
                console=console,
            )
    except ConflictingPathError as exc:
        print_error(exc)
        raise SystemExit(2) from exc

    if agent in ("claude", "all"):
        # Witan's own hook shell scripts — a generic file-copy, not part of the
        # JSON-config hook entries registered above. witan-code has no
        # equivalent: its hooks are all bare CLI commands (witan_code/hooks.py),
        # with nothing to copy.
        try:
            install_files(
                pkg_dir / "hooks",
                Path.home() / ".claude" / "hooks",
                suffix=".sh",
                dry_run=dry_run,
                executable=True,
                force=force,
            )
        except ConflictingPathError as exc:
            print_error(exc)
            raise SystemExit(2) from exc

        # Heal config drift: an older docs flow registered the workflow hooks as
        # `bash ~/.claude/hooks/workflow-*.sh` wrappers, which now coexist with
        # the bare `witan …` commands apply() just registered and make the block
        # emit twice. Prune the legacy wrapper entries so the bare command is the
        # single source of truth.
        settings_path = Path.home() / ".claude" / "settings.json"
        settings = load_json_object(settings_path)
        if settings and su.prune_legacy_hook_entries(settings):
            console.print(
                "  [yellow]pruned[/yellow] legacy workflow-hook wrapper "
                "registration(s) (were duplicating the bare `witan …` commands)"
            )
            write_json(settings_path, settings, dry_run)

    if dry_run:
        console.print("\n[dim](dry-run — no files written)[/dim]")
    else:
        console.print(
            "\n[bold green]Done.[/bold green] "
            "Restart your agent(s) to pick up the new MCP server and hooks."
        )
