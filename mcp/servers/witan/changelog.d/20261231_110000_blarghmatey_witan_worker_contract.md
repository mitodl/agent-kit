### Added

- `witan.worker_contract`: the prompt a fan-out worker starts with, and how a runner settles the task once the worker's harness stops. A worker that exits without recording an outcome is a crash: the task gets a comment naming the host, worktree and exit, and goes back to ready work. Nothing calls it until `witan runner` ships.
