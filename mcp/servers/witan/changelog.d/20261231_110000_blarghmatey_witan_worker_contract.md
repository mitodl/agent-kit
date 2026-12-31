### Added

- `witan.worker_contract`: the prompt a fan-out worker starts with, and how a runner settles the task once the worker's harness stops. An outcome the worker recorded stands. If the attempt still holds the claim without one, a request the runner stopped the worker at is recorded as `needs_human`, and any other exit is a crash: the task gets a comment naming the host, worktree and exit, and goes back to ready work. If another worker has the claim or the task is closed, nothing is written. Nothing calls this until `witan runner` ships.

### Changed

- A line break in a task's title, repo, reference or symbols, or in an overlapping task's holder, symbols or files, prints as a space in the `witan task run` prompt.
