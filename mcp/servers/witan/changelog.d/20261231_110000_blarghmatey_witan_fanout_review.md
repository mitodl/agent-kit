### Added

- `witan fanout review` walks the fan-out tasks waiting on a person: those a
  worker ended with `needs_human`, `ready_for_review` or `cannot_proceed`, and
  those whose newest fan-out session crashed. Answer, reject and requeue copy the
  worker's question, branch and commits into a task comment with your reply,
  then return the task to ready work. Approve opens the pull request from the
  worker's branch with `gh` and links it on the task, which stays out of ready
  work until you close it. Without a terminal, with `--list-only`, or under
  `--output-format json|toml|yaml`, it prints the queue and changes nothing.

### Security

- Text read from the graph no longer reaches the terminal with its control
  characters: `witan`'s text output drops ANSI and OSC escape sequences, other
  C0 and C1 controls, and Unicode bidirectional overrides.
