"""Integration tests for witan's own registration bundle + starter config.

Generic install-mechanics behavior (dry-run no-op, additive merge, JSON
skip-not-crash, hook dedup, ...) is covered by agent-config-kit's own test
suite (``packages/agent-config-kit/tests/``); the shared omnigraph installer is
covered by ``packages/witan-core/tests/test_omnigraph_install.py``. This only
asserts that ``witan_bundle()`` + ``apply("claude", ...)`` produces *witan's*
MCP entry and hook commands, and that the starter-config writer behaves.
"""

import json
import re
import tomllib
from pathlib import Path

from agent_config_kit import apply
from witan import setup
from witan.session_state import SESSION_ID_ENV_VARS


def test_witan_bundle_registers_witan_mcp_server_and_hooks(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    pkg_dir = tmp_path / "pkg"
    pkg_dir.mkdir()

    bundle = setup.witan_bundle(pkg_dir, "tester")
    apply("claude", bundle)

    claude_json = json.loads((tmp_path / ".claude.json").read_text())
    entry = claude_json["mcpServers"]["witan"]
    assert entry["type"] == "stdio"
    # Claude Code's hooks already require `witan` on PATH, so the MCP entry runs
    # that same install rather than a second one resolved from git `main`.
    assert entry["command"] == "witan"
    assert entry["args"] == ["serve"]
    assert entry["env"]["WITAN_AUTHOR"] == "tester"

    settings = json.loads((tmp_path / ".claude" / "settings.json").read_text())
    inject = [
        h
        for e in settings["hooks"]["UserPromptSubmit"]
        for h in e["hooks"]
        if h["command"] == "witan inject-context"
    ]
    checkpoint = [
        h
        for e in settings["hooks"]["Stop"]
        for h in e["hooks"]
        if h["command"] == "witan session-checkpoint"
    ]
    assert inject and checkpoint
    # Both prompt-path hooks carry a timeout so a hung git/graph can't stall.
    # It has to sit ABOVE the cold-path read cost, not inside it: at 15s the
    # hook was killed mid-read on a large graph, so the user paid the full
    # wait and got no block (agent-kit#349).
    assert inject[0]["timeout"] == 45
    # Longer than the read hook: this one is a write, and a write against a
    # deployment has been measured at up to 51s.
    assert checkpoint[0]["timeout"] == 60


def test_mcp_only_platforms_keep_the_self_contained_uvx_entry(tmp_path, monkeypatch):
    """Copilot has no witan hooks and so no CLI to point at — it still needs the
    uvx form, which is why the CLI entry is a per-platform override rather than
    a wholesale replacement."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    vscode_dir = tmp_path / ".config" / "Code" / "User"
    vscode_dir.mkdir(parents=True)
    monkeypatch.setattr("agent_config_kit.registry.vscode_user_dir", lambda: vscode_dir)
    pkg_dir = tmp_path / "pkg"
    pkg_dir.mkdir()

    apply("copilot", setup.witan_bundle(pkg_dir, "tester"))

    entry = json.loads((vscode_dir / "mcp.json").read_text())["servers"]["witan"]
    assert entry["command"] == "uvx"
    assert "--from" in entry["args"]


def test_cli_entry_goes_to_every_platform_that_gets_hooks(tmp_path):
    """Pinned as a literal so a platform gaining hooks in agent-config-kit
    fails here and gets a deliberate look, instead of silently changing
    which MCP entry its users get."""
    bundle = setup.witan_bundle(tmp_path, "tester")

    assert set(bundle.mcp_servers_by_platform) == {"claude", "pi", "codex"}


def test_codex_rerun_replaces_a_uvx_entry_with_the_cli(tmp_path, monkeypatch):
    """Re-running setup is how an existing Codex install moves off the uvx
    entry, so the CLI entry has to replace it, not sit beside it."""
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    codex_home = tmp_path / ".codex"
    codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    config = codex_home / "config.toml"
    config.write_text(
        '[mcp_servers.witan]\ncommand = "uvx"\nargs = ["--from", "witan-council", "witan", "serve"]\n'
    )
    pkg_dir = tmp_path / "pkg"
    pkg_dir.mkdir()

    apply("codex", setup.witan_bundle(pkg_dir, "tester"))

    assert tomllib.loads(config.read_text())["mcp_servers"]["witan"] == {
        "command": "witan",
        "args": ["serve"],
        "env": {"WITAN_AUTHOR": "tester"},
    }


def test_witan_bundle_includes_pi_extensions_as_plugin_hooks(tmp_path):
    pkg_dir = tmp_path / "pkg"
    ext_dir = pkg_dir / "extensions" / "pi"
    ext_dir.mkdir(parents=True)
    (ext_dir / "witan.ts").write_text("// stub")

    bundle = setup.witan_bundle(pkg_dir, "tester")

    plugin_hooks = [h for h in bundle.hooks if hasattr(h, "entry_path")]
    assert any(h.entry_path.name == "witan.ts" for h in plugin_hooks)


def test_witan_bundle_includes_bundled_skills(tmp_path):
    pkg_dir = tmp_path / "pkg"
    skill_dir = pkg_dir / "skills" / "witan-task"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("# witan-task")

    bundle = setup.witan_bundle(pkg_dir, "tester")

    assert any(s.name == "witan-task" for s in bundle.skills)


def test_install_default_config_writes_starter_file(tmp_path, monkeypatch):
    import tomllib

    from witan import config as cfg_module

    dest = tmp_path / "config.toml"
    monkeypatch.setattr(cfg_module, "DEFAULT_CONFIG_PATH", dest)

    setup.install_default_config(dry_run=False)

    assert dest.exists()
    parsed = tomllib.loads(dest.read_text())
    assert parsed == {
        "rank": {},
        "scan": {},
        "screen": {},
        "claims": {},
    }  # everything ships commented out


def test_install_default_config_skips_existing_file(tmp_path, monkeypatch):
    from witan import config as cfg_module

    dest = tmp_path / "config.toml"
    dest.write_text("author = 'do not touch'\n")
    monkeypatch.setattr(cfg_module, "DEFAULT_CONFIG_PATH", dest)

    setup.install_default_config(dry_run=False)

    assert dest.read_text() == "author = 'do not touch'\n"


def test_install_default_config_dry_run_writes_nothing(tmp_path, monkeypatch):
    from witan import config as cfg_module

    dest = tmp_path / "config.toml"
    monkeypatch.setattr(cfg_module, "DEFAULT_CONFIG_PATH", dest)

    setup.install_default_config(dry_run=True)

    assert not dest.exists()


# ── Legacy workflow-hook prune (A1 double-emission fix) ──────────────────────


def _settings_with(commands_by_event):
    return {
        "hooks": {
            event: [
                {"matcher": "", "hooks": [{"type": "command", "command": c}]}
                for c in commands
            ]
            for event, commands in commands_by_event.items()
        }
    }


def test_prune_removes_wrapper_keeps_bare():
    settings = _settings_with(
        {
            "UserPromptSubmit": [
                "witan inject-context",
                "bash ~/.claude/hooks/workflow-context-inject.sh",
            ],
            "Stop": ["bash ~/.claude/hooks/workflow-session-checkpoint.sh"],
        }
    )
    changed = setup.prune_legacy_hook_entries(settings)
    assert changed is True
    ups = settings["hooks"]["UserPromptSubmit"]
    assert [e["hooks"][0]["command"] for e in ups] == ["witan inject-context"]
    # Stop had only the wrapper → matcher entry dropped entirely, no empty hooks list.
    assert settings["hooks"]["Stop"] == []


def test_prune_matches_configs_hooks_form():
    settings = _settings_with(
        {
            "UserPromptSubmit": ["bash $REPO/configs/hooks/workflow-context-inject.sh"],
        }
    )
    assert setup.prune_legacy_hook_entries(settings) is True
    assert settings["hooks"]["UserPromptSubmit"] == []


def test_prune_idempotent_and_leaves_others():
    settings = _settings_with(
        {
            "UserPromptSubmit": ["witan inject-context"],
            "PostToolUse": ["witan-code reindex-hook"],
        }
    )
    assert setup.prune_legacy_hook_entries(settings) is False
    assert setup.prune_legacy_hook_entries(settings) is False
    assert len(settings["hooks"]["PostToolUse"]) == 1


def test_prune_no_hooks_section_is_noop():
    assert setup.prune_legacy_hook_entries({}) is False


# --- Pi extension source contract ------------------------------------------
#
# The Pi extension is TypeScript that no test here can execute, so these read
# its source. They pin the Pi prompt-injection budget to the Claude hook's and
# keep the package copy and its configs/pi mirror byte-identical.

_PKG_EXT = Path(setup.__file__).parent / "extensions" / "pi" / "workflow-context.ts"
_REPO_ROOT = Path(__file__).resolve().parents[4]
_CONFIG_EXT = _REPO_ROOT / "configs" / "pi" / "extensions" / "workflow-context.ts"


def _ts_const_ms(source: str, name: str) -> int:
    match = re.search(rf"^const {name} = ([\d_]+);$", source, re.MULTILINE)
    assert match, f"{name} is not declared as a numeric const"
    return int(match.group(1).replace("_", ""))


def test_pi_inject_context_timeout_matches_the_claude_hook():
    source = _PKG_EXT.read_text()
    timeout_ms = _ts_const_ms(source, "INJECT_CONTEXT_TIMEOUT_MS")

    assert timeout_ms == setup.INJECT_CONTEXT_TIMEOUT_SECONDS * 1000
    assert "timeout: INJECT_CONTEXT_TIMEOUT_MS" in source
    # Only the prompt-injection read blocks; session_shutdown stays detached.
    assert source.count("spawnSync(") == 1


def test_claude_inject_context_hook_uses_the_shared_constant(tmp_path):
    bundle = setup.witan_bundle(tmp_path, "tester")
    (hook,) = [
        h for h in bundle.hooks if getattr(h, "command", None) == "witan inject-context"
    ]
    assert hook.timeout_seconds == setup.INJECT_CONTEXT_TIMEOUT_SECONDS


def test_pi_checkpoint_env_drops_every_inherited_session_id():
    # A Pi launched from another agent's shell inherits that agent's id; the
    # checkpoint child must not, or a Pi with no id of its own would close the
    # enclosing session's handle.
    source = _PKG_EXT.read_text()
    body = re.search(
        r"^function checkpointEnv\(.*?^}$", source, re.DOTALL | re.MULTILINE
    )
    assert body, "checkpointEnv is not declared as a top-level function"
    for var in SESSION_ID_ENV_VARS:
        assert f"delete env.{var};" in body.group(0), var


def test_configs_pi_mirror_matches_the_package_extension():
    assert _CONFIG_EXT.read_bytes() == _PKG_EXT.read_bytes(), (
        f"{_CONFIG_EXT} drifted from {_PKG_EXT}; copy the package file over it"
    )


def _stores_at(monkeypatch, *targets: tuple[str | None, str]):
    from types import SimpleNamespace

    from witan import config as cfg_module

    monkeypatch.setattr(
        cfg_module,
        "every_target_config",
        lambda: [(name, SimpleNamespace(graph_uri=uri)) for name, uri in targets],
    )


def test_the_store_notes_check_only_local_stores_that_exist(tmp_path, monkeypatch):
    from witan_core import store_indexes

    monkeypatch.setattr(
        store_indexes,
        "upgrade_note",
        lambda *_a: (_ for _ in ()).throw(AssertionError("checked")),
    )
    _stores_at(
        monkeypatch,
        (None, "https://graph.example"),
        ("s3", "s3://bucket/g.omni"),
        ("gone", str(tmp_path / "x")),
    )

    assert setup.council_store_upgrade_notes(tmp_path / "omnigraph") == []


def test_the_store_notes_cover_every_target_once_with_its_own_command(
    tmp_path, monkeypatch
):
    """`setup` runs from wherever the user is, which routes to one target;
    every other target's local store is just as stale after an upgrade. A bare
    `witan migrate storage` would act on the store the user's directory routes
    to, so each note names a command that reaches its own store."""
    from witan_core import store_indexes

    default = tmp_path / "graph.omni"
    personal = tmp_path / "my stores" / "personal.omni"
    default.mkdir()
    personal.mkdir(parents=True)
    _stores_at(
        monkeypatch,
        (None, str(default)),
        ("work", "https://graph.example"),
        ("personal", str(personal)),
        ("alias", str(default)),
    )
    monkeypatch.setattr(
        store_indexes, "upgrade_note", lambda binary, s, remedy: f"{s}: {remedy}"
    )

    assert setup.council_store_upgrade_notes(tmp_path / "omnigraph") == [
        f"{default}: Run `WITAN_MEMORY_URI={default} witan migrate storage`.",
        f"{personal}: Run `WITAN_TARGET=personal witan migrate storage`.",
    ]
