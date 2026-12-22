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
   conversation, with the brief below.
3. **Worker: implement and prove it** (steps 4 and 5), then report. No PR yet.
4. **Coordinator: get the independent review** (step 6) from another fresh
   subagent, given the worktree, the diff range and the done-when. Send its
   findings to the same worker if your harness can continue one, otherwise to a
   new worker with the full brief and the existing worktree. The worker fixes
   them and re-runs the check.
5. **Open the PR** (step 7). Tell the worker to push, open it and report the
   URL. If the worker cannot be continued, do this yourself from its worktree.
6. **Coordinator: merge or hold, then close** (steps 7 and 8). Check the PR and
   the evidence live yourself. A worker's report is a claim, not evidence.

If a worker stops without a report, read the task's checkpoints and check them
against live state before starting another.

### Grouping small tasks

Each worker has to read the repo again, so give one worker several ready tasks
when they are small, touch the same files and fit in one PR. Leave out any task
whose last checkpoint is an unresolved `blocked:`, as step 3 of the loop does.
List the slugs in order in the brief. You claim the first. The worker claims
each later one with the same `session_id` when it reaches it, then reads its
comments before any edit. If the claim is refused, or a `blocked:` checkpoint
still applies, it skips the task and reports it. Release a skipped task the
worker did claim, and put what it waits on in the stop list. The group shares one branch, one review and one PR, with a separate
check for each task's done-when. The worker posts each checkpoint, `pr-opened`
above all, on every task in the group it has claimed, so a later session can
find the shared PR from any of them. You close each task on its own evidence.

### The worker's brief

The worker sees nothing you don't send. Include:

- the task slug (or the ordered slugs of a group, with the claim and skip rules
  above), with instructions to `task_get` it, read its comments, and load the
  `witan-task` skill;
- the `session_id` the task is claimed under, so its `task_claim` renews your
  lease instead of being refused, and the `session_slug` for `memory_store`;
- the worktree or branch to use, or an instruction to create one;
- any `overlaps` your claim returned, since the worker's renewal does not repeat
  them;
- every limit or instruction the user gave in this session. These override the
  pre-authorized items;
- the pre-authorized items that count as approval, for this project only, and
  every reserved decision;
- what earlier tasks established that this one needs, in a few lines;
- its limits: leave checkpoints; do not push or open a PR until told to; do not
  merge; do not close or release a task; do not start a task outside the brief;
  stop with the question when it needs a decision;
- the report format: branch and commits, PR URL if any, the check command and
  its result, anything left undone, and questions. At most 20 lines, with no
  logs or diffs.

## Without a subagent facility

Work one task through the sequential loop, then end the session with
`workflow_session_end`, saying what closed and which task is next. Give the user
the numbered stop list from `advancing.md` ("When to stop") for anything already
waiting on them, and put it in the session summary too. Then tell the user
to start a new session, and give them a prompt to paste that names the project,
asks to continue it with a worker per task, and repeats any limits they set that
still apply. Don't offer `witan task run`: its prompt covers one task on its own,
without this loop's review and close rules. Don't start the next task in this
session.
