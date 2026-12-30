### Fixed

- The Pi `workflow-context` extension no longer freezes Pi or holds back the
  prompt. It ran `witan inject-context` with `spawnSync` in
  `before_agent_start`, so Pi drew nothing until the read finished (1.6-4.4s
  measured). It now adds an empty hidden message there, starts the read with async
  `execFile` at `agent_start`, and fills the message in at its `message_end`,
  after Pi has shown the prompt. Cancelling the run kills the read.
- The block reaches the model as that hidden message, sent only when it
  changed, instead of replacing the system prompt: a changed system prompt
  makes pi-claude-code replay the conversation uncached. A block that
  differs only in its `(live, HH:MM UTC)` stamps counts as unchanged, and
  each request carries only the newest copy; older copies and empty
  placeholders are dropped from what is sent.
- The message names the Pi session id and tells the agent to start a workflow
  session with `witan session start … --session-id <id>`, which saves the
  handle `session-checkpoint` needs to auto-close it (a direct
  `workflow_session_start` to a deployment saves none).

### Notes

- `witan setup --agent pi` copies the extension into `~/.pi/agent/extensions/`,
  so upgrading the CLI does not update it. Re-run `witan setup --agent pi`
  after upgrading, then `/reload` Pi. A symlinked extension needs only the
  `/reload`.
