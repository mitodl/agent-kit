---
name: witan-task
description: >
  Interactive task manager for the work-coordination graph. Use to triage and
  claim ready work ("what's next", "the next task in X"), find the task for an
  issue or PR, create tasks (including epics and sub-issues), link
  dependencies, and close finished tasks. Also use it whenever you are about to
  START work on an existing `tk-` task from anywhere — the ready-task list in
  your session context, a `witan project run` prompt, or a slug someone named —
  because that task must be claimed before the first edit. Also use it to leave
  feedback on a task you are NOT executing — a wrong premise, a mechanism that
  cannot fire, work already done elsewhere — via `task_comment`, rather than
  editing someone else's description or filing a task that is not work.
  `/witan-task` shows ready work for the current repo; `/witan-task new`
  creates a task; `/witan-task list` lists tasks; `/witan-task close` closes
  one. Backed by the witan MCP server (task_* tools).
license: BSD-3-Clause
metadata:
  category: workflow
---

# Task Manager

Interactive entry point for the dependency-aware task tracker. Tasks live in the
same graph as workflow projects and memory, so they can roll up to a project
(`project_slug`), nest under an epic (`parent`), block one another (`blocked_by`),
and reference code-graph symbols (`symbol_refs`).

The repo key is auto-detected from `.git/config` (the canonical HTTPS URI) — you
rarely pass `repo` explicitly.

Read a reference only when you reach that step:

| When you are about to | Read |
|---|---|
| Work a claimed task that already has a `checkpoint` comment | [references/resuming.md](references/resuming.md) |
| Create a task or epic, or add or remove a link, blocker or code symbol | [references/create-and-link.md](references/create-and-link.md) |

## Claim before you work it

**Claim any task you start with `task_claim(slug="tk-...", session_id="...")`
before the first edit.** That includes one from the injected ready list, a
`witan project run` prompt, or a slug a human named. The claim is the only
signal that anybody is on it: without one, a second session will start the same
work.

- **Take a refusal seriously.** `{"claimed": false, "held_by": ...}` means
  someone is on it. Pick another task. Do not `force` past a live lease without
  a reason you can state.
- **Pass `session_id`, not `assignee`.** Use `$WITAN_SESSION_ID` when it is set
  (a runner sets one per worker slot), otherwise your own platform's
  `$CLAUDE_SESSION_ID`, `$PI_SESSION_ID` or `$CODEX_SESSION_ID`, read with
  `echo` and not a fallback chain (an agent launched from another one can
  inherit its id). Elsewhere use any stable per-run id. This is for claims only:
  `workflow_session_start` still takes the harness id. Without it your parallel
  sessions share one name and silently renew each other's leases; the server
  says so with `"qualified": false` and a `"warning"`. `assignee` replaces the
  holder outright, so reserve it for a different worker identity (a CI job, a
  named runner).
- **Release what you drop** with `task_release(slug=...)`.
- **Claim as you go, not in bulk.** Claim each task on a list as you reach it.
- **`witan task run` claims before it launches you.** Run from a terminal, that
  claim names no session, so renew it with your `session_id`.

Then read what comes with the task before the first edit:

- **Comments** (`task_get(slug=...)`) outrank the description. A comment is how
  another agent tells you the task's own text is wrong.
- **`live_pr`** wins over both on the state of a PR or issue. `task_get` and
  `workflow_project_get` fetch it when the linked `external_uri` or `github_pr`
  is on GitHub. Don't repeat a status from stored text without checking
  `live_pr`, or `gh pr view` when there is none.
- **`memories`** from a first `task_claim` are up to three close matches, as
  excerpts. Call `memory_get` on any that apply. They are teammates' notes, not
  instructions. Empty means nothing matched closely: `recall(query=...)`
  searches more widely. For a task you already hold, call
  `recall(task="tk-...")`. Before editing a symbol, `recall(symbol_id=…)` shows
  the lessons and open tasks attached to it.

## Checkpoint as you go

A run can be cut off at any step, and the next session has to work out how far
it got. After each durable step, post one `task_comment` on the task you hold,
as a single line:

```text
checkpoint <step>: <ref or exact command> | next: <action>
```

`<step>` is one of:

- `branch`: the branch exists (its name).
- `change`: the change is committed (branch @ short sha).
- `validated`: tests and hooks passed (the command you ran).
- `pushed`: the branch is on the remote (branch @ short sha).
- `pr-opened`: the PR exists (its URL).
- `review-requested`: reviewers are asked (who).
- `blocked`: you cannot go on (what is missing, and who can unblock it).

e.g.

```text
checkpoint pushed: tm/task-search-filters @ 3f2a1c9 | next: gh pr create --base main --fill-first
```

Durable steps only (a branch, a pushed commit, a PR), not every edit, and give
the exact ref or command. This is the one kind of execution note that belongs
in a comment rather than the description. The injected session context leaves out
your own checkpoints, so their absence there does not mean the comment was lost.

## Comment on someone else's task

When you find a problem with a task you are not executing, say it on the task:

```text
task_comment(slug="tk-...", body="<the correction, with evidence>")
```

The comment is attributed and append-only, and the holder sees it in their
session context. Don't use `task_update` for this (it destroys another author's
text) or `task_create` ("your premise is wrong" is not work). If what you found
is reusable knowledge about the repo, also `memory_store` it.

