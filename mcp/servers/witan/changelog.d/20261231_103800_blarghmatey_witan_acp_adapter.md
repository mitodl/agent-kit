### Added

- `witan.harness.adapter_for("opencode")` runs one unattended prompt on
  OpenCode over the Agent Client Protocol, for the coming `witan runner`. It
  answers OpenCode's permission requests itself: `read`, `edit` and `execute`
  calls whose locations are all inside the worktree are allowed once each, and
  anything else, or a question, cancels the turn and comes back as
  `Exit.parked`. This is not a sandbox: a shell command started in the worktree
  is allowed whatever it touches.
