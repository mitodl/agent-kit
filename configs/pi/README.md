# Pi Extensions

Pi has no Claude-style hooks, but its [extension events](https://pi.dev/docs/latest/extensions#events)
provide the equivalent triggers. These extensions mirror the Claude Code hooks
so the omnigraph trackers work the same under Pi.

| Extension | Pi events | Mirrors Claude hook(s) |
|---|---|---|
| `extensions/codegraph.ts` | `session_start`, `tool_call`/`tool_result` (`edit`/`write`), `before_agent_start`/`agent_start`/`message_end`, `session_compact`/`session_tree`, `session_shutdown` | codegraph-session-init + codegraph-reindex + codegraph-context + codegraph-checkpoint |
| `extensions/workflow-context.ts` | `before_agent_start`/`agent_start`/`message_end`, `session_compact`/`session_tree`, `session_shutdown` | workflow-context-inject + workflow-session-checkpoint |
| `extensions/verify-before-claiming.ts` | `before_agent_start` | the `session_start` hook in `agent-config.toml` that injects `verify-before-claiming` |

- **codegraph.ts** (owned by witan-code; see
  [mcp/servers/witan-code/witan_code/extensions/pi/codegraph.ts](../../mcp/servers/witan-code/witan_code/extensions/pi/codegraph.ts),
  installed by `witan-code setup --agent pi`) —
  - `session_start`: seeds/refreshes the whole repo's Layer-2 code graph in the background.
  - `tool_call`/`tool_result` (`edit`/`write`): incrementally re-indexes the edited file.
  - each run: injects the output of `witan-code inject-context --client pi-builtin`
    (or `--client pi` when pi-mcp-adapter's `mcp` tool is registered) as a
    hidden message: whether the code graph is indexed (file count,
    last-updated) or still being built, cross-repo coverage, and how to reach
    the `code_*` tools under Pi. Pi has no `ToolSearch`. Its built-in MCP
    declares no MCP tool to the model by default; a `codemode` script calls
    them under a server-prefixed name (`mcp__witan__code_find_definition`, or
    `mcp__witan_code__code_find_definition` for the `witan-code` server). The
    block therefore says to search for the exact name and call that:
    `return await searchTools("code_find_definition callers impact")`, then
    `return await tools.<name the search returned>({ name: "X" })`. Under
    pi-mcp-adapter the same steps go through its `mcp` proxy:
    `mcp({ search: "code_find_definition callers impact" })`, then
    `mcp({ tool: "<exact name the search returned>", args: { name: "X" } })`.
  - `session_shutdown`: opportunistically compacts the current repo's store and
    the shared bridge store (throttled) — has no session-id dependency, so it
    *is* mirrored under Pi.

  Requires `witan-code` on `PATH` (`witan-code setup --agent pi`, or
  `uv tool install --editable mcp/servers/witan-code`), or `witan` with
  witan-code mounted as `witan code`; otherwise no-ops.
- **workflow-context.ts** (owned by witan; see
  [mcp/servers/witan/witan/extensions/pi/workflow-context.ts](../../mcp/servers/witan/witan/extensions/pi/workflow-context.ts),
  installed by `witan setup --agent pi`) —
  - each run: injects the repo's active WorkflowProjects and ready
    tasks as a hidden message, with this Pi session's id and the
    `witan session start … --session-id` command that makes the session
    auto-close. Requires the `omnigraph` binary and the witan graph.
  - `session_shutdown`: runs `witan session-checkpoint`, whose optimize half
    (`spawn_background_optimize`) opportunistically compacts the memory graph
    store (throttled; see #124) so query latency doesn't re-bloat, and
    auto-closes the active WorkflowSession. The close looks the session handle
    up by the agent session id: Pi exposes `PI_SESSION_ID` only to commands its
    `bash` tool runs, not to its own process env, so the extension sets it on
    the checkpoint child from `ctx.sessionManager.getSessionId()` (and drops any
    inherited `CLAUDE_SESSION_ID`, `CODEX_SESSION_ID` or `WITAN_SESSION_ID` from
    that child only, since each names an enclosing session or a runner's worker
    slot rather than this Pi session).
    For the close to find the session, its handle must be saved locally under
    the same id: `witan session start --session-id <id>` saves it, and so does
    a `workflow_session_start` call to a local stdio server (not to a
    deployment). With no handle the close no-ops.

Both are best-effort: any failure (missing binary, non-git dir, no data) is
swallowed and never disrupts the session.

Neither extension blocks Pi's event loop or holds back the prompt. Each run
adds an empty hidden message (`display: false`), reads with async `execFile`
from `agent_start`, and fills the message in at its `message_end`, after Pi
shows the prompt. The wait looks like the model thinking, as with Claude
Code's hooks, but isn't shorter. Both reads run at once.

A block is saved only when it changed since the copy already in context (and
again after `session_compact` or `session_tree`); a block that differs only in
its `(live, HH:MM UTC)` stamps counts as unchanged. Otherwise the message
stays empty. Each request then carries one copy of each block: a
`context_with_system` handler drops older copies and empty placeholders from
what is sent (Bedrock would send an empty one as `<empty>`), not from the
session, so old copies stay saved and compaction still summarises them. A changed
block re-sends everything after the copy it replaces. The system prompt is left
alone: the blocks change during a session, and a changed system prompt costs
Pi's Claude Code providers a full uncached replay of the conversation.

- `workflow-context.ts`: one `witan inject-context` per run, with the 45s
  timeout of the Claude hook (`INJECT_CONTEXT_TIMEOUT_SECONDS` in
  `witan.setup`). It doesn't read ahead: the CLI marks teammates' comments on
  held tasks delivered when it renders them, so every read has to reach the
  model. Steering and follow-up messages queued during a run don't start
  another read.
- `codegraph.ts`: one `inject-context` per run for the MCP client registered
  then (15s timeout, `witan_code.setup`). With only witan-code installed, or a
  slow code graph, a run waits for this read (behind the prompt). It runs
  `witan code …` when no `witan-code` executable is on PATH
  (`uv tool install --with witan-code witan-council` exposes only `witan`).

Cancelling a run (Escape) kills a read still running, and its message stays
empty, so the block already in context stays the current one. A read that
already finished is kept. If the workflow read is killed
after the CLI rendered a comment, that comment is marked delivered without
being shown; it is still on the task (`task_get`). The same happens when a
run is cancelled after its workflow read finished but before the model saw
it (say, while the code-graph read is still running) and the next run brings
a different block, since only the newest copy is sent. `session_shutdown` kills a
read still running, so `pi -p` exits promptly.

Behaviour tests: each package's `tests/pi/*.test.mjs`, run under Node by
`tests/test_pi_extension.py`.

`verify-before-claiming.ts` belongs to this repo, not a package: `agent-kit apply
agent-config.toml` installs it as a plugin hook, and it appends the installed
`verify-before-claiming` skill's `SKILL.md` to the system prompt each turn.

The witan copies in `extensions/` must stay byte-identical to the package files
linked above; edit the package file, copy it here, and `tests/test_setup.py`
in each package fails if they drift.

## Installation

Symlink into Pi's global extensions directory (edits then take effect live; use
`/reload` in a running session):

```bash
ln -sf "$(pwd)/extensions/codegraph.ts"        ~/.pi/agent/extensions/
ln -sf "$(pwd)/extensions/workflow-context.ts" ~/.pi/agent/extensions/
```

The MCP servers themselves are configured separately in `~/.pi/agent/mcp.json`
(see [Local Development Setup](../../docs/internals/agent-memory.md#local-development-setup)).
