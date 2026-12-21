### Fixed

- The Pi `codegraph` extension no longer freezes Pi or holds back the prompt.
  It ran `witan-code inject-context` with `spawnSync` in `before_agent_start`
  (about 1.5s). It now adds an empty hidden message there, starts the read
  with async `execFile` at `agent_start` for the MCP client registered then,
  and fills the message in at its `message_end`, after Pi has shown the
  prompt. Cancelling the run kills the read.
- The code-graph block reaches the model as that hidden message, sent only
  when it changed, instead of replacing the system prompt: a changed system
  prompt makes pi-claude-code replay the conversation uncached. Each request
  carries only the newest copy; older copies and empty placeholders are
  dropped from what is sent.
- The extension runs `witan code …` when `witan-code` isn't on PATH, as with
  `uv tool install --with witan-code witan-council`, which exposes only
  `witan`. It called `witan-code` alone and did nothing there.

### Notes

- `witan-code setup --agent pi` copies the extension into
  `~/.pi/agent/extensions/`, so upgrading the CLI does not update it. Re-run
  `witan-code setup --agent pi` after upgrading, then `/reload` Pi. A symlinked
  extension needs only the `/reload`.
