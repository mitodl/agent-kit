# Advancing a project with one worker per task

In [the sequential loop](advancing.md) one session carries every earlier task's
file reads and test output into the next one. In this mode the main session only
coordinates, and each task is worked in a fresh context. It is still one task at
a time. Parallel work is what the project's fan-out policy is for.

Use it when the user asks for a worker or session per task, or the project
carries the `task-workers` tag. Otherwise run the sequential loop as written.

The loop's steps, close condition and stop rules in `advancing.md` still apply.
This file only says who does each step.

## With a subagent facility

1. **Coordinator: reconcile and claim** (steps 1 to 3). Don't read the code. If
   a task turns out to be unfinished, hand it to a worker like a new one.
2. **Coordinator: start one fresh worker** that does not inherit this
   conversation, with the brief below. Give one worker several tasks only when
   they are small and touch the same files, since each worker has to read the
   repo again. Claim each of them when the worker reaches it, not up front.
3. **Worker: implement and prove it** (steps 4 and 5), then report. No PR yet.
4. **Coordinator: get the independent review** (step 6) from another fresh
   subagent, given the worktree, the diff range and the done-when. Send its
   findings to the same worker if your harness can continue one, otherwise to a
   new worker with the worktree path. The worker fixes them and re-runs the
   check.
5. **Worker: open the PR** (step 7) and report its URL.
6. **Coordinator: merge or hold, then close** (steps 7 and 8). Check the PR and
   the evidence live yourself. A worker's report is a claim, not evidence.

If a worker stops without a report, read the task's checkpoints and check them
against live state before starting another.

### The worker's brief

The worker sees nothing you don't send. Include:

- the task slug, with instructions to `task_get` it, read its comments, and
  load the `witan-task` skill;
- the `session_id` the task is claimed under, so its `task_claim` renews your
  lease instead of being refused, and the `session_slug` for `memory_store`;
- the worktree or branch to use, or an instruction to create one;
- the pre-authorized items that count as approval, and every reserved decision;
- what earlier tasks established that this one needs, in a few lines;
- its limits: leave checkpoints, do not merge, do not close or release the task,
  do not start another one, and stop with the question when it needs a decision;
- the report format: branch and commits, PR URL if any, the check command and
  its result, anything left undone, and questions. At most 20 lines, with no
  logs or diffs.

## Without a subagent facility

Work one task through the sequential loop, then end the session with
`workflow_session_end`, saying what closed and which task is next. Tell the user
to start a new session for it, with `witan task run <slug>` or by asking to
continue the project. Don't start the next task in this one.
