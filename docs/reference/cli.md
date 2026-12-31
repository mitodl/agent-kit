<!--
  GENERATED FILE — DO NOT EDIT BY HAND.
  Regenerate with `just docs-gen` (or `./bin/gen_docs.py`).
  Source of truth: the cyclopts command tree (`witan.cli.app`)
-->
# witan

```console
witan COMMAND [OPTIONS]
```

witan — agent memory, planning, and collaboration graph.

## Table of Contents

- [`login`](#witan-login)
- [`logout`](#witan-logout)
- [`whoami`](#witan-whoami)
- [`fanout`](#witan-fanout)
    - [`review`](#witan-fanout-review)
- [`graph`](#witan-graph)
- [`inject-context`](#witan-inject-context)
- [`session-checkpoint`](#witan-session-checkpoint)
- [`journal`](#witan-journal)
    - [`list`](#witan-journal-list)
    - [`replay`](#witan-journal-replay)
    - [`drop`](#witan-journal-drop)
- [`lock`](#witan-lock)
    - [`run`](#witan-lock-run)
- [`optimize`](#witan-optimize)
- [`cleanup`](#witan-cleanup)
- [`memory`](#witan-memory)
    - [`import`](#witan-memory-import)
    - [`stale-refs`](#witan-memory-stale-refs)
- [`projects`](#witan-projects)
- [`project`](#witan-project)
    - [`status`](#witan-project-status)
    - [`tasks`](#witan-project-tasks)
    - [`create`](#witan-project-create)
    - [`update`](#witan-project-update)
    - [`advance`](#witan-project-advance)
    - [`complete`](#witan-project-complete)
    - [`block`](#witan-project-block)
    - [`unblock`](#witan-project-unblock)
    - [`run`](#witan-project-run)
- [`scan`](#witan-scan)
    - [`test`](#witan-scan-test)
    - [`rules`](#witan-scan-rules)
- [`session`](#witan-session)
    - [`start`](#witan-session-start)
    - [`end`](#witan-session-end)
    - [`sweep`](#witan-session-sweep)
    - [`list`](#witan-session-list)
- [`setup`](#witan-setup)
- [`target`](#witan-target)
    - [`add`](#witan-target-add)
    - [`set`](#witan-target-set)
    - [`list`](#witan-target-list)
    - [`remove`](#witan-target-remove)
- [`tasks`](#witan-tasks)
- [`task`](#witan-task)
    - [`show`](#witan-task-show)
    - [`create`](#witan-task-create)
    - [`new`](#witan-task-new)
    - [`edit`](#witan-task-edit)
    - [`comment`](#witan-task-comment)
    - [`close`](#witan-task-close)
    - [`claim`](#witan-task-claim)
    - [`release`](#witan-task-release)
    - [`outcome`](#witan-task-outcome)
    - [`update`](#witan-task-update)
    - [`link`](#witan-task-link)
    - [`unlink`](#witan-task-unlink)
    - [`run`](#witan-task-run)
- [`traces`](#witan-traces)
- [`trace`](#witan-trace)
    - [`list`](#witan-trace-list)
    - [`annotate`](#witan-trace-annotate)
    - [`mine`](#witan-trace-mine)
- [`ui`](#witan-ui)
- [`migrate`](#witan-migrate)
    - [`schema`](#witan-migrate-schema)
    - [`storage`](#witan-migrate-storage)
    - [`merge`](#witan-migrate-merge)
    - [`topics`](#witan-migrate-topics)
    - [`repo-keys`](#witan-migrate-repo-keys)
    - [`dedupe-sessions`](#witan-migrate-dedupe-sessions)
    - [`all`](#witan-migrate-all)
    - [`claim-authorship`](#witan-migrate-claim-authorship)
- [`code`](#witan-code)
    - [`index`](#witan-code-index)
    - [`reindex`](#witan-code-reindex)
    - [`doctor`](#witan-code-doctor)
    - [`why`](#witan-code-why)
    - [`deps`](#witan-code-deps)
    - [`symbols`](#witan-code-symbols)
    - [`diff-impact`](#witan-code-diff-impact)
    - [`stitch`](#witan-code-stitch)
    - [`inject-context`](#witan-code-inject-context)
    - [`serve`](#witan-code-serve)
    - [`lsp`](#witan-code-lsp)
    - [`optimize`](#witan-code-optimize)
    - [`cleanup`](#witan-code-cleanup)
    - [`reap-views`](#witan-code-reap-views)
    - [`checkpoint`](#witan-code-checkpoint)
    - [`session-init`](#witan-code-session-init)
    - [`reindex-hook`](#witan-code-reindex-hook)
    - [`setup`](#witan-code-setup)
    - [`branches`](#witan-code-branches)
    - [`repos`](#witan-code-repos)
    - [`login`](#witan-code-login)
    - [`logout`](#witan-code-logout)
    - [`whoami`](#witan-code-whoami)
- [`serve`](#witan-serve)
- [`lsp`](#witan-lsp)
- [`acp`](#witan-acp)
- [`run`](#witan-run)

**Commands**:

* [`acp`](#witan-acp): Run witan's ACP agent on stdio, for an editor's agent panel to start.
* [`cleanup`](#witan-cleanup): Remove old Lance versions to reclaim disk (**destructive**).
* [`code`](#witan-code): witan-code — tree-sitter code graph + cross-repo bridge.
* [`fanout`](#witan-fanout): Review what fan-out workers left for a person.
* [`graph`](#witan-graph): Visualize the workflow project and task dependency graph.
* [`inject-context`](#witan-inject-context): Print workflow context for the UserPromptSubmit hook.
* [`journal`](#witan-journal): Inspect and replay task writes queued while the deployment was unreachable.
* [`lock`](#witan-lock): Host-local named locks for commands that parallel workers contend on.
* [`login`](#witan-login): Authenticate to the deployed witan service via the OIDC device grant.
* [`logout`](#witan-logout): Forget the cached token for the configured deployment.
* [`lsp`](#witan-lsp): Run the witan language server on stdio, for an editor to start.
* [`memory`](#witan-memory): Search memory (BM25), or with no query list memories (filtered by --kind).
* [`migrate`](#witan-migrate): One-shot, idempotent schema and data migrations.
* [`optimize`](#witan-optimize): Compact the graph store's Lance fragments, optionally then cleaning up.
* [`project`](#witan-project): Manage workflow projects.
* [`projects`](#witan-projects): List workflow projects (default: active in the current repo).
* [`run`](#witan-run): Claim a task and launch an agent to execute it.
* [`scan`](#witan-scan): Introspect and dry-run write-path content scanning (ADR 0001).
* [`serve`](#witan-serve): Run the witan MCP server.
* [`session`](#witan-session): Manage workflow sessions.
* [`session-checkpoint`](#witan-session-checkpoint): Auto-close the active WorkflowSession on agent stop (Stop hook).
* [`setup`](#witan-setup): Install witan for one or all supported coding agents.
* [`target`](#witan-target): Register and inspect named [targets.*] blocks (deployed witan endpoints).
* [`task`](#witan-task): Manage tasks.
* [`tasks`](#witan-tasks): List tasks for the current repo (or filtered).
* [`trace`](#witan-trace): Inspect corpus trace records.
* [`traces`](#witan-traces): List corpus workflow traces (default: current repo).
* [`ui`](#witan-ui): Open the witan UI in a browser.
* [`whoami`](#witan-whoami): Show the identity the CLI presents to the deployed witan service.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

## witan login

```console
witan login
```

Authenticate to the deployed witan service via the OIDC device grant.

Prints a verification URL and a user code; approve it in a browser, and the
resulting token is cached (mode 0600) and refreshed automatically for
subsequent ``witan …`` commands.

``--target`` names which ``[targets.<name>]`` block to authenticate
against — needed for one with no ``match_*`` criteria, since that never
selects itself. It is an app-level option now, so either position works::

    witan --target ol login
    witan login --target ol

It is documented on the launcher rather than repeated on each command.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

## witan logout

```console
witan logout
```

Forget the cached token for the configured deployment.

``--target`` selects which one; see the launcher's help.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

## witan whoami

```console
witan whoami
```

Show the identity the CLI presents to the deployed witan service.

``--target`` selects which one; see the launcher's help.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

## witan fanout

Review what fan-out workers left for a person.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

### witan fanout review

```console
witan fanout review [OPTIONS]
```

Walk the fan-out tasks waiting on a person, one at a time.

The queue holds tasks a worker ended with ``needs_human``,
``ready_for_review`` or ``cannot_proceed``, and tasks whose newest fan-out
session crashed. Each item offers the actions that fit it:

- answer: record your reply and requeue the task.
- approve: open the pull request from the task's ``fanout/<slug>`` branch
  with ``gh``, as you, after showing its body and the commit it opens. The
  task stays out of ready work until it is closed.
- reject: record what has to change and requeue the task.
- requeue: requeue it with an optional note.

Requeueing writes a task comment with the worker's question or reason, its
branch and commits, and your reply, then releases the task. Workers can
pick it up once nothing blocks it. Without a terminal, or under
``--output-format json|toml|yaml``, it prints the queue and changes
nothing.

**Parameters**:

* `--project STR`: Only this ``wp-`` project's tasks.
* `--repo STR`: Only this repo's tasks (default: auto-detected).
* `--all-repos, --no-all-repos`: Every repo's tasks. *[default: False]*
* `--list-only, --no-list-only`: Print the queue without asking about each item. *[default: False]*

## witan graph

```console
witan graph [OPTIONS]
```

Visualize the workflow project and task dependency graph.

Prints a Rich summary of projects and tasks, then optionally writes an
interactive HTML graph (vis-network) or a Graphviz DOT file.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--repo STR`: Scope to a specific repo URI (default: current git repo).
* `--all-repos, --no-all-repos`: Include projects and tasks from every repo. *[default: False]*
* `--status STR`: Project status filter: active | completed | abandoned.
    Defaults to ``active``. Pass an empty string to include all. *[default: active]*
* `--all-tasks, --no-all-tasks`: Include closed tasks (default: open + in_progress + blocked only). *[default: False]*
* `--no-belongs-to, --no-no-belongs-to`: Omit dashed task→project edges to reduce clutter. *[default: False]*
* `--html PATH`: Write a self-contained interactive HTML graph to this path.
* `--dot PATH`: Write a Graphviz DOT file to this path.
* `--open-browser, --no-open-browser`: Open the generated HTML in the default browser (requires --html). *[default: False]*

## witan inject-context

```console
witan inject-context [OPTIONS]
```

Print workflow context for the UserPromptSubmit hook.

Emits active WorkflowProjects and ready Tasks for the current git repo to
stdout. Designed to be called by ``~/.claude/hooks/workflow-context-inject.sh``
— always exits 0 and never blocks even when the graph is missing or the repo
is not in git.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--debug, --no-debug`: Print detection/read diagnostics (repo, branch, graph reads, counts,
    and the reason for any swallowed failure) to stderr. stdout still carries
    only the injected block, so ``witan inject-context --debug`` is safe to
    run by hand to see why the block is blank. *[default: False]*

## witan session-checkpoint

```console
witan session-checkpoint
```

Auto-close the active WorkflowSession on agent stop (Stop hook).

Reads the session handle ``workflow_session_start`` returned (persisted
locally, see ``witan.session_state``) and passes its ``session_slug`` back to
``workflow_session_end``. No-op when there is no handle — the session was
already closed explicitly. Always exits 0 and never blocks. Also
opportunistically triggers a throttled background store compaction.

The end call goes through ``_srv()``, so it reaches whichever server actually
holds the session: the in-process module locally, or the deployment over MCP.
Writing straight to a local store here is what used to leave deployed
sessions open forever.

Under Codex, whose hooks get no session variable, the session id comes
from the hook's stdin payload instead.

The summary is derived from what the session left behind (see
``witan.session_summary``), because the next session's handoff shows it
and agents rarely write one. A session already ended, by an explicit
``workflow_session_end`` or an earlier Stop, is not closed again: its
summary stands and only the stale handle is dropped.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

## witan journal

Inspect and replay task writes queued while the deployment was unreachable.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

### witan journal list

```console
witan journal list
```

List queued writes for the selected deployment, oldest first.

### witan journal replay

```console
witan journal replay
```

Replay queued writes now, instead of waiting for the next call.

### witan journal drop

```console
witan journal drop ENTRY-ID
```

Remove one queued write without sending it.

**Parameters**:

* `ENTRY-ID, --entry-id`: The entry's id, from ``witan journal list``. **[required]**

## witan lock

Host-local named locks for commands that parallel workers contend on.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

### witan lock run

```console
witan lock run [OPTIONS] NAME [ARGS...]
```

Run a command while holding the host-local lock ``name``.

Commands holding the same name on this machine run one at a time; other
hosts are unaffected. Exits with the command's exit code (128 + N if a
signal killed it). SIGINT, SIGTERM and SIGHUP are forwarded to the command,
and the lock is held until it exits. Put witan's own options before ``--``,
e.g. ``witan lock run tests:<repo> --timeout 600 -- just test``.

While witan is in the terminal's foreground process group, a SIGINT is
taken as a Ctrl-C the command already got and is not forwarded, so a
runner should stop it with SIGTERM.

The command inherits the lock on POSIX only, so there killing just witan
leaves the lock held until the command exits. On Windows it does not, and
killing just witan frees the lock while the command may still be running.

**Arguments**:

* `COMMAND`: The command and its arguments, after ``--``.

**Parameters**:

* `NAME, --name`: What the lock guards, e.g. ``tests:<repo-url>``. Any string. **[required]**
* `--timeout FLOAT`: Seconds to wait for the lock before giving up with exit code 75
    without running the command. Waits indefinitely when omitted.

## witan optimize

```console
witan optimize [OPTIONS]
```

Compact the graph store's Lance fragments, optionally then cleaning up.

Collapses the many tiny fragments that accrue from every write so opening
the store stays cheap. Safe to run repeatedly; takes the store write lock.

Non-destructive on its own. ``--cleanup-older-than`` adds a destructive
``cleanup`` with no ``--yes`` prompt, because the Stop hook is what passes
it. The cleanup only runs if the optimize succeeded, and the hook has
already stamped both throttles, so a failing optimize also defers the
cleanup to the next cleanup window.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--store STR`: Store URI to optimize (default: the configured graph store).
* `--cleanup-older-than STR`: Then run ``cleanup`` removing versions older than this
    Go-style duration (e.g. 30d). Destructive; the Stop hook passes it on a
    slower cadence than optimize itself.

## witan cleanup

```console
witan cleanup [OPTIONS]
```

Remove old Lance versions to reclaim disk (**destructive**).

``optimize`` compacts fragments but leaves old versions behind; this GCs
the ones no retained graph commit pins. A commit is retained when either
bound keeps it. From omnigraph 0.11 it is also the only thing that
reclaims the storage of deleted branches. Irreversible, so it requires
``--yes``.

With neither bound given it keeps the last 2 days, the same policy the
Stop hook and the deployed maintenance job use.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--store STR`: Store URI to clean (default: the configured graph store).
* `--keep INT`: Keep the newest N graph commits of every live branch, whatever
    their age. (omnigraph 0.11 counted versions per table instead.)
* `--older-than STR`: Keep every graph commit newer than this Go-style duration (e.g. 7d).
* `--yes, --no-yes`: Confirm the destructive operation (required to actually run). *[default: False]*

## witan memory

```console
witan memory COMMAND [OPTIONS] [ARGS]
```

Search memory (BM25), or with no query list memories (filtered by --kind).

**Commands**:

* [`import`](#witan-memory-import): Import the memory coding agents keep on disk into the shared graph.
* [`stale-refs`](#witan-memory-stale-refs): List memories whose symbol_refs no longer resolve in the code graph.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `QUERY, --query`:
* `--kind CHOICE`: *[choices: pattern, project_fact, lesson, agent_context]*
* `--repo STR`:
* `--all-repos, --no-all-repos`: *[default: False]*
* `--limit INT`: *[default: 20]*

### witan memory import

```console
witan memory import [OPTIONS]
```

Import the memory coding agents keep on disk into the shared graph.

Reads the memory store of every agent detected on this machine (Claude
Code's auto memory, Codex's memories, Copilot's repository memory; the
agent-kit platform registry says where each lives) and reports, for each
memory, the kind it maps to, the repo its project resolves to, and whether
the graph already holds it. An agent with no memory store, or an empty
one, is named in the output. Nothing is written unless --confirm is passed
with --select or --all. Each write goes through memory_store, so the
secret and PII scan applies, and a blocked write is reported rather than
stored.

Memories map to kinds by what they are about: project facts and
references to project_fact, feedback and lessons to lesson, and user
memories to agent_context. A user memory is about a person, so --all and
glob patterns skip it; name it exactly in --select to include it.

**Parameters**:

* `--harness STR..., --empty-harness`: Only read these agents' memory, by agent-kit platform name (e.g.
    claude, codex, copilot). Repeatable or comma-separated. Defaults to
    every agent detected on this machine.
* `--repo STR`: Only consider memories whose project resolves to this repo, given as a
    URI or as org/name.
* `--map STR..., --empty-map`: Give a project the repo it belongs to, as
    --map=<project-dir>=<repo-uri>, in place of resolving it from disk:
    for a checkout that was deleted or moved, or a project that resolves
    to the wrong repo. <project-dir> is the project as the unresolved
    report names it (a Claude Code project directory under
    ~/.claude/projects such as -home-me-code-app, a Codex session's cwd, a
    Copilot workspace folder), or the absolute path it stood for, which
    also matches the Claude Code directory that path encodes to. Write it
    with "=" after --map, because a Claude Code directory starts with "-"
    and would otherwise read as an option. <repo-uri> is the repo's remote
    (https or SSH), not org/name. Applies to every agent whose project it
    names. Repeatable; a --map that names no project is refused.
* `--select STR..., --empty-select`: Memories to store, by the id shown in the dry run, by the memory's own
    name in its store (a file stem), or by a glob over either. Repeatable
    or comma-separated.
* `--all, --no-all`: Select every memory that is not already in the graph, except user ones. *[default: False]*
* `--confirm, --no-confirm`: Write the selected memories. Without it the command only reports. *[default: False]*

### witan memory stale-refs

```console
witan memory stale-refs [OPTIONS]
```

List memories whose symbol_refs no longer resolve in the code graph.

A review list, never an edit. ``missing`` means the repo is indexed and the
symbol is not, which may be a rename: the detail column lists indexed
symbols with the same name. ``unknown`` means the ref could not be checked
(the repo is not indexed, or witan-code is unreachable).

**Parameters**:

* `--repo STR`:
* `--all-repos, --no-all-repos`: *[default: False]*

## witan projects

```console
witan projects [OPTIONS] [ARGS]
```

List workflow projects (default: active in the current repo).

**Arguments**:

* `QUERY`: Free-text search over title and description, ranked by relevance.
    The server caps a search at 20 hits.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--repo STR`: Scope to a specific repo URI (default: the current git repo).
* `--status CHOICE`: Filter by active | completed | abandoned, or all for every status. *[choices: active, completed, abandoned, all]* *[default: active]*
* `--all-repos, --no-all-repos`: Span every repo in the graph. *[default: False]*
* `--fanout, --no-fanout`: Only active projects with fan-out enabled, the ones runners claim from. *[default: False]*
* `--limit INT`: Max rows. *[default: 50]*

## witan project

```console
witan project COMMAND SLUG
```

Manage workflow projects.

**Commands**:

* [`advance`](#witan-project-advance): Advance a project to a new phase.
* [`block`](#witan-project-block): Declare that ``slug`` must complete before ``blocks`` can begin.
* [`complete`](#witan-project-complete): Complete a project and seal its immutable corpus trace.
* [`create`](#witan-project-create): Create a new workflow project.
* [`run`](#witan-project-run): Launch an agent session focused on a workflow project.
* [`status`](#witan-project-status): Resume view — phase, ready tasks, last session, blockers ("what next").
* [`tasks`](#witan-project-tasks): List a project's tasks, optionally with their dependency structure.
* [`unblock`](#witan-project-unblock): Remove a project dependency declared with ``project block``.
* [`update`](#witan-project-update): Correct a project's metadata after creation.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `SLUG, --slug`: **[required]**

### witan project status

```console
witan project status [OPTIONS] SLUG
```

Resume view — phase, ready tasks, last session, blockers ("what next").

The single-call resume view for a project. Under ``--output-format
json|toml|yaml`` it prints the raw ``workflow_project_status`` payload.

**Parameters**:

* `SLUG, --slug`: Project ``wp-`` slug. **[required]**
* `--json, --no-json`: Shorthand for ``witan --output-format json``. A structured
    ``--output-format`` wins over it, so ``--output-format yaml … --json``
    is YAML. ``txt`` does not, because an explicit ``--output-format txt``
    and an ambient ``WITAN_OUTPUT_FORMAT=txt`` look the same here, and
    the per-command flag should win over the ambient one. *[default: False]*

### witan project tasks

```console
witan project tasks [OPTIONS] SLUG
```

List a project's tasks, optionally with their dependency structure.

``project <slug>`` already shows a flat task list; this focuses on the tasks
and, with ``--detail``, expands each task's blockers (what it waits on) and
dependents (what waits on it), resolving statuses from the project's own task
set so the dependency chain is visible without hopping between commands.

Under ``--output-format json|toml|yaml`` it prints ``task_list``'s rows
as the tool returned them, and ``--detail`` adds each row's
``dependents``: the slugs of the tasks in this list that it blocks.

**Parameters**:

* `SLUG, --slug`: Project ``wp-`` slug. **[required]**
* `--status STR`: Filter to open | in_progress | blocked | closed.
* `--detail, --no-detail`: Expand each task's blockers and dependents. *[default: False]*

### witan project create

```console
witan project create [OPTIONS] TITLE
```

Create a new workflow project.

**Parameters**:

* `TITLE, --title`: What the project delivers, readable on its own. No plan label as the
    name (``Cohort 4``, ``Phase 2``). **[required]**
* `--description STR`: Full objective description — what will be built and why. *[default: ""]*
* `--phase CHOICE`: Starting phase: discovery | spec | implementation | delivery. *[choices: discovery, spec, implementation, delivery]* *[default: discovery]*
* `--repo STR`: Repo URI to associate (default: auto-detected from git remote).
* `--github-issue STR`: URL of the tracking GitHub issue.
* `--tags STR..., --empty-tags`: Optional tags for grouping and search.
* `--allow STR..., --empty-allow`: An action agents may take on this project without asking. Repeat the
    flag for each item; items are not comma-split.
* `--reserve STR..., --empty-reserve`: A decision kept for a human. Repeatable, like ``--allow``.
* `--fanout, --no-fanout`: Let ``witan runner`` processes claim this project's ready tasks.
* `--fanout-concurrency INT`: Most runner-claimed tasks in flight at once, across all runners
    (default 1).
* `--fanout-harness CHOICE..., --empty-fanout-harness`: A harness runners may start for this project. Repeatable; unset
    allows any. *[choices: claude, pi, codex, copilot, opencode]*
* `--fanout-label STR..., --empty-fanout-label`: A label a runner must advertise to claim from this project, e.g.
    ``docker``. Repeatable.

### witan project update

```console
witan project update [OPTIONS] SLUG
```

Correct a project's metadata after creation.

Only what you pass is touched, so this can never blank a field by accident.

The common case is repos: a project's real blast radius is rarely known
during discovery, and until the set is right, the project doesn't surface
in the injected context of the repos where the work actually lands.

Two things this deliberately can't do, matching the MCP tool. It can't set
the phase — ``project advance`` stays the only route, so a transition is
always seen by its ordering check (it allows going backwards, which is how
a phase set in error gets corrected). And it can't complete a project:
``--status`` takes ``active`` or ``abandoned``, but ``completed`` belongs to
``project complete``, which seals a corpus trace. Nothing should mint a
trace without a narrative.

**Parameters**:

* `SLUG, --slug`: Project ``wp-`` slug. **[required]**
* `--title STR`: Replacement name, readable on its own (see ``project create``).
* `--description STR`: Replacement description.
* `--repos STR..., --empty-repos`: Replace the repo set wholesale.
* `--add-repo STR..., --empty-add-repo`: Repo URIs to add (repeatable, or comma-separated).
* `--remove-repo STR..., --empty-remove-repo`: Repo URIs to drop (repeatable, or comma-separated). Applied
    after additions.
* `--tags STR..., --empty-tags`: Replacement tags.
* `--github-issue STR`: Replacement tracking issue URL.
* `--status STR`: ``active`` or ``abandoned``.
* `--allow STR..., --empty-allow`: Replace the actions agents may take without asking. Repeat the flag
    for each item; ``--empty-allow`` clears the list.
* `--reserve STR..., --empty-reserve`: Replace the decisions kept for a human. Repeatable;
    ``--empty-reserve`` clears the list.
* `--fanout, --no-fanout`: ``--fanout`` lets runners claim this project's ready tasks;
    ``--no-fanout`` stops them.
* `--fanout-concurrency INT`: Most runner-claimed tasks in flight at once, across all runners.
* `--fanout-harness CHOICE..., --empty-fanout-harness`: Replace the harnesses runners may start. Repeatable;
    ``--empty-fanout-harness`` clears the list, which allows any. *[choices: claude, pi, codex, copilot, opencode]*
* `--fanout-label STR..., --empty-fanout-label`: Replace the labels a runner must advertise. Repeatable;
    ``--empty-fanout-label`` clears the list.

### witan project advance

```console
witan project advance --phase CHOICE [OPTIONS] SLUG
```

Advance a project to a new phase.

A backward or skip transition is not blocked from the CLI (elicitation is
only available in an MCP session), but the resulting ``advisory`` note is
surfaced so an unusual transition is still visible.

**Parameters**:

* `SLUG, --slug`: Project ``wp-`` slug. **[required]**
* `--phase CHOICE`: New phase: discovery | spec | implementation | delivery. **[required]** *[choices: discovery, spec, implementation, delivery]*
* `--github-pr STR`: URL of the PR, if one has been opened (recorded on delivery).

### witan project complete

```console
witan project complete --outcome STR [OPTIONS] SLUG
```

Complete a project and seal its immutable corpus trace.

**Parameters**:

* `SLUG, --slug`: Project ``wp-`` slug. **[required]**
* `--outcome STR`: Narrative of what was delivered — the primary content of the trace. **[required]**
* `--github-pr STR`: URL of the merged PR, if applicable.

### witan project block

```console
witan project block SLUG BLOCKS
```

Declare that ``slug`` must complete before ``blocks`` can begin.

**Parameters**:

* `SLUG, --slug`: The blocking project's ``wp-`` slug (must finish first). **[required]**
* `BLOCKS, --blocks`: The blocked project's ``wp-`` slug. **[required]**

### witan project unblock

```console
witan project unblock SLUG BLOCKS
```

Remove a project dependency declared with ``project block``.

**Parameters**:

* `SLUG, --slug`: The blocking project's ``wp-`` slug to remove. **[required]**
* `BLOCKS, --blocks`: The project to unblock. **[required]**

### witan project run

```console
witan project run [OPTIONS] [ARGS]
```

Launch an agent session focused on a workflow project.

Without a slug, shows an interactive picker of active projects. Multiple
selections offer a choice between a consolidated single-session prompt or
running each project sequentially in separate agent invocations.

**Parameters**:

* `SLUG, --slug`: Project slug to run directly (skips the picker).
* `--agent STR`: Agent CLI to launch (claude, pi, copilot, opencode, kilo).
* `--model STR`: Model flag passed to the agent.
* `--dry-run, --no-dry-run`: Print the prompt(s) without launching. *[default: False]*
* `--emit-spec, --no-emit-spec`: Print the launch spec as JSON instead of launching, for an editor or
    other launcher to run. Needs a slug. Claims nothing: the prompt has
    the agent claim each task it starts. Exits non-zero, after printing
    the refusal spec, when there is nothing to launch. *[default: False]*
* `--repo STR`: Scope the picker to a specific repo URI.
* `--all-repos, --no-all-repos`: Span all repos in the picker. *[default: False]*

## witan scan

Introspect and dry-run write-path content scanning (ADR 0001).

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

### witan scan test

```console
witan scan test [OPTIONS] TEXT
```

Dry-run active detectors against TEXT and print findings. Nothing is written.

Runs the exact same :class:`~witan.scan.ScannerRegistry` the write path
uses, so a clean run here means the write path will accept ``text``
unchanged. Findings are reported with their secret-free preview only —
the matched text is never printed.

**Parameters**:

* `TEXT, --text`: The string to scan. **[required]**
* `--field STR`: Field name to report context for (some detectors are field-aware,
    e.g. skipping ``author``). *[default: content]*
* `--node-type STR`: Node type to report context for (some detectors are node-aware). *[default: Memory]*

### witan scan rules

```console
witan scan rules
```

List active detectors: category, source, and enforcement mode.

## witan session

Manage workflow sessions.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

### witan session start

```console
witan session start --phase CHOICE [OPTIONS] PROJECT-SLUG
```

Link a session to a workflow project.

**Parameters**:

* `PROJECT-SLUG, --project-slug`: The ``wp-`` slug of the project this session belongs to. **[required]**
* `--phase CHOICE`: The phase this session is working in. **[required]** *[choices: discovery, spec, implementation, delivery]*
* `--session-id STR`: Unique id for the session.
    Defaults to ``$CLAUDE_SESSION_ID``, else ``$PI_SESSION_ID``, else
    ``$CODEX_SESSION_ID``, else ``$WITAN_SESSION_ID``, else a generated uuid. The Stop hook keys its state file on this.
* `--repo STR`: Repo URI to scope the session to (default: auto-detected).
* `--tags STR..., --empty-tags`: Optional tags.

### witan session end

```console
witan session end --summary STR [OPTIONS] SESSION-SLUG
```

Close a session with a handoff summary.

**Parameters**:

* `SESSION-SLUG, --session-slug`: The ``ws-`` slug returned by ``session start``. **[required]**
* `--summary STR`: What was accomplished and what remains — the resume artifact. **[required]**
* `--tools-used STR..., --empty-tools-used`: Optional list of tool names used.
* `--files-changed STR..., --empty-files-changed`: Optional list of file paths modified.

### witan session sweep

```console
witan session sweep [OPTIONS]
```

Close sessions that leaked open.

A session with no ``ended_at`` is not cosmetic: ``project complete`` folds
every linked session into the corpus trace, so a leaked one inflates
``session_count``, contributes its phase having recorded nothing, carries no
handoff summary, and cannot extend ``duration`` (computed from
``max(ended_at)``). It also drives the context hook's "N sessions in
<phase>" staleness nag on a project whose phase is progressing fine.

Dry-run by default — prints what it would close. Pass ``--yes`` to do it.
Closing an already-closed session just re-stamps ``ended_at``, so re-running
is harmless.

Against a deployment the per-actor client scopes the listing to the calling
user, so a sweep cannot reach a teammate's sessions.

**Parameters**:

* `--older-than STR`: Minimum age of a session to sweep (``30m``, ``6h``, ``2d``).
    Guards against closing a session that is legitimately running right now. *[default: 6h]*
* `--project STR`: Restrict to one project's sessions (``wp-`` slug).
* `--yes, --no-yes`: Actually close them. Without this, nothing is written. *[default: False]*

### witan session list

```console
witan session list [OPTIONS] [ARGS]
```

List a project's or a task's sessions, newest last.

Under ``--output-format json|toml|yaml`` it prints
``workflow_session_list``'s rows as the tool returned them.

**Parameters**:

* `PROJECT-SLUG, --project-slug`: The ``wp-`` slug whose sessions to list.
* `--task STR`: A ``tk-`` slug: list the sessions a runner started to work it, with
    each one's runner, harness and state.

## witan setup

```console
witan setup [OPTIONS]
```

Install witan for one or all supported coding agents.

Installs the omnigraph binary to ``~/.local/bin/``, writes a starter
``config.toml`` if one doesn't exist yet, copies bundled skills and
hooks/extensions to the agent's config directories, and merges the witan
MCP server entry into the agent's config file. When witan-code is also
installed (importable in this environment — e.g. via ``--with`` in the
MCP server's uvx invocation), its skill and hooks (registered as
``witan code …``, not a separate ``witan-code`` binary) are folded into
the same install pass — no separate MCP entry, since ``witan serve``
already mounts witan-code's tools in-process. A single ``witan setup``
then covers both packages; otherwise install witan-code separately with
``witan-code setup`` (or the mounted ``witan code setup``).

Pi reads the witan entry written to ``~/.pi/agent/mcp.json`` with its
built-in MCP support (Pi 0.99 or later), or with the pi-mcp-adapter Pi
package when that is installed. The install report warns when Pi's
settings show neither one would load it (the built-in turned off with
``-builtin:mcp``, or a Pi older than 0.99, and no adapter declared).

Re-run after every upgrade to refresh installed files.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--agent CHOICE`: Target agent — claude | pi | copilot | opencode | codex | all. (Kilo Code is
    pending a config-path verification fix — tracked separately.) *[choices: claude, pi, copilot, opencode, codex, all]* *[default: claude]*
* `--author STR`: Name written to graph nodes (default: git config user.name or $USER).
* `--dry-run, --no-dry-run`: Print what would happen without writing anything. *[default: False]*
* `--force, --no-force`: Replace a symlink or non-directory occupying a destination path. *[default: False]*

## witan target

Register and inspect named [targets.*] blocks (deployed witan endpoints).

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

### witan target add

```console
witan target add [OPTIONS] NAME
```

Register a named target — a deployed witan endpoint, or a local store.

Writes a ``[targets.<name>]`` block to the config file in effect
(``WITAN_CONFIG``, else ``~/.config/witan/config.toml``), creating a
starter config first if none exists. Comments in an existing file are
preserved: the block is appended, not re-serialised.

Joining a deployment is then::

    witan target add hosted \
        --remote-url https://witan.example.org/mcp \
        --oidc-issuer https://sso.example.org/realms/ol-platform-engineering \
        --match-orgs my-org
    witan login --target hosted
    witan whoami --target hosted

That registers code graphs on the deployment too: ``--remote-url`` implies
``code_transport = "mcp"``, so branches you index are visible to the rest of
the team rather than staying on this machine. Pass
``--code-transport direct`` (with ``--code-server``) for an in-cluster
writer such as the CI indexer.

Passing ``--match-orgs``/``--match-repos``/``--match-hosts``/``--match-paths``
lets the target select itself for matching checkouts, so ``--target`` is not
needed after the first time. Without any of them the target is only ever
reached explicitly (``--target``/``WITAN_TARGET``).

**Parameters**:

* `NAME, --name`: Target name — the ``<name>`` in ``[targets.<name>]``. **[required]**
* `--remote-url STR`: Deployed witan MCP endpoint, e.g. https://witan.example.org/mcp.
* `--oidc-issuer STR`: OIDC realm issuer minting its tokens; required with --remote-url.
* `--oidc-client-id STR`: Public OIDC device-grant client id (default ``witan-cli``).
* `--oidc-audience STR`: Expected JWT audience, matching the deployment's audience.
* `--server STR`: omnigraph store URI or server URL, for a local/self-hosted target.
* `--graph STR`: omnigraph graph id addressed on ``server``.
* `--code-server STR`: omnigraph-server URL holding this target's code graphs.
    The DATA tier, reachable from inside the cluster only — distinct from
    ``--server``, which addresses the memory graph.
* `--code-transport CHOICE`: How code-graph writes reach the cluster.
    ``mcp`` routes them through the deployed witan endpoint and is the
    default alongside ``--remote-url``; ``direct`` addresses
    ``--code-server`` and only works from inside the cluster. *[choices: direct, mcp]*
* `--author STR`: Attribution written to graph nodes under this target.
* `--agent STR`: Default agent CLI for ``witan run`` under this target.
* `--match-orgs STR..., --empty-match-orgs`: Repo orgs that should route here (repeatable, or comma-separated).
* `--match-repos STR..., --empty-match-repos`: Repo URIs/paths that should route here.
* `--match-hosts STR..., --empty-match-hosts`: Repo hosts that should route here.
* `--match-paths STR..., --empty-match-paths`: Local checkout path prefixes that should route here.
* `--force, --no-force`: Replace an existing block of the same name instead of refusing. *[default: False]*
* `--verify, --no-verify`: Check the OIDC issuer's discovery document before writing. *[default: True]*
* `--login, --no-login`: Run the device-grant login against the new target once written. *[default: False]*
* `--dry-run, --no-dry-run`: Print the block that would be written and exit. *[default: False]*

### witan target set

```console
witan target set [OPTIONS] NAME
```

Change individual keys on a registered target, leaving the rest alone.

The command for amending a target you already have. Only the keys you name
are touched::

    witan target set ol --code-transport mcp

Use this rather than ``add --force`` to change one thing. ``add`` builds the
block from its own flags, so replacing a block that way silently drops every
key ``add`` has no parameter for — ``token``, ``model``, ``code_dir``,
``code_token``, ``index_role``, ``actor`` — along with any flag you did not
re-type. ``set`` rewrites assignments where they sit and leaves the rest of
the block, comments included, exactly as it found it.

Cross-field rules are checked against the block as it will end up, so
``--code-transport mcp`` is accepted when ``remote_url`` is already there.
The rewritten file is parsed before it is written: a change that would leave
the config unreadable is refused, and nothing on disk changes.

**Parameters**:

* `NAME, --name`: Target to amend — the ``<name>`` in ``[targets.<name>]``. **[required]**
* `--remote-url STR`: Deployed witan MCP endpoint, e.g. https://witan.example.org/mcp.
* `--oidc-issuer STR`: OIDC realm issuer minting its tokens; required with remote_url.
* `--oidc-client-id STR`: Public OIDC device-grant client id.
* `--oidc-audience STR`: Expected JWT audience, matching the deployment's audience.
* `--server STR`: omnigraph store URI or server URL, for a local/self-hosted target.
* `--graph STR`: omnigraph graph id addressed on ``server``.
* `--code-server STR`: omnigraph-server URL holding this target's code graphs.
    The DATA tier, reachable from inside the cluster only — distinct from
    ``--server``, which addresses the memory graph.
* `--code-transport CHOICE`: How code-graph writes reach the cluster.
    ``mcp`` routes them through the deployed witan endpoint and is what a
    target with a ``remote_url`` wants; ``direct`` addresses
    ``--code-server`` and only works from inside the cluster. *[choices: direct, mcp]*
* `--author STR`: Attribution written to graph nodes under this target.
* `--agent STR`: Default agent CLI for ``witan run`` under this target.
* `--match-orgs STR..., --empty-match-orgs`: Repo orgs that should route here (repeatable, or comma-separated).
* `--match-repos STR..., --empty-match-repos`: Repo URIs/paths that should route here.
* `--match-hosts STR..., --empty-match-hosts`: Repo hosts that should route here.
* `--match-paths STR..., --empty-match-paths`: Local checkout path prefixes that should route here.
* `--verify, --no-verify`: Check the OIDC issuer's discovery document before writing. *[default: True]*
* `--dry-run, --no-dry-run`: Print the amended block without writing it. *[default: False]*

### witan target list

```console
witan target list
```

List configured targets, marking the one in effect here with ``*``.

### witan target remove

```console
witan target remove [OPTIONS] NAME
```

Delete a ``[targets.<name>]`` block from the config file.

**Parameters**:

* `NAME, --name`: Target to remove. **[required]**
* `--dry-run, --no-dry-run`: Report what would be removed without writing. *[default: False]*

## witan tasks

```console
witan tasks [OPTIONS] [ARGS]
```

List tasks for the current repo (or filtered).

Closed tasks are elided by default — the list is a working view of live work.
Pass ``--status closed`` to see them (or any other status to filter to it).

**Arguments**:

* `QUERY`: Free-text search over title and description, ranked by relevance.
    A search returns at most 20 hits, counted after ``--status``,
    ``--project`` and ``--assignee`` apply, and before ``--ready`` and the
    default closed-task elision. ``--limit`` can trim those hits but
    cannot raise a search past 20 yet.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--repo STR`: Scope to a specific repo URI (default: the current git repo).
* `--status STR`: Filter by open | in_progress | blocked | closed. Omitted: all
    non-closed statuses.
* `--project STR`: Scope to a WorkflowProject (``wp-`` slug).
* `--assignee STR`: Filter by owner.
* `--ready, --no-ready`: Show only ready-to-work tasks (open, all blockers closed). *[default: False]*
* `--all-repos, --no-all-repos`: Span every repo in the graph. *[default: False]*
* `--limit INT`: Max rows. A search (``QUERY``) is trimmed to it but not sent it yet,
    so it stays capped at 20: sending it would break against a server
    that predates ``task_search``'s ``limit``. *[default: 50]*

## witan task

```console
witan task COMMAND SLUG
```

Manage tasks.

**Commands**:

* [`claim`](#witan-task-claim): Claim a task for work (status in_progress, with a lease).
* [`close`](#witan-task-close): Close a task, recording an optional resolution.
* [`comment`](#witan-task-comment): Leave an attributed, append-only comment on a task.
* [`create`](#witan-task-create): Create a task in the work-coordination graph.
* [`edit`](#witan-task-edit): Edit an existing task in the terminal editor.
* [`link`](#witan-task-link): Link two tasks (or a task to a memory).
* [`new`](#witan-task-new): Compose a new task in a terminal editor.
* [`outcome`](#witan-task-outcome): Record how an attempt at a claimed task ended, and end the claim.
* [`release`](#witan-task-release): Release a claim, returning the task to ``open`` (or another status).
* [`run`](#witan-task-run): Claim one or more tasks and launch an agent to execute them.
* [`show`](#witan-task-show): Show one task's details, its sub-tasks, and blocker status.
* [`unlink`](#witan-task-unlink): Remove a link between two tasks (or a task and a memory).
* [`update`](#witan-task-update): Update a task's mutable fields (only provided fields change).

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `SLUG, --slug`: **[required]**

### witan task show

```console
witan task show SLUG
```

Show one task's details, its sub-tasks, and blocker status.

Under ``--output-format json|toml|yaml`` this prints ``task_get``'s record
as the tool returned it, every field included, and nothing else.

**Parameters**:

* `SLUG, --slug`: **[required]**

### witan task create

```console
witan task create [OPTIONS] TITLE
```

Create a task in the work-coordination graph.

**Parameters**:

* `TITLE, --title`: What the work is, readable on its own beside other repos' tasks. No
    prefix from a spec or plan (``A3:``, ``Phase 1:``). **[required]**
* `--description STR`: Full description of the task. *[default: ""]*
* `--type CHOICE`: bug | feature | task | chore | epic. *[choices: bug, feature, task, chore, epic]* *[default: task]*
* `--priority CHOICE`: p0 (highest) … p3. *[choices: p0, p1, p2, p3]* *[default: p2]*
* `--repo STR`: Repo URI (default: auto-detected from git remote).
* `--project STR`: wp- slug of the WorkflowProject this task rolls up to.
* `--parent STR`: tk- slug of the parent task/epic.
* `--blocked-by STR..., --empty-blocked-by`: tk- slugs that must close before this task is ready.
* `--discovered-from STR..., --empty-discovered-from`: tk- slugs of tasks during which this work was discovered.
* `--external-uri STR`: Reference URI (e.g. a GitHub issue or PR).
* `--symbol-refs STR..., --empty-symbol-refs`: Code-graph symbol ids (repo#path::Name) this task concerns.
* `--tags STR..., --empty-tags`: Optional free-form tags.

### witan task new

```console
witan task new
```

Compose a new task in a terminal editor.

Metadata fields sit above a large description pane, like a mail client's
compose window. Ctrl-S saves, F2 edits the description in $EDITOR, Esc
cancels. Needs a terminal and the ``tui`` extra; scripts and agents should
use ``task create``.

### witan task edit

```console
witan task edit SLUG
```

Edit an existing task in the terminal editor.

Only the fields you change are written. If the task changed since you
opened it you are asked whether to reload or overwrite. Setting the status
here behaves as in ``task update``: ``in_progress`` stamps a fresh lease and
fills a missing assignee with you, and ``closed`` runs the close path, so
prefer ``task claim``, ``task release`` and ``task close`` for those.

**Parameters**:

* `SLUG, --slug`: The ``tk-`` slug to edit. **[required]**

### witan task comment

```console
witan task comment SLUG BODY
```

Leave an attributed, append-only comment on a task.

For saying something *about* a task — typically someone else's in-flight
one — without rewriting their description or filing a task that is not work.

**Parameters**:

* `SLUG, --slug`: The ``tk-`` slug to comment on. **[required]**
* `BODY, --body`: The comment text. **[required]**

### witan task close

```console
witan task close [OPTIONS] SLUG
```

Close a task, recording an optional resolution.

Closing a blocker unblocks its dependents. A live claim held by someone
else is refused unless ``--force`` is passed.

**Parameters**:

* `SLUG, --slug`: The ``tk-`` slug to close. **[required]**
* `--resolution STR`: Short note on what was done.
* `--assignee STR`: Holder identity closing the task (default: the author). A claim taken
    by another of your own sessions still matches, since the check is on
    identity, not session.
* `--force, --no-force`: Close even while another person's claim is live. *[default: False]*

### witan task claim

```console
witan task claim [OPTIONS] SLUG
```

Claim a task for work (status in_progress, with a lease).

A live claim held by someone else is refused unless ``--force`` is passed
(CLI has no interactive steal prompt).

**Parameters**:

* `SLUG, --slug`: The ``tk-`` slug to claim. **[required]**
* `--assignee STR`: Holder identity (default: the author, qualified by this agent
    session so parallel sessions don't share one claim).
* `--force, --no-force`: Steal the task even if another holder's lease is still valid. *[default: False]*

### witan task release

```console
witan task release [OPTIONS] SLUG
```

Release a claim, returning the task to ``open`` (or another status).

**Parameters**:

* `SLUG, --slug`: The ``tk-`` slug to release. **[required]**
* `--assignee STR`: Holder identity releasing the task (default: the author, qualified
    by this agent session — a claim taken by another of your own sessions
    still matches, since the check is on identity, not session).
* `--status CHOICE`: Status to return the task to (default ``open``). *[choices: open, in_progress, blocked, closed]* *[default: open]*
* `--force, --no-force`: Release even if held by a different assignee. *[default: False]*
* `--if-claimed-at STR`: Release only the claim taken at this instant (a launch spec's
    ``claim.claimed_at``). A claim renewed since then is left alone, and
    ``--force`` does not lift this.

### witan task outcome

```console
witan task outcome [OPTIONS] SLUG OUTCOME
```

Record how an attempt at a claimed task ended, and end the claim.

The task returns to ``open`` and waits on a person until ``witan task
release`` requeues it.

**Parameters**:

* `SLUG, --slug`: The ``tk-`` slug the attempt was on. **[required]**
* `OUTCOME, --outcome`: ready_for_review | needs_human | cannot_proceed. **[required]** *[choices: ready_for_review, needs_human, cannot_proceed]*
* `--detail STR`: The question (needs_human), the reason (cannot_proceed), or a summary
    (ready_for_review).
* `--branch STR`: The pushed branch holding the work (required for ready_for_review).
* `--commits STR..., --empty-commits`: Commits on the branch for this task (required for ready_for_review).
* `--check-output STR`: Output of the acceptance check (required for ready_for_review).
* `--check-file PATH`: Read the acceptance check's output from this file instead.
* `--assignee STR`: Holder identity the claim was taken under (default: the author,
    qualified by this agent session).
* `--force, --no-force`: Record it on a task you do not hold, or over an outcome already
    recorded. *[default: False]*

### witan task update

```console
witan task update [OPTIONS] SLUG
```

Update a task's mutable fields (only provided fields change).

To *close* a task prefer ``task close``; to *claim* it prefer ``task claim``;
to add dependencies use ``task link``.

**Parameters**:

* `SLUG, --slug`: The ``tk-`` slug to update. **[required]**
* `--title STR`: New title, readable on its own. No prefix from a spec or plan.
* `--description STR`: New full description.
* `--type CHOICE`: bug | feature | task | chore | epic. *[choices: bug, feature, task, chore, epic]*
* `--priority CHOICE`: p0 (highest) … p3. *[choices: p0, p1, p2, p3]*
* `--status CHOICE`: open | in_progress | blocked | closed. *[choices: open, in_progress, blocked, closed]*
* `--repo STR`: Canonical repo URI to (re)assign this task to.
* `--project STR`: ``wp-`` slug of the WorkflowProject this task rolls up to.
* `--parent STR`: ``tk-`` slug of the parent task/epic.
* `--assignee STR`: Owner identity.
* `--external-uri STR`: Reference URI (e.g. a GitHub issue or PR).
* `--tags STR..., --empty-tags`: Replacement free-form tags.
* `--force, --no-force`: With ``--status closed``, close even while another person's claim
    is live. *[default: False]*

### witan task link

```console
witan task link FROM-SLUG TO-SLUG KIND
```

Link two tasks (or a task to a memory).

``from``/``to`` meaning depends on ``kind``:
blocks — from blocks to; parent — from is parent of to;
discovered_from — from was discovered from to; addresses — from addresses
memory to.

**Parameters**:

* `FROM-SLUG, --from-slug`: Source ``tk-`` slug. **[required]**
* `TO-SLUG, --to-slug`: Target ``tk-`` (or memory) slug. **[required]**
* `KIND, --kind`: blocks | parent | discovered_from | addresses. **[required]** *[choices: blocks, parent, discovered_from, addresses]*

### witan task unlink

```console
witan task unlink FROM-SLUG TO-SLUG KIND
```

Remove a link between two tasks (or a task and a memory).

The inverse of ``link``, with the same ``from``/``to`` meanings. Use it
when a link was recorded backwards or against the wrong slug; removing a
``blocks`` link is how a wrongly-blocked task becomes ready again.

Reports plainly when there was no such link — that is a no-op, not an
error, so re-running is safe.

**Parameters**:

* `FROM-SLUG, --from-slug`: Source ``tk-`` slug. **[required]**
* `TO-SLUG, --to-slug`: Target ``tk-`` (or memory) slug. **[required]**
* `KIND, --kind`: blocks | parent | discovered_from | addresses. **[required]** *[choices: blocks, parent, discovered_from, addresses]*

### witan task run

```console
witan task run [OPTIONS] [ARGS]
```

Claim one or more tasks and launch an agent to execute them.

Without a slug, shows an interactive picker of ready tasks. Multiple
selections offer a choice between a consolidated single-session prompt or
running each task sequentially in separate agent invocations.

The claim is always bare: any agent-session id in the environment is
dropped first, so the launched agent's own renewal qualifies it. The task
must belong to the repo checked out in the current directory, or have
none. Using the local store, it refuses before claiming when the agent,
started here, would match a named target instead.

**Parameters**:

* `SLUG, --slug`: Task slug to run directly (skips the picker).
* `--agent STR`: Agent CLI to launch (claude, pi, copilot, opencode, kilo).
* `--model STR`: Model flag passed to the agent.
* `--claim, --no-claim`: Mark each task in_progress before launching. *[default: True]*
* `--force, --no-force`: Take the claim even if someone else's lease is still live. A launch
    never offers to steal a held task (the question would land on stdout,
    ahead of ``--emit-spec``'s JSON), so this is the way past one. *[default: False]*
* `--dry-run, --no-dry-run`: Print the prompt(s) without launching or claiming. *[default: False]*
* `--emit-spec, --no-emit-spec`: Claim, then print the launch spec as JSON instead of launching, for an
    editor or other launcher to run. Needs a slug. Exits non-zero, after
    printing the refusal spec, when there is nothing to launch. *[default: False]*
* `--repo STR`: Scope the picker to a specific repo URI.
* `--all-repos, --no-all-repos`: Span all repos in the picker. *[default: False]*
* `--project STR`: Scope the picker to a specific wp- project slug.

## witan traces

```console
witan traces [OPTIONS]
```

List corpus workflow traces (default: current repo).

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--repo STR`:
* `--tags STR..., --empty-tags`:
* `--author STR`:
* `--all-repos, --no-all-repos`: *[default: False]*
* `--limit INT`: *[default: 50]*

## witan trace

```console
witan trace COMMAND SLUG
```

Inspect corpus trace records.

**Commands**:

* [`annotate`](#witan-trace-annotate): Record lesson/pattern memory slugs a completed trace produced.
* [`list`](#witan-trace-list): List corpus workflow traces (alias of ``witan traces``).
* [`mine`](#witan-trace-mine): Turn a completed trace into reusable pattern and lesson memories.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `SLUG, --slug`: **[required]**

### witan trace list

```console
witan trace list [OPTIONS]
```

List corpus workflow traces (alias of ``witan traces``).

**Parameters**:

* `--repo STR`:
* `--tags STR..., --empty-tags`:
* `--author STR`:
* `--all-repos, --no-all-repos`: *[default: False]*
* `--limit INT`: *[default: 50]*

### witan trace annotate

```console
witan trace annotate [OPTIONS] SLUG
```

Record lesson/pattern memory slugs a completed trace produced.

Unions with what the trace already records, so re-running is safe.

**Parameters**:

* `SLUG, --slug`: The ``wt-`` trace slug, or the ``wp-`` project slug it was built from. **[required]**
* `--lesson STR..., --empty-lesson`: A ``les-`` memory slug to add. Repeat for more than one.
* `--pattern STR..., --empty-pattern`: A ``pat-`` memory slug to add. Repeat for more than one.

### witan trace mine

```console
witan trace mine [OPTIONS] SLUG
```

Turn a completed trace into reusable pattern and lesson memories.

Run without ``--proposals`` first to print the raw material: the trace
and every session summary from its project. Review it, write the patterns
and lessons worth keeping to a JSON file, and run again with
``--proposals`` to create them. Each becomes a memory linked back to the
trace's project and recorded on the trace.

**Parameters**:

* `SLUG, --slug`: The ``wt-`` trace slug, or the ``wp-`` project slug it was built from. **[required]**
* `--proposals PATH`: JSON file of the form ``{"patterns": [...], "lessons": [...]}``. Each
    entry needs ``title`` and ``content``. A pattern may add ``repo``,
    ``language`` and ``tags``; a lesson may add ``repo``, ``severity`` and
    ``tags``. Either may set ``all_repos`` to file it under no repo
    instead of the current one.
* `--session-slug STR`: The ``ws-`` session to record as the provenance of every mined memory.

## witan ui

```console
witan ui [OPTIONS]
```

Open the witan UI in a browser.

Against the local store this starts a witan server on 127.0.0.1 serving
both the page and ``/mcp``, and opens it. The page is an MCP client
(ADR 0011), so serving both from one origin is what makes its tool calls
same-origin: no CORS, no preflight per call, and fastmcp's Host/Origin
guard admits the page under its same-origin rule without an allowlist.

★ AGAINST A REMOTE TARGET THIS OPENS A BROWSER AND EXITS, rather than
starting anything. ``witan serve`` refuses to re-serve a remote target over
HTTP for a reason that applies here verbatim: every forwarded call would
carry the cached OIDC token of whoever started the process, and this server
has no inbound authentication of its own, so binding it to a socket turns
it into a credential-sharing proxy. The deployment serves its own copy of
this page and does its own login.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--port INT`: Port to bind. Defaults to one the OS says is free.
    Env: ``WITAN_UI_PORT``. *[env: WITAN_UI_PORT]*
* `--browser, --no-browser`: Open a browser. ``--no-browser`` just prints the URL. *[default: True]*

## witan migrate

One-shot, idempotent schema and data migrations.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

### witan migrate schema

```console
witan migrate schema
```

Apply the bundled schema to the configured store (idempotent).

Reconciles an existing store with the current schema (new nodes/edges/fields).
Startup now does this on its own when ``schema.pg`` changes; this forces the
apply regardless of the mtime stamp.

Local stores only: a served graph's schema changes through omnigraph's
``cluster apply``, which omnigraph-server runs on every start.

### witan migrate storage

```console
witan migrate storage [OPTIONS] [ARGS]
```

Move a local store stuck on an old, incompatible omnigraph format.

omnigraph uses strict single-version storage: a release that bumps the
internal on-disk schema (e.g. 0.7 → 0.8) refuses to open graphs an older
binary wrote. This detects that refusal against your configured store.

If the current binary can convert the store in place (``omnigraph
upgrade``; from omnigraph 0.13, a format-9 store written by 0.11), it
does, and commit history and branches are kept. No old binary is needed.

If the current binary opens the store but cannot search a full-text index
an older omnigraph built (omnigraph 0.18), it rebuilds those indexes on
each branch, and the format, history and branches stay as they were.

Otherwise, using a still-installed pre-upgrade ``omnigraph`` binary, it
replays the documented rebuild — export with the old binary, then
``init`` + ``load`` with the new one. Node/edge data, vectors, and blobs
are preserved; commit history and branches are not.

Either way the original store is kept as ``<store>.pre-migrate``.

No-op if the store already opens and searches fine with the current binary. Only
handles local on-disk stores — s3:// and http(s):// stores are managed
externally and must be rebuilt by hand per omnigraph's upgrade docs.

**Parameters**:

* `OLD-BINARY, --old-binary`: Path to the omnigraph binary that last wrote this store, for the
    rebuild. Passing it forces the rebuild even when the store could be
    upgraded in place. Auto-detected as the first ``omnigraph`` on PATH
    that isn't the one witan is currently using, if omitted.
* `--yes, --no-yes`: Skip the confirmation prompt. *[default: False]*

### witan migrate merge

```console
witan migrate merge [OPTIONS] [ARGS]
```

Merge another store's data into this store, newest-record-wins on collisions.

Implements docs/migration-runbook.md's export -> reconcile -> load
(--mode merge) path: for every node present in both stores (same type +
slug), keeps whichever has the newer timestamp instead of `omnigraph load
--mode merge`'s raw last-loaded-wins overwrite, which ignores content
entirely. Rows only in ``source`` are always added; rows only in the
target are left untouched. Repeatable — re-running against an
already-merged target loads nothing new.

Each merge records a per-side watermark for the pair of stores, so the next
one can name the nodes BOTH sides have written since — the case where
newest-record-wins is not resolving a stale value but discarding somebody's
edit. Nothing is auto-merged; the divergent slugs are reported for you to
reconcile. The first merge of a pair has no watermark and says so.

**Parameters**:

* `SOURCE, --source`: Store URI to merge from (local path, ``s3://``, ``file://``, or an
    ``http(s)://`` omnigraph-server), or the path to a *local*
    ``omnigraph export`` JSONL — anything ending ``.jsonl`` is read as an
    export rather than re-exported, and is never fetched remotely. Use the
    export form to merge a store from another machine: Lance embeds
    absolute paths, so a ``.omni`` directory cannot be copied, but its
    export can.
* `--from STR`: Named ``[targets.<name>]`` block to merge *from*, in place of
    ``source`` — its ``server`` is the store URI. A target carrying only a
    ``remote_url`` is refused: there is no remote-export path, so it has
    nothing to merge from.
* `--to STR`: Named ``[targets.<name>]`` block to merge *into*, in place of the
    ambient destination. Spells out on the command line what setting
    ``WITAN_TARGET`` does out of the environment: a target with a
    ``remote_url`` is merged into through that deployment (as you, over
    MCP), one with only a ``server`` into that store URI. Mutually
    exclusive with ``target_uri``, which names a store rather than a
    target.
* `--target-uri STR`: Store URI to merge into. Defaults to the configured store. Created
    automatically if it's a local path that doesn't exist yet. A deployed
    graph is ``http(s)://<host>:<port>/graphs/<graph-id>`` (or just the
    configured store, when running in-cluster). Unlike ``source``, a
    ``.jsonl`` target is refused rather than treated as a store: merging
    appends to a graph, and an export is a snapshot of one.

    Named ``--target-uri`` and not ``--target`` because ``--target`` is
    the app-level option naming a configured ``[targets.<name>]``
    block. This takes a STORE URI, so sharing the spelling would have
    meant the launcher swallowing ``s3://bucket/graph.omni`` and
    resolving it as a target name.
* `--dry-run, --no-dry-run`: Preview the reconciliation decision for every colliding slug without
    writing anything. *[default: False]*

### witan migrate topics

```console
witan migrate topics
```

Backfill Topic nodes from existing memory tags.

For every distinct memory ``tag``, upsert a ``Topic{kind:"topic"}`` and a
``Tagged`` edge, and stamp ``inferred`` on a tag-derived ``Tagged`` edge
written before edge properties existed. Safe to re-run — already-created
topics and stamped edges are skipped. Fails fast if the Topic schema isn't
applied yet.

### witan migrate repo-keys

```console
witan migrate repo-keys
```

Fold every stored repo key onto its canonical, case-folded form (#142).

``normalise`` now lowercases GitHub/GitLab repo keys, so a key written
before that fix may still carry the old case and silently drop out of
every repo-scoped read. Rewrites Task/Memory/WorkflowSession ``repo`` (and
their ``symbol_refs`` repo prefixes), WorkflowProject/WorkflowTrace
``repos`` lists, and CodeBranch (recreated under the canonical slug, the
stale row marked ``abandoned``). Idempotent — safe to re-run, and safe to
run on a store with nothing to fix. Does not touch the code graph
(witan-code); prints which repos need `witan-code reindex` instead.

### witan migrate dedupe-sessions

```console
witan migrate dedupe-sessions [OPTIONS]
```

Flag WorkflowSessions a pre-upsert ``workflow_session_start`` duplicated.

Reports overlapping sessions that share a ``session_id`` — the signature of
a hook retry or transport reconnect — and marks the ones carrying no
summary as ``superseded_by`` the surviving session, so trace assembly and
the context hook's counts stop double-counting them. Nothing is deleted.

Dry by default: prints what it would do and changes nothing until
``--apply``. Sessions that share a ``session_id`` but ran one after another
are left alone — one session id legitimately spans several working stints.
Runs where every member wrote a real summary are reported rather than
guessed at; resolve those with ``--supersede``.

Deliberately not part of ``migrate all``: unlike the other migrations this
one makes a judgment call about corpus content, so it should be read before
it's applied.

**Parameters**:

* `--apply, --no-apply`: Write the marks instead of only reporting them. *[default: False]*
* `--supersede STR..., --empty-supersede`: ``<duplicate-slug>=<survivor-slug>`` pairs to mark regardless of the
    automatic rule. Repeatable.

### witan migrate all

```console
witan migrate all
```

Run the full bring-up: apply schema, backfill topics, fold repo keys.

All three steps are idempotent, so this is safe to re-run — including as
part of every deploy, to keep a live store self-healing.

### witan migrate claim-authorship

```console
witan migrate claim-authorship [OPTIONS] [ARGS]
```

Take ownership of rows an earlier migration left under your local name.

A local store writes ``author`` from ``WITAN_AUTHOR`` / git ``user.name`` /
``$USER``; a deployment resolves it from your token's
``preferred_username``. The two never converge, so before this was fixed
every row you migrated kept a name your deployed identity cannot match —
and ``memory_delete`` refuses anyone but the author, permanently (#267).

``witan migrate merge`` now claims rows as they arrive, so this is only
needed for a store merged before that landed. Re-merging will not fix
those: reconciliation is newest-record-wins, and a re-sent row loses to its
own already-applied copy.

Dry by default. Run ``witan whoami`` first if you are unsure which identity
you are claiming *to*.

**Parameters**:

* `WAS, --was`: The author string the rows currently carry. Defaults to this machine's
    configured local author, which is the right answer when you are
    repairing your own cutover from this same checkout.
* `--apply, --no-apply`: Write the change instead of only reporting it. *[default: False]*

## witan code

witan-code — tree-sitter code graph + cross-repo bridge.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

### witan code index

```console
witan code index [OPTIONS] [ARGS]
```

Incrementally index PATH (file or directory). Unchanged files are skipped.

**Parameters**:

* `PATH, --path`: *[default: .]*
* `--repo STR`: Canonical repo URI to key the code graph on. Required only when PATH
    has no git remote to detect one from, where indexing is refused rather
    than filed under a bare directory name.

### witan code reindex

```console
witan code reindex [OPTIONS] [ARGS]
```

Force re-index PATH, ignoring content hashes.

**Parameters**:

* `PATH, --path`: *[default: .]*
* `--rebuild, --no-rebuild`: Delete this repo's code graph, and the shared bridge graph if it is
    also unreadable, before indexing — the recovery for a store the
    installed omnigraph cannot open (`witan-code doctor`), or a local one
    it opens but cannot search or branch (a full-text index built before
    omnigraph 0.18, or a branch 0.17 created). A code graph is
    derived from the checkout, so this rebuilds it from source and needs no
    pre-upgrade binary; the deleted store is not backed up, because a copy
    nothing installed can read is just disk. Dropping the bridge costs
    every OTHER repo's cross-repo bindings until each is reindexed too. *[default: False]*
* `--yes, --no-yes`: Skip the confirmation prompt for ``--rebuild``. *[default: False]*
* `--repo STR`: Canonical repo URI to key the code graph on — see ``index``.

### witan code doctor

```console
witan code doctor
```

Check that every code graph — per-repo and the shared bridge — can be read.

Exits non-zero when any store is unreadable, so it is usable as a check.

### witan code why

```console
witan code why [OPTIONS] PATH
```

Say whether a file is in the code graph and, if not, which rule left it out.

An empty `code_*` result reads the same for an unused symbol and for a file
the indexer never wrote. This replays the indexer's own file filter on
PATH (unsupported language, skipped directory, nested checkout, symlinked
directory, gitignored) and looks the file up in the view the `code_*` tools read from its
checkout.

**Parameters**:

* `PATH, --path`: The file to explain, as part of the checkout this runs from when it is
    inside it, else as part of its own. **[required]**
* `--repo STR`: Canonical repo URI, when the checkout has no remote to detect it from.

### witan code deps

```console
witan code deps [ARGS]
```

Visualize cross-repo dependencies from the shared bridge store.

Prints a Rich summary of "repo A depends on repo B" links (A consumes a
contract B provides). Pass --html PATH to also emit an interactive graph.

**Parameters**:

* `KIND, --kind`: Filter to one contract kind (env_var/package/service/endpoint). *[choices: env_var, endpoint, package, service]*
* `REPO, --repo`: Keep only links touching a repo whose slug contains this substring.
* `HTML, --html`: Write a self-contained interactive HTML graph to this path.
* `OPEN-BROWSER, --open-browser, --no-open-browser`: Open the generated HTML in the default browser. *[default: False]*
* `MIN-PRECISION, --min-precision`: Minimum edge precision tier (docs/EDGE_PRECISION_TIERS.md). Default
    `heuristic` preserves prior behavior (every consumer/provider link
    this command has always shown). `precise` keeps only edges also
    covered by a Stage-2 canonical-symbol join — see `witan code stitch`. *[choices: precise, heuristic, fuzzy]* *[default: heuristic]*

### witan code symbols

```console
witan code symbols [ARGS]
```

Print a repo's symbol table from the bridge store (docs/SYMBOL_TABLE.md).

One row per (role, symbol): `exported` rows are the repo's public contract
surface; `external` rows are unresolved references Stage 2 joins against
other repos' exports.

**Parameters**:

* `REPO, --repo`: Canonical repo URI. Defaults to the repo detected from the CWD.
* `ROLE, --role`: Filter to exported or external rows. *[choices: exported, external]*
* `SCHEME, --scheme`: Filter to one symbol scheme (http/env/pkg/svc).

### witan code diff-impact

```console
witan code diff-impact [OPTIONS] [ARGS]
```

What a branch's diff touches: changed symbols, callers, consumers, work.

Maps the diff between ``head`` and its merge base with ``base`` to the
symbols it changes, by parsing both sides of each changed file with the
indexer's parser. For each changed symbol it lists callers (two levels,
from the default branch's index), the test files among those callers
(plus, for a method, a TS/JS class or type, or a language without import
resolution, test files naming it), bindings in other repos that share
its env vars, endpoints and packages, and the witan tasks and memories
that cite it, plus the tasks claimed on the head branch. Changed test
files are listed by file, not looked up. Every list carries its total, and the notes say what the
answer cannot see (an unindexed repo, symbols missing from the index,
callers the indexer cannot resolve or that exist only on this branch).
Tasks and memories need witan (council) installed alongside.

**Parameters**:

* `BASE, --base`: The ref the branch merges into. *[default: origin/main]*
* `HEAD, --head`: The ref under review. *[default: HEAD]*
* `--repo STR`: Canonical repo URI. Defaults to the repo detected from the CWD.
* `--limit INT`: Most changed symbols to look up; the rest are counted, not listed. *[default: 25]*
* `--max-items INT`: Most callers, tests, consumers, tasks or memories listed per symbol. *[default: 10]*

### witan code stitch

```console
witan code stitch [OPTIONS] [ARGS]
```

Print Stage-2 precise cross-repo edges from the bridge store (docs/SYMBOL_TABLE.md).

Joins every repo's unresolved external symbols against other repos'
exported symbols by canonical symbol string — distinct from the coarser
`witan code deps` heuristic (kind, key_norm) grouping.

**Parameters**:

* `REPO, --repo`: Keep only edges/gaps touching this repo. Omit to see the whole store.
* `--unresolved, --no-unresolved`: Print external references with no precise match instead of edges —
    gaps in indexing coverage (a provider isn't indexed yet, or none
    exists in this SOA). *[default: False]*

### witan code inject-context

```console
witan code inject-context [OPTIONS]
```

Print a short code-graph status block for the UserPromptSubmit hook.

Registered as the bare ``UserPromptSubmit`` hook command; always exits 0
and prints nothing when there's no store or in-flight index for the
current repo.

**Parameters**:

* `--client CHOICE`: Which agent the block's tool-discovery instructions are written for:
    ``claude`` (``ToolSearch``), ``codex`` (``tool_search``),
    ``pi-builtin`` (a ``codemode`` script, for Pi's built-in MCP), or
    ``pi`` (pi-mcp-adapter's ``mcp`` proxy). The Pi extension passes
    ``--client pi`` when the adapter's ``mcp`` tool is registered and
    ``--client pi-builtin`` otherwise. Omitted, as in the hook Claude
    Code and Codex share, it is read off the hook's stdin payload:
    ``codex`` for a Codex payload, ``claude`` for anything else. Nothing
    is inferred from the environment. *[choices: claude, codex, pi, pi-builtin]*

### witan code serve

```console
witan code serve
```

Run the code-graph MCP server standalone (code_* tools only).

When witan-code is mounted into the umbrella ``witan serve`` instead, that
command has already configured observability; the call here is idempotent so
the standalone path gets it too without double-configuring the combined one.

### witan code lsp

```console
witan code lsp
```

Run the witan language server on stdio, for an editor to start.

The same server as ``witan lsp``: it loads every installed witan
language-server plugin, so with only witan-code installed it serves the
code features alone. Each workspace folder routes to its own target, and
``WITAN_TARGET`` routes every folder. Needs the ``lsp`` extra:
``uv tool install 'witan-code[lsp]'``.

### witan code optimize

```console
witan code optimize [OPTIONS]
```

Compact a code-graph store's Lance fragments, optionally then cleaning up.

Collapses the many tiny fragments that accrue from every index/reindex so
opening the store stays cheap. Safe to run repeatedly; takes the store's
write lock.

Non-destructive on its own. ``--cleanup-older-than`` adds a destructive
``cleanup`` with no ``--yes`` prompt, because the Stop hook is what passes
it. The cleanup only runs if the optimize succeeded, and the hook has
already stamped both throttles, so a failing optimize also defers the
cleanup to the next cleanup window.

**Parameters**:

* `--store STR`: Store path to optimize (default: the current repo's store).
* `--bridge, --no-bridge`: Optimize the shared cross-repo bridge store instead. *[default: False]*
* `--cleanup-older-than STR`: Then run ``cleanup`` removing versions older than this
    Go-style duration (e.g. 30d). Destructive; the Stop hook passes it on a
    slower cadence than optimize itself.

### witan code cleanup

```console
witan code cleanup [OPTIONS]
```

Remove old Lance versions from a code-graph store (**destructive**).

``optimize`` compacts fragments but leaves old versions behind; this GCs
the ones no retained graph commit pins. A commit is retained when either
bound keeps it. From omnigraph 0.11 it is also the only thing that
reclaims the storage of deleted branches (``branches --prune``,
``reap-views --apply``). Irreversible, so it requires ``--yes``.

With neither bound given it keeps the last 2 days, the same policy the
Stop hook and the deployed maintenance job use.

**Parameters**:

* `--store STR`: Store path to clean (default: the current repo's store).
* `--bridge, --no-bridge`: Clean the shared cross-repo bridge store instead. *[default: False]*
* `--keep INT`: Keep the newest N graph commits of every live branch, whatever
    their age. (omnigraph 0.11 counted versions per table instead.)
* `--older-than STR`: Keep every graph commit newer than this Go-style duration (e.g. 7d).
* `--yes, --no-yes`: Confirm the destructive operation (required to actually run). *[default: False]*

### witan code reap-views

```console
witan code reap-views [OPTIONS]
```

Delete branch views nobody has written in a long time (**destructive**).

On a shared cluster graph every developer's every git branch gets a view of
its own, and nothing ever removes one — this is what bounds that. Views are
re-derivable caches, so a reaped view costs its owner a reindex, not work.

Distinct from ``branches --prune``, which asks whether *this checkout* still
has the git branch and so only makes sense against a store this machine
alone writes. This asks how long ago a view was last written, which a shared
graph can answer for every writer. A view with no writes of its own is never
reaped: it holds nothing, and there is no creation timestamp to age it by.

Reports by default; ``--apply`` is what deletes. On a shared graph deleting
requires ``WITAN_CODE_INDEX_ROLE=ci`` — Cedar grants ``branch_delete`` to
the CI indexer alone, and refusing here makes that a clear local error
rather than a server denial.

**Parameters**:

* `--store STR`: Graph to sweep — a store path, or an ``http(s)://`` omnigraph-server
    URL. Default: every store this config resolves to (cluster graphs when
    ``code_server`` is set, else the local ones), the shared bridge
    included.
* `--graph STR`: Cluster graph id, when ``--store`` is a server URL that doesn't
    encode one as ``.../graphs/<id>``.
* `--max-idle-days FLOAT`: Reap views idle at least this long (default: 14, or
    ``WITAN_CODE_VIEW_MAX_IDLE_DAYS``). ``0`` disables reaping.
* `--apply, --no-apply`: Actually delete. Without it, nothing is written. *[default: False]*

### witan code checkpoint

```console
witan code checkpoint
```

Opportunistically compact the current repo's store(s) (Stop hook).

Spawns a throttled, detached ``witan-code optimize`` for the current
repo's store and the shared bridge store, each at most once per
``WITAN_CODE_OPTIMIZE_INTERVAL``, if either exists and is due; every
``WITAN_CODE_CLEANUP_INTERVAL`` that run also cleans up. Best-effort
and non-blocking: always exits 0 and never raises, so a maintenance
failure can't fail the Stop hook. Registered as the bare ``Stop`` hook
command; not usually run by hand.

A no-op against cluster graphs — ``maintenance.due()`` never fires for a
remote store, since compacting the shared storage root is the cluster's
job rather than every client's at the end of every session.

### witan code session-init

```console
witan code session-init
```

Seed/refresh the whole repo's code graph in the background (SessionStart hook).

Detached and non-blocking — returns immediately regardless of repo size.
The refresh goes on the same per-checkout queue as ``reindex-hook``'s
edits, so one drainer at a time writes the checkout's code graph.
Registered as the bare ``SessionStart`` hook command; not usually run by
hand.

### witan code reindex-hook

```console
witan code reindex-hook
```

Incrementally reindex the file named in stdin's hook JSON (PostToolUse hook).

Reads the hook payload from stdin, extracts ``tool_input.file_path`` (or
``path``/``filename``) from Claude Code's, or every file a Codex
``apply_patch`` names, and queues each: one still on disk is reindexed,
and one the patch deleted or moved away has its rows purged. One detached
drainer per checkout applies the
queue, so parallel agents editing one worktree do not race each other's
writes to its branch view. Logs from the last drainer are kept in
``$TMPDIR/witan-code-<uid>/``. Best-effort: a missing or
malformed payload is a silent no-op. Registered as the bare
``PostToolUse`` (matcher ``Edit|Write``) hook command; not usually run by
hand.

### witan code setup

```console
witan code setup [OPTIONS]
```

Install witan-code for one or all supported coding agents.

Installs the omnigraph binary to ~/.local/bin/, copies the bundled skill
and Pi extension to the agent's config directories, registers the four
hooks (bare CLI commands — no wrapper scripts to copy), and merges the
witan-code MCP server entry into the agent's config file. Independent of
`witan setup` — running both is fine (each only touches its own entries);
running just this one is enough for a witan-code-only install.

Pi reads the witan-code entry written to ``~/.pi/agent/mcp.json`` with
its built-in MCP support (Pi 0.99 or later), or with the pi-mcp-adapter
Pi package when that is installed. The install report warns when Pi's
settings show neither one would load it (the built-in turned off with
``-builtin:mcp``, or a Pi older than 0.99, and no adapter declared).

Re-run after every upgrade to refresh installed files.

**Parameters**:

* `--agent CHOICE`: Target agent — claude | pi | copilot | opencode | codex | all. *[choices: claude, pi, copilot, opencode, codex, all]* *[default: claude]*
* `--author STR`: Name written to graph nodes (default: git config user.name or $USER).
* `--dry-run, --no-dry-run`: Print what would happen without writing anything. *[default: False]*
* `--force, --no-force`: Replace a symlink or non-directory occupying a destination path. *[default: False]*

### witan code branches

```console
witan code branches [OPTIONS]
```

List the in-flight branch views per indexed repo store, and who owns each.

A non-default git branch is indexed onto its own view, named for its
writer as well as the branch (docs/BRANCH_INDEXING.md), so two checkouts
of the same branch do not overwrite each other. Views are re-derivable
caches, so lifecycle is deletion, not merge.

**Parameters**:

* `--branch STR`: Show only views of this git branch — every writer's, which is how you
    find a teammate's in-flight work. Pass a listed view name to
    ``--branch`` on the read commands to query it.
* `--prune, --no-prune`: Delete the CURRENT repo's views whose git branch no longer exists
    locally, plus the ``_detached`` scratch view. Other repos' stores are
    only listed (their git refs aren't visible from here). Local stores
    only, on both counts below: pruning reads this machine's git refs as
    the authority, which is true of a store only this machine writes and
    false of a shared cluster graph. *[default: False]*

### witan code repos

```console
witan code repos
```

List the repositories that have a code graph indexed.

### witan code login

```console
witan code login
```

Authenticate to the deployed witan service via the OIDC device grant.

Prints a verification URL and a user code; approve it in a browser, and the
resulting token is cached (mode 0600) and refreshed automatically for
subsequent `witan-code …` commands.

The cache is shared with the `witan` CLI and keyed by (issuer, client id),
so if you already ran `witan login` against the same deployment you do not
need this at all — and running it here also logs `witan` in.

### witan code logout

```console
witan code logout
```

Forget the cached token for the configured deployment.

The cache is shared with the `witan` CLI, so this logs both out.

### witan code whoami

```console
witan code whoami
```

Show the identity the CLI presents to the deployed witan service.

## witan serve

```console
witan serve [OPTIONS]
```

Run the witan MCP server.

Serves the work-coordination tools (memory_*, task_*, workflow_*) and, when
witan-code is installed, mounts the code-graph tools (code_*) into the same
server so a single MCP entry exposes everything.

Defaults to ``stdio`` for local per-user use (Claude Desktop, ``uvx``). Pass
``--transport streamable-http`` (or set ``WITAN_MCP_TRANSPORT``) to expose an
HTTP endpoint for a shared, deployed service — this is what the deployed
witan tier runs, behind APISIX.

The legacy HTTP+SSE transport is not offered: MCP 2026-07-28 deprecates it
with a 12-month offramp, and witan has no deployment on it to carry over.

HTTP transports run behind fastmcp's Host/Origin guard in ``"auto"`` mode.
It validates the Host header when the server is bound to a loopback
address, and the Origin header when either the server or the request's
Host is loopback. A request carrying no Origin (the CLI, curl, an agent)
always passes. A server bound to a non-loopback address, which is what the
deployment runs, is unaffected by either check.

No Host/Origin allowlist is configured, deliberately: setting one for the
deployment would 403 every request from the browser UI. See the call to
``run`` in this function's body for the mechanism.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--transport CHOICE`: MCP transport. ``stdio`` for local; ``streamable-http`` (or its
    ``http`` alias) binds a network listener. Env: ``WITAN_MCP_TRANSPORT``. *[choices: stdio, http, streamable-http]* *[env: WITAN_MCP_TRANSPORT]* *[default: stdio]*
* `--host STR`: Interface to bind for HTTP transports. ``0.0.0.0`` inside a container.
    Note that the Host/Origin guard above engages only on a LOOPBACK bind:
    serving on ``0.0.0.0`` from a workstation to reach a browser on another
    machine turns both checks off, and that endpoint has no authentication
    of its own. Env: ``WITAN_MCP_HOST``. *[env: WITAN_MCP_HOST]* *[default: 127.0.0.1]*
* `--port INT`: Port to bind for HTTP transports. Env: ``WITAN_MCP_PORT``. *[env: WITAN_MCP_PORT]* *[default: 8000]*
* `--path STR`: URL path the MCP endpoint is served on (HTTP transports only).
    Env: ``WITAN_MCP_PATH``. *[env: WITAN_MCP_PATH]* *[default: /mcp]*
* `--shutdown-grace-seconds FLOAT`: How long uvicorn waits for in-flight requests after
    SIGTERM before dropping them. FastMCP's own default is **2 seconds**,
    which silently truncates any deployment that expects a rollout to drain
    — a witan write has been measured at 27s. Set this to the deployment's
    termination grace period. Env:
    ``WITAN_MCP_SHUTDOWN_GRACE_SECONDS``. *[env: WITAN_MCP_SHUTDOWN_GRACE_SECONDS]* *[default: 120.0]*

## witan lsp

```console
witan lsp
```

Run the witan language server on stdio, for an editor to start.

One server for every installed witan package: it loads the language-server
plugins witan-council and witan-code register, and routes each workspace
folder to its own target the way the CLI routes a checkout. ``--target``
and ``WITAN_TARGET`` route every folder. ``witan-code lsp`` starts the same
server. Needs the ``lsp`` extra: ``uv tool install 'witan-council[lsp]'``.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*

## witan acp

```console
witan acp [OPTIONS]
```

Run witan's ACP agent on stdio, for an editor's agent panel to start.

In a session, ``/task tk-…`` claims a task and starts the agent on it,
``/project wp-…`` starts it on a project's ready tasks, and ``/ready``
lists what is ready in the session's folder. The agent is the harness's own
ACP server (``opencode acp``, ``kilo acp``, ``copilot --acp``,
``claude-agent-acp``), and every permission request it makes goes to the
editor. ``--target`` and ``WITAN_TARGET`` route every session; otherwise
each session's folder is matched as the CLI matches a checkout. Needs the
``acp`` extra: ``uv tool install 'witan-council[acp]'``.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `--agent STR`: Harness to start (opencode, kilo, copilot, claude). Overrides
    WITAN_AGENT and the target/config-file default.
* `--model STR`: Model to select in the harness's model option once it starts, if it
    offers one by that id; the panel can change it after that.
* `--agent-command STR`: The harness's ACP server command, for one witan does not know, e.g.
    ``"gemini --experimental-acp"``.

## witan run

```console
witan run [OPTIONS] SLUG
```

Claim a task and launch an agent to execute it.

Claims the task (status in_progress, assignee = your author), then hands the
terminal to ``<agent>`` seeded with a prompt describing the work. Run from
the task's repo checkout so the agent has the right working directory.
The single-slug form of ``witan task run``: same claim, same launch, same
``--emit-spec`` output.

**Parameters**:

* `--output-format CHOICE`: txt | json | toml | yaml.
    Applies to tasks, task <slug>, projects, project status, project
    tasks, fanout review, session list, memory, memory import, traces, scan,
    target list, and mounted witan-code tables. Env: WITAN_OUTPUT_FORMAT. *[choices: txt, json, toml, yaml]* *[env: WITAN_OUTPUT_FORMAT]* *[default: txt]*
* `--target STR`: Which deployment to talk to.
    Names a [targets.<name>] block, and applies to every command — `witan
    tasks`, `witan memory` and `witan code index` included, none of which
    could be pointed at one before. Overrides auto-detection by checkout
    path and repo org. Env: WITAN_TARGET. *[env: WITAN_TARGET]*
* `SLUG, --slug`: **[required]**
* `--agent STR`: Agent CLI to launch (claude, pi, copilot, opencode, kilo). Overrides
    WITAN_AGENT env var and target/config-file default.
* `--model STR`: Model passed to the agent's --model flag. Overrides WITAN_MODEL env
    var and target/config-file default.
* `--claim, --no-claim`: Mark the task in_progress and assign it to you first. *[default: True]*
* `--force, --no-force`: Take the claim even if someone else's lease is still live. *[default: False]*
* `--dry-run, --no-dry-run`: Print the prompt and exit without launching or claiming. *[default: False]*
* `--emit-spec, --no-emit-spec`: Claim, then print the launch spec as JSON instead of launching, for an
    editor or other launcher to run. Exits non-zero, after printing the
    refusal spec, when there is nothing to launch. *[default: False]*