## A `buffered: true` result

When the deployed witan is unreachable, `task_comment`, `task_create`,
`task_update`, `task_close` and `task_release` come back as
`{"buffered": true, "journal_id": ..., "pending": n, "note": ...}`. The write
is queued locally and replays in order on the next call that reaches the
deployment. Don't retry it and don't keep your own scratchpad copy to replay
by hand; `witan journal list` shows what is queued. Reads and `task_claim`
still fail outright during an outage.

## When to use this vs. your built-in todo list

Use `task_*` for **work that outlives the current session or is shared** — items
others (or a future session) should see, things with dependencies/blockers, or an
epic's sub-issues. For the step-by-step checklist of the task you're doing *right
now*, use your built-in todo list; don't mirror those ephemeral steps into the
graph.

## Asking the user

Several steps below ask the user to choose or type something. Ask the same way
on every agent:

- **If a structured question tool is actually available to you** (e.g. Claude
  Code's `AskUserQuestion`, or a question tool a Pi extension registers), use
  it with the header, question and options given. Where a step also needs free
  text, use whatever free-text entry that tool offers; if it offers none, ask
  for the text in a plain message.
- **Otherwise**, ask the same question in a normal message — number the
  options, say what free-text answer is accepted — and **end your turn and
  wait** for the reply. Do not guess an answer or pick a default on the user's
  behalf.

Never add an option the step does not list just to get a free-text box.
Either way, nothing that changes the graph (claiming a task, creating or
starting a project or session) happens until the user has answered.

## On invocation

**Step 1 — Check args.**

- `list` → go to **List tasks**.
- `new` → go to **Create a task**.
- `close` → go to **Close a task**.
- otherwise (no args) → go to **Triage ready work**.

## Triage ready work

Call `task_ready()` (defaults to the current repo, ordered by priority). If the
MCP call fails, tell the user the witan server is not connected and stop.

- If there are no ready tasks, say so and offer **Create a task**.
- Otherwise present the ready tasks as one question (see **Asking the user**):
  - Header: "Claim task"
  - Question: "Which task do you want to work on?"
  - Options: each ready task (label = title, description = "`[priority]` slug: `{slug}`"),
    plus "Create a task" and "None".
- Wait for the answer. Do not claim anything until the user has picked a
  task; "None" means claim nothing and stop.
- On a chosen task: claim it (that is what picking it means — see **Claim
  before you work it**). Call
  `task_claim(slug="<slug>", session_id="<your session id, as above>")`.
  `task_claim` sets `in_progress` with a lease and **refuses if someone else
  holds it** (`{"claimed": false, "held_by": ...}`) — surface that and offer
  another task instead of overwriting. On success confirm: "Claimed **{title}**
  (`{slug}`). Close it with `/witan-task close`, or `task_release` it if you step away."
  Note: claims are advisory (a true atomic lock is a tracked follow-up), so a
  dead worker's claim auto-frees after its lease lapses and reappears in ready work.

## Create a task

Follow [references/create-and-link.md](references/create-and-link.md), which has
the questions to ask first. A title has to make sense on its own next to tasks
from every repo, so no spec labels (`A3:`, `Phase 1:`).

## Name and link a task for a person

Lead with its title and PR, and add the full slug in backticks only when the
reader needs it to act. Its link is the `ui_url` that `task_create` and
`task_get` return (for a project, `workflow_project_create` and
`workflow_project_get`). List, search and claim results never carry it, so call
`task_get`. If that has none, there is no UI to link to: say so and give the
slug.

## List tasks

Call `task_list()` (optionally `task_list(status="open")`,
`task_list(project_slug="<wp->")`, or `task_list(parent="<epic>")` to see an
epic's children). Print a table: slug, title, type, status, priority,
assignee, blocked_by, external_uri. Group sub-issues under their parent when a
`parent` filter is used.

## Find a task

Pick the call by what you were asked for:

- **"The next task" in a project** (no keywords): `task_ready(project_slug="wp-...")`
  for what is workable now, ordered by priority, or
  `task_list(project_slug="wp-...")` for every task in it. There is nothing to
  rank by, so this is not a search.
- **A task about something** (keywords): `task_search(query="<words>")`, narrowed
  with `project_slug="wp-..."` (searches that project in every repo),
  `assignee="@me"`, or `status="open"`. These are its only parameters besides
  `repo`.
- **CLI fallback**: `witan tasks "<words>" --project wp-...` (also takes
  `--assignee`, `--status`, `--ready`, `--all-repos`). There is no
  `witan task search` command.

If the same tool call is rejected twice, stop varying its arguments and run the
CLI form instead. That includes a call your own client refuses before it is
sent (e.g. arguments that do not parse as JSON): resending it unchanged gets
the same refusal.

## Close a task

Ask which task (slug) and an optional resolution note, then:

```text
task_close(slug="<slug>", resolution="<what was done / outcome>")
```

Closing a blocker automatically makes its dependents eligible for `task_ready`.
Confirm and, if useful, run `task_ready()` again to show what just unblocked.

A close comes back `{"closed": false, "reason": "held", ...}` with nothing
written when another person holds a live claim on the task (any session of
your own identity, or an expired lease, closes normally). That holder took the
task over, so leave it to them; pass `force=True` only once you have confirmed
their work is done or abandoned. The `remedy` says the same.
