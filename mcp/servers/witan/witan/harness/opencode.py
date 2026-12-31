"""What it takes to run OpenCode unattended: its rules, and proof they apply.

By default OpenCode runs commands without asking. The session gets an agent of
its own, :data:`AGENT`, whose rules OpenCode puts after every other rule in its
config, where the last match wins. Before a session starts, OpenCode is asked
what it resolved, and anything else is refused.

OpenCode also runs code a repository supplies (``.opencode/plugin``, and MCP
servers named in ``opencode.json``) before it asks about anything.
``OPENCODE_DISABLE_PROJECT_CONFIG`` does not prevent it: in 1.19.6 every
prompt starts a second config loader that ignores the variable and imports
``.opencode/plugin/*``. So a worktree with such files is refused.

A running OpenCode does not notice such files, but it reads them when its
instance is disposed, which any local process can ask of its HTTP server
(``POST /instance/dispose``), a worker's shell command included. The second
loader also starts over after an hour unused. So the check is repeated before
the prompt and before each call that is allowed, and an edit of those files is
not allowed. A command that writes them and forces the reload itself is not
caught.

The repository still reaches the model as text: OpenCode loads its
``AGENTS.md`` or ``CLAUDE.md``, and the skills in ``.claude/skills`` and
``.agents/skills``, without asking and through symlinks. The user's own config
applies too, plugins and MCP servers included. With ``lsp`` or ``formatter`` on
there, reading or editing a file can run a tool from the worktree's
``node_modules``.

Checked against OpenCode 1.19.6, its source and ``opencode debug``. A later
version that reads repository config from other places would need
:data:`REPO_CONFIG` extended; :func:`verify` notices when that config shows in
``opencode debug config``, but not when only the second loader reads it.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from .acp_client import AcpStartError
from .base import SessionSpec
from .process_group import spawn_in_group

AGENT = "witan-worker"
"""The agent, and so the ACP session mode, a worker runs as."""

RULES = {
    "*": "ask",
    # These act on nothing outside the session.
    "todowrite": "allow",
    "skill": "allow",
    # How the worker reads its task and records its outcome. OpenCode names an
    # MCP tool <server>_<tool>.
    "witan_*": "allow",
    "witan-code_*": "allow",
}
"""A worker's rules. The last match wins, so ``*`` comes first."""

UNANSWERABLE = {"task": "deny", "question": "deny"}
"""Tools whose requests OpenCode does not pass on over ACP. It drops a
subagent's permission requests, and the turn would wait on them forever."""

REPO_CONFIG = (".opencode", "opencode.json", "opencode.jsonc")

JS_WHITESPACE = (
    "\t\n\v\f\r \u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008"
    "\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff"
)
"""What JavaScript's ``trim()`` removes. Python's ``strip()`` keeps U+FEFF."""

OUTPUT_LIMIT_BYTES = 50 * 1024 * 1024


def _rules(allowed_tools: Sequence[str]) -> dict[str, str]:
    if unanswerable := sorted(UNANSWERABLE.keys() & set(allowed_tools)):
        raise AcpStartError(
            f"allowed_tools names {', '.join(unanswerable)}, which opencode "
            "cannot run over ACP without hanging"
        )
    return {**RULES, **dict.fromkeys(allowed_tools, "allow"), **UNANSWERABLE}


def environment(spec: SessionSpec) -> dict[str, str]:
    """The variables that give a session its agent, rules and model.

    Replaces an inherited ``OPENCODE_CONFIG_CONTENT``.

    :raises AcpStartError: when ``spec`` cannot be run safely.
    """
    if spec.model is None:
        # OpenCode would pick one itself, possibly on a provider nobody chose.
        raise AcpStartError(
            "SessionSpec.model is not set; opencode needs an explicit "
            "provider/model to run unattended"
        )
    if spec.prompt.lstrip(JS_WHITESPACE).startswith("/"):
        # The command can be a skill from the repository, and OpenCode runs
        # the !`shell` parts of its text without asking.
        raise AcpStartError(
            "the prompt starts with '/', which opencode would run as a command"
        )
    config = {
        "default_agent": AGENT,
        "model": spec.model,
        # Names the session, from the prompt.
        "small_model": spec.model,
        "agent": {
            AGENT: {
                "mode": "primary",
                "model": spec.model,
                "permission": _rules(spec.allowed_tools),
            }
        },
    }
    return {"OPENCODE_CONFIG_CONTENT": json.dumps(config)}


