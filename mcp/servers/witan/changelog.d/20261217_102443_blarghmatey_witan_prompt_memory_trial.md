### Added

- A trial, off by default: with `WITAN_PROMPT_MEMORY=1`, `witan inject-context`
  shows one team memory matching the prompt you just typed. It shows at most one
  per prompt, and never the same one twice in a session. Prompts of 4 to 30
  words are sent to the target's witan server to be matched. Slash commands, and
  anything the client marks as pasted or as a harness message, are not; a short
  paste it leaves unmarked is. Claude Code and Codex pass the prompt to the
  hook, Pi does not, and a local store has no lookup.
- Each lookup logs a `witan.memory.surfaced` line with `surface="prompt"`, never
  the prompt. The block spells out the `memory_get` call with the session id, so
  a read can be joined to the surfacing.
