### Added

- `witan.harness.adapter_for("opencode")` runs one unattended prompt on
  OpenCode over the Agent Client Protocol, for the coming `witan runner`. It
  answers OpenCode's permission requests itself: `read`, `search`, `edit` and
  `execute` calls whose locations are all inside the worktree are allowed once
  each, and anything else, or a question, cancels the turn and comes back as
  `Exit.parked`. A session has `stop()`, and `wait(timeout=...)` for a runner's
  deadline.

  This is not a sandbox. The only location a shell command has is the directory
  it starts in, so one started in the worktree is allowed whatever it touches.

  A start is refused, with `AcpStartError`, when `SessionSpec.model` is not set,
  when OpenCode reports other rules than the ones witan set, and when the
  worktree or a directory above it has a `.opencode`, `opencode.json` or
  `opencode.jsonc`. OpenCode runs plugins and MCP servers from those without
  asking, and `OPENCODE_DISABLE_PROJECT_CONFIG` does not stop it (checked on
  1.19.6). Editing those files parks the session, and so does the next allowed
  call after they appear. `Exit.usage` has the token counts of the turn's last
  model call only, under `last_model_call`. Subagents are off, because OpenCode does not pass their permission
  requests on.
