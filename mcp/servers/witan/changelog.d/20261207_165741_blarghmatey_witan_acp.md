### Added

- `witan acp`, an ACP agent an editor's agent panel starts (Zed, JetBrains AI
  Assistant, CodeCompanion, agent-shell). In a session, `/task tk-…` claims
  the task through the launch contract and starts the harness on it,
  `/project wp-…` starts it on a project's ready tasks, and `/ready` lists the
  folder's ready work. The harness is its own ACP server (`opencode acp`,
  `kilo acp`, `copilot --acp`, `claude-agent-acp`, or any command given with
  `--agent-command`); its updates, permission requests and file and terminal
  requests are relayed to the editor, so the person answers every permission
  prompt. The session is recorded in the project with `runner="witan acp"`
  and ended when the harness exits or the editor closes it. Needs the new
  `acp` extra: `uv tool install 'witan-council[acp]'`.
- `witan.harness.acp_client`, which drives a harness's ACP server as its
  client: protocol version 1, one session per worktree, multi-turn input, and
  the session's updates in the same JSONL event log the native adapters write.
