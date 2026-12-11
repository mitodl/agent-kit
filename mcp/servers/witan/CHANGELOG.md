# Changelog

All notable changes to `witan-council` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/) (pre-1.0:
a MINOR bump may include breaking changes).

<!-- scriv-insert-here -->

## [0.58.0] - 2026-12-11

### Added

- `witan task new` and `witan task edit <tk-slug>` open a compose-style terminal
  editor for tasks: type, priority, status, repo, assignee, tags, link, parent
  and blocked-by fields above a large description pane. `Ctrl-S` saves, `F2`
  edits the description in `$EDITOR`, `Esc` cancels. An edit writes only the
  fields you changed, re-links the parent and blockers through `task_link`, and
  asks whether to reload or overwrite when the task changed since you opened it.
  A server refusal keeps your text on screen, and unsaved work is autosaved as a
  draft under `$XDG_STATE_HOME/witan/drafts`. It goes through the same dispatch
  as the rest of the CLI, so it works against a deployed witan, including the
  offline write journal. It needs a terminal and the new `tui` extra
  (`pip install 'witan-council[tui]'`); `task create` and `task update` are
  unchanged for scripts and agents.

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

### Fixed

- `witan --target <name>` now selects the store for local commands too. The
  in-process server builds its client from the config when it is first
  imported, which happens after the launcher reads `--target`, so a command
  such as `witan --target personal migrate storage` acted on the untargeted
  store. The launcher now exports the flag as `WITAN_TARGET`, which every
  later config read in the process sees. `witan setup`'s store-upgrade notes
  print `witan --target <name> migrate storage` instead of the
  `WITAN_TARGET=<name>` form.
- `witan setup` run with `WITAN_TARGET` set (or `--target`) reports the
  untargeted store's upgrade note again. The untargeted entry it checks
  resolved through `WITAN_TARGET` to the named target's store, so setup
  listed that store twice, kept one, and never named the untargeted one.

### Notes

- Clearing an assignee or a repo is not possible from the editor, because
  `task_update` reads a blank value as "leave alone". The staleness check
  re-reads the task just before writing, so a write landing in between still
  wins; closing that gap needs an `if_updated_at` guard on `task_update`.

## [0.57.0] - 2026-12-08

### Changed

- `witan task claim` prints the lease the server granted alongside the
  assignee, e.g. `(assignee=alice, lease 120 minutes)`. A lease that is not
  whole minutes is printed in seconds, as the `witan task run` prompt states
  it. The claim confirmations from `witan task run` and from a consolidated
  multi-task run print it the same way.

