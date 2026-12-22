# Setting up and editing a project

## Multi-repo projects

A project can span several repos (e.g. a Django service, its frontend, and the
infra repo that deploys it) or none (a cross-cutting objective). Pass the set
via `repos`; the repo you create from is added automatically:

```text
workflow_project_create(
    title="B2B self-serve analytics",
    description="StarRocks MVs + FastAPI service surfaced in the MIT Learn site",
    repos=[
        "https://github.com/mitodl/mit-learn",
        "https://github.com/mitodl/ol-infrastructure",
    ],
)
```

You don't have to list every repo upfront — the set **accretes**: whenever
`workflow_session_start` runs in a repo not yet in the set, that repo is added.
A project surfaces in the injected context of any repo in its set. Omit `repos`
entirely (from outside any git repo) to create a "floating" project tied to none.

Guessing at creation time is normal — a project's real blast radius is rarely
known during discovery — so the set is editable. Getting it right matters:
repo-scoped recall from a repo missing from the set will not surface the project
at all.

```text
workflow_project_update(
    slug="wp-b2b-self-serve-analytics-8db781",
    add_repos=["https://github.com/mitodl/ol-analytics-api"],
    remove_repos=["https://github.com/mitodl/mit-learn"],   # guessed wrong
)
```

Pass `repos=[...]` instead to replace the set wholesale. Repos are a plain list
on the project node, so a removal really removes.

## Correcting a Project

`workflow_project_update` is the general escape hatch for metadata set wrong or
learned later. Every argument is optional and only what you pass is touched:

```text
workflow_project_update(
    slug="wp-...",
    title="B2B self-serve analytics",       # renamed
    description="...",                      # scope grew
    tags=["analytics", "starrocks"],
    github_issue="https://github.com/mitodl/hq/issues/10594",
    status="abandoned",                     # work stopped without an outcome
)
```

Two things it deliberately can't do:

- **Set the phase** — use `workflow_project_advance`, which is also how a phase
  set in error is corrected (it allows going backwards).
- **Complete a project** — `status` takes `active` and `abandoned` only.
  `workflow_project_complete` stays the only route to a corpus trace, so a trace
  never exists without an outcome narrative.

## Recording an autonomy envelope

When the user grants something "for this project", record it instead of only
acting on it, so the next session doesn't have to ask:

```text
workflow_project_update(
    slug="wp-...",
    preauthorized=["deploy to the QA stack", "use the existing ~/.ssh/deploy key"],
    reserved_decisions=["merging to main", "anything touching production data"],
)
```

Each argument replaces its whole list, so read the project first to add one
item, and pass `[]` to clear a list. Whoever writes a list becomes its setter
for every item in it, so editing someone else's project turns its author's
grants into suggestions until the author sets them again. The CLI equivalent is
`witan project update <slug> --allow "..." --reserve "..."` (repeat a flag per
item; `--empty-allow` / `--empty-reserve` clear).

## Fan-out Policy

Whether `witan runner` processes may work a project's ready tasks in parallel
is data on the project, next to the envelope: `fanout_enabled`,
`fanout_concurrency` (most runner-claimed tasks in flight across all runners,
1 when unset), `fanout_harnesses` (which of `claude`, `pi`, `codex`,
`copilot`, `opencode` a runner may start; unset allows any) and
`fanout_labels` (labels a runner must advertise, e.g. `docker`). A project
that never set `fanout_enabled` is never claimed from. Turn it on only when
the user asks:

```text
workflow_project_update(slug="wp-...", fanout_enabled=True, fanout_concurrency=3)
```

The CLI equivalent is `witan project update <slug> --fanout
--fanout-concurrency 3`; `--no-fanout` stops runners from claiming more.

## Writing the spec so it can be cited

PRs, issues, task titles, and code comments will cite the spec written in the
`spec` phase, often in repos where the reader has never seen it. Write it so
those citations stay readable:

- Give each section and each decision a heading that says what it decides,
  e.g. `### Writes go through the MCP tier`, not `### D3`. A number in front
  is fine; a number alone is not a name.
- When you cite the spec anywhere else, use that name and link the heading:
  "the row-count guard in the
  [scoped-pull contract](https://github.com/mitodl/ol-data-platform/blob/main/docs/design/contentfile_scoped_pull_contract.md#4-the-scoping-problem--the-part-that-needs-new-code)",
  not "the §4 guard". Labels like §4, D3, A5, Phase 0, or Cohort 4 mean
  nothing outside the spec that defines them.
- Tasks created from the spec get titles that read on their own (see the
  witan-task skill's "Create a task"). The spec section goes in the
  description, as a named link.