def refuse_repo_config(cwd: Path) -> None:
    """Refuse a worktree OpenCode would load config or code from.

    OpenCode looks in every directory from ``cwd`` up to the repository's root.
    Above that is refused too, except the user's own ``~/.opencode``.

    :raises AcpStartError: naming what it found.
    """
    cwd = cwd.resolve()
    own = Path.home().resolve() / ".opencode"
    found = [
        str(path)
        for directory in (cwd, *cwd.parents)
        for name in REPO_CONFIG
        if (path := directory / name) != own and os.path.lexists(path)
    ]
    if found:
        raise AcpStartError(
            "opencode runs plugins and MCP servers from a repository's config "
            f"without asking, so it is not run unattended here: {', '.join(found)}"
        )


async def _debug(
    command: Sequence[str], *args: str, env: Mapping[str, str], cwd: Path
) -> dict[str, Any]:
    argv = [*command[:-1], "debug", *args]
    try:
        async with spawn_in_group(
            argv, env=env, cwd=cwd, limit=OUTPUT_LIMIT_BYTES
        ) as process:
            out, err = await process.communicate()
        result = json.loads(out) if process.returncode == 0 else None
    except (OSError, ValueError) as exc:
        raise AcpStartError(f"{' '.join(argv)} failed: {exc}") from exc
    if not isinstance(result, dict):
        raise AcpStartError(
            f"{' '.join(argv)} did not report its config (status "
            f"{process.returncode}): {err.decode('utf-8', 'replace')[-2000:]}"
        )
    return result


async def verify(
    command: Sequence[str], spec: SessionSpec, env: Mapping[str, str]
) -> None:
    """Check what OpenCode resolves in the worktree, without a model and
    without running anything from the repository.

    :param command: The ACP server's argv, ending in ``acp``.
    :param env: The whole environment the session will have.
    :raises AcpStartError: when the worktree adds to its config, or the rules
        or model in effect are not the ones :func:`environment` set.
    """
    refuse_repo_config(spec.cwd)
    # --pure lists plugins without importing them.
    here = await _debug(command, "config", "--pure", env=env, cwd=spec.cwd)
    with tempfile.TemporaryDirectory() as empty:
        elsewhere = await _debug(command, "config", "--pure", env=env, cwd=Path(empty))
    if here != elsewhere:
        keys = sorted(
            k for k in here.keys() | elsewhere if here.get(k) != elsewhere.get(k)
        )
        raise AcpStartError(
            f"the worktree changes opencode's config: {', '.join(keys)}"
        )
    agent = await _debug(command, "agent", AGENT, env=env, cwd=spec.cwd)
    _check_rules(agent.get("permission"), _rules(spec.allowed_tools))
    model = agent.get("model") or {}
    if (resolved := f"{model.get('providerID')}/{model.get('modelID')}") != spec.model:
        raise AcpStartError(f"opencode resolved model {resolved}, not {spec.model}")


def _check_rules(effective: Any, rules: Mapping[str, str]) -> None:
    expected = [(name, "*", action) for name, action in rules.items()]
    actual = [
        (r.get("permission"), r.get("pattern"), r.get("action"))
        for r in effective or ()
    ]
    # OpenCode ends every agent's rules by allowing the directory it keeps
    # its own truncated tool output in.
    if actual and _is_tool_output(actual[-1]):
        actual.pop()
    if actual[-len(expected) :] != expected:
        raise AcpStartError(
            "opencode's rules for the session are not the ones witan set; they "
            f"end with {actual[-len(expected) :]}"
        )


def _is_tool_output(rule: tuple[Any, Any, Any]) -> bool:
    name, pattern, action = rule
    return (name, action) == ("external_directory", "allow") and str(pattern).endswith(
        "/opencode/tool-output/*"
    )