- The maintenance window runs `optimize --claim` and `cleanup --claim`. A
  0.18 cluster server claims each graph's `main` writer epoch when it starts,
  and a direct command that holds no epoch is fenced ("writer fenced on
  branch 'main'") with nothing published, so without the flag every graph's
  maintenance fails on 0.18. The 0.17.1 CLI refuses `--claim`, so this needs
  the 0.18 image.
- The Cedar bundles grant `witan-admin` `branch_claim` on `main` on the
  memory, code and bridge graphs. 0.18 checks it for a direct command's
  `--claim`, and without it the window's commands are denied.

- The `witan` and `omnigraph-server` images bake omnigraph 0.18.0, label storage format 20 still serving from 14, and add the `edu.mit.ol.omnigraph.min-cluster-internal-schema` label at 19. A 0.18 server serves only a cluster root bootstrapped by 0.18 (a v5 ledger), so the deployed format-14 roots are exported with 0.17.1 and reloaded, and ol-infrastructure refuses a 0.18 image against a root below the label. The HTTP contract stays 0.14.
- `witan migrate storage` rebuilds a local store's full-text indexes when omnigraph 0.18 opens the store but cannot search them (`method: full_text_rebuild`), after copying the store to `<store>.pre-migrate`, because 0.17 cannot search an index 0.18 rebuilt. An in-place `upgrade` does the same afterwards. A store with a branch 0.18 cannot open (one 0.17 created) takes the export-and-load rebuild instead.
- `witan migrate storage`'s rebuild loads the export in merge batches under `chunking.LOAD_MAX_BYTES`. omnigraph 0.18 refuses a load source over 32 MiB, a local one included, so a single overwrite load of a large store would fail.
- `witan setup` checks the local memory store and, with witan-code installed, each local code graph against the omnigraph it just installed, and prints `witan migrate storage` or `witan code reindex --rebuild` for each one that needs it. It changes nothing itself.

## [0.56.0] - 2026-12-07

### Added

- `witan lock run <name> -- <cmd>` runs a command under a host-local named
  lock, so parallel workers on one machine take turns at a shared resource
  (e.g. a repo's Docker test stack). The lock is an exclusive file lock under
  `${XDG_STATE_HOME:-~/.local/state}/witan/locks`, released by the kernel when
  its holders exit however they exit. On POSIX the command inherits the lock,
  as with `flock(1)`, so killing only witan, or a command exiting while a
  process it started keeps running, leaves the lock held until that process
  exits. On Windows the command does not inherit it, so killing only witan
  frees the lock while the command may still be running. The command's exit
  code passes through, and SIGINT, SIGTERM and SIGHUP are forwarded to it,
  except that while witan is in the terminal's foreground process group a
  SIGINT is taken as a Ctrl-C the command already got and is not forwarded, so
  a runner should stop it with SIGTERM. `--timeout` gives up after that many
  seconds with exit code 75 without running the command.

- `$WITAN_SESSION_ID` is read ahead of `$CLAUDE_SESSION_ID`, `$PI_SESSION_ID`
  and `$CODEX_SESSION_ID` for a task claim's holder and the CLI proxy's
  `session_id`. A runner sets one per worker slot, so parallel workers under
  one author get distinct claim holders on any harness, including Copilot and
  OpenCode, which export no id of their own. The parked workflow-session
  handle reads it last, after the harness ids, so the Stop hook and the Pi and
  Codex checkpoints still find a handle keyed by the harness id. The MCP
  instructions and the `witan-task` skill say to pass it on claims when set. A
  launch spec's `unset_env` now lists it, and the launcher strips an inherited
  one before it claims.

- `WorkflowSession` records fan-out sessions: `task_slug`, `runner`, `harness`, `mode` (`oneshot`, `resume`, `live`), `harness_session_ref`, `host` and `cwd` (where the harness keeps that session, which a resume needs), `state` (`starting`, `running`, `exited`, `crashed`, `cancelled`), `event_log` (the path of the host-local JSONL log, not its content, secret-scanned since it may be a presigned URI) and `attach_endpoint` (no setter until live sessions exist), all optional. `workflow_session_start` takes them, the new `workflow_session_update` changes a running session's state, harness session ref and event log, and `workflow_session_end` takes a final `state`. A session ended without one keeps the state its runner recorded, so a Stop hook that closes the session first does not wipe it.
- `workflow_session_list(task_slug=...)` and `witan session list --task <tk-slug>` list the sessions that worked a task, with their runner, harness and state.

- `task_record_outcome` (and `witan task outcome`) records how a claimed
  attempt ended: `ready_for_review` with the branch, commits and acceptance
  check output, `needs_human` with the question, or `cannot_proceed` with the
  reason. Only the claim's holder may record it (the exact session, since
  fan-out workers are one person in several sessions), `force` overrides, and
  it ends the claim. The holder and time are kept as `outcome_set_by` and
  `outcome_set_at`. `task_get` and `witan task show` return the outcome, and
  task listings carry `outcome`.

- `witan.harness`: the adapter layer fan-out runners will start workers
  through. `ClaudeAdapter` (`claude -p --output-format stream-json`) and
  `PiAdapter` (`pi -p --mode json`) start a session in a worktree, report the
  harness session id as a `SessionRef`, and resume it on the same host. Each
  normalizes its harness's output into ACP v1 session updates and appends
  them to a per-session JSONL event log, with witan's fields under `_meta`.

### Changed

- A task carrying an outcome waits on a person: `task_ready` and the context
  hook leave it out, and `task_claim` refuses it (`reason: "outcome"`) unless
  forced. `task_release` requeues it and clears the outcome (`cleared_outcome`
  names it), except when releasing to `closed`. A claim or a reopen from
  `closed` clears it too; `task_close` keeps it. A task write queued in the
  journal before an outcome was recorded replays as a comment instead of
  clearing it, including an outcome recorded between replay's read and the
  write: `task_release` and `task_update` take `if_no_outcome_since` and
  refuse (`reason: "outcome_recorded"`) when an outcome landed at or after it.

- The `witan` and `omnigraph-server` images bake omnigraph 0.17.1 and label
  storage format 18 (`edu.mit.ol.omnigraph.internal-schema`), still serving
  from 14. Deployed graphs keep their format: 0.17 never stamps an existing
  graph 18, and `omnigraph upgrade` converts only standalone graphs. A graph a
  0.17 `cluster apply` creates is born at 18, which a 0.16 image cannot open,
  so rolling back to 0.16 after one is created strands it. The HTTP contract
  stays 0.14, and upstream requires the bundled CLI and the server to move
  together. Under 0.17.1 a graph the caller holds no permission on answers
  403, not 0.17.0's 404, so witan-code still reports a policy gap as an
  unreadable graph rather than a missing one.

### Notes

- The `Task` schema gains seven optional `outcome*` properties. A deployed
  graph needs the schema applied before the image that writes them.

## [0.55.0] - 2026-11-25

### Added

- The claim lease length is server configuration: `WITAN_CLAIM_LEASE_SECONDS`,
  or `[claims].lease_seconds` in config.toml, defaulting to 3600. A value that
  is not a positive whole number of seconds fails the server's start.
- A granted `task_claim` returns `lease_seconds`, the lease the server
  enforces, so a client renewing a lease schedules from the server's value.

- A fan-out policy on workflow projects, the data a `witan runner` reads to
  decide where to claim: `fanout_enabled`, `fanout_concurrency` (the cap on
  runner-claimed tasks in flight across all runners, 1 when unset),
  `fanout_harnesses` (any of `claude`, `pi`, `codex`, `copilot`, `opencode`;
  unset allows any) and `fanout_labels` (labels a runner must advertise), with
  `fanout_set_by` recording who last changed it. `workflow_project_create`
  and `workflow_project_update` take all four, and `witan project create` /
  `update` take `--fanout/--no-fanout`, `--fanout-concurrency`,
  `--fanout-harness` and `--fanout-label`. Each field is written by its own
  mutation, so an edit to one cannot turn fan-out back on from a stale read.
- `workflow_project_list(fanout_enabled=True)` and `witan projects --fanout`
  list the active projects with fan-out on. `witan.fanout.FanoutPolicy` reads
  the policy off a project row and `admits` a runner's harnesses and labels;
  a project that never set the policy reads as disabled, so a runner never
  claims from it.

### Changed

- `witan lsp`'s `witan.runTask` (with `claim: false`) and `witan.runProject`
  can now return `handoff: true`, when the editor's environment carries none
  of `WITAN_TARGET`, `CLAUDE_PROJECT_DIR` or `WITAN_REPO`, the server was not
  started with `--target`, and the window has one folder. The check reads the
  editor's environment from witan-core's `CommandContext.editor_environ`
  rather than this process's, which `serve()` has already stripped, so the VS
  Code client offers its Copilot and Claude Code handoffs. Requires witan-core
  0.62.0 or later.

- `witan task run`'s prompt states the lease the claim reported instead of the
  launcher's own 60-minute constant, and `witan project run`'s prompt points
  the agent at `lease_seconds` in its own claim. A launcher talking to a
  deployment no longer tells its agent the wrong lease.

### Notes

- The schema change is additive (five optional `WorkflowProject`
  properties). A deployed graph needs the schema applied before the image
  that writes them.

## [0.54.0] - 2026-11-24

### Added

- `witan.runTask` takes `claim: false`, which returns the unclaimed task spec a
  chat-panel handoff needs. Its prompt has the agent claim the task first.
- A launch spec from `witan.runTask` that took a claim carries `release`, the
  `slug`, `claimed_at` and `uri` to pass `witan.releaseTask` unchanged.

- `docs/editors.md`: setting up `witan lsp` in Neovim 0.12 and in Emacs with
  eglot or lsp-mode, including list commands rendered as quickfix and
  `tabulated-list-mode` buffers and launches run in a terminal, and what each
  editor shows for every feature.

- `task_ready` and `task_list` take `include_unfiled` (default true). `false`
  keeps a repo-scoped read to that repo's own tasks, leaving out the tasks
  filed under no repo.
- `witan lsp`'s `witan.listReadyTasks`, `witan.listProjects` and
  `witan.listMyWork` take `scope` (`repo`, `repo+unfiled` or `all`) or
  `project` (a `wp-` slug, in any repo), and answer with the scope they
  applied. A folder with no git remote answers the `all` and `project`
  scopes (with no tasks for its branch) and refuses the repo scopes. The
  editor guide's Neovim commands take it as an argument, and its Emacs
  commands ask for it under a prefix argument.

- `witan lsp` answers `witan.uiBundle` with the path of the web UI bundle this install ships, for an editor webview to load, and the council plugin declares its share of the web UI's reads so the host can relay them. A relayed read runs with prompts off, as the plugin's own tool calls do. Against a witan-core from before the relay it declares none of them and loads as before.
- The web UI reads through the editor when it runs in a VS Code webview (`src/webview.ts`), and over MCP to its own origin everywhere else. `src/mcp.ts` is still the one module that picks, and the views are unchanged.
- The bundle's scripts and stylesheets name the files they load relative to themselves; only `index.html` names the `/ui/` mount, so a webview can serve the bundle from its own path.

- `witan lsp` answers `witan.listProjectTasks` (`project`, a `wp-` slug): the
  project's open tasks in dependency waves, each with its wave, open blockers
  (in and outside the project), cycle flag, place on the longest chain,
  downstream count and whether `task_ready` returned it. A project names no
  repo, so a folder with no git remote lists it too. The wave rule is
  `witan.waves`, the language server's twin of the web UI's waves view; both
  test suites run the cases in `ui/src/views/waves.cases.json`. The editor
  guide's Neovim `:WitanWaves` and Emacs `witan-waves` list it with a Wave
  column.

### Changed

- `witan.releaseTask` requires `uri` and no longer defaults to the first
  workspace folder. The release has to go through the folder the launch was
  invoked from, because the spec's `cwd` can be another folder that routes to
  a different graph.
- A launch spec that took a claim always has `handoff: false`, from the CLI's
  `--emit-spec` as well as the language server.

- `witan lsp`'s work lists default to the `repo` scope, so a task filed under
  no repo no longer shows among a repo's ready tasks unless the `repo+unfiled`
  scope is asked for. A deployment that predates `include_unfiled` refuses
  the `repo` scope, so against one the lists fall back to `repo+unfiled` and
  answer that scope.

## [0.53.0] - 2026-11-23

### Added

- `witan project run` prompts carry a "Team memories" section: the memories a
  first `task_claim` would surface for each of the first five ready tasks the
  prompt lists, deduplicated and capped at three, each naming the task it
  matched. The lookup goes through `workflow_project_run_memories`, which is
  listed only to witan's CLI, and a failed lookup does not block the launch.
  Each run logs a `witan.memory.surfaced` line with `surface="project_run"`,
  the project, the tasks considered and matched, and the scores.
- `witan task run` and `witan project run` (and the language server's launch
  commands) set a fresh `WITAN_CLIENT_INSTANCE` in the launched agent's
  environment and make the launch claim or memory lookup under it, so the
  agent's later reads join to the surfaced line logged on its behalf.

### Changed

- The `witan` and `omnigraph-server` images bake omnigraph 0.16.0 and label
  storage format 17 (`edu.mit.ol.omnigraph.internal-schema`), still serving
  from 14. Deployed graphs stay at format 16: 0.16 never stamps an existing
  graph 17, and `omnigraph upgrade` refuses cluster graphs. A graph a 0.16
  `cluster apply` creates is born at 17, which a 0.15 image cannot open, so
  rolling back to 0.15 after one is created strands it. The HTTP contract
  stays 0.14.

- The Cedar bundles grant `witan-admin` the two actions 0.16 adds,
  `maintain` (optimize and index builds) and `reclaim` (cleanup), on the
  memory, code and bridge graphs. 0.16 judges a direct maintenance command on
  a cluster graph by the graph's applied policy and denies one that names no
  actor (upstream #1423), so without them the nightly window's every
  `optimize` and `cleanup` is refused.
- The maintenance window passes `OMNIGRAPH_MAINTENANCE_ACTOR` to `optimize`
  and `cleanup` as `--as`, and fails before stopping the server when the
  config directory holds policy bundles and it is unset. The `omnigraph`
  stack's maintenance CronJob has to set it to `svc-witan-admin` before this
  image deploys.

- `witan.memory.surfaced` and `witan.memory.read` lines carry
  `client_instance`, a digest of the calling client process (the proxy's
  `X-Witan-Client-Instance` header, a handshake-era client's `Mcp-Session-Id`,
  or this process under local stdio). `session` falls back to it when the
  caller passes no `session_id`, so a `memory_get` through the proxy no
  longer logs a null session.
- `witan.memory.read` lines carry `bulk`, true from the 20th call to one read
  surface by one actor's one client process within a minute, or the 100th by
  one actor across all their clients, so a scripted sweep can be left out of
  a measurement without filtering it by hand.
- Requires witan-core 0.61.0 for `witan_core.client_instance`.

## [0.52.0] - 2026-11-23

### Added

- `witan task run --emit-spec` and `witan project run --emit-spec` print a JSON
  launch spec (`version`, `kind`, `slug`, `launchable`, `argv`, `cwd`, `env`,
  `unset_env`, `handoff`, `prompt`, `agent`, `model`, `claim`) instead of
  launching, for an editor or other launcher to run (ADR 0012, "3. The launch
  contract"). A refusal (`not_found`, `no_workspace`, `target_mismatch`, or a
  refused claim passed through as `claim`) prints a spec with
  `launchable: false` and no `argv`, and exits 1. `target_mismatch` (with the
  matched name in `target`) means the launcher used the local store, but an
  agent started in the launch folder would match a named target, so it would
  not find the task it was handed; nothing is claimed. `build_launch_spec` in `witan.cli.run_helpers` returns
  the same spec as data, with no console output, for the language server.
- `task_release` takes `if_claimed_at`: it releases only when the task is still
  `in_progress` under the claim taken at that instant, and otherwise returns
  `reason: "claim_changed"`. `force` does not lift it. A launcher uses it to
  give back the claim of a launch that failed without releasing a claim the
  launched agent has since renewed. `witan task release --if-claimed-at` passes
  it from the command line.

- `witan lsp` runs the witan language server on stdio for an editor to start (ADR 0012). It needs the new `lsp` extra (`uv tool install 'witan-council[lsp]'`). witan-council registers a plugin under `witan.lsp.plugins` that provides no features yet; it routes each workspace folder through the CLI's own dispatch, a `RemoteServerProxy` for a deployed target and the local store behind `local_server`'s guard otherwise.
- `config.load`, `load_remote_config` and `diagnose_local_dispatch` take `project_path=`, which routes by that checkout instead of the process's.

- `witan run` takes `--emit-spec` and `--force`, the same as `witan task run`.
  `witan run <slug> --emit-spec` prints the same JSON launch spec as
  `witan task run <slug> --emit-spec`, since both build it through
  `build_launch_spec`.

- The witan-council language-server plugin provides its features (ADR 0012's feature map). A memory whose `symbol_refs` names a symbol the code graph no longer has gets an Information diagnostic on the first line of that file, listing the memory and its rename candidates. Hover on a symbol lists the tasks and memories whose `symbol_refs` name it, with their titles as escaped plain text; it needs a plugin that resolves positions to symbols, and is off without one. Commands: `witan.listStaleRefs` (every ref that is not live, including those whose file is gone), `witan.listReadyTasks`, `witan.listProjects`, `witan.listMyWork`, `witan.runTask` and `witan.runProject` (the launch spec, built in-process, with `handoff` always false because `serve()` has already dropped the overrides the check looks for; the server never starts the agent), and `witan.releaseTask` (fenced on the spec's `claim.claimed_at`, never forced). Each takes one object argument, with `uri` naming the workspace folder (or a file in it) it applies to.

### Changed

- `witan task run` claims bare. It hides every agent-session id variable
  (`CLAUDE_SESSION_ID`, `PI_SESSION_ID`, `CODEX_SESSION_ID`) from its own
  environment while claiming, so run from inside an agent session it no
  longer claims as that session; the launched agent's first renewal records
  its own. The launched agent, including the one the picker's consolidated
  mode starts, no longer inherits those variables, `CLAUDE_PROJECT_DIR` or
  `WITAN_REPO`, and gets `WITAN_TARGET` pinned to the target the claim was
  taken in (or unset, for the local store).
- `witan task run` and `witan project run` refuse when the current directory
  is not a checkout of the task's repo (or one of the project's repos), before
  claiming. A task or project with no repo runs anywhere. `--dry-run` skips
  the check.
- `witan task run` no longer offers to steal a held task at the terminal; it
  reports the holder and `--force` takes the claim. The question would have
  landed on stdout ahead of `--emit-spec`'s JSON.
- The open-blockers warning `witan task run` prints goes to stderr.

- Requires witan-core 0.59.0.

- The CLI's local-store guard lets `task_for_branch` read the local store, as it already did `task_ready`.
- The local-store guard refuses a write with `LocalWriteRefused`, a `SystemExit` that carries its explanation as `message`, so the language server can fail the editor's request with that text instead of an exit code. The CLI still exits 1.

- The language-server plugin escapes teammate-written text in hovers with witan-core's `escape_markdown` instead of its own copy, and `witan.lsp_plugin.plain` is gone. Hover output is unchanged. Requires witan-core 0.60.1.

## [0.51.0] - 2026-11-18

### Added

- `memory_stale_refs` takes `include_superseded` (default `False`) to check
  superseded memories' `symbol_refs` as well. The default call still checks
  current memories only.
- The web UI's Memory view passes `include_superseded` where its list can hold
  superseded memories (a topic page, or "Show superseded"), so a superseded
  memory citing a missing symbol is marked stale there instead of being
  labelled unchecked. The memory panel shows its missing refs the same way.

### Changed

- A Topic name (and so its slug) is scanned under the strictest policy across
  the base `[scan]` config and every `[scan.overlay]` table
  (`ScanConfig.strictest()`), since a Topic is shared across repos. One repo's
  overlay can now redact, and so merge, Topic names other repos share.

- Task titles read on their own. The witan-task skill and the `task_create`
  `title` parameter say not to prefix a title with a spec or plan label
  (`A3:`, `Phase 1:`, `Cohort 4:`) and to cite the spec section by name in the
  description instead. Those prefixes reached ready-work lists and session
  context, where a reader from another repo has no way to resolve them.
- The witan-project-tracker skill says how to write a `spec`-phase document so
  it can be cited from elsewhere: headings that say what each section decides,
  and citations that name the section and link it rather than giving "§4" or
  "D3" alone.
- The same guidance reaches every other title surface: `task_update`,
  `workflow_project_create`, `workflow_project_update`, `memory_store`, and
  `witan task create`/`update` and `witan project create` on the CLI. Each
  used to describe a title as a "short label" or "short name".
- The witan-project-tracker and witan-task skills, and the
  `workflow_session_end` `summary` parameter, say to name a task by its title
  and PR rather than its slug or the slug's hex suffix ("blocked on b5c4a8"),
  and to put a decision to the user as the choice itself with a
  recommendation rather than as "decide D3".
- A session summary the Stop hook writes lists each task and memory as its
  title followed by its slug in parentheses, rather than slug first.
  `memory_update`'s `title` parameter gets the same guidance as `memory_store`.

### Fixed

- A memory's `tags` are now scanned on `memory_store` and `memory_update`, and
  a Topic's slug is built from its name as the scanner stores it, so PII in a
  tag survives in neither the memory nor the `tp-` slug. Every topic lookup
  (`recall(topic=...)`, `memory_link` to a `name:kind` spec, the tag sync in
  `memory_update`, `witan migrate topics`) builds the slug the same way, so
  reads find what writes keyed. Names that redact to the same text now share
  one Topic (two email tags are both `tp-topic-redacted-email`), a tag whose
  scan fails gets no Topic, and a secret in a tag now refuses the write, as it
  does in a title. An update that omits `tags` links the Topics of the tags as
  stored, so a legacy tag the update redacts is still findable. Reusing an
  existing Topic still runs the Topic name's scan, so a name the policy now
  blocks refuses instead of linking to a Topic keyed on an older redaction.
  Existing
  Topics are not re-keyed; an existing memory's tags are scanned the next time
  it is updated.

## [0.50.0] - 2026-11-17

### Added

- `witan memory import --map=<project-dir>=<repo-uri>` gives a project its
  repo in place of resolving it from disk, so memories of a deleted or moved
  checkout can be imported. `<project-dir>` is the project as the unresolved
  report names it (a Claude Code project directory, a Codex cwd, a Copilot
  workspace folder) or the absolute path it stood for. The repo is
  canonicalised like any explicit `repo` and must be a remote URI; a `--map`
  that names no project, or gives one project two repos, is refused.

- The web UI's Memory view marks a memory whose `symbol_refs` cite a symbol
  the code graph no longer has (`memory_stale_refs`), with a "Stale refs only"
  filter, and the memory panel shows each ref as missing (with same-named
  candidates) or unchecked (with the reason). A ref that could not be checked,
  e.g. in a repo nobody indexed, is counted above the list and never marked
  stale. `memory_stale_refs` checks current memories only, so where the view
  shows superseded ones (a topic, or "Show superseded") it says they are
  unchecked. `memory_stale_refs` joins the UI's bound read set, so the deployed
  page's read-only token may call it (ADR 0011, 2026-11-13 amendment).

- A pluggable prompt-injection classifier slot. Name a provider (a
  `witan.classifiers` entry point or a `module:Attr` path) and its model in
  `[screen]` or `WITAN_SCREEN_PROVIDER`/`WITAN_SCREEN_MODEL`, and memory, task
  and task-comment writes are classified at the `change()` choke point, with
  the verdict, classifier version and a digest of the screened text stored on
  the record. witan ships no provider, so this is off by default. Classifier
  output is parsed fail-closed: anything but `{"decision":"clean"}` or
  `{"decision":"flagged"}` resolves to `flagged`. Long text is classified in
  chunks and stops at the first flag; text needing more than 16 classifier
  calls is stored flagged ("too long to screen") without one.
- `memory_get`, `task_get` (and each of its comments) and the memories a first
  `task_claim` surfaces carry a `screening` value. A record with no verdict for
  its current text reads as `unscreened` with a "[NOT security-screened ...]"
  notice. A flagged label names only reasons witan wrote itself; the
  classifier's own reason stays in `screen_reason` for operators. `witan task
  show` and the `witan run` launch prompt print the notices too.

- Every tool carries MCP annotations: `readOnlyHint` on reads, and on writes
  `destructiveHint` (true for deletes, closes, merges, field overwrites,
  rewritten memory links and session summaries, phase advances, and link
  removal) plus
  `idempotentHint` where a repeat changes nothing more.
  Clients can auto-approve the reads. `witan serve` against a deployed target
  republishes the deployment's annotations.

### Changed

- Tool and parameter descriptions are cut to what an agent needs to choose a
  value. Text several tools repeated (the agent session id, `session_slug`,
  `assignee`, slug prefixes, `ui_url`, `live_pr`, `lease_expired`, write
  contention) now lives once in the server instructions. The agent-facing
  manifest drops from 94,561 to 62,355 characters.

### Fixed

- `memory_stale_refs` (`witan memory stale-refs`) decides liveness with witan-code's exact-id lookup, `code_find_definition(symbol_id=...)`, instead of reading the ref's file and falling back to a name lookup capped at 50 rows. The file read resolves a relative path against the cwd when a same-named file exists there, so a live symbol whose name also repeated past the cap read as missing. The name lookup now supplies `candidates` for a missing ref, and still counts the ref live when it returns the ref's own id, since a reindex deletes and reloads a file's rows as separate writes and the exact lookup can land between them. This needs a witan-code with that parameter; against an older one every indexed ref reports `unknown` ("definition lookup failed") rather than a wrong verdict.
- `recall(memory=...)` fills each symbol's `definition` from the same exact-id lookup instead of a name lookup. A ref whose name repeated past the 50-row cap got no definition, or another file's symbol of that name; a ref that no longer exists now gets no `definition` rather than its same-named symbols elsewhere. Against an older witan-code, no symbol gets a `definition`.

- A slug is now built from the title as the write-path scanner stores it, so
  PII redacted out of a title no longer survives in the slug (the node's
  permanent key). This covers `memory_store`, `task_create`,
  `workflow_project_create` and `task_comment`, whose slug comes from the
  comment body. Building the slug fails closed: when its scan cannot complete
  (a scanner raises under either `on_scanner_error` setting, or the write has
  no scan mapping), the slug is built from the placeholder `unscanned`
  instead of the raw text, and `witan.scan.slug_unscanned` is logged.
  Existing slugs are unchanged.

- A repo-scoped `task_search` returns its unscoped (`repo=None`) matches
  however many matches in other repos outrank them. The unscoped half was
  picked out of the all-repos read after that read's cap, so 20 better
  matches elsewhere (10,000 with a `limit` above 20) left it empty. It now
  reads through its own query pair with a repo-null predicate. The `assignee`
  filter also moved into the query, ahead of the same cap, and selects only
  that holder and its `#<session>` qualifiers, so tasks held by identities
  that merely contain it (`xagentA` for `agentA`) cannot fill the cap.

- `witan serve` against a deployed target sent no server instructions, so
  every "see instructions" in a tool description pointed at nothing. It now
  sends them, and appends witan-code's instructions when it mounts the
  `code_*` tools, which `mount` alone dropped.

- `memory_store`, `task_create`, `workflow_project_create` and `task_comment`
  no longer fail with `AttributeError` when a screening classifier is
  configured. Building a slug asks the installed write guard for the text it
  will store, and neither the Screener nor the chain of a scan guard plus a
  Screener could answer.

### Notes

- Schema change: four nullable `screen_*` properties on `Memory`, `Task` and
  `TaskComment`, and the memory, task and comment insert/update mutations write
  them. A deployed graph needs `schema.pg` applied (the pulumi-omnigraph
  deploy) before this image rolls out, or every memory and task write fails
  on the unknown property. Local stores re-apply it on startup.

## [0.49.0] - 2026-11-13

### Added

- A first `task_claim` (not a renewal) returns `overlaps`: other in-flight
  tasks (`in_progress` with a live lease) whose `symbol_refs` share a symbol or
  a file with the claimed task's, shared symbols first. It is advisory and never
  refuses the claim, and a failed lookup returns an empty list rather than
  failing it. Each first claim logs a `witan.claim.overlaps` line with the
  count, so the share of claims that found one is countable. `witan task claim`
  prints them, and `witan task run` puts them in the launched agent's prompt.

- `witan session-checkpoint` (the Stop hook) now closes a session it auto-closes
  with a summary built from what the session recorded: tasks in the project it
  claimed or closed, memories it stored, its branch and commits since the session started,
  and uncommitted files. That summary is what `workflow_project_status` shows
  as the next session's handoff, which used to be a fixed placeholder. A
  session with no activity gets a one-line "no recorded activity" summary, and
  the placeholder is kept only when a read failed and nothing else was found.
  The reads share an 8-second budget, so they and a slow deployed write still
  fit in the hook's 60-second timeout; a read past the budget is abandoned and
  the session closes with the placeholder.
- `workflow_project_memories` takes `session`, a `ws-` slug, to return only the
  memories that one session produced in a single query.

- `witan memory import` reads the memory coding agents keep on disk (Claude
  Code's auto memory, Codex's memories and Copilot Chat's repository memory,
  located through agent-config-kit's platform registry) and reports each
  memory's kind, the repo its project resolves to, and whether the graph
  already holds it. It reads every detected agent by default, `--harness`
  picks some, and an agent with no memory store, or an empty one, is named in
  the output. It writes nothing unless `--confirm` is passed with `--select`
  or `--all`, and every write goes through `memory_store`, so the secret and
  PII scan applies. `user` memories are skipped unless named exactly in
  `--select`, and a project that does not resolve to a single git checkout
  with a remote is reported as unresolved.
  `witan memory` is now a command group; `witan memory [QUERY]` still
  searches and lists as before.

- `memory_stale_refs` (and `witan memory stale-refs`) resolves every current
  memory's `symbol_refs` against witan-code and lists the memories with a ref
  that is `missing` (its repo is indexed and the symbol is not) or `unknown`
  (not a symbol id, the repo is not indexed or its store is unreadable, or
  witan-code is unreachable). It only reports. A missing ref carries
  `candidates`, the indexed symbols with the same name, since a move or
  rename leaves the memory true.

- `task_search` takes `limit` (default 20, at most 10,000). Agents were
  passing it and getting a validation error. A limit above 20 reads through
  the uncapped search queries, since the default pair caps each half at 20 in
  the query. Those queries apply `status` and `repo` (and the project
  queries `status`) before their own cap, so matches outside the requested
  scope cannot crowd out the ones inside it. `witan tasks QUERY` does not send
  `limit` yet, so it keeps working against a deployment that predates the
  parameter, and `--limit` does not apply to a search.

- `witan trace mine <slug>` prints a completed trace's material to mine, and
  with `--proposals <file.json>` creates the pattern and lesson memories,
  each under the current repo unless it names a `repo` or sets `all_repos`.
  `witan trace annotate <slug> --lesson … --pattern …` records memories already
  written. Both accept the `wp-` or `wt-` slug.

### Changed

- Requires witan-core 0.56.0. 0.55.0 added `witan_core.timeutil.parse_timestamp`,
  which replaces eight local copies of the same naive-as-UTC timestamp parse,
  and 0.56.0's remote proxy stops sending the detected repo beside
  `all_repos`, which this server now refuses.

- witan-council requires agent-config-kit 0.15 or later.

- **BREAKING: `task_comment`'s `text` parameter is now `body`, and `witan task
  comment`'s `--text` flag is now `--body`.** `body` was the name agents
  guessed (48 wrong-parameter errors in about 30 days of transcripts), and it
  is the field name `task_get` already returns comments under. No alias is
  kept, so a client and the deployment it talks to must both be on this
  version or both be older. A mismatch either way fails with a validation
  error, and that includes a `task_comment` queued in the offline journal and
  replayed across the upgrade, which replay drops as refused (with a logged
  warning). When an older client replays a queued task write that no longer
  applies, it posts a conflict note on the task with `text`, which an
  upgraded deployment refuses too, so replay reports that write as lost.
- `workflow_session_end`'s `session_slug` description now says it is the `ws-`
  slug from `workflow_session_start` and not the agent's own session id, which
  agents were passing as `session_id`.

- `claim_authorship`, `store_merge`, `workflow_trace_list`,
  `workflow_trace_get`, `workflow_trace_annotate` and `workflow_trace_mine` are
  no longer in an agent's `tools/list`, over stdio or on the deployment. Agents
  called them a handful of times in 30 days, but ToolSearch loaded
  `claim_authorship` in 83 sessions and `store_merge` in 57. They stay callable
  by name and are listed to witan's own remote proxy (by its `clientInfo`),
  because that is how `witan migrate merge`, `witan migrate claim-authorship`,
  `witan traces` and `witan trace` reach a deployed graph. `witan serve`
  against a deployment no longer republishes them. A CLI on a witan-core older
  than 0.53.0 does not identify itself as the proxy, so against an upgraded
  deployment those commands report that the tool does not exist until the CLI
  is upgraded.

- BREAKING: `repo=""` no longer means "every repo". The most common malformed witan tool call in agent transcripts is an empty value for `repo` (`"repo": }`), which the client rejects before it is sent, and the documented empty-string sentinel is the suspected cause. Every tool that could span repos now takes `all_repos=True` for that: `memory_search`, `memory_list`, `memory_contradictions`, `recall`, `task_list`, `task_search`, `task_ready`, `workflow_project_list`, `workflow_project_search` and `workflow_trace_list`. On `memory_store`, `task_create` and `workflow_session_start`, `all_repos=True` files the row under no repo (what `repo=""` did there), and so does `all_repos: true` on a `workflow_trace_mine` pattern or lesson proposal. An empty `repo` is refused with an error naming `all_repos`, as is `repo` together with `all_repos`. `task_claim` and `task_for_branch` refuse an empty `repo` but take no `all_repos`, because they use `repo` only to key a branch. `memory_update` and `task_update` refuse an empty `repo` rather than storing `""` as the row's repo.
- The `witan` CLI's `--all-repos` sends `all_repos=True`, and the web UI sends `all_repos: true` where its repo filter is "All repos".
- An un-upgraded remote-proxy client is refused on any call that sends `repo=""`, including `witan` CLI `--all-repos` before this release. Its `all_repos=True` calls are refused too, because an older witan-core proxy injects the detected repo beside the flag. Upgrade witan-council and witan-core together.

### Removed

- Breaking: `task_unlink` is gone. Pass `remove=True` to `task_link`, with the
  same `from_slug`, `to_slug` and `kind`, to remove a link. The result and the
  `blocked_by`/`parent_slug` resync are unchanged. `witan task unlink` still
  works and calls it.
- Breaking: `workflow_project_search` is gone. Pass `query` to
  `workflow_project_list` for the same BM25 search over title and description,
  ranked and capped at 20. Its `repo`, `status`, `phase` and `ready` filters
  apply to the matches.
- Breaking: `workflow_project_block`, `workflow_project_unblock` and
  `workflow_project_get_blockers` are gone. Call `workflow_project_update` on
  the blocked project with `add_blocked_by=[<blocker>]` or
  `remove_blocked_by=[<blocker>]`, the same shape as `add_repos`/`remove_repos`.
  A self-block now raises `ValueError` instead of returning `linked: false`.
  `workflow_project_get` gains a `blockers` list with each blocker's `slug`,
  `title`, `status` and `phase`, the fields `witan project show` read from
  `get_blockers`. `witan project block`/`unblock` keep their names.
- Breaking: `topic_get`, `symbol_context`, `memory_neighbors`,
  `memory_symbols` and `memory_for_contract` are gone; each is now a `recall`
  seed. A seed that has something to say about itself adds a section to the
  result, present only when its argument was passed:
  - `topic_get(topic)` is `recall(topic=…)`. Its `topic` section is the Topic
    node, or `null` for none.
  - `symbol_context(symbol_id)` is `recall(symbol_id=…)`. Its `symbol`
    section lists the tasks.
  - `memory_neighbors(slug)` and `memory_symbols(slug)` are
    `recall(memory=slug)`. Its `memory` section holds `neighbors` (every edge
    kind, each with its `edge` properties) and `symbols`. The `kinds` filter
    is gone; read the kinds you want from the result.
  - `memory_for_contract(key_norm, kind)` is
    `recall(contract=key_norm, contract_kind=kind)`. Its `contract` section
    holds the Topic and the witan-code `bindings`.

  The memories come back in recall's ranked list. Pass `hops=0`,
  `include_superseded=True` and a high `limit` to get exactly the set the old
  tool returned, with nothing expanded in or pruned out (it is still ranked
  rather than in store order). The web UI's memory panel
  and topic page read through `recall` now.

### Fixed

- `recall`'s description said embeddings were deferred behind
  `WITAN_EMBED_ENABLED`. Nothing reads that variable, so it now says embeddings
  are not implemented and `recall` seeds from BM25 only.

- `task_close` now refuses, writing nothing, while another person holds a live
  claim on the task, and answers with `held_by` and a `remedy` naming
  `witan task close <slug> --force`. A worker whose lease lapsed and whose task
  was taken over could close the new holder's work when it finished late, and
  unblock its dependents with it. A claim held by any session of the closer's
  own identity, an expired lease, and a task with no named holder close as
  before. `task_update(status="closed")` gets the same check, so it is not a
  way around it. Both take `force`, `task_close` takes `assignee` for a claim
  made under an explicit name, and `witan task close` / `witan task update`
  take `--force` and exit 1 on a refusal.
- A task write queued in the journal with `force` (e.g. `witan task close
  --force` during an outage) now replays over another person's claim instead
  of being turned into a comment.
- A queued `task_close` or `task_update(status="closed")` that the server
  refuses on replay, because someone claimed the task after replay checked its
  holder, now becomes a comment on the task naming the new holder, as a
  conflict found before the write does. Replay used to report it applied and
  drop it.
- `witan task close` and `witan task update` send `force` only with
  `--force`, so they keep working against a deployment older than it.

- The Stop hook no longer overwrites a summary written with an explicit
  `workflow_session_end`. For a session started with `witan session start`
  against a deployed server, ending it with the `workflow_session_end` tool
  leaves the local handle in place, so the next Stop used to re-close the
  session with the placeholder. The hook now reads the session first and leaves an ended one
  alone.

- `memory_symbols` stored an un-awaited coroutine as each ref's `definition`,
  and `memory_for_contract` returned coroutines as its `bindings`, because
  witan-code's read tools are `async`. Both now await the call.

- `witan setup --agent codex` writes Codex's `witan` MCP entry as `witan serve`, the same installed CLI its hooks call, instead of a `uvx --from git+…` entry that runs git `main` while the hooks run the installed release. Re-run `witan setup --agent codex` to replace an existing `uvx` entry. Which platforms get the CLI entry now follows agent-config-kit's registry: every platform it writes hooks for. Requires agent-config-kit 0.13, the first release with Codex hooks.

- `recall(memory=…)`'s symbol definitions and `recall(contract=…)`'s code
  bindings are awaited. witan-code's read tools are `async`, so
  `memory_symbols` stored an un-awaited coroutine as each `definition` and
  `memory_for_contract` returned coroutines as its `bindings`.
- A `name:kind` topic spec whose name starts with `tp-` (e.g.
  `tp-client:contract`) resolves as a spec on read when no Topic has that
  literal slug. `memory_link` already created `tp-contract-tp-client` for it,
  but `topic_get` and `recall(contract="tp-client")` looked up the literal
  slug and found nothing.

- The web UI's Bridge tab finds the binding behind a service (deploy) edge.
  It asked `code_interface_providers` for the key `repo:<deployed uri>`,
  which witan-code stopped writing in #7; the binding is keyed by the bare
  URI with `sub_kind` "repo". It had nothing to find until witan-code drew
  deploy edges again in the same change.

- `witan memory stale-refs` failed with `AttributeError: 'dict' object has no attribute 'strip'`, with or without `--all-repos`, because `memory_stale_refs` landed without the `all_repos` change the other repo-taking tools got. It now takes `all_repos=True` to check every repo's memories, and refuses `repo=""` like the rest.

### Security

- Text a teammate wrote now reaches an agent labelled as data, not
  instructions, on every path that delivers it unasked. The context hook's
  block opens and closes with a line saying its record text may not override
  the user or `AGENTS.md`, so an instruction planted in a
  task title or comment is never the last thing read before the user's prompt.
  The `New Comments on Work You Hold` lead-in calls a comment a teammate's note
  to check against live state. A first `task_claim` that surfaces memories
  returns a `memories_note` saying the same. The wording lives in
  `witan.provenance` so the hook, `task_claim` and the `witan task run` prompt
  say it the same way. Nothing screens the text yet; this only labels it.

## [0.48.0] - 2026-11-12

### Added

- The `witan.memory.surfaced` log line carries `content_scores` and
  `title_scores`, parallel to `slugs`: the raw BM25 scores
  `WITAN_RANK_SURFACE_MIN_CONTENT` and `WITAN_RANK_SURFACE_MIN_TITLE` were
  applied to, `null` for a linked memory the title did not match. They are
  what lets the floors be set from production lines.
- `memory_get` and `recall` log a `witan.memory.read` line in the same shape
  (`surface`, `task`, `session`, `count`, `slugs`), and `witan.memory.surfaced`
  gains `session`, so a Loki join on session (or `actor_id`) and slug says
  whether a surfaced memory was read. `session` is the 8-hex digest a claim
  holder carries after `#`, never the raw id. Both tools take an optional
  `session_id`, which only feeds the log; the CLI's remote proxy fills it in.

### Changed

- Under `--output-format json|toml|yaml`, the table commands print the records
  behind the table instead of its display cells, still inside the
  `{title, rows}` envelope. This breaks scripts that parse the old shape.
  Empty values are `null` in JSON and YAML and omitted in TOML, where they
  used to be `""`, and every row carries the fields the table does not show.
  The fields whose type or name changes:
  - `tasks`: `repo` is the full URI (`null` when unscoped) rather than
    `org/name`; `blocked_by` is a list (`null` when none) rather than a
    comma-joined string. Rows for `witan tasks <query>` come from
    `task_search` and carry no `blocked_by`, as before.
  - `projects`: `repos` is a list of full URIs rather than a comma-joined
    string of `org/name`.
  - `traces`: `repos` likewise; `sessions` is `session_count`, and `mined`
    (`"2p/1l"`) is the `patterns_slug` and `lessons_slug` lists (`null`
    when empty).
  - `memory`: `repo` is `null` rather than `""` for an unscoped memory. A
    listing outside a repo with no `--all-repos` gets `memory_list`'s slim
    rows, which carry only `slug`, `kind`, `title` and `tags`.
  - `target list`: `cur` (`"*"`) is a boolean `current`, and `matches` is the
    `match_orgs`, `match_repos`, `match_hosts` and `match_paths` lists. Each
    row carries every key in the target's table, including witan-code's
    (`code_server`, `code_transport`, `index_role`, ...), except `token` and
    `code_token`.
  - `scan test`: `span` (`"4-24"`) is the integers `start` and `end`, and
    `suppressed` is `null` rather than `""` when a finding is not allowlisted.
  - `journal list`: `args` is an object rather than a JSON-encoded string, and
    each row adds `context`.

  `scan rules` and `journal replay` already printed their data and are
  unchanged. `witan code repos|symbols|stitch` still print display cells.

### Fixed

- A remote failure or refusal caught by the `witan` entrypoint (an unreachable
  deployment, a Cedar denial, a missing tool, a local `Refusal`) now prints to
  stderr. It went to stdout, so under `--output-format json|toml|yaml` a
  consumer parsing stdout got a sentence instead of a document. This also
  covers `witan code …`, which runs under this entrypoint rather than
  witan-code's own.

- Error messages and notices keep a long path on one line.
  Rich hard-wrapped them at 80 columns when no standard stream is a
  terminal (an agent's shell, a CI job), which put a newline inside any
  longer path. Tables still wrap to the width.
  Red error prints outside `witan target` now go through `print_error`,
  so they are escaped too, and the local-store notice no longer drops
  the `[name]` of the matched target.

- More CLI errors now print to stderr: a misconfigured remote, a config that
  will not load (`witan task run`), `No task ...` from `task close` and the
  other task and project commands that still printed it to stdout, and a
  refused `witan migrate merge`, including the accounting printed after a merge
  that failed part-way. They went to stdout, so under
  `--output-format json|toml|yaml` a consumer parsing stdout got a sentence
  instead of a document, and a redirected `migrate merge` log kept the totals
  but not the error that explained them.

## [0.47.0] - 2026-11-12

### Changed

- Raised the `witan-core` floor to `>=0.51.1`, which pins omnigraph 0.14
  (storage format 16) and speaks HTTP contract 0.14 or 0.13, whichever the
  server stamps. A 0.14 data tier refuses an older client's requests.
- The `witan` image bakes the omnigraph 0.14.0 CLI and labels itself
  `edu.mit.ol.omnigraph.internal-schema=16`. The `omnigraph-server` image
  ships the 0.14.0 server with the patched CLI (`OMNIGRAPH_CLI_SOURCE=patched`)
  so its entrypoint and maintenance scripts can still reach the S3 cluster
  root.

- A deployment's per-actor omnigraph client asserts its actor to the data
  tier (`Omnigraph-If-Actor`), so on omnigraph 0.14 a token mapped to the
  wrong actor is refused instead of writing under someone else's name.

- The `witan` and `omnigraph-server` images bake omnigraph 0.15.0. Storage
  format (16) and HTTP contract (0.14) are unchanged. The `omnigraph-server`
  image takes the release CLI again instead of building the patched one,
  because 0.15 accepts an inline `s3://` cluster root (upstream #1189) and
  lists `cleanup` versions (upstream #1188), the two changes the patch
  backported. Its `edu.mit.ol.omnigraph.cli-source` label is gone. This
  supersedes the patched-CLI note in the 0.14 pin's entry.

- `witan migrate topics` also stamps the Tagged edges written before edge
  properties existed. An unstamped edge whose topic one of the memory's tags
  derives is rewritten as `inferred` (role `tag`), so `recall` weights the
  topic-sibling hop on graphs older than 0.33.0. Unstamped edges no tag
  derives, and memory-to-memory edges, are left as they are.

- `task_create`'s `similar` check searches every repo with the title plus the
  start of the description, and each hit carries its `repo`. Replayed against
  42 tasks closed as duplicates in production, the original reached the top 3
  for 40 of them, up from 36 with the title alone in the caller's repo.

### Fixed

- `task_claim` with a `session_id` renews a live claim held under the
  caller's own bare identity instead of refusing it as `held`, and records the
  session on it. `witan task run` claims before launch with no session id, so
  the launched agent could not renew its own claim the way the witan-task
  skill says to. The `witan task run` prompt now asks for the session id on
  renewal too.

- `--help` shows every parameter's description. Most commands documented
  parameters as `name: text` on one line, which cyclopts' numpydoc parser
  reads as a parameter type, so `--help` printed nothing for them or only
  the wrapped continuation line (e.g. `--remove-repo  after additions.`).

- A deployment no longer tells a caller to run `witan migrate schema` when its
  graph is missing an edge property or the `TaskComment` type. That command
  calls `apply_schema`, which the remote CLI refuses, so the hint was a dead
  end in exactly the case it fires. A deployment now says the schema ships in
  the omnigraph-server image and is applied when that image is deployed.

- `witan migrate schema` against a served graph now refuses up front with the
  path that works: omnigraph changes a served graph's schema only through
  `cluster apply`, which omnigraph-server runs on every start, so deploy or
  restart omnigraph-server. With an omnigraph 0.14+ CLI it used to fail on
  plain HTTP to a non-loopback server, which pointed at TLS, a fix that would
  still have been refused.

### Security

- A token issued to the web UI's Keycloak client (`WITAN_UI_OIDC_CLIENT_ID`,
  read from the token's client id, which Keycloak sets as `azp`) can call only
  the UI's bound read tools (ADR 0011 §3), and `tools/list` shows it only
  those. It could previously call every tool, so a script injected into the
  deployed page could write to the shared graph as the person viewing it.
  Other clients keep every tool. A call to a tool that does not exist now
  fails as "not found or not authorized".

## [0.46.0] - 2026-11-02

### Added

- `task_create`, `task_get`, `workflow_project_create` and
  `workflow_project_get` return `ui_url`, the link that opens the task or
  project in the web UI, when the deployment serves one
  (`WITAN_OIDC_RESOURCE_URL`, `WITAN_UI_OIDC_CLIENT_ID` and a built bundle). A
  local server returns none. The `witan-task` skill tells agents to hand over
  that link instead of building one.

- A first `task_claim` returns `memories`: up to three the task links to
  (`Addresses` or a shared `symbol_refs` entry) or its title closely matches,
  each with its author and an excerpt. `witan task run` puts that list in the
  prompt, labelled as teammates' notes, so a session reads what the team has
  learned without anyone deciding to look. A title match needs a hit in both the
  memory's title and its content, above raw BM25 floors
  (`WITAN_RANK_SURFACE_MIN_CONTENT`, `WITAN_RANK_SURFACE_MIN_TITLE`), because a
  task title as a plain search returns mostly noise.
- Every first claim logs `witan.memory.surfaced` with how many memories it
  carried, including none.

### Changed

- Every omnigraph command witan builds itself (`schema apply`, `upgrade`,
  `snapshot`, `export`, `load` in `witan migrate storage`, and the export in
  `witan migrate merge`) addresses its store with `store_cli_args`, so it
  takes `--target` on omnigraph 0.14 and `--store` before it. 0.14 removed
  the positional store URI from `schema apply` and `upgrade`. `init` passes
  the generated operator config on 0.14 (`init_cli_args`).
- `witan migrate merge` decides whether a store is the configured one by its
  resolved server and graph (`store_address`) rather than by comparing CLI
  flags, which now depend on the binary.
- `config/operator-config.example.yaml` is the omnigraph 0.14 format (a
  `direct` target and `defaults.target`, with a commented server target). It
  documents running the CLI by hand; witan passes its own generated operator
  config on 0.14 and does not read this file.
- Raised the `witan-core` floor to `>=0.48` for `store_address` and
  `store_cli_args(..., binary=)`.

- The remote merge (`witan migrate merge` against a deployment) exports its
  source store through `OmnigraphClient.export_to` instead of its own
  `omnigraph export` subprocess. A source on a deployed omnigraph-server now
  goes over the pooled HTTP transport, which the 0.14 CLI's refusal of
  plain-http server targets would otherwise have broken, and every source rides
  the shared retry policy.

- `recall` and `memory_search` cap the total `content` in a result, so a default
  call fits in a tool response. The best-ranked memories stay whole. Past the
  budget a memory's `content` is cut to an excerpt and it gains
  `content_truncated` and `content_chars`; `memory_get` returns the full text.

- `recall(task=...)` also seeds from the task's title with the same match. It
  previously found nothing for a task with no links or `symbol_refs`. Memories
  linked by `Addresses` or `symbol_refs` now score above those matches on
  relevance, though recency, corroboration and confidence still count.

### Fixed

- `recall` no longer makes an omnigraph read per memory, which is what made it
  take minutes on a deployed graph. It read every expansion relation once per
  seed and every candidate once by slug, so a query that reached about 900
  memories to return 5 made 1,128 reads. Expansion and scoring now read `$slugs`
  lists, 200 slugs to a read, and `content` is read only for the memories being
  returned. Which memories rank where is unchanged.

## [0.45.0] - 2026-10-27

### Added

- The `witan-project-tracker` skill has an "Advancing a Project" section for
  "advance the X project": a sequential loop that first reconciles your
  in-progress tasks against their PRs' live state, then claims, implements,
  reviews and opens a PR for ready tasks one at a time. Merging follows the
  autonomy envelope. A task closes only on evidence checked in that session
  and quoted in its resolution (a merged PR, plus the release or rollout when
  the done-when needs one). A task whose done-when needs a human step, or
  that hits a reserved decision, is held with a `checkpoint blocked:` comment
  while the loop works the rest, and the loop stops with one numbered list of
  decisions, each with a recommendation.

- `task_get` and `workflow_project_get` add `live_pr` when the record's
  `external_uri` (task) or `github_pr` (project) is a GitHub PR or issue: its
  state, draft flag, review decision and check counts, fetched just now with
  your own `gh`, plus `fetched_at`. It is added on your machine, by the stdio
  server or by `witan serve`'s forwarder to a deployment; the deployment's own
  response is unchanged. A failed lookup reports `{"error": ...}`.
- The context hook shows the same state as a `(live, HH:MM UTC)` line under each
  shown project with a `github_pr`, each in-flight-branch task, and each held
  task with a linked PR (in a new `## Work You Hold` block when no other block
  names the task). At most 5 lookups per render, run concurrently under the
  hook's shared deadline. A lookup that fails renders nothing. One that misses
  the deadline is named in the hook's `witan context partial:` line, and that
  render is not cached, so the next prompt looks it up again.
- `witan task show`, `witan project` and `witan project status` print the live
  line too, and `witan project status` prints the project's `updated_at`.
- Comments in the hook's `New Comments on Work You Hold` block carry their
  date.
- `WITAN_LIVE_PR=0` turns the lookups off. Answers are cached per URL for 120s.

### Changed

- `workflow_project_list` rows carry `github_pr` and `task_for_branch` rows
  carry `external_uri`, which the hook needs to find the linked PR.
- The witan-task skill says stored descriptions and comments are snapshots and
  that `live_pr` wins where they disagree.

## [0.44.1] - 2026-10-26

### Changed

- Requires witan-core 0.46.0, whose device login sends PKCE (`S256`). The
  `witan-cli` Keycloak client will require PKCE, and `witan login` on an older
  witan-core will then fail.

## [0.44.0] - 2026-10-21

### Changed

- The cleanup that rides a background optimize now keeps 2 days of versions
  instead of 30, matching the deployed nightly cleanup. Nothing reads older
  history, and on omnigraph 0.13 a cleanup's cost grows with every version
  still present ([ModernRelay/omnigraph#1095](https://github.com/ModernRelay/omnigraph/issues/1095)).
- `witan cleanup --yes` with neither `--keep` nor `--older-than` now keeps 2 days
  as well, since it shares the default. Pass `--older-than 30d` to keep the
  old window.
- `task_claim` writes its CodeBranch upsert and `WorksOn` edge in the claim's
  own fenced commit instead of a second one, so a claim or lease renewal costs
  one graph commit instead of two. On omnigraph 0.13 same-branch commits
  serialize at about 1s each, which caps a graph at about 0.9 writes/s. A
  claim refused or lost to a rival still writes neither, and a retry rebuilds
  the branch steps from its own read. This shipped in 0.44.0 but was left out
  of it at release.
- The two cleanup changes already shipped in 0.43.0, whose entry left them out.

## [0.43.0] - 2026-10-20

### Added

- Against a deployed witan, `task_comment`, `task_create`, `task_update`,
  `task_close` and `task_release` are queued locally when the deployment
  cannot be reached and replayed on the next call that reaches it. The agent
  gets `{"buffered": true, "journal_id", "pending", "note"}` instead of an
  error. `task_update`, `task_close` and `task_release` are also queued after
  a gateway 502/504, since applying them twice is harmless. Reads and
  `task_claim` still fail outright.
- On replay, a queued update, close or release of a task someone else now
  holds, or that was closed since, is posted as a comment on the task instead
  of applied. A queued `task_create` is skipped if a task with the same title
  was created since.
- `witan journal list|replay|drop` shows, replays, or discards queued writes,
  and the context hook prints a line when any are queued.

- The web UI puts a copy button beside project and task names (the project list, a project's header, Ready list and task table, board cards, search results, the task detail panel, and the `task_ready`, `task_list` and `workflow_project_status` widgets). It copies the slug, not the title, for pasting into the `witan` CLI. A tick shows when the copy lands and a cross when it fails, and both are announced to screen readers. Where the Clipboard API is unavailable or refused (a non-secure context, or a widget iframe without `clipboard-write`) it falls back to the `copy` command.

### Changed

- Requires witan-core 0.44.1.

- Breaks older clients: upgrade witan-council before merging into a
  deployment running this release. One `store_merge` call now writes at most 32 tasks
  the deployment already holds (and 96 KiB of them), and the server refuses a
  batch whose collisions need more with `MergeBatchTooLarge`, before writing
  anything. A dry run is refused the same way. `witan migrate merge` from this
  release splits its batches to at most 32 Task rows per call, so it never
  hits the refusal. Older clients send batches of up to 2 MiB, so they are
  refused whenever one batch would overwrite more than 32 tasks, or more than
  96 KiB of them, with newer copies; the refusal names this version and the upgrade command
  (`uv tool upgrade ol-agent-kit`, or `uv tool upgrade witan-council`).

### Fixed

- The web UI's blocker badges count only open blockers. A task whose blockers
  have all closed, and a closed task, show no badge; the project list counts
  only blocking projects that are still active. Blockers from outside a
  project are looked up so the project page can count them.

- Closing a task now moves its `blocked` dependents back to `open` in every
  repo, not only the closed task's own. A dependent in another repo kept
  `status: blocked` after its last blocker closed, so `task_list`, the CLI and
  the web UI reported it as blocked while `task_ready` returned it as ready.
- `task_release(status="closed")` now unblocks dependents, as `task_close`
  does.

- `store_merge` and `witan migrate merge` no longer overwrite a claim that
  lands while they run. A winning source row for a task the target already
  holds is now written by a mutation fenced on a fresh read of that task
  rather than loaded, so a task whose status, assignee or `claimed_at` changed
  since the merge's export keeps the target's row. Its decision comes back as
  `kept-target` with a `fenced` reason (`claim_changed`, or `target_newer` when
  re-running newest-record-wins against the fresh row keeps the target).
  Those writes go in fenced commits of at most 32 tasks and 96 KiB, sized from
  measurements against omnigraph 0.13.0 (`witan/merge_bounds.py`). A single
  task past 128 KiB gets a commit of its own, which on a local or s3 target
  needs witan-core 0.44.1 (it no longer passes params on the command line), so
  the witan-core floor is now `>=0.44.1`.

## [0.42.0] - 2026-10-16

### Added

- The witan-task skill has a checkpoint convention for long runs. After each durable step (branch, change, validated, pushed, pr-opened, review-requested, blocked) the holder leaves one `task_comment` line, `checkpoint <step>: <ref or exact command> | next: <action>`. A session that claims a task with checkpoints checks the last one against git and GitHub and resumes from the first step live state does not confirm, so a run cut off by a spend limit, network error or OOM kill can be picked up where it stopped.

- `task_search` takes `project_slug` and `assignee` (`"@me"` included), the
  filters `witan tasks QUERY --project/--assignee` already offered. Without
  them, an agent that passed either one got a schema rejection. A project
  search spans every repo. With either filter the
  20-hit cap applies after filtering, so a match ranked below the unfiltered
  query's top 20 is still found.
- The witan-task skill has a "Find a task" section: `task_ready`/`task_list`
  for the next task in a project, `task_search` for keywords, and
  `witan tasks "<query>"` as the CLI fallback (`witan task search` does not
  exist).

- Workflow projects carry an autonomy envelope: `preauthorized` (actions an
  agent may take on the project without asking) and `reserved_decisions`
  (decisions kept for a human). `workflow_project_create` and
  `workflow_project_update` take both, with replace-list semantics and `[]` to
  clear; `workflow_project_get`, `workflow_project_status`,
  `workflow_project_list` and `workflow_project_search` return them. The CLI
  takes `--allow` / `--reserve` (repeatable) on `project create` and
  `project update`, and shows both in `project status` and `project <slug>`.
- `workflow_project_update` writes an envelope list only when it is passed,
  through its own mutation, so an unrelated edit can't restore a grant or drop
  a reservation another session changed after it read the row.
- The secret/PII scanner checks each envelope item on create and update, with
  the configured block/redact/warn action applied per item.
  `workflow_project_update`'s title and description edits are now scanned too;
  they went through a mutation the scanner had no entry for.
- Each envelope list records who last set it (`preauthorized_set_by`,
  `reserved_decisions_set_by`), resolved server-side the way `author` is and
  never taken from the caller. Writing a list makes the caller its setter for
  every item in it.
- The context hook renders a project's envelope under its bullet, naming the
  setter, capped at 5 items of 160 characters each. A `preauthorized` list set
  by the project's author reads as `Pre-authorized by the project author`;
  one set by anyone else reads as a suggestion to confirm with the user.
  `witan project run`, `project status` and `project <slug>` show the full
  lists the same way.
- The witan-project-tracker skill has an "Autonomy Envelope" section: treat
  pre-authorized items as standing approval only when the author or the
  current user set them, batch reserved ones into one list, and read
  historical notes as past state rather than standing rules.

- `$CODEX_SESSION_ID`, which Codex sets in every command its shell tool runs, is the last fallback for the agent session id, after `$CLAUDE_SESSION_ID` and `$PI_SESSION_ID`. It is the id Codex hands its hooks, so `witan session start` run from Codex parks the handle where the Stop hook looks. The witan-workflow and witan-project-tracker skills tell a Codex agent to pass it to `workflow_session_start`.

### Changed

- The web UI renders agent-written prose (task descriptions, resolutions and
  comments, project descriptions, session summaries, memory content) as a safe
  subset of markdown: lists, tables, code, emphasis, links and bare URLs.
  markdown-it's tokens are walked into lit-html templates and no HTML string is
  ever built. Images render as links, never `<img>`; raw HTML, footnotes and
  entities render as text. `/ui/` responses also send
  `Referrer-Policy: no-referrer` and `X-DNS-Prefetch-Control: off`.

- The context hook's "New Comments on Work You Hold" block skips `checkpoint ` comments written by the task's holder, matched by person across sessions. Without this, every checkpoint an agent left came back on its own next prompt as a new comment to act on. A teammate's checkpoint on a task you hold still shows.

- `witan tasks QUERY` passes `--project` and `--assignee` to `task_search`
  instead of filtering its 20 hits client-side. Against a deployment older
  than this release, a search with either flag fails until the deployment is
  upgraded.

- The `witan-task` skill description now triggers on "what's next", "the next
  task in X" and finding the task for an issue or PR, and the
  `witan-project-tracker` description on "continue the X project", "advance
  the X project" and "pick up where we left off". Re-run `witan setup` after
  upgrading to install the new descriptions.

- Blocker checks in `task_create`, `task_ready`, `task_unlink` and the
  unblock pass after `task_close` read the status of every blocker they need
  in one query instead of one `get_task` per blocker.
  `workflow_project_get_blockers`, `recall`'s contradiction pass and
  `witan migrate topics` do the same for their per-slug reads.

- `memory_list`'s language-filtered and slim listings and
  `memory_contradictions` drop superseded memories in the query with
  `not { $_ supersedes $m }`, instead of reading the superseded set
  separately and filtering in Python. That is one read instead of two, and
  the language-filtered and slim listings now prune before their 10,000-row
  cap rather than after it.
- The ranking edge index reads the superseded and contradicted sets with
  `exists { }` blocks: one row per memory rather than per edge, and one
  read instead of two for the contradicted set.

- The memory, task and project searches and listings in `read.gq` take their
  optional filters (`repo`, `kind`, `status`) as nullable parameters, so each
  read is one query instead of one per filter combination (36 queries become
  12). Against omnigraph 0.13.0 the collapsed queries returned the same rows
  in the same order, with the same limits and bm25 scores, for every filter
  combination, and timed within noise of the ones they replace. A caller
  running `read.gq` queries by name passes the filter key as `null` to leave
  it off: `search_all` is now `search_memories` with `repo` and `kind` null.

- Requires witan-core 0.42 for `change_many(if_commit=...)`, which fences a task row and its edge in one commit.

### Removed

- The web UI no longer keeps oidc-spa's `crypto.subtle` polyfill alive under
  vite 8, so login over plain http on a non-loopback host no longer works.
  https and loopback (`localhost`, `127.0.0.1`) are unaffected: browsers give
  them `crypto.subtle` natively, and the polyfill is never loaded there.

- `task_claim`'s post-write verification read, the loop that retried it until its `graph_commit_id` caught up with the claim's own, and the `witan.task_claim.verify` / `witan.task_update.conditional` log lines. A successful conditional write already proves nobody claimed, closed or blocked the task first, so the read-back could only observe a later write meant to change the holder (a `force` steal, an explicit reassignment). `witan.commit_ids`, which only that loop used, is gone too.
- The unconditional fallback for a conditional task write whose read reported no `graph_commit_id`. omnigraph 0.13 reports one on both transports, so such a read now raises instead of sending the claim without a precondition.

### Fixed

- `witan inject-context` against a deployed target now gives all of its reads
  one shared deadline, 30s from when the hook starts (`WITAN_CONTEXT_DEADLINE`
  overrides it). A read still unanswered at the deadline is cancelled, and the
  blocks that did answer render with a line naming what timed out. Before, a
  deployment that accepted a request and never answered held the hook for the
  MCP client's 300s read timeout, so the client killed it at its 45s hook
  timeout and nothing was injected. A partial block is never cached, so the
  next prompt retries the full read.

- `task_unlink` and `workflow_project_unblock` delete exactly the one edge
  named, with a single delete on both endpoints. They used to delete every
  edge on one endpoint and re-insert the others, so a concurrent reader could
  see those edges missing and a failure between the two steps lost them.

- `task_claim` decides whether a task is claimable on the same read its conditional write is fenced on. It used to decide on an earlier read, so a rival that claimed in between was overwritten by a write whose precondition still held, and both callers could be told `claimed: true`. A rival found on the fenced read is now reported as `lost_race` and nothing is written.

- Every task write is fenced on the read it merged from. `update_task` replaces the whole row, and `task_update`, `task_close`, `task_release`, `task_link`, `task_unlink`, the unblock sweep and `migrate_repo_keys` wrote it unconditionally, so an edit that read a task before a claim landed put back `status=open` and no assignee, and a second caller was then granted the same task. Each write now states its read's `graph_commit_id` and, when the store refuses it, re-reads and merges again (up to five attempts with jittered backoff, then `WriteContention` with nothing written). Changes that depend on the row (`blocked_by` appends, the release holder check, the unblock sweep) are recomputed on each attempt's read.
- `task_release` checks the holder on the row its write is fenced on, so a claim someone else took after the caller's read is refused rather than released.
- `task_close` (and `task_update` to `closed`) no longer fails after its close committed. Reopening each dependent is its own fenced write; one that runs out of attempts is skipped, the rest are swept, and the closed task comes back with a `warning` naming the dependents still marked blocked (they are still ready). A retried close keeps its original `closed_at`.
- `task_unlink(kind="parent")` clears `parent_slug` whenever the row still names that parent, so re-running it repairs a sync that ran out of attempts after the edge was deleted.
- `task_claim` on a stale-blocked task whose reopen runs out of attempts reports `contention` instead of raising.
- `migrate_repo_keys` that runs out of attempts on a task says it is safe to re-run and reports the counts done so far, and no longer counts a task another writer had already folded.
- A `task_claim` that runs out of attempts reads the task once more and reports `lost_race` or `closed`/`blocked` when that is why, instead of `contention` with a remedy that asserted what it had not checked.

- `witan session-checkpoint` closes the session under Codex. Codex runs its Stop hook with no session variable in the environment, so the checkpoint would find no handle and leave the session open. It now takes the id from the hook's stdin payload when the payload is Codex's (it carries `turn_id`); a Claude Code payload is not read, so the Claude path is unchanged.
- `witan session-checkpoint` sends a half-configured remote's error to stderr. It went to stdout, which Codex reads as a malformed Stop decision and reports as a failed hook.
- The Pi extension's shutdown checkpoint drops an inherited `$CODEX_SESSION_ID` from its child, as it already did `$CLAUDE_SESSION_ID`. A Pi started from Codex's shell with no session id of its own would otherwise close the Codex session's witan session.

### Notes

- `schema.pg` adds four nullable properties to `WorkflowProject` (two
  `[String]?` lists and their `String?` setters).
  It is an additive migration (`omnigraph schema plan` reports it supported),
  and a local store picks it up on its own. A deployed graph needs the schema
  applied before the witan image that writes the fields rolls out.

## [0.41.0] - 2026-10-15

### Added

- The witan UI has an Assignee filter beside Repo and Project: a checkbox per person plus Unassigned, with Clear. It narrows the Board, Timeline, Search results and a project's task table to the selected people, and the Projects list to projects that contain at least one of their tasks. Waves dims the other tasks instead of dropping them, because removing one would renumber the waves behind it. A claim's session qualifier (`<email>#<session>`) is stripped, so one person is one checkbox, and a task whose claim has lapsed still counts as held by its assignee. The selection is carried in the URL as repeated `assignee=` parameters, so a filtered view is linkable.
- While an Assignee filter is on, or its menu is open, the Projects tab also reads every task (three `task_list` calls per poll, four with Closed on), so the menu has people to offer and the list has tasks to narrow by. With neither, the landing tab reads no tasks. The status bar reports that read when it fails, and Refresh re-runs it with the project list.

### Changed

- `witan cleanup` no longer defaults to `--keep 10`. From omnigraph 0.12
  `--keep` counts graph commits per live branch, not versions per table, so
  that default would cut a store to its last ten writes. With neither bound
  it now keeps the last 30 days, as the Stop hook does. The help text
  describes both bounds in graph commits. `--older-than` on its own
  no longer adds an implicit `--keep 10`.
- `witan optimize` and `witan cleanup` say why they do nothing for a deployed
  (`http(s)`) graph: they are direct-storage commands, and from omnigraph 0.12
  they are refused while the server holds the cluster's `serve` lock.

- `witan migrate storage` converts the store in place with `omnigraph upgrade`
  when the current binary offers that route, which omnigraph 0.13 does for a
  format-9 store written by 0.11. Commit history and branches are kept and no
  old binary is needed. A copy of the store is taken first as
  `<store>.pre-migrate`. Older stores are still rebuilt by export and load.
  Passing `OLD_BINARY` forces the rebuild. The result carries `method`:
  `upgrade` or `rebuild`.

- Requires witan-core 0.41 or later, the first release on omnigraph 0.13.
  Every deployed omnigraph server is on 0.13 and refuses a client that does
  not send `Omnigraph-Http-Api: 0.13`.

### Removed

- The web UI no longer keeps oidc-spa's `crypto.subtle` polyfill alive under
  vite 8, so login over plain http on a non-loopback host no longer works.
  https and loopback (`localhost`, `127.0.0.1`) are unaffected: browsers give
  them `crypto.subtle` natively, and the polyfill is never loaded there.

### Fixed

- `task_claim`'s post-write verification no longer compares graph commit ids
  as strings. From omnigraph 0.12 an id is `hb1.<block>.<slot>.<nonce>` with a
  decimal slot, so from the tenth write in a block a newer commit sorted as
  older and the catch-up check retried to its cap, or trusted a stale read.
  The ids are parsed: slot order within a block, the commits' own ULIDs
  otherwise.

- The commit id parser refuses a history-block slot of 16384 or more, which
  omnigraph cannot emit. It was accepted and ordered as a real commit.

## [0.40.1] - 2026-10-02

### Changed

- `witan setup --agent pi` no longer warns that pi-mcp-adapter is missing when
  Pi's built-in MCP (Pi 0.99 and later) will read the witan entry. The docs
  describe the built-in as the default.
- Requires `agent-config-kit>=0.12`, which has that check; with an older one,
  `witan setup --agent pi` still printed the pi-mcp-adapter warning.

### Fixed

- The `Stop` hook's background `witan optimize` now also runs `cleanup --older-than 30d` at most once per `WITAN_CLEANUP_INTERVAL` (default weekly; `0` disables). On omnigraph 0.11 `optimize` no longer reclaims deleted branches' storage and only `cleanup` does, so a local store otherwise grew without bound. `witan optimize` gains `--cleanup-older-than` to run both in one process.

## [0.40.0] - 2026-09-30

### Added

- `witan setup --force` replaces a symlink or non-directory occupying an install destination (e.g. a stale symlink under `~/.pi/agent/extensions` or `~/.claude/hooks`). Without it, `witan setup` now exits 2 with the conflicting path instead of a `FileNotFoundError` traceback.

- The web UI has a search box in its filter bar that finds projects and tasks by text. Tasks come from `task_search` within the chosen repo, or from every task in the chosen project when one is selected; projects are matched on title, slug, phase and tags. Results link to the project rollup or open the task in the detail panel, and the search is part of the URL, so it can be shared.

- `concurrency-probe --worker-timeout` sets the worker deadline for a
  deployment whose `WITAN_REMOTE_WRITE_QUEUE_SECONDS` exceeds the default.

### Fixed

- `concurrency-probe` no longer kills its workers before the server's mutate
  timeout expires, which had left committed rows in the shared graph that
  cleanup never saw. The worker timeout now defaults to the mutate timeout
  plus 30s, and a 30s settle runs before reconciling when any write failed.

## [0.39.0] - 2026-09-28

### Added

- **`witan projects --status all` lists every status.** The server already read
  `status=None` as every status, but the CLI had no way to send it: `--status ''`
  reached the server as an empty string and failed its `Literal` validation.
  `--status` now takes `all` and maps it to `None`.

### Changed

- Allow cyclopts 5 (`cyclopts>=4,<6`). Under cyclopts 5, `--help` shows a
  value placeholder after each option (e.g. `--target STR`), and a usage error
  such as an unknown option exits with code 2 instead of 1.

### Fixed

- **Structured output no longer carries Rich-escaped titles.** `witan tasks` and
  `witan projects` escaped the query in their table title before handing it to
  `render_table`, so `witan --output-format json tasks '[wip] grafana'` printed a
  title containing `\[wip]`. `render_table` now takes a plain title and escapes
  it itself, in `txt` mode only. That also fixes `witan memory QUERY`, whose
  title was never escaped and lost any bracketed text in `txt` mode.

## [0.38.0] - 2026-09-25

### Added

- **A guide to the web UI**, `docs/web-ui.md` (mirrored to the docs site as
  "The witan web UI"), with screenshots of each tab taken from the Witan UI
  project's own tasks, sessions and memories.

### Changed

- **The Pi workflow extension's context timeout is a named constant pinned to
  the Claude hook's.** `workflow-context.ts` already waited 45s, like the
  `witan inject-context` hook `witan setup` installs; both now read one named
  value (`INJECT_CONTEXT_TIMEOUT_SECONDS` in `witan.setup`,
  `INJECT_CONTEXT_TIMEOUT_MS` in the extension), and a test fails if they, or
  the `configs/pi/extensions` mirror, drift.

- `witan setup --agent pi` (and `--agent all` when Pi is detected) now warns
  when the pi-mcp-adapter Pi package is not declared in Pi's settings, since
  Pi ignores the witan MCP entry in `~/.pi/agent/mcp.json` without it. The
  warning comes from agent-config-kit's preflight via
  `witan_core.cli.report_install`. The README and the `setup` help document
  the prerequisite (`pi install npm:pi-mcp-adapter`).

- The `agent-config-kit` floor is raised from `>=0.7` to `>=0.10`, the first
  release whose `InstallResult` carries the `prerequisites` that warning is
  built from; on an older agent-config-kit the warning silently never
  appeared.

- The `witan-core` floor is raised from `>=0.39` to `>=0.40`, the first
  release whose `report_install` prints those `prerequisites`; on 0.39 the
  server still runs but the warning is silently dropped.

- **The web UI has a typographic and colour system.** Alegreya Sans for the
  interface and Alegreya for the names of things (projects, tasks, memories),
  self-hosted because the page's CSP is `default-src 'self'`, with tabular
  figures wherever times and counts line up. Three state colours: blue for held
  work, yellow for a lapsed lease, red for a contradiction or cycle, each also
  carried by something other than hue. Board cards are edged by status, the
  detail panel's read state sits under its title rather than squeezed beside
  it, dense label columns drop their underlines until hovered, the Graph and
  Bridge canvases draw labels in the page's face, and the top bar no longer
  pushes the page sideways on a phone. The MCP Apps widgets share the
  stylesheet but not the fonts, which would have added about 190 KB of base64
  to each single-file widget, so they fall back to the system face.

### Fixed

- **Pi sessions now auto-close their WorkflowSession on shutdown.** The Pi
  workflow extension's `session_shutdown` handler ran `witan
  session-checkpoint`, but the checkpoint looked the parked session handle up
  by `$CLAUDE_SESSION_ID` alone, and the `witan-workflow` skill told Pi to
  invent a random session id, so under Pi the close never found anything. A
  new `session_state.current_session_id()` resolves the agent session id as an
  explicit value, else `$CLAUDE_SESSION_ID`, else `$PI_SESSION_ID`; the
  checkpoint, `witan session start`, the local-stdio provenance and task-claim
  holder fallbacks, and the remote proxy's injected `session_id`/`session_slug`
  all use it. Pi exposes `PI_SESSION_ID` only to its bash tool's commands, so
  the extension now sets it on the checkpoint child from
  `ctx.sessionManager.getSessionId()`, dropping any inherited
  `CLAUDE_SESSION_ID`/`PI_SESSION_ID` from that child only (also when Pi's id
  is unavailable, so the close no-ops rather than closing an enclosing
  session's handle), and the `witan-workflow`, `witan-project-tracker` and
  `witan-task` skills tell Pi agents to pass `$PI_SESSION_ID` as the
  `session_id`, reading only their own platform's variable rather than a
  `${CLAUDE_SESSION_ID:-$PI_SESSION_ID}` fallback that would pick an
  inherited Claude id. Claude Code behaviour is unchanged:
  `$CLAUDE_SESSION_ID` still wins whenever it is set.

- **`witan-workflow` and `witan-task` no longer require Claude's
  `AskUserQuestion`.** Both skills told the agent to build an
  `AskUserQuestion` call and to use its "Other" option for free text, which Pi
  (and any agent without that tool) cannot do. Each skill now has an "Asking
  the user" section: use a structured question tool when one is actually
  available, otherwise ask the same question in a normal message and wait for
  the reply. Every choice, limit and confirmation gate is kept, and the skills
  now state outright that nothing is claimed, created or started before the
  user answers. A test keeps `AskUserQuestion` out of the bundled skills except
  inside that capability-scoped section.

- `workflow_project_advance` and `workflow_project_complete` no longer blank
  a project's `github_pr` when called without one — both now fall back to
  the value already on the project instead of overwriting it with null.

## [0.37.0] - 2026-09-23

### Added

- **`witan ui` serves the UI, and the witan process serves it too.** One
  process serves both the page and `/mcp`, so the page's tool calls are
  same-origin: no CORS, no preflight per call, and the Host/Origin guard
  admits it without an allowlist.

  `GET /ui/{path}` serves the bundle, resolving inside the bundle directory
  and refusing anything that resolves outside it, and falls back to
  `index.html` so a client-side route survives a reload. `GET /ui/config.json`
  tells the page which mode it is in, so one bundle serves both: `{"auth":
  null}` locally, and the issuer, client id and audience when
  `WITAN_OIDC_ISSUER` is set. Every `/ui/` response, including the error path
  below, carries `Content-Security-Policy: default-src 'self'; connect-src
  'self' <issuer origin>; frame-ancestors 'none'` and
  `X-Content-Type-Options: nosniff`. `index.html` is sent `no-cache` and the
  content-hashed assets `immutable`, so a client cannot keep an old index that
  points at assets a deploy has replaced.

  `WITAN_OIDC_ISSUER` is validated rather than interpolated: it goes into the
  CSP, and a value carrying `; script-src *` would otherwise emit a second
  directive that overrides `default-src 'self'` for scripts. A non-http(s)
  scheme, userinfo, or anything but a hostname and port is refused at
  startup.

  With OIDC on and the new `WITAN_UI_OIDC_CLIENT_ID` unset, `/ui/` answers 503
  naming the variable rather than serving a page that renders and then cannot
  log in. The routes register only when a bundle was built, so a source
  install that skipped the frontend build serves `/mcp` exactly as before.

  `witan ui` runs that server on loopback and opens a browser. Against a
  remote target it opens the deployment's own page and exits, keeping the
  boundary `witan serve` already enforces: this server has no inbound
  authentication, so binding a remote-backed one to a socket would make it a
  credential-sharing proxy.
- **A web UI ships inside the wheel.** `mcp/servers/witan/ui/` is a
  TypeScript/Vite package built to `witan/ui_dist/`, which hatch carries into
  the sdist and the wheel. This release adds the package, its build and its
  packaging.

- **`task_list` takes a `limit`.** 1 to 10,000, applied to every scope.
  Omitted, nothing changes: 50 rows unscoped, uncapped when scoped by repo,
  project or parent. Without it an unscoped read returned the 50 most recently
  updated tasks and said nothing about the rest, so `task_list(repo="")` and
  `witan graph --all-repos` were quietly partial on a graph of any size. The
  in-repo callers pass it now: `witan tasks --limit` reaches past 50,
  `witan graph` draws the whole graph, and the context hook's held-task block
  no longer misses your own tasks because they fell outside the newest 50.
- **Task list rows carry `created_at` and `closed_at`.** Only `task_get`
  returned them, so anything plotting a task's lifetime needed one read per
  task. (`closed_at` is an invariant of `status`; see the Changed section.)
- **`task_get` returns its edges:** `blocks` (the tasks this one holds back,
  the inverse of `blocked_by`), `children`, and `branches` (the `CodeBranch`es
  working it). `DiscoveredFrom` is still not exposed — it has no read query.
- **`in_progress` rows carry `lease_expired`,** on `task_list`, `task_ready`
  and `task_get`. This is the server's own rule (`readiness.status_pickable`,
  including the `updated_at` fallback), so a stale claim is visible without a
  client copying `CLAIM_LEASE_SECONDS` and drifting from it. Rows in any other
  status do not carry the key, since a lease is not a thing that exists there.
  It is not inferable from `task_ready` membership: an `in_progress` task whose
  lease lapsed while it still has an open blocker never appears in Ready.
- **`workflow_session_list` takes a `since`.** Keeps sessions that ended at or
  after it, plus every still-open one. An unscoped read otherwise returns every
  session ever recorded, and grows forever. The comparison runs in Python, so
  this bounds the response rather than the store read. A `since` that does not
  parse raises rather than being ignored, since a tolerated one would silently
  return every session.
- **`workflow_project_status` reports `ready_truncated`.**

- **`Task.first_claimed_at`: when the work actually started.** `claimed_at`
  could never answer that. `task_claim` rewrites it on every lease renewal and
  the lease is an hour, so any task worked for longer than that has already
  lost its first claim; `task_release` nulls it outright. The new field is set
  on the first arrival at `in_progress` — through `task_claim` or
  `task_update(status="in_progress")` — and is then never cleared, by a
  release, a close or a reopen. It is returned by `task_get` and every
  `task_list`/`task_ready` projection.

  **No backfill.** A task last claimed before this ships has no first-claim
  time, and anything plotting it should say so rather than substituting
  `claimed_at`, which means something else.

  **Additive nullable property, so it carries the agent-kit#326 ordering
  constraint:** omnigraph's schema apply has to land before the witan image
  that writes it. Deployed, getting that backwards fails the migrations Job
  and blocks the rollout rather than breaking the running service (see
  `les-a-witan-schema-image-ordering-violation-fails-cl-a16abf`); recovery is
  to deploy pulumi-omnigraph and re-trigger the witan deploy. A local store
  needs nothing: `_ensure_graph` re-applies on `schema.pg`'s mtime.

  Verified as an additive migration against a store built from the previous
  `schema.pg` carrying a real `in_progress` Task row: `schema plan` reports
  `supported: yes` with the single `add property` change, apply moves the
  graph manifest to 3, the pre-existing row keeps its data with
  `first_claimed_at` null, and all 113 read queries and 59 mutations lint
  clean against the new schema.

- **The UI reads the graph through a typed MCP client.**
  `mcp/servers/witan/ui/src/mcp.ts` is the one file in the frontend that knows
  it speaks MCP: one named function per tool in ADR 0011's bound read set, no
  generic `call(name, args)`, and no writes. Results are taken out of their
  envelope by each tool's recorded `x-fastmcp-wrap-result` flag rather than by
  guessing from the value's shape, which matters because a wrapped list and an
  unwrapped dict carrying a `result` key are indistinguishable at runtime, and
  `task_get` of a slug that does not exist is a present `null` rather than an
  error.

  The result types are hand-written (the tools carry no output schema worth
  generating from) and kept honest by `ui/fixtures/`, real results recorded
  from real tool calls by `just ui-fixtures`. `just ui-fixtures-check` gates
  them in CI on server changes as well as frontend ones, so a renamed field
  fails the frontend suite in the PR that renamed it.

- **The UI's Projects tab: the project list, one project's rollup, and the task
  detail panel.** The rollup draws `workflow_project_get`,
  `workflow_project_status`, `task_list` and `workflow_session_list` side by
  side, so ready work, every task, the dependency edges and the session
  summaries are one page. The detail panel shows every field `task_get`
  returns — description, resolution, the full timestamp set, `symbol_refs`,
  `external_uri` and the comment thread — with blockers, dependents, children,
  the parent epic, the project and the CodeBranches carrying the work as links
  rather than slugs.

  The shell around them is what every later view mounts in. Filters, the
  active tab and the open slug live in the URL fragment, so a link to a stale
  claim can be pasted to whoever holds it, and the back button, the Escape key
  and the panel's close link cannot disagree about what is open. Views poll
  every 30 seconds and on window focus, and a failed read keeps the last good
  data on screen marked stale rather than blanking it: a board that empties
  itself because one poll hit a restarting server reads as "nothing is ready",
  which is a lie a person acts on.

  Two distinctions in there are load-bearing. `task_get` of a missing slug
  returns `null` as its value, so "no result yet" and "the result was null"
  are different states, and conflating them leaves every stale link reading
  "Reading…" forever. And the graph stores most timestamps without an offset,
  which `new Date()` reads as local time, so they are parsed as UTC
  explicitly; left to the browser every stored instant renders shifted by the
  viewer's offset, and a claim lease age with it.

- **`memory_contradictions` lists every pair of memories that contradict each
  other.** No read returned that before: `recall` reports a pair only when both
  memories land in its ranked result, and `memory_neighbors` needs a slug to
  start from. Each row carries both endpoints and the link's
  `confidence`/`role`/`author`/`created_at`, one row per unordered pair (the
  newer link wins when a pair is stored both ways), newest first. A pair is in
  scope when either memory is in the requested repo. It joins ADR 0011's bound
  UI read set, amended to say so, and the UI read layer exposes it as
  `memoryContradictions` for the memory view's contradictions inbox.

- **The UI's Board tab: Ready, In progress, Blocked and Closed columns, with
  who holds each claim and for how long.** Ready is `task_ready`'s own result
  for the current scope, in its order, so the column cannot disagree with what
  an agent is told is ready. In progress cards show the holder and the lease
  age, measured from `claimed_at` (or `updated_at` for a legacy claim, as the
  server's lease rule does), and a card is marked "claim lapsed" exactly when
  the server's `lease_expired` says so. That includes a lapsed claim whose task
  also has an open blocker, which never appears in Ready. Blocked cards list
  each open blocker as a link with its status, including blockers in another
  repo, which is why the board reads the non-closed tasks across every repo
  and narrows the columns in the browser by the tools' own scoping rule.
  Closed shows the newest 50 by `closed_at` and appears only when the Closed
  filter is ticked.

  Every read passes `limit`, because the unscoped `task_list` reads are
  otherwise capped at 50 rows without saying so, and because `task_ready`
  sorts before it truncates, so a smaller limit would push ready tasks into
  Blocked.

- **The Witan UI's Memory tab.** It opens on a contradictions inbox: every
  unresolved Contradicts pair in scope, both bodies side by side with their
  authors, timestamps and the link's provenance, plus the two `memory_link`
  calls that resolve the pair. Below it, memories can be browsed
  (`memory_list`), recalled (`recall`, with recall's own contradiction pairs
  marked) or plain-searched (`memory_search`), narrowed by kind, language,
  category, severity, tag and author, and listed by topic (`topic_get`). A
  memory opens in the panel with its topics and every neighbour grouped by
  edge kind, each showing the link's confidence, role and author. Asserted and
  inferred links are drawn differently, since recall weights them
  differently. Superseded memories are hidden unless "Show superseded" is on.
- **`memory_neighbors` reports `superseded_by`**, the inbound side of
  `supersedes`: the memories that replaced this one. A reader who lands on a
  superseded memory had no way to find what to read instead.

- **The UI's Timeline tab: where the last two weeks went, per project.** Each
  task is a lead-time bar from `created_at` to `closed_at` (or to the read, if
  still open), with the stretch since `first_claimed_at` drawn solid inside it.
  `claimed_at` is not used as a work start, because every lease renewal
  rewrites it; it appears only as a "current lease since" mark on in-progress
  tasks, orange when the server says the lease lapsed. Tasks claimed before
  `first_claimed_at` existed are drawn hatched rather than given a guessed
  start. Each project's sessions sit in lanes under its tasks, including
  projects that have since completed, which the rest of the UI's
  active-only project list would drop.

  Two things are left out on purpose, and the page says how many. An open task
  nobody ever claimed has no start but its filing date, so its bar would look
  like work in flight; against a real graph that was most of the chart. And a
  session that was never ended is drawn as a start mark only. The Stop hook
  ends a session only when it finds its handle on local disk, so an agent that
  died or ran without the hook leaves it open, and a bar to now would claim
  weeks that may never have been worked. For the same reason a task that was
  claimed and released gets a mark at its first claim rather than a work
  segment running to now: when it was released is not recorded.

  The window is 7, 14 (default), 30 or 90 days, in the URL. Sessions are read
  with `workflow_session_list(since=...)`; the view re-reads on focus and on
  Refresh rather than every 30 seconds, since it plots elapsed time. Bars are
  SVG positioned in percentages, because the page's CSP blocks inline styles.

- **The web UI logs in on a deployed witan.** When `/ui/config.json` names an
  issuer, the page runs the authorization code flow with PKCE against it
  through oidc-spa, using the client id from `WITAN_UI_OIDC_CLIENT_ID`, and
  sends the access token as a bearer header on every `/mcp` call. Tokens are
  held in memory only; a reload goes back through Keycloak's SSO session
  without a prompt. A 401 restarts the login once (parallel 401s share it),
  and a 401 right after a fresh login stops for the life of the page with a
  message pointing at the Keycloak client's audience mapper, instead of
  redirecting forever. `witan ui` against a local
  store is unchanged: its config has no issuer, and the page sends no
  credential. The Keycloak `witan-ui` client ships in ol-infrastructure.

- **The UI's Waves tab: how many serialized rounds of work a project has
  left.** One project's open tasks are laid out by depth in the `Blocks` graph
  rather than by date, since tasks carry no estimate or due date: wave 0 has no
  open blocker, and each later task sits one wave past its deepest one. The
  longest chain is drawn heavier, each task shows how many tasks wait on it,
  and the page names the wave-0 task that unblocks the most. Blockers from
  other projects are read with `task_get` and drawn as dashed stubs; closed or
  deleted ones hold nothing back, as in `task_ready`. A cycle in the `Blocks`
  edges is drawn and named rather than failing the layout. `task_ready` is read
  alongside and the page lists any task where it and wave 0 disagree, instead
  of trusting its own copy of the readiness rule.

- **`witan task <slug>` has a structured mode, and a `show` alias.** Under
  `--output-format json|toml|yaml` it prints `task_get`'s record whole (every
  field, comments, `blocks`, `children`, `branches`). It used to be
  `console.print` end to end, so the flag had nothing to act on. TOML omits a
  null field rather than blanking it, so an unset `closed_at` does not parse
  as present.
- `witan project tasks` and `witan session list` honour `--output-format`,
  printing the tool's rows. `project tasks --detail` adds each row's
  `dependents`.

- **MCP Apps widgets for `task_ready`, `workflow_project_status`, `recall` and
  `task_list`, so Claude Desktop and claude.ai draw those results inline.**
  Each tool names a `ui://witan/<tool>.html` resource in `_meta.ui.resourceUri`;
  a host that renders MCP Apps puts it in a sandboxed iframe and hands it the
  tool's result. `task_ready` draws the Ready column with each claim's age,
  `workflow_project_status` the rollup with its ready list and last session,
  `recall` the ranked memories with any contradicting pair called out, and
  `task_list` the rows grouped by status. The widgets reuse the web UI's own
  renderers and call nothing back to the server.

  The tool results are unchanged. Claude Code renders no widgets and shows the
  text result, which stays byte-identical with and without the binding. A tool
  is bound only when its widget was built, so a source install that skipped
  the frontend build registers the four tools exactly as before.

- **The UI's Graph tab: `witan graph`'s project and task graph, in the page.**
  It reads what the CLI reads (active projects and every task in scope, lifted
  off the unscoped 50-row cap) and draws the same nodes and edges, through a
  TypeScript port of `visualize.py`'s transform that a recorded fixture holds
  to the Python. Clicking a task opens the shared detail panel, and clicking a
  project opens its rollup. vis-network is bundled and loaded only when the tab
  is opened, rather than fetched from unpkg as the CLI's HTML file does, so the
  page reaches nothing but its own origin. The Closed filter toggles closed
  tasks without a re-read. Above 400 nodes each project is drawn as one node
  that opens on click, so a graph-wide scope lays out in well under a second
  instead of never settling, and a List view gives every node as a link for
  keyboard and screen-reader use. `witan graph` keeps its terminal, HTML and
  DOT output.

- **The UI's Bridge tab: the cross-repo dependency graph, drillable to the
  bindings behind each edge.** witan-code's `code_repo_dependencies` is drawn
  as a repo graph with an edge table beside it; an edge lists the contracts
  behind it, and a contract opens the `InterfaceBinding` rows in the edge's two
  repos through `code_interface_providers` and `_consumers`. Filters for
  contract kind, a confidence floor, stoplisted generic keys (DEBUG, PORT) and
  Stage-2 precise edges. The tab appears only when the server has witan-code
  mounted, and a server without it no longer fails the page's tool check. ADR
  0011 is amended to bind the three tools as optional, and never the
  `code_*` tools that elicit.

### Changed

- **`closed_at` is now an invariant of `status`.** It recorded "when this task
  last closed", which is not the same thing and could not be plotted. Two
  surfaces produced rows that contradicted their own status: `task_release`
  accepts a `status` that may be `closed` but wrote only status, assignee and
  `claimed_at`, leaving a closed task with no close time at all; and reopening
  through `task_update` kept the old value, leaving an OPEN task carrying one.

  Every transition to `closed` now stamps it and every transition out of
  `closed` clears it, whichever surface makes the move — the rule is derived
  from the merged status inside `_update_task`, which `task_claim`,
  `task_update`, `task_close` and `task_release` all funnel through, rather
  than being restated at each of them. A closed row keeps its original close
  time across unrelated edits.

  Rows already written wrong are not swept: they are corrected the next time
  anything writes them, so a row untouched since then still carries the old
  spelling.

  This supersedes the caveat recorded with "Task list rows carry `created_at`
  and `closed_at`", which said `closed_at` was not yet an invariant of status.

- **`memory_search` and `recall` rank on omnigraph's real BM25 score instead of
  rank position.** The engine could not project `bm25(...)` as a column before
  0.11, so relevance was the candidate's POSITION in the result: top hit 1.0,
  last hit 0.0, whatever the scores actually were. That is a function of the
  row count alone, so twenty near-identical weak matches were spread across the
  full range while a set with one excellent match was compressed into it, and
  the composite score then weighed that against real recency and corroboration
  numbers. The eight memory search queries now return `bm25(...) as score`.

  Relevance is scaled over each run's own best rather than min-max scaled;
  min-max would pin the worst row of every run at its floor, which is the
  rank-position defect in better arithmetic.

  **A title-only hit still never outranks a content hit on the relevance
  term**, and that now takes saying out loud. The content and title runs score
  different fields and their scores are not comparable: measured on 0.11.0, a
  memory whose title matched and whose content said nothing relevant scored
  0.902 on `title` against 0.675 for the best `content` match, because a short
  field inflates under BM25 length normalisation. Concatenating the runs used
  to make content precedence true by construction; normalising each run to
  0-to-1 would have silently dropped it. So each run is scaled into a band
  instead — content into the upper half of `[0, 1]`, title-only into the lower
  — which keeps the old ordering as an explicit policy while the engine's score
  does the spacing inside each band.

  **If you have tuned `WITAN_RANK_W_BM25`, double it to hold station.** A band
  is half as wide as the old range, so the relevance term now spans
  `0.5 * w_bm25` where rank position spanned `1.0 * w_bm25`, and recency,
  corroboration and confidence weigh twice as heavily against BM25 spacing as
  before. Relatedly, a query that matches only titles now caps its hits at 0.5
  where a lone title-only hit used to score 1.0; the title band does not widen
  because the content run came back empty.

  Result rows are unchanged: the score is used for ranking and stripped before
  it reaches a caller. Task and project search are untouched, because they
  return the engine's order directly and never re-rank.

- **`memory_list` hides superseded memories by default**, as `memory_search`
  and `recall` already did. `include_superseded=True` keeps them.
- **`memory_contradictions` carries each side's `content` and `confidence`**,
  so reviewing a pair no longer takes a `memory_get` per side.
- **`memory_contradictions` drops a pair once either side is superseded**,
  since superseding is how a contradiction is resolved, and `recall` never
  reported such a pair anyway. `include_superseded=True` keeps them.

- **Requires witan-core 0.39 or later.** Nothing new is imported, so an older
  witan-core loads, but it runs without 0.39.0's fewer lost writes between
  parallel agents (jittered conflict retries and `WriteContention`, and
  in-process serialisation of `s3://` writes), and without the refusal text
  that `log_safe_message` puts on the `mcp.tool_call` log line. The floor
  makes an external install pick them up.

### Fixed

- **`task_ready` no longer re-reads blockers it has already fetched.** Its
  repo-scoped branch scans every Task and then narrows to the candidates, but
  resolved blocker statuses against the narrowed set — so every blocker living
  in another repo was unknown and fetched again, one `get_task` per blocker.
  Measured against a deployment that was ~3.0s of a 4.2s call, on identical
  scans to a 1.2s `task_list`.

- **The context hook issues its independent reads together.** `witan
  inject-context` against a deployment made up to ten sequential tool calls, so
  the cold path was their sum. It now runs in two waves (the second needs the
  first's answers), which measured 11.3s -> 6.5s on the same graph, byte-identical
  output. Each read keeps its own failure isolation, and a machine that cannot
  start threads falls back to running them in line. The wave primes the proxy's
  tool schema once first, so the fan-out does not have every worker discover it
  (4 `tools/list` cold, against 1 for the sequential path it replaced); against
  a `witan-core` predating `prime_tool_schema` this is skipped and the old
  behaviour stands.

- **The context hook's ready list respects cross-repo blockers.** It offers a
  repo-scoped slice of an all-Task scan, and an unresolvable blocker counts as
  closed — so a task blocked by an open task in another repo was advertised as
  ready to work. `readiness.filter_ready` now takes the wider row set, which
  the hook already had in hand.

- **The prompt and stop hooks get timeouts above what they are timing.** Both
  were 15s. `witan inject-context` was measured at 16-23s cold on a large graph,
  so the hook was killed mid-read and the user paid the full wait for no block;
  it is now 45s. `witan session-checkpoint` writes, and a write has been measured
  at up to 51s, so it is now 60s — being killed there leaves a session open with
  no handoff summary. The pi `workflow-context` extension was tighter still at
  5s and now matches at 45s.

- **`workflow_project_status` reported a wrong `counts.ready`.** It counted a
  list already truncated at 100, so any project with more ready tasks than that
  reported exactly 100. The count is now taken before the truncation and is
  exact; `ready_tasks` is still capped at 100, and `ready_truncated` says when
  the two disagree. Those rows also keep `lease_expired`, so a widget bound to
  this tool can see a stale claim without a second call. The count is bounded
  by the project's own task count rather than by a constant, since ready work
  is a subset of it, so there is no second ceiling further out.
- **`witan tasks QUERY --assignee` no longer drops older matches.** That path
  intersects search hits with `task_list(assignee=...)`, and `assignee` is
  applied after a read capped at 50 rows, so a genuine hit vanished whenever
  it fell outside the 50 most recently updated tasks.

- **A claim holder's session qualifier is a digest of the whole session id.**
  It was the first 8 characters, which is the entire shared prefix and none of
  the distinguishing part for Claude Code's session-URL form
  (`session_01NFADvkst516nGYnrkHMHuD`) — an id an agent calling a deployed
  witan directly has to pass itself. Every such caller claimed as
  `<identity>#session_`, so `task_claim`'s `current_holder != holder` test went
  False, the second session renewed the first's lease and was told
  `claimed: True`, and the response said `qualified: true` throughout: the
  silent double-claim the qualifier exists to prevent. A digest assumes nothing
  about where an id's entropy sits. Nothing recorded under the old spelling
  needs migrating, but a session holding a claim across the rollout computes a
  different qualifier than the one on record, so it is refused its own renewal
  (told the task is held by its former self) until the 60-minute lease lapses.

- `recall(repo=X)` no longer reports a Contradicts pair with both sides in
  another repo. Topic-sibling expansion crosses repos, so recall could flag a
  pair that `memory_contradictions(repo=X)` and the memory view's inbox omit.
  Recall now reports a pair only when both memories are in its result and at
  least one is in `repo`, the same rule `memory_contradictions` scopes by, so
  for an explicit or detected repo every pair recall flags is in the inbox for
  the same `repo`. `repo=""` still reports every pair among the returned
  memories. The two disagree in one mode: with no repo detected and none
  passed, recall's query seed spans every repo, so recall reports every pair
  among its result, while `memory_contradictions` keeps only pairs touching an
  unscoped memory.

- **`memory_list` no longer comes back short when superseded memories sit
  inside its 100-row cap.** The listing read the 100 newest memories and then
  dropped the superseded ones, so a repo with more than 100 memories, some
  superseded, got fewer than 100 rows with no sign that more current memories
  existed. The default read now excludes superseded memories in the query
  (`list_current_memories*`), so fewer than 100 rows is the whole listing and
  exactly 100 means there may be more. `language` filtered after the cap in
  the same way; a language-filtered listing now reads every memory, filters,
  and then takes the 100 newest. The Witan UI's Memory tab says when its
  browse list is at the cap.

- **An empty list under `--output-format` prints `rows: []`, not a
  sentence.** `tasks`, `projects`, `memory`, `traces`, `scan test`, `scan
  rules` and `target list` each returned early on an empty result with prose
  like `No tasks.` on stdout and exit 0, before the format was consulted, so
  every JSON consumer threw on an empty list. The empty message is now a
  `render_table` argument, and the `txt` view is unchanged. The mounted
  `witan code` tables have the same bug and are not covered here.
- `witan project status` honours the global `--output-format`. Its own
  `--json` flag used to win and the global flag had no effect; `--json` is
  now shorthand for `--output-format json`, and a structured
  `--output-format` wins over it. `txt` does not, since an explicit
  `--output-format txt` cannot be told apart from an ambient
  `WITAN_OUTPUT_FORMAT=txt`.
- Under a structured format, stdout holds one document and nothing else. The
  notices `scan test`, `scan rules` and `target list` print alongside their
  table go to stderr there. stderr also carries log lines on success, so
  consumers should branch on the exit code.
- `witan task <slug>`, `witan project <slug>` and `witan project
  status|tasks` on a missing slug exit 1 with the error on stderr. `task
  <slug>` and `project <slug>` used to print it on stdout and exit 0. The
  `target list` config-parse error also moves to stderr.

### Security

- **`witan serve` turns on fastmcp's Host/Origin guard on every HTTP
  transport.** The local endpoint is unauthenticated, so once `witan ui`
  serves a page from the same process, any other page the user has open can
  POST tool calls to 127.0.0.1 and read the graph. `host_origin_protection`
  ships off in fastmcp; passing `"auto"` turns it on. On a loopback bind it
  rejects a foreign Host (421, closing DNS rebinding) and a foreign Origin
  (403, closing the cross-site POST from a remote page). The CLI, curl and
  agents send no Origin and are unaffected.

  Two limits worth knowing. The guard still admits any other LOOPBACK origin,
  such as a dev server on `localhost:3000`, so a page served by another
  process on the same machine can still reach the endpoint. And the checks are
  keyed on the bind address: `witan serve --host 0.0.0.0` on a workstation
  gets neither. Both are accepted for now; code already running on your
  machine does not need the browser to reach the store.

  No allowlist is set, deliberately. `allowed_hosts` switches Origin
  validation on unconditionally, and behind APISIX's TLS termination the
  server computes the request origin as `http://<host>` while the page sends
  `Origin: https://<host>`, so every POST from the deployed page would 403.

## [0.36.0] - 2026-09-18

### Added

- **`witan projects` and `witan tasks` take an optional free-text query.**
  `witan tasks 'grafana dashboard'` or `witan projects gravitino` ranks
  results with the server's existing `task_search` /
  `workflow_project_search` BM25 search, capped at 20 hits. The other flags
  still apply. Task hits are filtered on their own status and project fields,
  and `--ready` / `--assignee` are checked against the server's listing.
  Search results omit the `blocked_by` column because search rows don't carry
  it.

### Fixed

- **`witan tasks --ready --status X` filters by status.** `task_ready` takes
  no status, so `--status` was ignored and `--ready --status open` also listed
  `blocked` tasks whose blockers had closed and `in_progress` tasks with lapsed
  leases.

## [0.35.0] - 2026-09-18

### Added

- **S3 graph targets can select their AWS CLI profile and region in
  `config.toml`.** Set `s3_profile` and optionally `s3_region` globally or on a
  `[targets.<name>]` block (environment overrides: `WITAN_S3_PROFILE` and
  `WITAN_S3_REGION`). Witan exports short-lived credentials before each
  omnigraph subprocess, removing the need for a credential wrapper script.
  Requires `witan-core>=0.37`.
- **`witan migrate merge` carries each end's S3 credentials separately.**
  `--from <name>` / `--to <name>` now pass that target's own
  `s3_profile`/`s3_region` for its end of the merge, so two buckets under two
  profiles work in one command. The ambient config's profile is applied only to
  the configured store — the same rule `_store_client` already used for a
  bearer token, because another `s3://` URI is a different bucket that may take
  a different profile. A remote merge's client-side source export honors them
  too; a deployment destination refuses them, since it holds its data tier's own.

## [0.34.1] - 2026-09-16

### Fixed

- **A write naming a slug that does not exist is refused by name.**
  `task_create` with a placeholder blocker, or `workflow_session_start` with a
  mistyped project, used to fail as "omnigraph mutate failed" with the engine's
  error report and land in Sentry (WITAN-6, WITAN-V). When the engine rejects
  an edge for a missing endpoint, the `_tool` wrapper now raises
  `MissingReference` ("task_create: no Task with slug 'tk-…'"), a `Refusal`
  logged at WARNING, so no tool pays an existence read up front.
  `task_link(kind="parent")` to a missing child, which never reached the engine
  and reported success, raises it too. `memory_link` keeps returning
  `linked: false` with the missing slugs.
- **The local CLI prints a `Refusal` as one line.** `main()` only caught the
  remote error types, so a refusal raised by a directly-called tool function
  (`MissingReference`, `WriteBlocked`) escaped as a traceback.

## [0.34.0] - 2026-09-16

### Changed

- **Every edge type is keyed on `(@src, @dst)`.** Re-linking an existing pair
  upserts one row instead of appending a parallel edge, and the upsert replaces
  all of that edge's properties. Needs omnigraph 0.11 and a graph built from
  this schema: a key cannot be added to an existing edge type, so deployed and
  local graphs are rebuilt in the format-9 cutover. The WorksOn/ForProject
  existence reads stay, because they save a write on every lease renewal.
- **`witan migrate storage` rebuilds from the bundled schema and normalizes
  the old export.** The old binary's `schema show` has no edge keys, and a key
  can only be declared when a type is created. The export goes through
  `witan_core.export_rows.normalize_export` before the load, and the result
  reports `edges_collapsed`.
- **`store_merge` / `witan migrate merge` reconcile edges instead of passing
  them through.** On a keyed target a merged edge replaces the target's row, so
  an older or property-less source edge would have erased the target's `role`,
  `author` and `created_at`. Source edges are ranked against the target on
  `(edge, from, to)` with the same rule as the export collapse and load only
  when they win; a re-run loads nothing. The report's passthrough label is now
  "unkeyed".

- **A scanner block is logged at WARNING, not reported to Sentry.**
  `scan.WriteBlocked` is now a `witan_core.refusal.Refusal`, so fastmcp logs it
  at WARNING with no traceback and the client receives the block message
  unchanged. It is still a `RuntimeError`. Requires witan-core 0.35.

## [0.33.0] - 2026-09-03

### Added

- **Memory edges carry properties, and reads project them.** The five
  memory↔memory edges and `Tagged` gained `confidence`
  (`asserted` | `inferred`), `role`, `author`, and `created_at`. omnigraph 0.9.0
  introduced the bound traversal (`$m $w:supersedes $other`), which binds the
  matched edge row and makes those columns projectable, filterable, and
  orderable; before it, a traversal could only assert an edge existed. That is
  why the graph had never recorded who made a link, when, or why.

  - `memory_link` takes `role` (free text: *why* these two are linked, which
    the edge kind alone does not say) and `confidence`, stamps `author` and
    `created_at`, and returns the stamped `edge` — the three machine-set
    properties only. `role` is scanned on the write path and may be redacted
    before it lands, so reporting the caller's own value back would state a
    value that is not in the graph; read it back with `memory_neighbors`.
  - `memory_neighbors` and `memory_get(include_topics=True)` return an `edge`
    dict per neighbour/topic.
  - `Tagged` edges auto-derived from a memory's free-string `tags` are stamped
    `inferred`; a `memory_link(kind="tagged")` naming the topic is `asserted`.
  - `recall` expansion is confidence-weighted: an inferred hop costs an extra
    `WITAN_RANK_W_INFERRED_EDGE` (default 0.35) of distance, accumulated along
    the path so an inferred edge keeps its penalty when the route is extended;
    a neighbour reachable both ways is scored at its best route. It re-ranks
    only — an inferred neighbour is still expanded from and still returned. Set
    the knob to `0` for the previous uniform-hop behaviour.

  **Requires a schema apply.** The properties are an additive migration
  (`omnigraph schema plan` reports `supported: yes`) — no format change, no
  rebuild, existing edges keep their rows with the new properties null. A local
  store picks it up automatically when `schema.pg`'s mtime moves; a **deployed
  graph must have the schema applied before this release serves traffic**, or
  every memory read and write that touches an edge property fails with
  `edge \`X\` has no property \`confidence\``. That error now carries the fix
  (`witan migrate schema`) rather than only the engine's wording.

  **Nothing backfills existing edges**, and a null `confidence` deliberately
  scores as `asserted` — the weight those edges already had. Reading null as
  `inferred` would look more accurate and would silently re-rank every existing
  graph on the day this shipped.

### Fixed

- **`memory_update` no longer accumulates parallel `Tagged` edges.** An insert
  is not an upsert, so re-linking a tag the memory already carried wrote a
  second edge to the same Topic — three updates left four. Harmless while every
  traversal had set semantics, and quadratic the moment a traversal binds the
  edge. Now skips already-linked topics, the same check `witan migrate topics`
  has always done. Pre-existing duplicates are still there; `topic_siblings`
  binds only the SIBLING's edge so they cost linearly rather than as a cross
  product (measured: 32 rows → 8, against 2 for one link apiece).
- **`bin/gen_docs.py` no longer glues a section preamble onto the next edge.**
  A comment block that resumes after a blank line is a new block, so prose
  describing a whole section stops landing in one edge's Meaning cell. The
  generated edge table also gained a Properties column.

## [0.32.0] - 2026-09-03

### Added

- **`witan-probe` Cedar group for synthetic council monitoring.** A fourth
  non-human identity (`svc-witan-probe`), granted `read` + `invoke_query` on
  the `memory` graph only — nothing else. Lets an out-of-band CronJob prove
  `council` answers a real query between pod restarts, a gap neither existing
  health check can see (omnigraph's `/healthz` is unauthenticated and flat by
  design; witan's own probe deliberately answers from process state alone).
  None of the three existing service identities fit: `svc-witan-ci` is
  permanently excluded from the memory graph, `svc-witan-admin` is
  break-glass and should not run on a schedule, and `svc-witan` is the
  serving tier's own live credential — not something a monitoring job should
  hold or rotate in lockstep with. Optional in the deployed cluster the same
  way `witan-admin` is — an environment with no minted probe token simply
  drops the group at boot. See `policy/README.md` and
  ol-infrastructure `tk-an-authenticated-synthetic-probe-for-council-to--e89d8f`.

## [0.31.0] - 2026-09-02

### Changed

- **BREAKING: `witan migrate merge --target <uri>` is now `--target-uri <uri>`.**
  `--target` became an app-level option naming a configured `[targets.<name>]`
  block (below), and `migrate merge` was the one command where the same spelling
  meant something else — a store URI, with `--to` as its target-name flag. Left
  alone, the launcher would have swallowed `s3://bucket/graph.omni` and resolved
  it as a configured target while `merge` received no destination at all, on the
  one command whose whole job is moving data between stores. Only the public
  flag changed; `--from`/`--to` are untouched, and the internal plumbing still
  calls it `target` because internally it genuinely is a target URI.

- **`--target` is an app-level option, so every command takes it.** It used to
  be declared per command, on seven of them, which left `witan tasks`, `witan
  memory` and `witan code index` — the last being the command that *writes* code
  graphs — reachable only through `WITAN_TARGET` or checkout auto-detection. It
  is now bound by the launcher, works in either position (`witan --target ol
  tasks` and `witan tasks --target ol` are the same), and still resolves
  `--target` > `WITAN_TARGET` > `match_*`. The seven commands dropped their own
  parameter: a meta-level flag is consumed by the launcher and stripped from the
  tokens the subcommand parses, so keeping it would have left each of them
  binding `None` and silently falling back to the ambient target.

### Added

- **`witan target set <name> --<key> <value>`** — amend one key on a registered
  target. The previously documented way to do that was `target add --force`,
  which rebuilds the block from the flags it is given and therefore DELETES
  every key it has no parameter for: `author`, `model`, `token`, `code_dir`,
  `code_token`, `index_role` and `actor` were all dropped by a re-register
  replaying the four flags the onboarding doc listed. It hid because one TOML
  block feeds two config models with different field sets, and neither declares
  `extra`, so each silently discards the other's keys. `set` rewrites each named
  assignment where it sits — keeping its indentation and any trailing comment —
  parses the result before writing it, and refuses a value that spans several
  lines rather than half-rewriting it.

- **`witan target add --code-transport` / `--code-server`.** `--remote-url` now
  implies `code_transport = "mcp"`, so a target registered for a deployment puts
  its code graphs there too rather than on the laptop. Written as an explicit
  key rather than by changing the global default, which keeps meaning what the
  in-cluster writers (CI indexer, maintenance jobs) need.

- **`task_comment(slug, text)`** — say something *about* a task without mutating
  it. Every write primitive either overwrote another author's description or
  created a node, so an agent that found a problem with someone else's in-flight
  task had to choose between clobbering their text and inflating the work list.
  A `TaskComment` is attributed, timestamped and append-only, and deliberately
  leaves the task's row alone including `updated_at` — that field doubles as the
  advisory-lease start for an `in_progress` task with no `claimed_at`, so bumping
  it would silently renew a stranger's claim. Surfaced by `task_get` and by the
  UserPromptSubmit hook.

- **`witan whoami` reports code-graph routing.** It answered only the identity
  half while the other half is routed by a separate setting that can, and on
  production did, disagree with it for months with nothing saying so. An
  unreadable code config is now reported in place of the line rather than
  swallowed — `whoami` loads that config nowhere else, so dropping the line read
  as "witan-code is not installed".

### Fixed

- **The local-code-graph warning reaches a reader.** The one runtime detection
  that a target has memory on the deployment and code graphs on the laptop was
  emitted only from `witan serve`, into an MCP subprocess's stderr, while the
  person who could act on it is in a terminal. It now also fires on the CLI
  dispatch path, throttled once per day per target
  (`WITAN_LOCAL_CODE_GRAPH_WARN_INTERVAL`), gated on a tty so the hooks and the
  CI indexer cannot spend the window that was meant for a human.

- **`witan target add`/`set`/`remove` no longer widen the config file's
  permissions.** `os.replace` keeps the *temp* file's mode, which is
  `0o666 & ~umask` — commonly 0644 — so a config chmod'd to 0600 because it
  holds a `token`/`code_token` was quietly made world-readable by any setting
  change. Measured 0600 → 0644 before the fix.

- **`witan whoami` reported a code-graph route indexing does not take.**
  `store_for_repo` checks the MCP transport first and returns without reading
  `code_server`, so a config setting both indexes through the endpoint; the
  reporter checked `code_server` first and said "direct".

- **A witan-code too old for `--target` no longer costs `--output-format` too.**
  The launcher forwards both settings into the mounted `witan code …`, and they
  have different minimum witan-code versions: `witan_code.output` has been there
  for many releases, `witan_code.selected_target` only from witan-code 0.18.0.
  They shared one `try`/`except ImportError`, so an older witan-code sent BOTH
  down the except and silently disabled `--output-format` for `witan code …` —
  a feature that had nothing to do with the newer one, lost with no error.
  witan-code is not a dependency of this package (it is an optional runtime
  mount installed alongside), so nothing constrains the pair and a one-sided
  upgrade is an ordinary user state rather than a mistake.

## [0.30.0] - 2026-09-01

### Added

- **`witan.task_claim.verify` logs `write_graph_commit_id`.** The line already
  carried `caught_up` and `verify_attempts`, but neither is readable on its
  own: `caught_up` is `True` both when the post-write catch-up check ran and
  passed *and* when `write_commit is None` short-circuited it, and
  `verify_attempts` stays `1` in that second case for the same reason. So a
  tier supplying no `graph_commit_id` logs exactly what a healthy verified
  claim logs. Telling them apart previously meant inferring it from a
  neighbouring `witan.task_update.conditional` line, which reports a different
  call's *read* commit. `null` now means the check never ran. Found while
  investigating `tk-investigate-the-root-cause-of-the-2s-verificatio-f154aa`
  against 14 days of deployed production logs.
- **`witan migrate merge` verifies that every source row arrived.** The counts
  it printed said what the merge *decided*; none of them answered "did all of
  it arrive?". The documented way to answer that was `omnigraph export` on both
  stores plus a `jq` type-count comparison, which is unavailable to exactly the
  person who most needs it — once the target is the deployed graph, the data
  tier is ClusterIP-only and an ordinary user holds no bearer token to export
  it. `store_merge` and `merge_store` now also report `source_rows`,
  `passthrough` (edge and unkeyed rows) and `duplicate_slugs`, and the merge
  reconciles them against its decisions: `Verified: all N source row(s)
  accounted for (…)`, showing the arithmetic rather than a verdict the reader
  cannot check. Two identities are checked, because the two transports stop in
  different halves — over the deployment a failed batch returns no decisions
  at all, while in process reconciliation completes over the whole export
  before the first load, so only a written-row check sees a load that died. A
  merge that stops part-way (including one interrupted at the terminal) now
  reports how much landed and that re-running is the remedy, instead of only
  reporting that it failed. A deployment too old to report the fields says so
  rather than computing a zero, which would have read as a merge that lost
  every edge row in the source.

- **`task_search`/`workflow_project_search`: BM25 full-text search for Task and
  WorkflowProject nodes.** Only Memory had full-text search before this —
  `task_list`/`workflow_project_list` are filters, not ranked search, so there
  was no way to ask "does something like this already exist" for a task or
  project. `task_create`/`workflow_project_create` now also return a
  `similar` field (top 3 title matches, warn-only — never blocks creation),
  surfaced by the CLI (`witan task create` / `witan project create`) as a
  `similar:` line per match. Phase 0 of a 3-phase plan to reduce duplicate
  task/project tracking: lexical search first, embeddings only if this proves
  insufficient in practice. See memory
  `pf-analysis-embeddings-for-task-workflowproject-mem-73b601` in the shared
  witan memory graph for the full rationale.

- **`task_claim` reports whether its holder names a session.** The success
  return gains `"qualified"`, and a deployed call that defaulted the holder and
  received no `session_id` also gets a `"warning"`. Without the id, one
  person's concurrent sessions all claim under the same name, the
  `current_holder != holder` contention check cannot separate them, and the
  second session silently renews the first's lease while being told it claimed.
  The server cannot supply the id (a pod has no `$CLAUDE_SESSION_ID`, MCP
  carries no session state), so this is reported rather than refused. Sampling
  the deployed graph found 13 such claims across three people. An explicit
  `assignee` is exempt. See the 2026-08-27 addendum to ADR-0003.

### Changed

- **Floor raised to `fastmcp>=4,<5`.** FastMCP 4.0 went GA; the
  `fastmcp>=3.4.2,<5` straddle this package carried alongside witan-core is
  dropped. No behavior change on this package's own code — witan-core's
  version-sniffing shims are what actually moved (see its changelog); this is
  a dependency-floor release, breaking only for a caller still resolving
  fastmcp 3.4.x, which pre-1.0 semver treats as a MINOR bump. Closes
  `tk-move-the-fastmcp-floor-to-4-when-4-0-goes-ga-454f78`.

- **A deployed witan with no caller JWT now refuses instead of falling back to
  the service credential.** `_resolve_client` handed those requests
  `_default_client`, whose token is `WITAN_MEMORY_TOKEN` — bound to
  `svc-witan-ci`, which `policy/memory.policy.yaml` declares no group for. Every
  call through it came back `unknown actor 'svc-witan-ci'`, which is also what a
  genuinely missing actor-token entry says, so a guaranteed 403 was masking a
  real signal. ADR-0004 kept the fallback for admin/migration CLI commands "run
  inside the deployed container"; those run in the migration Job and break-glass
  pod, neither of which sets `WITAN_OIDC_ISSUER`, so they take the local branch
  and are unaffected. See the 2026-08-27 addendum to ADR-0004.

### Fixed

- **The `witan-task` skill told callers to pass the session id as `assignee`.**
  That replaces the holder instead of qualifying it, recording a session and no
  person — there is one such holder in the deployed graph. It now says to pass
  `session_id`, and to reserve `assignee` for a genuinely different worker.

### Fixed

- **The umbrella CLI configures observability, which is what actually covers
  the CI indexer.** `witan code …` mounts witan_code's cyclopts App but not its
  meta launcher, so `witan code index` — literally what
  `docker/witan-ci-index.sh` runs — dispatches through `witan.cli._launcher`
  and never executes witan-code's own. Configuring it only there (the first cut
  of this fix) left the production path with no Sentry client and the incident
  it was written for just as silent. The output-format forwarding a few lines
  down is the tell: it exists because witan-code's launcher, which sets that
  itself, is bypassed. Caught in review on #288.

<!-- scriv-end-here: a real `## [Unreleased]` heading below was never
renamed when it shipped, and scriv's version parser rejects any non-version
`## [...]` heading in the entries it scans. This walls off the rest of the
archive (everything below here is untouched history) rather than rewriting
what actually happened. -->

## [Unreleased]

### Changed

- **`import witan.server` needing the omnigraph binary is now a decision on
  record, not an open question.** On a fresh install the module raises
  `RuntimeError: omnigraph binary not found`, because `_ensure_graph` creates
  the local store at module scope. `bin/check_core_floor.py` printed that on
  every run under `UNRELATED`, alongside genuinely unexplained failures, which
  is how a report becomes a line people learn to ignore.

  Deferring the bootstrap to first use was weighed and declined. Importing this
  module IS a write and the CLI depends on it: `_srv` diagnoses routing before
  importing and hands the guard the import unevaluated, so a refused write never
  reaches the store — the #261 fix, for a `task close` that reported success
  against a graph nobody was reading for nine days. That invariant is checkable
  in one line (`"witan.server" not in sys.modules`); "touched on first use"
  would not be.

  `_ensure_graph`'s docstring now carries the reasoning, and the floor check
  reports this case as EXPECTED with its reason rather than as an anomaly.
  Entries are matched on module, exception type and a message substring
  together, so an unrelated `RuntimeError` from the same module cannot inherit
  an explanation that does not apply to it. No behaviour change.

## [0.29.1] - 2026-08-24

### Fixed

- **`task_update(status="in_progress")` could stamp a lease with nobody named
  as holder.** It set `claimed_at` — deliberately, so "started" has one
  representation rather than reading as instantly and permanently free — but
  never touched `assignee`, so a caller that used it instead of `task_claim`
  to mark work started (a common substitution: "update the status" reads as
  the obvious verb, and the docstring only *preferred* `task_claim` rather
  than refusing) left the task at `(in_progress, claimed_at set, assignee
  null)`. `task_claim` correctly refuses that state and correctly cannot say
  who holds it — which is exactly right once reached, but the state should
  not have been reachable through the normal tool surface in the first
  place. Live-checked against the deployed graph: several tasks across
  unrelated projects are in it right now, so this was not a one-off.

  `task_update` now defaults a missing `assignee` the same way `task_claim`
  does — via `_claim_holder`, qualified by a new `session_id` parameter for
  a deployed caller the same way `task_claim`'s already is — but only to
  fill a genuine gap: a task that already has an assignee keeps it, so
  marking someone else's task `in_progress` to log status does not silently
  reassign it. The fill is resolved by `_update_task` itself, against the
  read it takes immediately before writing — not from a value `task_update`
  precomputed off an earlier, separate read — so a real `task_claim` landing
  in between cannot be silently overwritten by a stale default. Existing
  rows already in the broken state are left to their lease rather than
  swept — a `readiness.status_pickable` task without a live lease is
  reclaimable regardless of `assignee`, and backfilling one for another
  actor's already-in-progress work would mean guessing an identity there is
  no way to know correctly.

  A blank `assignee` is now normalised to "not provided" rather than written
  through. `_claim_holder` had always read one that way (`if assignee:`)
  while the write path tested `is not None`, so the two disagreed and an
  explicit `assignee=""` slipped past both halves of the fix above — the
  blank was written AND the default declined to fill it, reconstructing the
  same unnameable-holder state through the very parameter meant to prevent
  it. Worse, on a task that already had a holder the blank silently
  *cleared* it: a live lease whose owner was erased by a call that named
  nobody. Blank now means "leave the assignee alone", so it fills a gap like
  any other missing value and never clears one; whitespace counts as blank,
  since a holder is displayed to humans and matched by `_holder_matches` and
  `" "` names nobody either. Clearing an assignee is still deliberately not
  offered here.

## [0.29.0] - 2026-08-24

### Fixed

- **`witan migrate merge` no longer discards a divergent edit in silence.**
  Reconciliation is newest-record-wins per node, which is right when one side is
  simply stale. It is not the same thing when BOTH stores have written the same
  node since they last agreed: there the loser's edit is deleted, and several
  witan fields are append-only logs rather than values —
  `WorkflowProject.description`, which accretes status blocks, above all. Hit
  for real on 2026-08-19, where the local store held the fourth update to a
  project description and the deployment held the fifth, and merging either way
  would have dropped one permanently.

  The loss was invisible: a discarded divergence counted as `kept`, the same
  bucket as the 3000-odd nodes that genuinely needed no action, and `--dry-run`
  printed `kept-target` for it exactly as it did for them.

  A merge now records a watermark for the pair of stores — the newest timestamp
  in the source, and the newest that will be in the target once its winners land
  — in `~/.config/witan/merge-watermarks.json` (`$WITAN_MERGE_WATERMARKS`). The
  next merge uses it to name every node both sides have written since, with both
  timestamps and which side was kept. The merge rule is unchanged and nothing is
  auto-merged; what changes is that the slugs to reconcile by hand are now
  nameable. The decisions carry a `diverged` flag and the counts a `diverged`
  total, which cuts across `updated`/`kept_target` rather than partitioning with
  them.

  Each side is only ever compared against its own mark — a source is a laptop's
  clock and a deployed target is a cluster's, and comparing across them would
  read skew as divergence. The first merge of a pair has no watermark and says
  so, which is "cannot tell", not "nothing diverged". `--dry-run` reports
  divergence but records nothing, since it wrote none of the winners its mark
  would describe.

  Over the deployment the watermark crosses as a `store_merge` parameter and is
  threaded batch to batch, so the mark the client records covers the whole merge
  rather than its last batch. A deployment too old to return one yields no mark
  at all rather than a partial one, and the CLI says the next merge will be
  blind.

## [0.28.0] - 2026-08-21

### Fixed

- **The launch surfaces that hand an agent a list of ready tasks now tell it to
  claim one before working it.** `witan task run` has always claimed before
  launching, so its agent arrives holding the task. `witan project run` does
  not — it passes up to 20 ready tasks and cannot know which the agent will
  pick, so claiming them all would hold leases on work nobody starts. Its
  prompt named only `task_close` and `workflow_project_advance`, so the whole
  list stayed unclaimed while being worked.

  That is not a bookkeeping gap. `in_progress` with a live lease is what makes
  `task_ready` hide a task from the next session and what makes `task_claim`
  refuse a second holder; an unclaimed task being actively worked is
  indistinguishable from one nobody has touched. On 2026-08-21 two sessions
  took the same task off that list and wrote the same fix for it in parallel
  (#271 and #272), each unaware of the other, and it only surfaced when the
  second one hit a merge conflict.

  The project-run prompt now says to claim each task as it is reached, that a
  refusal means someone else is on it, and to `task_release` anything claimed
  and then dropped. Both prompts also state what a claim actually buys: it is
  a lease, not a lock — it lapses after `CLAIM_LEASE_SECONDS` (60 minutes) and
  nothing on the launch path renews it, so an agent still working past that
  has to call `task_claim` again or the task returns to ready work underneath
  it. The session-context hook's ready-task list says the same
  in place of its old "use `task_update`/`task_close` … to claim and progress
  them", which read as something to do at some point. The single-task prompt
  states which case it is in — claimed for you, or claim it first under
  `--no-claim` — rather than telling an agent that already holds the lease to
  take it again.

- **The `witan-task` skill states the rule once, up front, and not only for its
  own interactive path.** Claiming was described inside "Triage ready work",
  where it applied to a human picking from a menu and said to *ask* whether to
  claim. The rule is now that any `tk-` task you start gets claimed first —
  whatever surfaced it: this skill, the session context's ready list, a
  `witan project run` prompt, or a slug someone named — and the skill
  description says so, so it is discoverable from those other entry points.

## [0.27.0] - 2026-08-21

### Changed

- **Raised the `witan-core` floor to `>=0.32` — a RUNTIME floor.** `setup` now
  calls `install_omnigraph(dry_run, strict=False)` to keep the old
  keep-going-on-a-refusal behaviour, which witan-core 0.32.0 made opt-in when
  it started raising `OmnigraphInstallFailed` by default (see witan-core's
  CHANGELOG for why the CI callers needed that default). Anything below 0.32
  has no `strict` parameter, so resolving below it is a `TypeError` **when
  setup runs** — the module imports fine and every test passes, which is exactly the
  case `just check-core-floor` documents itself as unable to catch.

  No behaviour change for anyone: `setup` keeps going on a refused binary and
  keeps printing the reason, as before.

  0.32, not the 0.31 this branch was authored against: agent-kit#276 took
  0.31.0 while this was open. The pyproject line auto-merged without a
  conflict on rebase — both sides named the same number — so this floor has
  to be re-checked by hand each time, and a value one release low is silent.

## [0.26.0] - 2026-08-21

### Fixed

- **A deployed `task_claim` never recorded the branch it was claimed on.** It
  called `repo_module.detect()` and `repo_module.current_branch()` on the
  *server*. Under local stdio that is correct — the server is a child of the
  agent and shares its working directory — and under a deployment it runs in a
  container with no checkout, so both answered nothing,
  `_code_branch_steps` took its `if not repo` / `if not branch` early exit, and
  no `CodeBranch` and no `WorksOn` edge were written.

  Nothing surfaced: that exit is not the failure path, so not even the
  `witan.code_branch.tracking_failed` warning fired, and the claim returned
  `{"claimed": true}` as usual. Every branch→task link was therefore local-only,
  which is why 0.24.0's `task_for_branch` answered zero for a branch that had
  just been claimed on, and why the `## In-Flight Branch` block still could not
  render for a deployed user.

  `task_claim` now takes `repo` and `branch`, `workflow_session_start` takes
  `branch` (it already had `repo`, so only half of its `ForProject` edge was
  affected — enough to skip the whole `CodeBranch`), and the remote proxy fills
  both in client-side. The server-side read remains as a fallback for the
  in-process case, where it is the right answer; an explicit value from the
  caller always wins over it.

  Measured against a real deployment rather than inferred: claiming a task from
  a checkout against CI 0.24.0 succeeded (`status=in_progress`) while
  `task_for_branch` for that same branch returned zero.

### Added

- `_BRANCH_IS_CHECKOUT` / `_BRANCH_IS_EXPLICIT` classify every tool declaring a
  `branch` parameter by whether that branch is the caller's checkout or one they
  are asking about. `test_every_branch_tool_is_classified` fails on an
  unclassified tool — the mirror of #268's `repo` guard, added because this bug
  left no error behind and a second one would not either.

### Changed

- Raised the `witan-core` floor to `>=0.30` for the `_resolve_branch` /
  `_branch_means_checkout` hooks. Behavioural, not bookkeeping: on 0.29 the
  overrides target base methods that do not exist, so they are never called,
  nothing fails to import, no test fails, and the branch stops being sent —
  restoring the bug above in full.

## [0.25.0] - 2026-08-21

### Fixed

- **Memories you migrated are yours again, and deletable.** A local store
  writes `author` from `WITAN_AUTHOR` / git `user.name` / `$USER`; a deployment
  resolves it from the token's `preferred_username`. `store_merge` preserved
  each row's original value, so every row a user migrated arrived carrying a
  name their deployed identity can never match — and `memory_delete` refuses
  everyone but the author. The result was that **every memory in a migrated
  store became permanently undeletable by the person who wrote it**
  ([#267](https://github.com/mitodl/agent-kit/issues/267)), with no
  client-side workaround: once `remote_url` is set, `cfg.author` is ignored for
  that comparison.

  `witan migrate merge` now tells the deployment which identity the incoming
  rows carry, and rows matching it are restamped to the calling actor. Rows
  authored by anyone else are untouched, which is what makes this safe to do by
  default: on your own store every row matches, so nobody has to discover a
  flag; on a teammate's export nothing matches, so merging their store through
  your credential cannot quietly reattribute their work to you.

  The migration runbook already promised this ("written **as you**, under your
  own credential") — it was true of authorization and not of attribution.

### Added

- **`witan migrate claim-authorship`** — take ownership of rows an earlier
  migration left under your local name. Needed because the fix above only helps
  rows arriving from now on: re-running the merge cannot repair a store already
  merged, since reconciliation is newest-record-wins and a re-sent row loses to
  its own already-applied copy. This rewrites in place instead, across all five
  authored node types (`Memory`, `WorkflowProject`, `WorkflowSession`,
  `WorkflowTrace`, `Task`).

  Output goes through `esc()` at the render boundary (0.23.0's rule): an
  author string is stored content, and a lowercase bracketed substring in one
  would otherwise be dropped silently from the very message meant to show
  which identity replaces which, while a bracketed absolute path would take
  the command down with `MarkupError`.

  Dry by default; `--was` defaults to this machine's configured local author,
  which is the right answer when repairing your own cutover from the same
  checkout. Idempotent — a second run finds nothing. Writes are flushed in
  `_MIGRATE_BATCH_SIZE` chunks through `change_many`: a whole-store repair
  writing per row would leave one Lance version per matching slug, which is
  the fragmentation `_backfill_topics` already batches to avoid and is the
  difference between one flush and an afternoon against a deployed data tier.

  It does **not** verify that the name you claim was ever yours, and that is
  deliberate rather than an oversight: `store_merge` already accepts whatever
  `author` a row carries (the basis of the hand-edited-export workaround in
  #267), so this makes an existing capability usable without hand-editing a
  JSONL against a live shared graph rather than creating a new one.
  Constraining it means constraining `store_merge` too — the ADR-0004 D5
  revisit, recorded there as its own decision to take rather than folded into
  this fix.

- `store_merge(claim_from_author=…)` and a `claim_authorship` tool, the MCP-tier
  halves of the two above. `set_*_author` mutations are deliberately separate
  from `update_memory` / `update_task`: folding `author` into those would make
  attribution editable through `memory_update`, where nothing constrains who
  you may claim a row for.

### Changed

- ADR-0004 gains an addendum recording that D5's "no backfill" assumption did
  not survive store migration, and that `author` — which D5 calls descriptive —
  is in fact the only row-level ownership control witan has, because ADR-0002
  records that Cedar cannot scope a delete to a row's owner.

## [0.24.0] - 2026-08-21

### Added

- **`task_for_branch(branch, repo=None)`** — the tasks a git branch is already
  linked to, via the `WorksOn` edge a successful `task_claim` writes.
  `workflow_session_start` also touches the branch's `CodeBranch` but links it
  `ForProject`, not `WorksOn`, so a session-only branch has no task to return.
  The underlying `code_branch_tasks` query had no tool in front of it, so it
  was reachable only by a direct store read.

### Fixed

- **The `## In-Flight Branch` block now renders on a deployed target.** It
  warns a session that its current branch is already linked to an open task,
  and prints who holds it. 0.21.0 routed the context hook through the
  deployment but had no tool for this read, so it passed `open_branch_tasks=[]`
  unconditionally — leaving the block live only for local single-user stores
  and dead for every deployed user.

  That is backwards for what the block is for. On a personal store the linked
  task is almost always your own; on a shared graph it may be held by someone
  else, and the block is the only thing that says so before a second person
  starts the same work.

  The remote read is isolated the way the local path's already is: a
  deployment that predates `task_for_branch` answers with an unknown-tool
  error, and that must cost this block alone rather than the projects and
  ready-tasks block rendered above it. **The tool has to be deployed before
  the block appears** — a client on 0.24.0 against an older server degrades
  exactly as 0.23.0 did, and says so under `--debug`.

  Stale-repo-case detection still has no remote equivalent and is still
  reported unavailable; it only nags about running `witan migrate repo-keys`.

## [0.23.0] - 2026-08-21

### Fixed

- **CLI renderers no longer drop bracketed text from stored content.** Rich
  reads `[...]` in `Console.print` as a style tag, so a task resolution saying
  `code_transport is not set on [targets.production]` printed as
  `code_transport is not set on ,` — the identifier naming *which* target was
  misconfigured was the part removed, and nothing indicated anything was
  missing. Reading the same task back through `task_get` showed the stored text
  intact, so this was always display-only.

  0.18.0 escaped the four `witan serve` startup sites it had just written, one
  call site at a time; every other renderer kept printing stored text straight
  into markup. The escaping now happens at the two shared boundaries —
  `render_table` per cell, and `esc()`/`print_error()` for the line-oriented
  renderers — rather than per call site, since per-site escaping is exactly how
  the first fix left the rest broken. `witan task show`, `task close`,
  `project show`, `project status`, `trace show`, `session list`, `migrate`,
  `whoami` and the pickers all print stored text whole again.

  Dry-run prompt output (`witan task run --dry-run`) turns off all three of
  Rich's substitutions rather than escaping — it exists to show the exact text
  the agent will receive, and `markup=False` alone still rendered a prompt
  saying `:warning:` as ⚠ while the agent got the literal characters.

  Most of these went silently: Rich drops a tag it cannot resolve to a style,
  so `[rank]`, `[targets.production]` and a markdown `[link]` all just vanish.
  One shape is worse — a bracketed absolute path (`[/var/lib/witan]`) parses as
  a *closing* tag and raises `MarkupError`, taking the whole command down.

## [0.22.0] - 2026-08-21

### Fixed

- **`memory_update` and `task_update` no longer re-scope a row to whichever
  repo the caller happens to be sitting in.** Against a deployment, any
  `memory_update` that omitted `repo` — updating only `tags`, or only
  `confidence` — silently rewrote `repo` to the caller's detected repo. Because
  `memory_search` and `memory_list` are repo-scoped by default, the memory then
  vanished from reads in the repo it actually documents, with no error and no
  warning ([#268](https://github.com/mitodl/agent-kit/issues/268)).

  The rewrite came from the client, not the server. `_update_memory` merges
  `changes.get("repo", current.get("repo"))` and has preserved the stored value
  correctly since #170 — but the remote proxy injected a detected `repo` into
  every tool declaring the parameter, so by the time the server saw the call,
  `repo` was no longer omitted. The mechanism now lives behind witan-core
  0.29.0's `_repo_means_detect` hook, and `_REPO_IS_UPDATE_FIELD` names the two
  tools where an omitted `repo` means "leave it": `memory_update` and
  `task_update`. Correcting a repo by passing one explicitly is unaffected —
  that is what the parameter is for (#145).

  `task_update` was not in the report and fails identically; it has the same
  "only non-null arguments are applied" contract over the same server-side
  merge.

  Reproduces only over the proxy, which is why it survived: under local stdio
  nothing injects a repo, and the memory being edited usually belongs to the
  repo you are sitting in anyway. The regression tests therefore run through
  the in-memory proxy harness rather than the direct tool surface. A third test
  fails on any tool that declares `repo` and has not been classified as scoping
  or updating, so the next such tool cannot inherit a meaning by accident.

  **No deployment roll is involved.** The issue reasoned that `main` looked
  correct and inferred deployed-version drift; the defect ships in the client,
  and rolling the service would not have changed the behaviour.

### Changed

- Raised the `witan-core` floor to `>=0.29` for the `_repo_means_detect` hook
  above. This is a behavioural floor, not a bookkeeping one: on 0.28 the
  override targets a base method that does not exist, so it is never called,
  nothing fails to import, no test fails, and the re-scoping returns. It
  subsumes 0.21.0's `>=0.28`, which stays satisfied.

## [0.21.0] - 2026-08-21

### Fixed

- **`witan project show`, `witan trace show`, and `witan session list` no
  longer crash against a deployed target.** All three bypassed the MCP tool
  layer with `s.client.read(...)` to reach queries with no dedicated tool —
  correct for the in-process local server, where `s.client` is a real
  omnigraph client, but `RemoteServerProxy` has no `client`: `__getattr__`
  handed back a plain dispatch closure for that name, and `.read(...)` on it
  raised `AttributeError: 'function' object has no attribute 'read'`.

  Routed through existing tools instead — `workflow_project_get_blockers`,
  `workflow_trace_get`, and a new `include_superseded` flag on
  `workflow_session_list` (for `session list`'s dedupe view, the one caller
  that wants superseded rows back) — which dispatch correctly against either
  target. Regression-tested end to end against a real `RemoteServerProxy`.

### Changed

- Raised the `witan-core` floor to `>=0.28` for the refreshed omnigraph
  `edge` digest (see witan-core's CHANGELOG) — a version below it fails
  `witan setup`'s checksum and leaves the CLI with no binary at all.

## [0.20.0] - 2026-08-20

### Fixed

- **A CLI write run from a directory no target matches no longer lands on the
  local store and reports success.** Target selection is path-based, so
  `[targets.production]` claiming `~/code/mit` via `match_paths` routes to the
  deployment from inside a matched checkout and to
  `~/.local/share/witan/graph.omni` from anywhere else. Nothing in the output
  distinguished the two: `witan task close` printed `Closed <slug>` and the
  full resolution text, exited 0, and the deployed graph still showed the task
  `open` with `closed_at: null` nine days later. Found by tripping over it —
  five closes run from a scratch directory, none of which applied.

  The same family as the `witan serve` defect fixed in 0.18.0, on the other
  path out of the same config file. `serve` now refuses to start rather than
  fall back; the CLI kept falling back, per command.

  Writes now refuse, naming the store they would have written, the deployed
  targets that exist, and the three ways forward (run from a matched checkout,
  `WITAN_TARGET=<name>`, or `WITAN_MEMORY_URI` to choose a local store on
  purpose). Reads still fall back — a stale read is recoverable in a way a
  write to the wrong graph is not — but announce which store answered.

  The message names `WITAN_TARGET` rather than `--target` deliberately: the
  flag exists only on `login`/`logout`/`whoami`/`run`/`migrate merge`, and not
  on `task close` — the command that produced this report. The env var is read
  for every command.

  Scoped to the ambiguous case only. An install with no `remote_url` target
  has no deployment it could have meant, and behaves exactly as before; so
  does one where a target matched, `WITAN_MEMORY_URI` is set, or config.toml
  sets a global `server`, all of which name the store deliberately.

  The message names `WITAN_TARGET` rather than `--target` deliberately: the
  flag exists only on `login`/`logout`/`whoami`/`run`/`migrate merge`, and not
  on `task close` — the command that produced this report. The env var is read
  for every command.

  Two defects in the first revision were caught in review, both real. The
  guard imported `witan.server` before refusing, and that import runs
  `_ensure_graph` at module scope — so it created the local store and
  re-applied its schema before saying no. Refusing after the side effect is
  not refusing; the import is now deferred behind the first allowed read.
  And `witan session list`, `witan trace show` and `witan project show` call
  `s.client.read(...)` directly, going around the tool surface a tool-name
  allowlist covers, so refusing `client` wholesale broke three working read
  commands. `client` is now a facade over `read`/`graph_uri` only — handing
  back the real client would let the one path that already bypasses the tool
  layer bypass the guard too.

### Added

- `config.diagnose_local_dispatch()` / `config.LocalDispatch` — classifies a
  local-store dispatch as deliberate or accidental, and
  `witan.cli.local_dispatch` acts on it. The guard is a proxy over the
  in-process server rather than a check at each of the ~50 dispatch sites,
  which are not uniform (`_fn(s.tool)` in most of the CLI, `s.tool()` in
  `witan migrate`) — a per-site list would have the same shape as the bug,
  where the one site somebody forgets is indistinguishable from it.

## [0.19.0] - 2026-08-20

### Added

- **`witan migrate merge --from <name>` / `--to <name>`** — name a configured
  `[targets.<name>]` block on either end of a merge, where `--target` stays a
  literal store URI. `--from` resolves the block's `server` as the source; a
  target carrying only a `remote_url` has nothing to export and is refused by
  name rather than silently doing nothing. `--to` builds that target's
  destination directly: the deployment's proxy when it has a `remote_url` (the
  explicit spelling of `WITAN_TARGET=<name>`, which was previously the only
  supported way to aim a cutover), or its `server` as a target URI when it
  does not.

  `--to` and `--target` are mutually exclusive, as are the positional source
  and `--from`; both combinations name one end twice, so they are refused
  rather than resolved by an unstated precedence rule. With neither new flag,
  resolution is exactly as before: positional source, ambient `_srv()`.

  A named target is resolved *whole*, not reduced to its `server` string: a
  remote target's `graph` is folded into the URI as `/graphs/<id>` (nothing
  downstream can recover it otherwise), a `file://` server keeps its scheme,
  and a target declaring a `token` this path cannot carry is refused rather
  than authenticated with whatever `OMNIGRAPH_BEARER_TOKEN` happens to be
  exported.

### Changed

- **`witan-core` floor raised to `>=0.27`** — the one entry in that list that
  is not about a missing symbol. 0.26.0 pins the moved omnigraph `edge`
  digest, so `witan setup` against it fails the checksum and installs no
  binary; `witan/server.py` bootstraps a graph at import time, so the CLI is
  unusable rather than degraded.

- **`docs/migration-runbook.md` is now a sequence of steps.** The cutover
  leads with `witan migrate merge <store> --to ol` in place of an
  `export WITAN_TARGET=ol` line, and gains a take-stock step: inventory the
  local store by repo before merging it into a shared graph, with a two-pass
  `jq` filter for anything that should stay behind. The verified `--mode
  merge` collision behaviour, the slug-collision arithmetic, and the BM25
  measurement behind "verify by slug, not by search" move to
  `docs/store-merge-findings.md`.

### Fixed

- **The runbook no longer recommends `witan memory show <slug>`**, which does
  not exist — `witan memory` is search-or-list only, so the one step "verify
  by slug, not by search" exists to protect had no working spelling. Replaced
  with a `witan memory --kind <kind>` listing and `witan task <slug>`, both of
  which read the graph directly rather than through BM25.

## [0.18.0] - 2026-08-19

### Fixed

- **`witan serve` no longer silently opens the LOCAL store when the matched
  target is a deployed one.** `config.load()` builds `graph_uri` from a
  target's `server` field only, so a target declaring `remote_url` and no
  `server` fell through every candidate to the default local store — with no
  error and no warning. `serve` opened it, while the CLI
  (`cli._common._srv`) dispatched to the deployment from the same config, in
  the same directory, at the same moment. An agent's writes and its
  operator's `witan` commands went to two different graphs, and nothing said
  so.

  Observed in production on 2026-08-19, the day `[targets.production]` took
  over `~/code/mit` via `match_paths`: three `workflow_session_start` calls
  failed against a wedged local store while the deployment's log recorded no
  such call at all, and the CLI-backed context hook was reading production
  throughout. It was invisible until then only because the previously
  matching target declared a *local* `server`, so both paths had agreed.

  This is the failure `RemoteServerProxy._unreachable_hint` already refuses
  to allow on the CLI side, in its own words: falling back silently "would
  split your memory across two graphs with no signal that it happened,
  leaving a merge nobody knew to run."

### Added

- **`witan serve` re-serves a deployed witan's tool surface**
  (`witan.remote.serve`). The tools are read off the DEPLOYMENT — names,
  schemas and descriptions — so the deployed release stays the authority on
  what it serves and a version skew cannot produce a locally-invented schema.
  Each call dispatches through the same `RemoteServerProxy` the CLI uses, so
  client-side context injection (`repo`, `session_slug`, `session_id` from
  the local checkout) and token refresh behave identically either way.

  The local hop exists precisely because the deployment cannot see the
  caller's checkout; an agent pointed straight at the endpoint would have to
  know and pass all three itself on every call.

- **A refusal to start, rather than a fallback, when the deployment cannot be
  reached** (`witan.cli.remote_errors`). An MCP server's stderr is read, if
  ever, long after the fact — the visible symptom is only that the witan
  tools are missing — so the message carries the whole diagnosis: the
  endpoint, which setting supplied it, why no fallback happened, and both
  ways forward (`witan login`, or `WITAN_TARGET=<local target>`).

- **A startup warning when the memory graph is deployed but code graphs are
  not.** The two are routed by separate settings (`remote_url` and
  `code_transport = "mcp"`) with nothing tying them together, and a target
  that sets only the first leaves branch indexes on one machine — which
  defeats the reason branches are indexed per writer at all: so another
  session, and another developer, can see work still in flight. A warning
  rather than a refusal, since a local code graph is legible from the outside
  (`witan code` reports its store path) and is a legitimate choice before
  cluster graphs are provisioned.

  `code_*` is deliberately NOT proxied: indexing reads source files, so
  witan-code must run where the checkout is. Its graph still belongs in the
  cluster, via `code_transport = "mcp"` routing the STORE through the
  deployment's `code_store_*` tools.

- **Re-serving a deployed target is stdio-only.** Every call this process
  forwards is authenticated with the OIDC token of the user who started it,
  and the process authenticates nobody inbound — so over a socket it would be
  a credential-sharing proxy, letting anyone who can reach the port act as
  that user with none of the per-caller JWT->actor mapping (ADR-0004) the real
  deployment does. `--host 0.0.0.0` is documented on this command, so that was
  reachable by configuration rather than only by mistake. The deployment's own
  `--transport streamable-http` is unaffected: it serves its own graph and has
  no `remote_url`, so it never takes this branch.

### Changed

- **Startup diagnostics now go to stderr, not stdout.** Under the default
  stdio transport stdout IS the JSON-RPC channel, so a message printed there
  is a non-protocol line mid-stream that can stop the client completing MCP
  initialization — and it was invisible to the person it was written for.
  Dynamic text in those messages is Rich-escaped: the code-graph warning
  interpolates a target name as `target [production]`, which Rich otherwise
  parses as a style tag and silently swallows, leaving a warning that names
  no target at all.

- Requires `witan-core>=0.26` for `RemoteMCPProxy.dispatch` and
  `RemoteMCPProxy.remote_tools`.

## [0.17.6] - 2026-08-19

### Changed

- **Every MCP tool parameter now carries a description in its JSON Schema.**
  62 of 200 parameters across 25 tools had none, because FastMCP builds the
  schema from the docstring's numpydoc `Parameters` section and a parameter
  with no entry there gets no `description`. That schema is what reaches the
  model, so an agent calling `task_update` was choosing among 12 undescribed
  parameters from names and types alone — this is tool-calling accuracy, not
  just documentation. The worst gaps were `task_update` (12), `memory_update`
  (10), and `recall` (9).

  The descriptions record what a parameter *does to the graph* rather than
  restating its name. Notably: `task_update.status` stamps a lease on
  `in_progress` and unblocks dependents on `closed`, so it is not a plain
  field write; `task_update.parent` writes the `parent_slug` field and the
  `ParentOf` edge in one commit; `memory_update.tags` leaves `Tagged` edges in
  place for removed tags, because edges cannot be individually retracted;
  `recall.hops` is clamped to 0–2; and `store_merge.dry_run` is the only way
  to preview which side wins each `(type, slug)` before the graph changes.

## [0.17.5] - 2026-08-19

### Changed

- **Collapsed several more multi-commit write paths to one commit each**,
  continuing #226's audit: `task_link`'s `blocks` and `parent` kinds (edge +
  denormalized field sync), `workflow_project_block` (edge + `blocked_by`
  sync), and `workflow_trace_mine`'s trailing writes (an `Informed` edge per
  mined memory plus the trace's own annotation update, previously N+1
  separate commits after the mined memories themselves). Nothing about what
  gets written or returned changes — only how many Lance commits it costs.
  `workflow_project_unblock`/`task_unlink`'s edge-removal paths are
  deliberately NOT touched here: `_unlink_edge`'s delete-then-reinsert
  sequence can't share a commit with the trailing field update anyway —
  omnigraph rejects a mutate body mixing deletes with inserts/updates — so
  batching those needs a different shape, not this pass's mechanism.

## [0.17.4] - 2026-08-18

### Fixed

- **`task_claim` no longer leaks a raw omnigraph conflict to callers under
  write contention.** Fixes
  tk-task-claim-exhausts-its-3-attempt-no-backoff-cas-674414: the CAS retry
  loop fired 3 immediate, unbacked-off attempts and, on exhaustion, re-raised
  the raw `OmnigraphConflict` — surfacing omnigraph's internal "write
  authority ... changed during preparation" text straight through the MCP
  boundary whenever an unrelated write kept colliding on a hot table (most
  often `node:Task`, written by every claim/update/close across every
  session). Widened the retry budget to 5 attempts, added jittered backoff
  between them, and report exhaustion as a structured `{"claimed": false,
  "reason": "contention"}` instead.
- **A CAS retry no longer risks resurrecting a task that closed mid-retry.**
  `_update_task`'s merge sets `status` from the caller's `claim` dict
  unconditionally, regardless of what its own fresh read shows, so a retry
  that didn't revalidate first could silently revert a close (or a new
  block) committed during the backoff window back to `in_progress`. The
  post-conflict re-read now checks for `closed`/`blocked` and reports that
  reason instead of ever looping back into a write that would stomp it.

## [0.17.3] - 2026-08-18

### Fixed

- **`task_claim`'s post-write verification no longer trusts a stale
  re-read.** Fixes tk-mutual-exclusion-violated-2-of-8-racers-both-got-52b3dd:
  under concurrent load, an unconstrained verification read could return a
  snapshot up to 2 seconds older than a rival's write that had already
  committed, letting two racers both observe themselves as the winning
  claimant. The verification read stays unconstrained (so it can still see
  a legitimate later clobber — a rival `force` claim, a concurrent
  `task_update`) but now retries, comparing its own reported
  `graph_commit_id` against the claiming write's, until it has caught up.
  Raised the `witan-core` floor to `>=0.25` for `change()`'s widened return
  value, which supplies that comparison floor.

## [0.17.2] - 2026-08-18

### Changed

- **Raised the `witan-core` floor to `>=0.24`** and requested its new
  `sentry` extra. 0.23 has no `sentry` extra published, so a lower floor
  would let an external install resolve a witan-core that silently lacks
  Sentry support (or errors on the unknown extra) rather than getting the
  `SENTRY_DSN`-gated reporting this release adds.

## [0.17.1] - 2026-08-18

### Added

- **Claim tracing: `witan.task_update.conditional` and
  `witan.task_claim.verify`.** Together they record, per racer, the
  `graph_commit_id` its conditional claim FENCED against and the one its
  post-write verification read was SERVED AT.

  Diagnostic for a mutual-exclusion violation observed against CI on
  2026-08-18, where two of eight racers both left `task_claim` with
  `claimed: true` on the same task. That failure is **silent** — all eight
  handlers reported `outcome: ok` with normal durations — so nothing in the
  existing telemetry separates a correct claim from a double one, and the first
  investigation could only infer a mechanism it had no way to test.

  The pair is what makes it testable: two racers verifying at *different*
  commits while each sees itself proves a stale verification read directly;
  verifying at the *same* commit and still disagreeing kills that hypothesis.
  `unconditional_fallback` covers a third case nobody has checked — a tier
  supplying no `graph_commit_id` sends the write unconditional, which would
  explain a lost mutual exclusion with no staleness involved.

  Kept at INFO rather than DEBUG on purpose: claims are low-frequency, and this
  is the record of which of two callers was actually granted a task.

## [0.17.0] - 2026-08-17

### Changed

- **`task_claim` is now a real compare-and-swap.** `_update_task(conditional=…)`
  states the `graph_commit_id` its own read saw, so the claim applies only while
  the branch head has not moved (omnigraph #470, witan-core 0.23.0).

  ★ The precondition comes from `_update_task`'s **own** read, not from the
  caller. That is the invariant the whole thing rests on: the merged row is
  built from that snapshot, so "the head has not moved" is exactly "nothing
  changed under the values I am about to write back". A token from any earlier
  read — including `task_claim`'s own status check — would fence the wrong
  interval and be worse than no precondition, because it would look rigorous
  while guaranteeing nothing.

  What this buys is a **truthful** refusal, not a rarer one. Losing was
  previously inferred from a conflict that might have belonged to someone else;
  a 412 is the store saying the write did not apply. Expect MORE conflicts than
  contention, since the precondition is the whole branch head — an unrelated
  `memory_store` invalidates it exactly like a rival claim.

  Degrades rather than fails: a tier supplying no `graph_commit_id` (pre-#470,
  or the CLI path) writes unconditionally, which is the previous best-effort
  claim. The post-write verification therefore STAYS — it is what covers that
  path, and removing it would make correctness depend on a server capability
  this code cannot see from where it runs.

- **Raised the `witan-core` floor to `>=0.23`.** Mandatory, not cosmetic:
  `_update_task` calls `read_with_commit`, added to witan-core in the same
  change, so 0.22 raises AttributeError on every task update.

## [0.16.1] - 2026-08-17

### Fixed

- **Raised the `witan-core` floor to `>=0.22`, so a published install cannot
  ship a `task_claim` that fails to keep its contract.** 0.22 classifies a
  write-authority conflict (HTTP 409) as retryable; `_retry_loop` raises
  `OmnigraphConflict` only for that classification, and `task_claim` catches
  exactly that exception to re-read and answer `{"claimed": false, "reason":
  "lost_race"}`.

  On witan-core 0.21 the classification is `FATAL`, so that branch is
  unreachable and the losers of a race get an opaque `RuntimeError` instead of
  the structured refusal ADR-0003 has parallel agents rely on — measured
  against QA at 6 of 8 racers. Mutual exclusion was never affected; exactly one
  racer wins either way.

  Note this is a **behavioural** floor, the first in this package — every other
  entry in that pin's comment is an import floor, where an older witan-core
  fails loudly at load. This one imports cleanly and is wrong quietly, which is
  why it is documented at length rather than appended to the list.

## [0.16.0] - 2026-08-17

### Fixed

- **witan's `async` tools ran blocking omnigraph subprocesses on the event
  loop, stalling every other request — including `/health`.** FastMCP
  dispatches *sync* tool functions through a threadpool, so they may block
  freely. Six tools are `async def` — solely so they can `await` an elicitation
  helper — and those run *on* the loop. Each then called straight into
  `client.read`/`change`/`change_many`, which shell out to the `omnigraph`
  binary. While that subprocess ran, nothing else could be scheduled.

  ★ **The CPU figure is what identifies it.** Measured in QA at 16 concurrent
  writers: the pod used **0.011 cores** — 1.1% of one CPU, with no limit set —
  while `/health` failed probes at 5s *and* 10s, readiness ejected the only
  replica, and the gateway returned 503 to every caller while all 16 writes
  committed. A loop that is merely *busy* burns CPU. A loop that cannot
  schedule a trivial coroutine for ten seconds at 1% CPU is *blocked*, waiting
  on I/O it never yielded from.

  All 19 store calls across the six tools now route through `_offload`, which
  runs them in a worker thread. Wrapping each call rather than the whole
  handler is deliberate: the loop is released *between* calls too, so a tool
  making several lets other coroutines interleave.

  ★ **`_offload` carries a context, and that is not ceremony.** Redaction
  notices live in a `ContextVar`, which is *copied* into a worker thread rather
  than shared — the property that stops one caller's redactions bleeding into
  another's. `scan.notice` states the resulting invariant plainly: "`record`
  and `annotate` must run in the SAME context." The first version of this fix
  ignored it, and three tools began rewriting content while reporting nothing —
  the exact data-loss path that module exists to close. Caught by the existing
  `test_scan_notice` tests. `_offload` now runs the call inside a `Context` it
  owns and merges the notices back via `notice.adopt`.

  This was never a regression from any recent change: it has been there as long
  as these tools have been `async`, masked by ToolHive's 30s deadline failing
  the call before the pattern could show itself.

### Added

- `test_event_loop_blocking.py`, a structural guard asserting no `async def`
  tool reaches the store without `_offload`. Functional tests cannot catch this
  — the store returns the same rows whether or not the loop was blocked, so it
  was only ever visible in production as probe timeouts. Includes a test that
  the guard itself can fail, since a pure AST walk over a clean file looks
  identical to a broken detector.

## [0.15.0] - 2026-08-16

### Fixed

- **`witan serve` no longer drops in-flight requests two seconds into a
  shutdown.** FastMCP builds its uvicorn config with a hardcoded
  `timeout_graceful_shutdown: 2`, so on SIGTERM the server stopped accepting
  connections, gave running requests two seconds, and dropped the rest. A witan
  write has been measured at **27s** under load, so every one in flight was
  severed by a deploy, an eviction or a node drain — and a severed write is
  precisely the indeterminate outcome a caller cannot safely retry.

  `serve` now passes `uvicorn_config={"timeout_graceful_shutdown": …}`,
  defaulting to 120s to match the request budget the deployment enforces at its
  gateway, and settable via `--shutdown-grace-seconds` /
  `WITAN_MCP_SHUTDOWN_GRACE_SECONDS`.

  ★ **This could not be fixed from the deployment side.** ol-infrastructure sets
  `terminationGracePeriodSeconds: 150` so the kubelet waits — but uvicorn
  declined to use it, so the pod-side setting bought time nothing spent. Both
  halves are required, and the pod-side half is the one that looks sufficient;
  a comment there asserted exactly that until this was found.

  Verified against the real library rather than the test double: with
  `uvicorn.Config` instrumented, `120.0` arrives where fastmcp's `2` would have
  been. stdio runs are unaffected — they pass no uvicorn config at all.

## [0.14.0] - 2026-08-16

### Fixed

- **`witan login` was broken for anyone installing from PyPI**, with an
  `ImportError` before the CLI could start:

  ```text
  ImportError: cannot import name 'SessionLife' from 'witan_core.remote.oidc'
  ```

  0.13.0 imports `SessionLife` at module scope in `witan/remote/oidc.py`, but
  its floor was `witan-core>=0.20`, and 0.20.0 does not export it. The symbol
  and its caller landed in the same change (#239) without bumping either the
  library's version or this floor. The workspace resolves witan-core by path,
  so every test passed while a `uv tool install` resolved a pair that cannot
  import each other.

  Floor raised to `witan-core>=0.21`. This is the **fifth** time this exact
  failure has shipped, and the first to reach a user — the pin comment now says
  so, at the place where the next person will be adding a symbol.

  Nothing in CI catches this; only a real install does.

## [0.13.0] - 2026-08-15

### Added

- **An unauthenticated `GET /health` route**, so witan can be probed by a
  kubelet directly and no longer needs a ToolHive proxy in front of it to be
  deployable. Returns `{"status", "service", "version"}`; the version is the
  installed `witan-council` distribution, which makes "did my image actually
  roll out?" a `curl` instead of an exec into the pod.

  **It is deliberately shallow and must stay that way.** The handler answers
  from process state alone and never touches the graph. A probe that checked
  the data tier would be the exact failure that took the deployed service down
  on 2026-08-12: ToolHive's proxy `/health` synchronously pinged its backend,
  a burst of concurrent writes saturated that backend, the ping stopped
  answering, and the kubelet's 5s liveness probe killed a container that was
  working perfectly — turning a slow write queue into ~60s of outage for
  readers too. Depth converts backend *slowness* into frontend *death*, and
  fires precisely when killing the pod is most harmful. A graph outage is real
  and belongs in alerting on the spans witan already emits, where it degrades
  a dashboard instead of a pod. A test asserts the handler cannot reach the
  client at all, so a later "just one quick lookup" fails CI rather than
  production.

  Unauthenticated because the kubelet carries no bearer token. The exemption
  is the route, not the auth provider: fastmcp applies `auth=` to the protocol
  endpoint only, verified against 4.0.0b2 by a test that mounts this same
  handler on a JWT-guarded server and asserts `/health` 200 alongside `/mcp`
  401.

## [0.12.0] - 2026-08-13

### Changed

- **The first call of every agent session costs one Lance commit instead of
  four.** `workflow_session_start` wrote its session row, the project's repo
  set, the CodeBranch upsert and the ForProject edge as four separate `mutate`
  calls; against the deployed store each is a full commit cycle against S3 at
  ~3.5-4s, so the call spent 14-16s of the deployment's 30s deadline before any
  other user contended for anything. `task_update(parent=…)` was three commits
  and is now one. Nothing about what gets written changes
  ([#226](https://github.com/mitodl/agent-kit/pull/226)).
  The CodeBranch helpers now return their mutations for the caller to commit —
  edges may reference a node inserted earlier in the same body, so a node and
  its edges legitimately share a commit. `task_claim` deliberately keeps a
  standalone commit: its claim is a compare-and-swap with a post-write
  verification read, so the branch metadata must only land once the claim is
  known won.
- A write cut off by a gateway (502/504) surfaces as
  `RemoteWriteIndeterminate` rather than "the deployed service could not be
  reached", and the CLI renders it as a sentence. `witan migrate merge` says
  the opposite of the generic advice, because it can: the merge reconciles
  newest-record-wins, so re-running it is the remedy rather than the risk
  ([#225](https://github.com/mitodl/agent-kit/pull/225)).

### Fixed

- `parent_slug` and the `ParentOf` edge are two encodings of one fact and were
  written in separate commits, so a reader landing between them saw a task
  parented one way and not the other. They now land together or not at all —
  and `task_update` against a task that does not exist writes nothing, edge
  included.
- `test_zero_weights_preserve_bm25_order` was flaky, red on main since
  2026-08-10, and wrong in a way that predated the flake: it compared
  `search_all` against `memory_search`, which resolves a repo first and so runs
  `search_by_repo`. Two different queries. Separately, omnigraph 0.9.0 returns
  BM25-**tied** rows in nondeterministic order — identical calls, same process,
  same store, came back one way 6/6 in one store and split 4/2 in the next,
  where 0.8.1 was stable across 15 runs. The re-rank test now supplies its own
  seed, so it asserts the property it is named for; a companion test asserts
  set equality end-to-end, which is the part that is stable.

## [0.11.6] - 2026-08-10

Client-side preparation for omnigraph 0.9.0
([#217](https://github.com/mitodl/agent-kit/pull/217)). The omnigraph pin is
unchanged; this is what has to be true before it can move.

### Fixed

- Every cross-store merge died on omnigraph 0.9.0. Its `export` renders a
  `DateTime` as integer epoch milliseconds where 0.8.x wrote a naive ISO-8601
  string, and `_parse_ts` fed that to `datetime.fromisoformat`, whose
  `except ValueError` does not catch the `TypeError` an int raises. Both
  representations are now read, because `witan migrate merge` accepts a `.jsonl`
  export taken on another machine and old exports outlive the stores that wrote
  them.

  Milliseconds, not microseconds — `omnigraph commit list` reports *its*
  timestamps in microseconds, so the obvious fix by analogy with existing code
  in this repo is wrong, and wrong silently: it dates every row to January 1970
  and inverts which side of a merge wins.
- `merge_store` sent its whole reconciled set through one unchunked
  `load_batch`. That was safe while the only ceiling was the served request
  body; 0.9.0 caps keyed writes at 8,192 rows per table in the engine, local
  stores included, so a merge of more than `LOAD_MAX_ROWS` rows of one type is
  now refused. Chunked via `chunk_records`, which also guarantees the
  nodes-before-edges ordering this path wants. Batches commit independently, so
  a part-way failure leaves the earlier ones applied — recoverable by
  re-running, since reconciliation makes a re-sent row lose to its own
  already-applied copy.
- `migrate_storage_format` aborted instead of finding a usable binary.
  `_find_pre_upgrade_binary` returned the installer's set-aside copy
  unconditionally, but `OmnigraphClient._find_binary` resolves `PATH` *before*
  `~/.local/bin`, so a Homebrew install can be current while an unrelated stale
  backup sits beside it. It now collects candidates — set-aside copies
  newest-first, then `PATH` — and proves each by opening the store with it.
  Which binary can read a given store is not decidable from names or versions.

### Changed

- Requires `witan-core>=0.16`, for `omnigraph_install.preserved_binaries()`.
  The workspace resolves witan-core from the local path, so a stale floor is
  invisible here and only bites a published install — at the worst moment,
  since this code path runs during a format-break recovery.

## [0.11.5] - 2026-08-07

### Fixed

- A server-side tool error on a remote target reads as a sentence instead of a
  traceback. `fastmcp.exceptions.ToolError` is not a `RuntimeError`, so it
  missed every `except RuntimeError` in the CLI: against a local store a failing
  tool gave one red line, and against a deployment the same failure gave ~40
  lines of cyclopts/asyncio/fastmcp internals with the message on the last one.
  Found during the first live cutover on
  `WITAN_TARGET=ci witan migrate merge <store> --dry-run`; the message the user
  needed was real and useful, and simply buried.
- The fix is not merge-specific. Only `witan migrate` has `except RuntimeError`
  of its own, so `main()` now also catches `RemoteToolFailed` — which is what
  covers memory, tasks, projects and traces, where a Cedar denial on the shared
  deployment is the common way to hit this.

### Changed

- Floor bumped to `witan-core>=0.14` for `remote.proxy.RemoteToolFailed`, which
  `witan/remote/proxy.py` re-exports at module scope. Bumped in the same change
  that adds the caller, as the pin comment asks — the workspace resolves
  witan-core by path, so nothing in CI can catch a stale floor.

## [0.11.4] - 2026-08-07

### Fixed

- Floor bumped to `witan-core>=0.13`: `witan/graph.py` re-exports
  `StoreUnavailable` (added to `witan_core.omnigraph` in 0.13.0) at module
  scope. The `>=0.12` floor left in place after that addition resolved a
  published `witan-core` that could not satisfy the import, so a plain
  `pip install`/`uv tool install witan-council` (or the `ol-agent-kit`
  meta-package) failed at startup with
  `ImportError: cannot import name 'StoreUnavailable' from 'witan_core.omnigraph'`.
  No behavior changes in this package; the `store_merge`/`export_to`
  merge-resilience fix that introduced the symbol landed earlier and is
  unaffected — this release only closes the floor gap it left behind.

## [0.11.3] - 2026-08-07

### Fixed

- `memory_search` and `recall` now find terms that appear only in a memory's
  **title**. All four search queries matched `search($m.content, …)` alone, so a
  term in a title and nowhere in the body could never match — not "ranked low",
  never, at any corpus size. Titles in this corpus are full sentences carrying
  the distinguishing identifiers, and an agent recalling context queries with
  exactly those words, so this was the common case failing quietly.
- `read.gq` gains a `_title` twin for each of the four search queries. They are
  separate queries rather than one predicate because the query language will not
  `or` two `search(…)` calls in a single match (`expected comp_op`). `_search_rows`
  unions the two runs, deduping by slug.

### Changed

- Content matches *seed* ahead of title-only matches: the two BM25 runs are not
  on a comparable scale, so title hits are appended rather than interleaved by
  score, which gives content hits the higher positional proxy (`_rerank`'s
  `norm_bm25`). This is a seeding order, not a guarantee about the final
  result — the proxy is one weighted term in `_score` alongside recency,
  corroboration and confidence, so a well-corroborated title-only hit can
  finish above a marginal content hit, exactly as it can among content hits.
- `memory_search` applies its 20-row cap *after* supersession pruning rather
  than before. `_search_rows` now returns the full candidate union and the
  caller caps. Capping candidates first meant 20 superseded content hits could
  occupy every slot, discard the title hits behind them, and prune to an empty
  result with a valid title match sitting just past the cut. `recall` already
  capped after pruning and just sees more candidates.

## [0.11.2] - 2026-08-07

### Fixed

- `witan migrate merge` against a deployment no longer dies with a raw
  `fastmcp.exceptions.ToolError: … 413: Request body too large`. The refusal is
  classified as `RemotePayloadTooLarge` and printed as a sentence by `main()`,
  alongside the three remote failures already handled. This is the other half of
  0.11.1's client bound: that stops witan *producing* oversized bodies, this is
  what happens when one gets through anyway — a deployment whose cap is lower
  than `MCP_LOAD_MAX_BYTES` assumes, or a single record no batch size can split.

### Added

- `_merge_batch_refusal` adds merge-specific context to a 413 refusal, where it
  is known rather than assumed: which batch was refused, the budget it was sized
  against, and how many batches already landed. A `--dry-run` is reported as
  writing nothing at all rather than as a partial write — the base message used
  to tell its user the merge "stopped part-way", which invites a hunt for
  half-migrated rows that do not exist.

### Changed

- `witan-core` floor raised to `>=0.12` — `RemotePayloadTooLarge` is imported at
  module scope in `remote/proxy.py` and `cli/__init__.py`, and 0.11 does not
  export it. Third time this floor has been tripped; the pin comment now says so
  and says what to do about it.

## [0.11.1] - 2026-08-07

### Fixed

- **`migrate merge` against a deployment sized its batches by the wrong
  ceiling.** It chunked on `LOAD_MAX_BYTES` — omnigraph's 8 MiB buffered-body
  budget — but rows shipped through the MCP tier ride as a JSON tool parameter,
  where the MCP SDK caps request bodies at 4 MiB. A real personal graph went out
  as one oversized request and the deployment answered `413 Request body too
  large`. Now bounded by `witan_core.chunking.MCP_LOAD_MAX_BYTES`: on the store
  that produced the original failure, 2 requests with a 4.78 MB body becomes 4
  requests with a largest of 2.10 MB.

### Changed

- **Requires `witan-core>=0.11`** — `remote/proxy.py` imports
  `MCP_LOAD_MAX_BYTES` at module scope, which 0.10 does not export.

## [0.11.0] - 2026-08-07

> Also covers 0.10.0, which was published from the workspace without its own
> entry; its batched-write work is folded in below.

### Added

- **`witan target add|list|remove` — join a deployment without hand-editing
  TOML.** Registering a deployed witan meant hand-writing a `[targets.<name>]`
  block with two URLs you had to get exactly right, in a file you had to know
  the path of. `witan setup` did not help: it writes a starter config only when
  none exists, and every remote key in it is commented out.

  The sharp edge was the issuer — a typo in it did not surface as a *config*
  error, it surfaced later as an auth failure during `witan login`, far from
  its cause. So `target add` verifies the issuer **at registration time**
  against its `.well-known/openid-configuration`, reusing the same
  `discover_endpoints` the device grant itself later relies on (RFC 8414 §3.3
  issuer-match check included). Nothing is written if it fails; `--no-verify`
  covers offline registration.

  Blocks are appended as *text*, never round-tripped through a TOML writer: the
  shipped config.toml is almost entirely comments documenting every key, and
  re-serialising the parsed document would silently delete all of them.
  `--force` replaces a block **in place** — `match_target` returns the first
  match, so moving it to the end of the file would silently re-order routing
  precedence. Writes are atomic (temp file → `fsync` → `os.replace`) and
  explicitly UTF-8: these are the only commands that rewrite a user-owned file,
  and a truncated config.toml is not a soft failure, since `load_toml` raises
  on a decode error and every later `witan` command stops working.

  Deliberately *not* included: an `--env <name>` shorthand deriving both URLs
  from one flag. That needs a specific organisation's SSO and service hostnames
  compiled into a general-purpose package; verifying the issuer generically
  removes the same class of typo without the coupling.

- **`--target` on `login`, `logout`, and `whoami`.** A target carrying no
  `match_*` selectors never selects itself, so it was previously reachable only
  by exporting `WITAN_TARGET`.

- **`store_merge` — `witan migrate merge` through the MCP tier (ADR-0007 D5).**
  A user with `remote_url` + `witan login` can now merge their local store into
  the deployed graph with no kubectl, no port-forward and no AWS credentials.
  The client exports its own store and ships rows in batches; the server
  reconciles each batch against the graph it already holds a client on and
  writes the winners — **as the calling user**, evaluated by Cedar, rather than
  as `svc-witan-admin`, which is what the in-cluster fallback records.
  `--dry-run` works over this path, and re-running is a no-op.

- **`task_unlink`** — remove a link recorded backwards or against the wrong
  slug. Removing a `blocks` edge is how a task wrongly marked blocked becomes
  ready again.

- **Structured logging and OpenTelemetry** (`witan_core.observability`), wired
  into `witan serve`, plus Cedar policy bundles shipped in the image with
  membership rendered at boot.

### Fixed

- `migrate merge` addressed every store as `--store <uri>`, which omnigraph
  0.8.1 rejects for an http(s) target — a remote graph is reachable only as
  `--server <url> --graph <id>`, so the merge failed at its first export
  against any deployment. It also now accepts an `omnigraph export` JSONL as
  its source, which matters because a Lance store embeds absolute paths and
  therefore cannot travel; only its export can.
- Unleased `in_progress` tasks are treated as held rather than free.
- Unprovisioned policy groups are dropped instead of rendered empty.
- MCP tools refuse positional arguments instead of guessing their names.

### Changed

- **Requires `witan-core>=0.10`** — `remote/proxy.py` imports
  `witan_core.chunking` and `config.py` imports `resolve_config_path`, neither
  of which exists in 0.9. The previous `>=0.9` floor would let an external
  install resolve a witan-core this server cannot import.

## [0.9.0] - 2026-08-01

### Added

- **`witan session sweep` — close sessions that leaked open.** ~10 sessions in
  the graph today have no `ended_at`, residue of the temp-file session
  mechanism that never worked against the deployed service (fixed going
  forward by the tool-returned handle, but that fix cleans up nothing). An open
  session is not cosmetic: `workflow_project_complete` folds every linked
  session into the corpus trace, so a leak inflates `session_count`,
  contributes its phase having recorded nothing, carries no handoff summary,
  and cannot extend `duration` (computed from `max(ended_at)`). It also drives
  the context hook's "N sessions in <phase>" staleness nag on projects that are
  progressing fine.

  `--older-than` (default `6h`) keeps the one legitimately-running session
  safe; dry-run by default, `--yes` performs it; `--project` narrows the scope.
  The sweep summary says plainly that it was a sweep and that nothing is known
  about what the session did — these were never checkpointed, so borrowing the
  Stop hook's wording would be a lie in the corpus. Idempotent (re-closing just
  re-stamps `ended_at`), and it clears the local handle so a later Stop hook
  doesn't try to re-close what was just swept.

  Dispatches through `_srv()`, not a direct `OmnigraphClient` — working only
  locally is the exact bug that created this backlog. That needed a listing on
  the tool surface, so **`workflow_session_list`** is new too (`project_slug`,
  `open_only`; superseded sessions always excluded). Under a deployment the
  per-actor client scopes it to the caller, so a sweep cannot reach a
  teammate's sessions.

- **`witan project update`** — the CLI half of `workflow_project_update`, which
  shipped without one. Surfaces `--title`, `--description`, `--repos` /
  `--add-repo` / `--remove-repo`, `--tags`, `--github-issue` and `--status`,
  and keeps the tool's two refusals: no `--phase` (that belongs to `project
  advance`, so transitions stay behind the ordering check) and no `--status
  completed` (that belongs to `project complete`, which seals a corpus trace).
  Fixing a stale project description is most urgent exactly when the graph is
  misbehaving, and a human at a terminal shouldn't need an agent session to do
  it. (#144)

- **`memory_update` and `memory_delete` — repairing a memory no longer means
  dropping to `omnigraph export`/filter/`load`.** A memory written against the
  wrong `repo` silently vanished from every repo-scoped read, and the only fix
  on the MCP surface was to store a duplicate and supersede the original, which
  leaves the mis-scoped node in the graph forever. `memory_update` is a
  per-field-optional read-merge-write over the existing `update_memory`
  mutation (partial updates preserve omitted fields; `repo` is case-folded
  through `normalise` so the correction actually matches what `repo.detect`
  returns). `memory_delete` hard-deletes, guarded by `confirm=True` plus an
  author check, and returns the deleted node so an accidental delete can be
  re-stored from the tool result.

  Deletion is documented — in both tool descriptions and the server
  instructions — as **graph hygiene, not secret erasure**: a deleted memory
  stays fully readable from any prior commit via `omnigraph query --snapshot`,
  so the answer for leaked credentials is rotation, and scrubbing history is an
  admin `omnigraph cleanup`. Soft delete was rejected: `superseded_by` already
  occupies that role, and two hide-mechanisms on one node type is worse than
  one. Neither tool is `_ADMIN_ONLY` — both are per-user and author-scoped, so
  they work over the remote CLI like the rest of the memory surface. (#145)

### Changed

- **`ActorTokenResolver` moved to `witan_core.identity`,** joining
  `derive_actor_id` there. witan-code resolves the same actors' tokens
  server-side now: under ADR-0005 path c the deployed MCP tier performs a
  remote indexer's code-graph writes as the caller, from the same provisioned
  `{actor_id: token}` file, in the same process `witan serve` mounts both tool
  surfaces into. `witan.identity` re-exports both, unchanged for every caller.

### Fixed

- **`witan inject-context` no longer fails the UserPromptSubmit hook on a bad
  config.** The command documents that it "always exits 0 and never blocks",
  and the rest of it honours that carefully — but `cfg_module.load()` ran
  unguarded as its first statement, so it failed before any of that machinery
  could help. Two ways in: `load_toml` raises on *any* TOML error and
  `tomllib` fails the whole document, so one stray character in a
  `[targets.*]` table takes out context injection entirely; and `load()` also
  raises for a `WITAN_TARGET` naming an undefined target, so a stale env var
  breaks the hook with a perfectly valid config file. Now guarded the same way
  `session-checkpoint` already was — including `SystemExit`, which is not an
  `Exception` — with the reason on stderr under `--debug` and stdout left
  empty. `load_toml` itself stays strict: failing loudly is right for `witan
  serve`; the hook is the caller that needs to be forgiving, and it is the
  caller that now says so.

- **Additive schema changes now reach an existing local store.**
  `_ensure_graph` early-returned on `store.exists()`, so `init` + `schema
  apply` ran only when a store was first created. After that, a new node type
  or field added to `schema.pg` never reached it, and the failure mode was a
  query erroring or silently returning nothing against a store one revision
  behind. The remedies all existed but all required knowing to run them after a
  version bump: the `apply_schema` admin tool, `witan migrate schema`, or
  re-running `install.sh`.

  An existing store is now re-applied when `schema.pg`'s mtime differs from the
  stamp beside it — witan-code's approach, now shared via
  `witan_core.omnigraph`. Remote (http/s3) URIs stay a no-op: a deployment's
  schema is provisioning's job, and `schema apply` against a server takes a
  different argument form entirely. The re-apply cannot raise, because
  `_ensure_graph` runs at import time and a failure there would take down
  `witan serve` at startup; a failed apply leaves the stamp unwritten and is
  retried next call. Creation keeps `check=True`.

## [0.8.0] - 2026-07-31

### Changed

- **`derive_actor_id` moved to `witan_core.identity`.** witan-code needs the
  same ADR-0004 `sub` → `act-<id>` mapping client-side, to name the code-graph
  branch views a writer owns; a view named by one derivation and authorized
  against another would be a bug with no symptom until two users collide on
  it. `witan.identity` re-exports it, so `from witan.identity import
  derive_actor_id` is unchanged. `ActorTokenResolver` stays here — reading the
  provisioned token map is server-side only.

### Added

- **`workflow_project_update` — the missing post-creation edit path.** Until now
  a project's `title`, `description`, `tags` and `github_issue` could not be
  changed at all after creation, and its repo set could only ever *grow*, as a
  side effect of running `workflow_session_start` in a new repo. That made the
  common case — a repo set guessed during discovery, before the work's real
  blast radius was known — uncorrectable, and a project missing a repo does not
  surface in that repo's injected context at all. The new tool edits every
  mutable field, replaces the repo set wholesale (`repos`) or by delta
  (`add_repos` / `remove_repos`, both canonicalized so a differently-cased
  spelling still matches), and can mark a project `abandoned`. Repos are a plain
  list field rather than edges, so a removal really removes — unlike
  `workflow_project_unblock`, which can only update its denormalized field.
  Deliberately cannot set `phase` (`workflow_project_advance` owns transitions,
  including backwards ones) or `status="completed"` (`workflow_project_complete`
  stays the only route to a corpus trace, so a trace never exists without an
  outcome narrative).
- **`witan migrate dedupe-sessions`** reconciles sessions the pre-fix
  `workflow_session_start` duplicated, marking them `superseded_by` the
  surviving session (a new `WorkflowSession` field — run `witan migrate schema`
  first). Nothing is deleted: a marked session keeps its row and its edges and
  is simply skipped by every aggregate read. Dry by default, and deliberately
  not part of `migrate all` — unlike the other migrations it makes a judgment
  call about corpus content.

  Sharing a `session_id` is not on its own evidence of duplication, so only
  sessions that overlap *in time* are considered — and overlap is transitive:
  given `s1 [10:00-10:10]` and a retry `s2 [10:05-10:20]`, a session starting
  10:12 is still a duplicate, because s2 was open and the fixed
  `workflow_session_start` would have handed back its handle. Within an
  overlapping run only members with no summary of their own are marked, keeping
  the fullest summary as the survivor; a run where every member wrote a real
  summary is reported for review rather than guessed at, and resolved with
  `--supersede <duplicate>=<survivor>`.

### Fixed

- **`workflow_session_start` is re-entrant, and no longer duplicates a session
  on retry.** Every call minted a node, so a hook retry, a transport reconnect,
  or the replica failover its own docstring warns about silently created a
  second `WorkflowSession` for one real agent session — and
  `workflow_project_complete` aggregates every linked session into the
  `WorkflowTrace`, so duplicates inflated the corpus and skewed anything mined
  from it. A call for a (`project_slug`, `session_id`) whose session is still
  open now returns that handle with `existed: true`, merging any newly-supplied
  `repo` and `tags` into it.

  That check and the insert are not one atomic operation, so two *simultaneous*
  starts — a client retrying while the first request is still in flight, or two
  replicas handling one retry — can still both insert. The engine can't
  arbitrate it the way it does for `task_claim`: optimistic concurrency detects
  competing writes to one row, and these are two rows under two freshly-minted
  slugs. So it is resolved immediately after the insert instead, by keeping the
  earliest-started open session and superseding the rest. Writes serialize and a
  reader sees every write that preceded it, so the racer who inserted second
  always observes both rows, and keep-earliest is a rule both compute
  identically — they converge on the same handle. Costs one extra read per *new*
  session; the re-entrant path never reaches it.

  Idempotency is keyed on the *open* session rather than the pair alone,
  deliberately: one `$CLAUDE_SESSION_ID` routinely spans several working stints
  that are each closed with their own summary (the corpus holds clusters of
  eight), and folding those into one node would destroy seven of them. A retry
  always re-fires before the first call was ended; a new stint always starts
  after. Because the repo accretion still runs on the re-entrant path, calling
  this once per repo remains a valid way to widen a project's repo set — but
  `workflow_project_update` now does that directly.

- **Deployed multi-user writes are attributed to the calling user, not the
  server container.** `cfg.author` is resolved once at process startup, so under
  a deployment every `Memory`, `WorkflowProject`, `WorkflowTrace`,
  `WorkflowSession`, and `Task` carried a single author value deployment-wide —
  making `workflow_trace_list(author=…)` an inert filter, flattening the ranking
  layer's author-trust signal, and leaving mined corpus traces without usable
  provenance. A new `_current_author()` resolves the identity per request from
  the validated JWT (`preferred_username`, then `email`, then the derived
  `act-<sub>`). `task_claim` / `task_release` default their holder to the same
  helper, so parallel agents no longer all claim as one identity. Local stdio
  behavior is unchanged — `WITAN_AUTHOR` / git config / `$USER` remains correct
  there and stays in use. See ADR-0004 addendum D5.

## [0.7.2] - 2026-07-31

### Changed

- **`RemoteConfig` and the remote-config resolution moved to
  `witan_core.remote.config`** (re-exported from `witan.config`, so imports and
  behavior are unchanged). It carried nothing witan-council-specific and should
  have been extracted alongside `witan_core.remote.oidc`/`proxy`; witan-code now
  shares it, which is what lets one `[targets.<name>]` block and one login route
  both CLIs at the same deployment.
- The token-cache location moved to `witan_core.remote.oidc.cache_path()` — same
  `~/.config/witan/tokens.json` path and `WITAN_TOKEN_CACHE` override, now
  shared with witan-code rather than a private copy.
- **Requires `witan-core>=0.6`.**

## [0.7.0] - 2026-07-30

### Changed

- **Requires `witan-core>=0.5`** (was `>=0.2`) — the server now imports
  `witan_core.caching` and `elicit.MRTRElicitationMiddleware`, neither of which
  exists below that.
- **Elicitation works on the stateless protocol era again.** Every prompt the
  server raises — steal-the-claim (`task_claim`), supersede (`memory_link`), the
  backward-phase confirm (`workflow_project_advance`), the thin-outcome expand
  (`workflow_project_complete`), and the repo prompt on writes — had been
  silently returning its non-interactive default on any MCP 2026-07-28
  connection. See the `witan-core` 0.5.0 entry for the mechanism.
- **`tools/list` declares a cache directive** — `ttlMs=300000`,
  `cacheScope=private` — so clients can stop re-fetching the 37-tool surface
  every session.
- **`instructions` now distinguish `task_*` from MCP `tasks/*`.** The tool family
  tracks work items and is unrelated to MCP's async-execution extension.

### Added

- **ADR-0009** (`docs/adr/0009-stateless-mcp-protocol-era.md`, numbered 0006 at
  the time) records the move
  to the stateless 2026-07-28 era: what it unlocks (multi-replica behind a plain
  round-robin LB, no session affinity), the two pieces of state that are still
  per-replica, and why the fastmcp 3.4.x/4.x straddle stays until 4.0 GA.
  ADR-0004 and ADR-0005 gained pointers to it.

## [0.6.0] - 2026-07-21

### Added

- **`witan migrate repo-keys`** (issue #142): a one-shot, idempotent
  migration that folds every stored repo key onto its canonical,
  case-folded form (`witan-core` 0.4.0's `normalise` change). Rewrites
  Task/Memory/WorkflowSession `repo` (and their `symbol_refs` repo
  prefixes), WorkflowProject/WorkflowTrace `repos` lists (deduping entries
  that fold onto the same key), and CodeBranch (recreated under the
  canonical slug — its slug embeds `repo`, so it can't be updated in place
  — with the stale row marked `abandoned`). Now part of `witan migrate
  all`, so a routine deploy self-heals a store instead of needing this run
  by hand. Prints which repos' canonical key changed case, since the code
  graph (witan-code) isn't touched by this migration and needs its own
  `witan-code reindex` for those repos.
- The injected context block now warns when it detects pre-migration,
  differently-cased data for the current repo (reusing reads the hook
  already makes, so this costs nothing extra) — a nudge to run `witan
  migrate repo-keys`, not the exhaustive check itself.

### Fixed

- **`repo.detect(override=...)` and the `WITAN_REPO` env var now route
  through `normalise`** (issue #142), same as an auto-detected git remote.
  Previously an explicitly-passed `repo=` (or `WITAN_REPO`) was stored
  verbatim — an SSH-style URL, a `.git`-suffixed URL, or mismatched case all
  bypassed canonicalization and could never join against auto-detected
  data for the same repo. Same fix applied to the context-injection hook's
  own `WITAN_REPO` handling (`context.py`), so it can't drift from
  `repo.detect`'s resolution.
- Depends on `witan-core[cli,remote]>=0.2,<1` (unchanged range; picks up
  0.4.0's repo-key case-fold).

## [0.5.0] - 2026-07-20

### Added

- `[targets.<name>]` blocks gained a `match_paths` criterion — routes by
  local checkout path prefix (e.g. `match_paths = ["~/code/personal"]`),
  checked before `match_repos`/`match_hosts`/`match_orgs` since it pins a
  specific filesystem location regardless of remote, and applies even when
  no repo remote is configured at all. See the `load()` docstring in
  `witan/config.py` for the full precedence order.
- `[targets.<name>]` blocks can now also carry `remote_url`/`oidc_issuer`/
  `oidc_client_id`/`oidc_audience` — the CLI's remote MCP-client mode (ADR
  0005) is now resolved the same way as the omnigraph `server`/`graph`
  fields (env var > target > global config.toml > default), instead of
  `WITAN_REMOTE_URL`/`WITAN_OIDC_*` env vars alone. This lets different
  orgs/repos/checkouts point at different deployed witan services, and a
  single target can route both the omnigraph store and the deployed
  service under one name. `RemoteConfig` gained `target_name`; `witan
  whoami` now shows it. `load_remote_config()` gained an optional `target`
  argument. Existing `WITAN_REMOTE_URL`/`WITAN_OIDC_*`-only setups are
  unaffected (env vars still take precedence over any target).

### Changed

- Target routing (`match_target`, `parse_target_tables`, `to_list`) moved to
  `witan_core.target_config`; `witan-code` now shares it (and this same
  `config.toml`), so a single `[targets.<name>]` block can carry overrides
  for both servers — witan's `server`/`graph`/`token`/… alongside
  witan-code's `code_dir`. No user-facing behavior change for existing
  `match_orgs`/`match_repos`/`match_hosts` configs. Now depends on
  `witan-core[cli,remote]>=0.2,<1` (unchanged range; picks up 0.3.0).

## [0.4.0] - 2026-07-16

### Added

- **`witan --output-format json|toml|yaml`**: a global option (default
  `txt`; env `WITAN_OUTPUT_FORMAT`) that renders table-producing commands
  (`tasks`, `projects`, `memory`, `traces`, `scan test`, `scan rules`, plus
  `witan-code`'s `code repos`, `code symbols`, and `code stitch` when
  installed) as a machine-readable dump of the same rows instead of a rich
  table.

### Changed

- Adopted the shared `witan-core` package for the CLI scaffolding
  (`make_app`/`report_install`/`resolve_author` + agent-name constants) and the
  remote MCP-client stack (OIDC device-auth + `RemoteServerProxy`), replacing
  the previously duplicated copies; witan-council now binds only its own policy
  on top. No user-facing behavior change. Now depends on
  `witan-core[cli,remote]>=0.2,<1`.

## [0.3.0] - 2026-07-10

### Added

- **`witan --version`**: prints the installed package version, appending a
  git short ref when installed editable (local workspace) or directly from
  a VCS URL (`uvx --from git+...`), via the new
  `agent_config_kit.resolve_version()` helper.

### Changed

- `agent-config-kit` dependency bumped to `>=0.4,<1` (was `>=0.1,<1`) to
  require the version that ships `resolve_version`, which backs the new
  `--version` flag.

## [0.2.0] - 2026-07-09

Initial PyPI release. `witan` is the umbrella CLI and MCP server for the
team-wide work-coordination graph: `memory_*` (patterns, project facts,
lessons, agent context, with BM25 + graph-expansion recall), `task_*`
(work-coordination graph with dependencies and claiming), and `workflow_*`
(cross-session project/session tracking). Covers `witan serve` (the MCP
server), `witan tasks`/`witan memory`/`witan project`/`witan trace` CLI
commands, `witan scan`/`witan migrate` graph maintenance, session hooks, and
mounting `witan-code` as `witan code …` when it's installed alongside it.
