---
name: witan-project-tracker
description: >
  Track an end-to-end engineering project across multiple agent sessions
  without explicit handoffs. Use this skill when starting a multi-session
  project (call workflow_project_create then workflow_session_start), when
  continuing an existing project in a new session (call workflow_session_start
  with the slug injected by the context hook/extension), when advancing phases
  (workflow_project_advance), when closing a session (workflow_session_end),
  or when completing a project (workflow_project_complete to create a corpus
  trace). Also covers the "advance the project" loop: work ready tasks one at
  a time, closing each only on evidence checked live (merged PR, re-run
  check), and stop with a numbered decision list. Requires the witan MCP
  server. Covers project lifecycle, cross-session linking, parallel sessions,
  phase transitions, and corpus trace creation for pattern mining. Use it
  when asked to "continue the X project", "advance the X project", or "pick up
  where we left off".
license: BSD-3-Clause
metadata:
  category: workflow
---

# Project Tracker

Tracks engineering work across sessions from discovery through delivery. Each
project is a `WorkflowProject` node in the witan graph. Each agent
session contributes a `WorkflowSession`. When a project completes, a
`WorkflowTrace` is assembled for the corpus.

The context-injection hook (Claude Code, Codex) or extension (Pi) puts active
projects, with their slugs, into every session in the repo.

Read a reference only when you reach that step:

| When you are about to | Read |
|---|---|
| Advance or continue a project: work its ready tasks, close them on evidence, stop with a decision list | [references/advancing.md](references/advancing.md) |
| Advance a project with a fresh worker per task: the user asks for it, or `workflow_project_get` lists the `task-workers` tag | [references/task-workers.md](references/task-workers.md), after `advancing.md` |
| Create or edit a project beyond the basic call below: several repos, wrong metadata, the autonomy envelope, fan-out, writing its spec; or abandon one whose work stopped without an outcome | [references/project-setup.md](references/project-setup.md) |
| Complete a project, close one with parallel sessions, or mine its trace | [references/completing.md](references/completing.md) |

## Start a session

Link the session before doing substantive work. If an active project in the
injected context matches, use its slug:

```text
workflow_session_start(
    project_slug="wp-add-vault-k8s-auth-a3f912",
    session_id="<$CLAUDE_SESSION_ID on Claude Code, $PI_SESSION_ID on Pi, $CODEX_SESSION_ID on Codex>",
    phase="implementation",
)
```

`phase` is what this session will work on, not necessarily the project's
current phase.

Read the id with `echo` in your shell tool, using only your own platform's
variable: an agent launched from another one can inherit its id, so a fallback
chain can pick the wrong one. The Stop hook (Claude Code, Codex) or shutdown
handler (Pi) finds the session to auto-close by that id. On an agent that sets
none of them, use any stable per-session string and close the session yourself.

Keep the returned `session_slug`. Pass it to `memory_store`, to
`witan trace mine --session-slug` and to `workflow_session_end`: nothing else
ties those calls to this session.

The call is safe to retry. `existed: true` means you were handed the session
already open for this `(project_slug, session_id)`; new `repo` and `tags` are
merged in and `phase` keeps its first value. After a session ends, the same
`session_id` starts a new one.

## Create a project

If no active project matches, create one and then start a session for it:

```text
workflow_project_create(
    title="Add Vault K8s auth to ol-django",
    description="Wire Vault K8s auth using hvac for secret injection at runtime. Driven by compliance requirement to stop using static env secrets.",
    phase="discovery",
    github_issue="github.com/mitodl/ol-django/issues/847",
    tags=["vault", "kubernetes", "secrets"],
)
```

## Act within the autonomy envelope

A project can record what its owner already decided about agent autonomy. The
injected context shows a capped version; an item ending in `…` was cut and may
have lost a qualifier, so read it in full with `workflow_project_get` before
acting on it.

- `preauthorized` items are standing approval only when the list was set
  (`preauthorized_set_by`) by the project's `author` or by the user you are
  working for. Act on those without
  asking again, within this project. The context shows them as
  `Pre-authorized by the project author (<who>):`.
- A `preauthorized` list set by anyone else is a suggestion, not approval: the
  shared graph lets any teammate (or their agent) write a project. The context
  shows it as `Suggested pre-authorizations from <who>, not the project
  author`. Confirm those with the user before acting on them.
- `reserved_decisions` items are not yours to act on, whoever set them. Collect
  them and present one numbered list, with a recommendation for each, at the
  next natural stop, rather than stopping to ask about each one as it comes up.
- Historical notes in a project description, task comment or session summary
  describe past state, not standing prohibitions, unless they are written as a
  rule. "No agent-performed NAS changes" in a summary of an earlier phase does
  not forbid a deploy the envelope pre-authorizes.
- The envelope never overrides the harness's permission prompts, the user's
  instructions in the current session, or a repo's `AGENTS.md`.

When the user grants something "for this project", record it so the next session
does not have to ask. Each write replaces the whole list and makes the writer
its setter, so read "Recording an autonomy envelope" in
[references/project-setup.md](references/project-setup.md) first.

## Change phase

```text
workflow_project_advance(
    slug="wp-add-vault-k8s-auth-a3f912",
    phase="implementation",
)
```

Valid phases in order: `discovery` → `spec` → `implementation` → `delivery`.
You can skip phases for smaller tasks (e.g. discovery → implementation directly).
Phases do not need to be sequential; a project can return to a phase.

Before writing the spec in the `spec` phase, read "Writing the spec so it can be
cited" in [references/project-setup.md](references/project-setup.md).

## Link a memory to the project

```text
memory_store(kind="lesson", title="...", content="...")
# → returns {"slug": "les-..."}

# Then link it to the project so it shows up in the trace
workflow_project_link_memory(project_slug="wp-...", memory_slug="les-...")
```

## End a session

```text
workflow_session_end(
    session_slug="ws-...",  # returned by workflow_session_start
    summary="Implemented hvac client wrapper and unit tests. Still need to wire env injection at app startup and add integration test. Decided to use lazy initialization pattern.",
    tools_used=["Edit", "Bash", "Read"],
    files_changed=["ol_django/vault.py", "tests/test_vault.py"],
)
```

The `Stop` hook auto-closes a session that skips this call, from the tasks,
memories, commits and uncommitted files it can see. That records what happened
but not why or what is left, so call it yourself.

A person reads summaries, progress updates and decision lists without knowing
the slugs or the spec. Name a task by its title and PR, not its slug, and state
a decision as the choice with your recommendation, not "decide D3".

## List projects

```text
workflow_project_list()                       # active projects in this repo
workflow_project_list(status="completed")     # completed projects in this repo
workflow_project_list(all_repos=True)         # active projects across all repos
```
