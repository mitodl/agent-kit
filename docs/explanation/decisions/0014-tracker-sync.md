<!--
  MIRRORED FILE — DO NOT EDIT HERE.
  Edit mcp/servers/witan/docs/adr/0014-tracker-sync.md instead; `just docs-gen` copies it into the site.
-->

!!! info "This page lives with the code"

    The authoritative copy is
    [`mcp/servers/witan/docs/adr/0014-tracker-sync.md`](https://github.com/mitodl/agent-kit/blob/main/mcp/servers/witan/docs/adr/0014-tracker-sync.md).

# 14. Tracker sync: people own the issue, witan owns the work under it, and a reconciler connects them

- Status: Accepted
- Date: 2026-12-27
- Deciders: witan platform owners
- Tracking: task `tk-write-the-witan-tracker-sync-spec-in-agent-kit-o-86ade7`,
  project `wp-bridge-witan-and-github-tracker-as-the-team-view-6673a0`
- Related: [RFC mitodl/hq#14278](https://github.com/mitodl/hq/discussions/14278)
  (why, and the options considered); `docs/adr/0001-write-path-content-scanning.md`
  (the scan intake text passes through); `docs/adr/0002-witan-cedar-authorization-bundle.md`
  (the bundle that gains a sync actor); `docs/adr/0003-atomic-task-claims-cas.md`
  (the claims the sync must not override)

## Context

People see status and set priority in an issue tracker. Agents claim, break
down and hand off work in witan. Nothing connects the two, so agent progress
never reaches the board, and a person cannot hand work to an agent from the
place they plan it.

The RFC settled the direction: split ownership by level and sync a few events
at the boundary, instead of mirroring tasks one-to-one. This ADR specifies the
data model, the adapter interface, the reconciler and the rules for each event.
GitHub Issues with Projects v2 is the first adapter. Board names, labels and
columns are configuration, because witan is open source and other teams use
other trackers and other boards.

### Facts that shaped the design

Checked 2026-12-27 against this repository, GitHub's live GraphQL schema and
the mitodl org.

1. A task has one free-form `external_uri`, used for issues and PRs alike. A
   project has `github_issue` and `github_pr`.
2. `updated_at` does not cover every change a person should see.
   `task_comment` leaves the task's row untouched on purpose, a project's
   `updated_at` does not move when its tasks do, and a claim lapses with no
   write at all.
3. `LabeledEvent`, `RenamedTitleEvent` and `ProjectV2ItemStatusChangedEvent`
   all carry an `actor` and a time.
   Other board fields, such as our Custom Type, have no such timeline event,
   so who set them cannot be checked there. `ClosedEvent` has an actor and a
   time too. Body edits are not timeline events: they are in the issue's
   `userContentEdits`, each with an `editor` and `editedAt`. The two most
   edited issues we looked at returned exactly 100 edits, the newest ones plus
   the original, so a long history can have a gap.
4. Setting a board field takes `projectId`, `itemId`, `fieldId` and `value`.
   There is no expected-value argument, so a board write cannot be fenced.
5. A board's collaborators are users and teams. We found no way to limit a
   GitHub App to one board, and GitHub documents Projects as an organization
   permission.
6. The App witan-code clones with is installed on every mitodl repo with
   `contents: read` and `metadata: read`.
7. The team's board has the "Item closed" and "Pull request merged"
   automations enabled, so witan is not the only automation moving cards.

## Decision

### 1. Each field has one writer

| field | writer |
|---|---|
| issue title, body, labels, assignee, open/closed | tracker |
| board fields other than Status | tracker |
| board Status | people, and witan within the limits in section 5 |
| witan's status comment, decision comments and decision label | witan |
| task breakdown, claims, blockers, sessions, project phase | witan |
| priority of a linked task | tracker on every run when `priority_map` is configured, otherwise witan |

witan never edits an issue's title or body, never assigns a person and never
closes an issue.

An issue's title and body are copied into witan once, at intake. After that an
agent may refine the task's description without the next run overwriting it.

### 2. A linked item is a node, and pull requests are recorded separately

```text
node ExternalRef {
    slug:        String @key        // "<provider>:<item>", e.g. github:mitodl/hq#123
    provider:    String @index      // adapter name, or "web" for a link nothing syncs
    item:        String             // the provider's own spelling
    url:         String
    native_id:   String?            // provider's stable id, to notice a transferred issue
    tracker:     String? @index     // the configured tracker it syncs with
    synced:      Bool               // false: recorded, never written to
    // Sync state. Durable, because each run is a new pod.
    comment_id:      String?
    comment_digest:  String?
    board_state:     enum(pending, confirmed, released)?
    board_from:      String?
    board_to:        String?
    board_event_at:  DateTime?      // newest status change seen when the move was recorded
    inbound_cursor:  DateTime?
    trigger_at:      DateTime?      // time of the last intake trigger acted on
    close_handled_at: DateTime?     // time of the last issue close acted on
    settled_at:  DateTime?          // read time of the run that published the final state
    created_at:  DateTime
    updated_at:  DateTime
}
```

`Task` and `WorkflowProject` each gain `tracker_ref: String? @index`, the slug
of the item the record is the work for. `Task` also gains
`change_refs: [String]?`, the slugs of the pull requests that deliver it.
`Task.external_uri` and `WorkflowProject.github_issue` are removed.
`WorkflowProject.github_pr` stays as it is.

Separating the two is what makes "move the card when the PR merges" possible.
With one field, recording the PR overwrites the link to the issue.

An item a tracker provider holds links to at most one record, a task or a
project. Two records reporting on one card would each undo the other's status.
Amended 2026-12-28: a `web` reference may be named by any number of records,
because nothing syncs to a web link. Its node has no `tracker`, is `synced:
false`, and its `trigger_at`, `close_handled_at` and `inbound_cursor` stay
empty. Linking and unlinking never write to a web node that is already there, so
what one record does leaves the others' links as they were. A GitHub issue in a
repository no tracker is configured for still follows the one-record rule, since
configuring the tracker later would sync it. The node's key does not enforce
this, since two records could name the same node. The write does: the record and
its `ExternalRef` go in one commit, fenced on the graph head read by the check
that no other record names the item. `task_create` is not fenced today, so
linking adds that. A run that stops during intake therefore leaves both or
neither, and the next run cannot create a second task.

Amended 2026-12-28: `tracker_url: ""` on either update tool removes a record's
link. Removing or re-pointing it sets `synced: false` on the old node in the
same fenced commit and keeps the rest of its sync state, so no item keeps
syncing with no record behind it. A node another record still holds is left as
it is. When `external_uri` or `github_issue` names the old item, removing
empties it and re-pointing sets it to the new URL, or the migration would link
the old item again.

The node may already exist, from the migration or an earlier link. The same
fenced read finds it, and linking then updates only `tracker`, `synced` and the
three times below. It never replaces the row, which would lose the comment id
and the record that a person holds the card.

Linking and backfill set `trigger_at`, `close_handled_at` and `inbound_cursor`
to the time of linking, except on a web link. Intake sets `trigger_at` to the trigger's own time.
Labels, closes and comments older than the link therefore have no effect.

The tool parameters follow the fields. `task_create`, `task_update`,
`workflow_project_create` and `workflow_project_update` take `tracker_url`, and
the two task tools also take `change_urls`. The server turns each URL into a
reference. A `tracker_url` whose repository is in a configured tracker's `repos`
list gets that tracker's name and `synced: true`. Any other is recorded with
`synced: false`.

Inbound comments need three more schema changes. `TaskComment` gains
`source_url: String? @index` and `source_actor: String?`. A new `ProjectComment`
node has the same fields as `TaskComment`, with `project_slug` in place of
`task_slug`. `WorkflowProject` gains the four `screen_*` fields tasks have.

The migration has three steps, because a removed field cannot be read back:

1. Add the node and the new fields.
2. Run `witan migrate external-refs`. A GitHub PR URL becomes a `change_refs`
   entry, an issue URL becomes `tracker_ref`, and any other URL becomes a `web`
   reference. Every row it creates has `synced: false`. Amended 2026-12-28:
   records sharing a web link are all linked to it. When several records name
   one issue, a link made before the migration wins; otherwise the command
   gives it to the only project among them, or failing that to the only record
   still live (a task not closed, an active project). It prints each choice, and
   `--dry-run` prints them without writing. An issue neither rule settles is
   listed, linked to nothing, and makes the command exit non-zero.
   `--keep <issue-url>=<slug>` says which record gets an issue, overriding the
   two rules (not an existing link). Each record that does not get it has the
   URL added to its description, so the association is not lost.
3. Drop the old fields in a later release. The schema migration in that release
   refuses to run while any record has a value in an old field that step 2 has
   not carried over, so an unresolved duplicate blocks the drop.

`live_pr` and the context hook read the new fields from step 2 onward.

### 3. Trackers are adapters found through an entry point

Adapters register in the `witan.trackers` entry-point group, the pattern
scanners use (`witan/scan/registry.py`). Only providers named in configuration
are loaded, and one that fails to load stops the run.

```python
class TrackerAdapter(Protocol):
    provider: str

    def parse_url(self, url: str) -> ItemRef | None: ...
    def get_items(self, refs: Sequence[ItemRef]) -> list[Item]: ...
    def find_intake(self, trigger: Trigger) -> list[IntakeCandidate]: ...
    def comments_since(self, ref: ItemRef, since: datetime) -> list[Comment]: ...
    def status_changes(self, ref: ItemRef) -> list[StatusChange]: ...
    def change_state(self, refs: Sequence[ItemRef]) -> list[ChangeState]: ...
    def can_write(self, login: str, ref: ItemRef) -> bool: ...
    def upsert_status_comment(
        self, ref: ItemRef, comment_id: str | None, body: str
    ) -> str: ...
    def post_comment_once(self, ref: ItemRef, body: str, marker: str) -> str: ...
    def set_status(self, ref: ItemRef, status: str) -> None: ...
    def set_label(self, ref: ItemRef, label: str, present: bool) -> None: ...
```

`post_comment_once` puts a hidden marker in the comment, and returns the
existing comment if the sync already posted one with that marker. A run that
stops after posting therefore does not post twice.

An adapter reads and writes the tracker. It never reads the graph and never
decides what to do. Every rule in sections 5 to 8 lives in the reconciler, so a
second adapter inherits them. A tracker with no board leaves `set_status`
unsupported, declared through a capability set, and the reconciler skips it.

`ChangeState` holds a state (`open`, `merged`, `closed` or `unknown`) and whether
the repository is public. `unknown` covers a pull request the credential cannot
read, and never moves a card. A repository whose visibility is not known counts
as private. `Item` reports its repository's visibility the same way.

### 4. `witan sync` compares full state on a schedule

Each run reads every `ExternalRef` with `synced: true` that is not settled,
reads the same items from the tracker, computes what the tracker should show,
and writes only the differences.

A reference is settled once its item, its record and, for a project, every task
under it are closed, and a run has published that final state with no error and
no close left to handle. That run sets `settled_at` to the time it read them. A
task and an issue that both close between two runs therefore still get their
last update.

The reference is unsettled again if its record or any such task is open or has
an `updated_at` later than `settled_at`, or if its item is open. To find
reopened items, each run reads the open or closed state of settled items in
batches, and nothing else about them. A comment on an issue that stays closed
is not brought in unless a run finds the
issue open again.

There is no watermark. The second fact above lists three changes a watermark on
`updated_at` would miss, and the set is small: linked issues, not the whole
task graph. A run that fails is repaired by the next one.

- `witan sync` performs one run and exits. `--dry-run` prints the planned
  writes and performs none. `--tracker <name>` limits it to one tracker.
- Two runs never write to one tracker at once. The deployment's CronJob uses
  `concurrencyPolicy: Forbid`, every five minutes by default, but that does not
  cover a run started by hand. So a run with something to write, backfill
  included, first takes a lease on the tracker: a `SyncLease` node keyed by
  tracker name, with an expiry and an id unique to the run, written with the
  same fence as a task claim. The actor cannot be the holder, since a manual and
  a scheduled run may share one. The run then reads and compares again, because
  another may have just finished. Before each tracker write it checks that it
  still holds the lease with time to spare, renews it when it does not have
  enough, and stops if it has lost it. It releases the lease when it finishes. A
  run that finds the lease held writes nothing and says which run holds it. A
  run that stalls between the check and the write can still overlap another,
  because the tracker cannot check the lease.
- An error on one item is logged and the run continues. The exit status is
  non-zero if any item failed.
- `max_writes_per_run` (default 50) caps tracker writes, so a bad mapping
  cannot rewrite a whole board before someone notices. Reaching it is a failure.
- A graph write happens only when there is something to change. Task writes are
  fenced on the whole graph head, so an idle run that wrote would slow every
  agent. An idle run takes no lease for the same reason.

### 5. witan moves a card forward, and a person who moves it wins

Configuration names the column for each witan state, the board's column order,
and the starting columns witan may move a card out of.

| witan state | our column |
|---|---|
| project in `discovery` or `spec` | In Design |
| project in `implementation` | In Progress |
| project in `delivery` | In QA |
| task claimed for the first time (`first_claimed_at` set) | In Progress |
| at least one pull request in the task's `change_refs` merged, and none open or `unknown` | In QA |

In QA means the agent's work is done and a person has to verify it. witan never
sets Needs Triage, Ready for Design, Ready or Done.

Our starting columns are Ready for Design and Ready. The RFC says witan moves a
card only out of columns it set, but read literally it could never make the
first move, since a person placed every new card. A card in Needs Triage stays
there: linking work to it does not triage it.

Every move is recorded as `pending` with its from and to columns and the time of
the card's newest status change (`board_event_at`), then made, then recorded as
`confirmed`. A move is made only to a column later in the
configured order than the one the card is in. So a project in spec whose card is
already in Ready stays in Ready until implementation starts.

The state recorded on `ExternalRef` decides who holds the card:

| recorded | card is in | action |
|---|---|---|
| nothing | a starting column | move to the mapped column |
| nothing | any other column | leave it |
| `pending` | `board_to` | record `confirmed`; an earlier run stopped after the write |
| `pending` | `board_from`, no status change after `board_event_at` | make the move again; the write never happened |
| `pending` | `board_from`, with a later status change | record `released`; the card moved and someone put it back |
| `confirmed` | `board_to` | move if the witan state now maps to a later column |
| `pending` or `confirmed` | a starting column later than `board_to` | move to the mapped column; a person has handed it on |
| `pending` or `confirmed` | anywhere else | record `released` |
| `released` | anywhere | leave it |

If the card's status history cannot be read, a `pending` card is left alone and
checked again on the next run.

The row for a card handed on is the design review. witan puts a card in In Design, a person
approves the design by moving it to Ready, and witan takes it to In Progress
when implementation starts.

A `released` card is the person's. Applying the intake trigger again, at a
time later than `trigger_at`, hands it back and clears the recorded state.
Without `released`, dragging a card from In Progress back to Ready would look
like a new card in a starting column, and the next run would move it again.

A project that returns to an earlier phase keeps its column, and the status
comment shows the phase.

If a person moves a card between the run's read and its write, witan overwrites
that move, because the board offers no conditional write. The run reads a card
immediately before moving it to keep the window short.

A task closed with no merged pull request does not move its card. The status
comment gives the resolution, and a person decides where the card goes.

### 6. One status comment, edited in place

The comment holds the phase or task status, counts of open, in-progress,
blocked and closed tasks, the linked pull requests, what is waiting on a
person, and a link to witan's UI when one is configured. It carries no
timestamp, since that would change it on every run.

It is written when the digest of its rendered text differs from
`comment_digest`. It starts with a hidden marker naming the reference. When
`comment_id` is unset, the adapter looks for its own earlier comment with that
marker before posting, so a run that stopped between posting and recording the
id does not leave two.

On an issue in a public repository, everything the sync posts is limited to
counts, status and links to pull requests in public repositories. That covers
decision and rejection comments as well as this one. Task titles, resolutions
and decision text come from a graph whose readers are not the public, and a
link to a private repository gives away its name. `public_detail = true` lifts
the limit on text. Links to private repositories are never posted.

### 7. Intake needs a trigger applied by someone with write access

A configured label or a move into a configured column turns an issue into witan
work. Both record who did it and when, which other board fields do not. The run
acts on a trigger only when its time is later than the stored `trigger_at`, so a
label left on an issue is one trigger, not one per run. Removing and reapplying
it is a new one. An issue is accepted only when all of these hold:

- the person who applied the trigger has write access to the repository;
- every change to its title or body since the trigger was made by someone who
  also has write access. Otherwise an author without access could replace the
  text after it was approved. Title changes come from `RenamedTitleEvent` and
  body edits from `userContentEdits`, read in the same request as the text that
  is copied. The issue is rejected if a change has no author, or if the edit
  history is at its limit and could be hiding edits made since the trigger;
- the repository is in the tracker's `repos` list.

A rejected issue gets one comment saying which condition failed. Its marker
includes the trigger's time, so the same trigger is answered once.

What it becomes:

- An item whose type is configured as an epic (our board's Custom Type, Epic)
  becomes a project. Anything else becomes a task. The type decides the shape
  and never authorizes intake, because its author is not recorded.
- An issue whose parent is linked to a project becomes a task in that project.
  An issue with no linked parent becomes a standalone task. If the parent is
  linked later, the next run files the task under it, unless it already has a
  project.
- Taking in an epic does not take in its sub-issues. Each needs the trigger.
- The task's repo comes from `repo_map`, which maps a label or board field
  value to a repo. With no match, the issue's own repo is used, unless it is
  listed in `planning_repos`. For those the record has no repo and shows up in
  every repo's ready work. Our `mitodl/hq` is a planning repo.
- Priority comes from `priority_map`. With no match it is `p2`.

Intake writes through the same functions the MCP tools use, so the content scan
applies to tasks and projects. The injection screen, where a classifier is
configured, covers memories, tasks and task comments today. This work adds
project text and `ProjectComment` to the screen, and `ProjectComment` to the
scan's field map, before either receives text from a tracker.
The sync process loads the serving tier's `[scan]` and `[screen]`
configuration. When the scan blocks the text, nothing is stored and the comment
on the issue names the detector, never the matched text.

### 8. Comments and closes come in, and decisions go out

Issue comments. A comment by someone with write access is stored on the linked
record. The sync's own comments and other bots' are skipped. `inbound_cursor`
starts at the time of linking, so earlier discussion is not imported. Each stored
comment keeps its source URL, and an existing one with that URL is not stored
again. The author is the sync actor, with the person kept in a separate
`source_actor` field: the graph's `author` is always the authenticated caller,
and a sync that could write any name there would weaken that for every record.

`TaskComment` holds comments on tasks only, so a project gets a matching
`ProjectComment` node, returned by `workflow_project_get` and shown in the
injected context. Filing a task per comment would put items that are not work
into the ready list.

The context hook shows task comments as raw text under their `author`, which
here would be the sync. For a comment with a `source_url` it shows
`source_actor`, says the text came from the tracker, and includes the record's
screening notice.

Closing the issue. The sync acts on the latest close of an issue that is still
closed, and only when its time is later than `close_handled_at`. The change to
the record and the new `close_handled_at` go in one fenced commit. A run that
stops partway therefore cannot replay the close, and a task someone reopens in
witan stays open. What happens depends on what is linked:

- If the task is already closed, only `close_handled_at` is set. Its own
  resolution is kept.
- An open task is closed, with a resolution naming the issue and its close reason, if
  the person who closed the issue has write access to the repository. GitHub
  lets authors close their own issues without it, and closing a task unblocks
  the tasks waiting on it.
- If that person has no write access, or the close has no author, the task stays
  open and gets a comment saying who closed the issue. That counts as handled.
  If the access check itself fails, nothing is recorded and the next run tries
  again. An automation that closes issues is treated like any other author.
- If someone holds a live claim on the task, `task_close` already refuses. The
  sync comments on the task, leaves `close_handled_at` unchanged and tries again
  on later runs, so the task closes when the claim ends. The close event's URL
  is the comment's `source_url`, which keeps it to one comment.
- A project is not closed, because it may have open tasks. The sync adds a
  project comment, which agents see in their context, and the status comment
  lists the open tasks still under it.

Reopening an issue changes nothing in witan by itself. Applying the trigger
again reopens the task.

Decisions. A task whose recorded outcome is `needs_human` is waiting on a
person. Its question appears in the status comment, and is posted once as a
separate comment mentioning the issue's assignees, since editing a comment
notifies nobody. The marker is the task and `outcome_set_at`. A configured
label stays on the issue while any such outcome is open.

A project's `reserved_decisions` appear in the status comment and notify nobody.
The list holds standing limits ("merging to main") as well as questions, and
nothing in it says which entries are waiting for an answer.

A reply reaches the agent as a comment and nothing more. The sync never clears
a reserved decision or requeues a task because of one.

### 9. Identity comes from a table in configuration

`[trackers.<name>.identities]` maps tracker logins to witan actors. It is used
to show who wrote an inbound comment. An unmapped login is shown as the login.
A verified-email lookup through the App may be added as an optional fallback.

Authorization never uses the table. It asks the tracker for the login's access
to the repository.

### 10. The sync has its own GitHub App and its own graph actor

The sync authenticates as a new GitHub App, installed only on the repositories
whose issues it writes to. For us that is `mitodl/hq`.

| permission | why |
|---|---|
| Issues: write | comments and the decision label |
| Metadata: read | repository access checks |
| Pull requests: read | merge state |
| Organization Projects: write | board Status |

Projects write reaches every board in the organization. We accept that. Without
it the sync could only comment, and the board is what people read. The limit on which board is written is in our
configuration and code, not in GitHub. The adapter resolves the configured
project number at startup and refuses to write to any other project id.

Reusing witan-code's App would be worse: it is installed on every repo, so
adding Issues write there would grant it on all of them. The code that signs
the JWT and fetches a token is reused instead. It moves from
`witan_code/github_app.py` to witan-core, with the environment variable prefix
as a parameter. `python -m witan_code.github_app` stays, because the indexer's
script calls it. Tokens last an hour, longer than a run.

In the graph the sync is `svc-witan-sync`, in a new `witan-sync` group granted
`read`, `invoke_query` and `change` on any branch of the memory graph. It is not
`svc-witan-admin`, which can also change the schema and run maintenance, and
its own name keeps its writes identifiable.

Order matters when deploying this. `policy/render_groups.py` runs when
omnigraph-server starts and stops the boot on an actor or group it does not
know. The image with the new group and actor has to be running before the
`svc-witan-sync` token is provisioned.

### 11. Configuration

Each board is one table. An item found on two configured boards belongs to the
first. Values are validated at startup, and a column, field or option name the
board does not have stops the run. A renamed column fails loudly instead of
silently ending the sync.

```toml
[trackers.engineering]
provider = "github"
repos = ["mitodl/hq"]
planning_repos = ["mitodl/hq"]
max_writes_per_run = 50

[trackers.engineering.board]
owner = "mitodl"
number = 1               # the board's number in its URL
status_field = "Status"
order = ["Needs Triage", "Ready for Design", "In Design", "Ready", "In Progress", "In QA", "Done"]
start_columns = ["Ready for Design", "Ready"]

[trackers.engineering.board.project_columns]
discovery = "In Design"
spec = "In Design"
implementation = "In Progress"
delivery = "In QA"

[trackers.engineering.board.task_columns]
claimed = "In Progress"
merged = "In QA"

[trackers.engineering.intake]
label = "witan"          # or column = "...", or both
type_field = "Custom Type"
epic_values = ["Epic"]

[trackers.engineering.decisions]
label = "needs-decision"

[trackers.engineering.identities]
example-login = "person@example.org"
```

`priority_map` and `repo_map` are tables under `[trackers.<name>]`. Each names
the `field` or label set it reads and maps its values.

The label names are placeholders until the board's owner picks them. Neither map
is in the example, on purpose. Our board's Priority options describe areas of
work as much as urgency, so mapping them to `p0` to `p3` needs the board's owner.

## Delivery

Each step ships alone and is useful without the next.

1. Outbound. The data model and migration, the adapter interface, the GitHub
   adapter, `witan sync` with sections 5 and 6, the App and the CronJob. It
   covers items a person or agent links after launch, by setting `tracker_ref`.
   The change that moves the token code also raises the `witan-core` floor in
   both servers to the release that contains it, and `just check-core-floor`
   checks that. The code signs the JWT with `joserfc`, which only witan-code
   declares today, so witan-core gains an extra that carries it and both servers
   depend on that extra. The import is inside a function, so the floor check
   would not notice it missing.
2. Intake, as in section 7.
3. Conversation: comments, closes and decisions, as in section 8.
4. Backfill. `witan sync backfill --tracker <name>` sets `synced: true` on
   migrated references whose item is on that board. It runs once, by hand,
   after the outbound step has run cleanly in Production.

Each step first runs with `--dry-run`, then against a test board in QA, then
Production.

Webhooks and a second adapter wait until someone needs them.

### To confirm before the outbound step is built

These could not be tested without the App, and each has a fallback.

- That the App's installation token can read merge state of pull requests in
  public repositories where the App is not installed. If not, or for private
  repositories, the state is `unknown` and the card waits for a person, or the
  App is installed there as well.
- That the App can move a card on a private organization board with only the
  permissions above.
- That the App's token can read an issue's status-change events for a private
  board. If not, a move interrupted partway is left for a person.
- Which of our board's automations fire on a merged pull request, and on which
  cards. An automation that moves a linked issue's card reads as a person's
  move, and releases it.

## Alternatives considered

- One-to-one mirror, or GitHub as the only source of truth. Rejected in the
  RFC.
- An outbox written with each change. It needs a write on every task mutation,
  against a graph where writers already contend, and still misses lapsed
  claims.
- Webhooks first. They need a public endpoint, which many witan users do not
  have, and a reconciler is needed anyway to repair missed deliveries.
- Provider, item and URL as three fields on each record. The sync state needs
  somewhere durable to live, and one node per item gives it one place.
- Sync state in a file or ConfigMap. Every run is a new pod, and losing the
  state would release cards or post comments twice.
- A machine user with access to one board, in place of the App. It would narrow
  Projects access, but costs a seat and a long-lived token, and would still
  reach any board whose base role gives organization members write.
- Status comment only, with no board writes. It avoids organization-wide
  Projects write, but the board would stay wrong, which is the problem being
  solved.

## Consequences

- The board shows agent progress up to one interval late.
- A manual run started while another is writing does nothing, and has to be
  started again. After a crash, the tracker gets no updates until the lease
  expires.
- Issue text becomes agent instructions. The write-access and edit checks limit
  who can do that, and the content scan blocks secrets. None of them makes the
  text safe, and records stay labelled unscreened until a classifier is configured.
- Agents have to record pull requests in `change_refs`. A task that does not
  never moves its card to In QA. The witan-task skill's checkpoint for an
  opened PR has to set it.
- Removing two fields changes the parameters of `task_create`, `task_update`,
  `workflow_project_create` and `workflow_project_update`, along with the CLI,
  the web UI and the skills that mention them.
- A leaked App key could edit any board in the organization until it is
  revoked.
