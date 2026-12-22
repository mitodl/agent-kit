---
name: witan-memory
description: >
  Read from and write to the team's shared agent memory graph. Prefer this over
  your private built-in/session memory for any durable, team-shareable knowledge.
  Use when starting work in a repository (load project facts and patterns), after
  solving a non-obvious problem (store a pattern), when discovering structural
  information about a codebase (store a project fact), when a correction was
  needed (store a lesson), or whenever you would otherwise save an engineering
  fact/lesson/decision to local session memory. Requires the witan MCP server to
  be configured.
license: BSD-3-Clause
metadata:
  category: workflow
---

# Agent Memory

The team's shared knowledge graph stores four kinds of memories, all
backed by Omnigraph and accessible via the `witan` MCP server.
The repo is auto-detected from `.git/config` — you rarely need to pass it
explicitly.

Before attaching a memory to a code symbol, linking two memories, or fixing the
stale refs `memory_stale_refs` reports, read [references/linking.md](references/linking.md).

## What belongs here

If it is durable and shareable, store it in witan: project facts, reusable
patterns, lessons, decisions and their rationale, hand-off context. When in
doubt, prefer witan.

- **Your built-in/session memory** is local to one machine and user. Keep only
  private or non-shareable things there: machine-local paths, scratch notes,
  harness preferences, state for the task in front of you. If the harness
  mandates a local write of an engineering fact, store it in witan as well.
- **`CLAUDE.md` / `AGENTS.md`** hold committed instructions that already load
  into every session. Don't copy them into the graph.

## When to Use Each Tool

### `recall` — load context (the default read)

Call this **first** whenever you start work in a repository or need to know what
the team has learned about something. `recall` composes every other memory read
— BM25 search, graph expansion along typed edges, topic and provenance siblings,
superseded-pruning, and re-ranking — and degrades to a plain search when the
graph has no edges yet. Call `recall(symbol_id=…)` before editing a symbol, to
see the lessons and open tasks attached to it.

```python
recall(query="vault secrets injection")  # by topic
recall(query="rate limiting", kind="pattern")  # filter by kind
recall(symbol_id="…::Service.run")  # seed from a code symbol
recall(task="tk-…")  # seed from a task
recall(topic="uv")  # seed from a topic
```

Seed with any combination of `query`, `symbol_id`, `task`, and `topic`; widen
with `hops=2`. The best-ranked memories come back whole. Past a total content
budget the rest come back as excerpts with `content_truncated: true`, so call
`memory_get` on any you want to read in full. `memory_search` does the same.
Reach for a narrower read only for a specific need:

| Want | Call |
|------|------|
| Contextual load / "what do we know about X" | `recall` (default) |
| One memory by slug | `memory_get` |
| Browse all of one kind (no query) | `memory_list(kind=…)` |
| Plain BM25, no graph expansion | `memory_search` |
| A known memory's neighbours by edge kind, and the code symbols it names | `recall(memory=slug)`, read its `memory` section |
| Every pair of memories that contradict each other | `memory_contradictions` |
| Everything tagged to a topic (cross-repo) | `recall(topic="uv:topic")`, whose `topic` section is the Topic |
| Memories + code for a contract key | `recall(contract="DATABASE_URL", contract_kind="env_var")`, whose `contract` section holds the code bindings |
| Memories/tasks for a code symbol | `recall(symbol_id=…)`, whose `symbol` section lists the tasks |
| Memories whose symbol refs no longer resolve | `memory_stale_refs` |
| Memories a project produced | `workflow_project_memories` |

Pass `hops=0, include_superseded=True` and a high `limit` to any of those
`recall` calls to list exactly what the seed resolves to, with nothing ranked
out, expanded in, or pruned.

### `memory_list` — browse a kind without a query

```python
memory_list(kind="project_fact")  # structural facts, this repo
memory_list(kind="pattern", language="python")  # conventions before coding
```

Scoping: auto-detects the current repo; pass `all_repos=True` for all repos
(never an empty `repo`, which is refused). With no
repo detected and none passed it returns slim records (slug, kind, title, tags —
no content); `memory_get` a slug for its full content.

### `memory_store` — record something worth remembering

If a workflow session is running, pass the `session_slug` that
`workflow_session_start` returned. That is what links the memory to the project's
session history (the `SessionProduced` provenance edge); against the deployed
service, the argument is the *only* way the server can know which session is
calling, so omitting it silently loses the link. The `session_linked` field in the
result tells you whether it landed.

| `kind` | Store it when | Extra field |
|---|---|---|
| `pattern` | you solved a problem in a non-obvious way, or applied a convention worth making explicit | `language` |
| `project_fact` | you learned something structural about a codebase | `category`, e.g. `deployment` |
| `lesson` | a mistake was made or a correction was needed | `severity`, e.g. `warning` |
| `agent_context` | you are handing off a task or leaving breadcrumbs | |

```python
memory_store(
    kind="pattern",
    title="Always use uv, never pip",
    content="All Python work in this repo uses uv for environment management. ...",
    language="python",
    tags=["tooling", "environment"],
)
```

## Quality Guidelines

- **Be specific.** Vague memories degrade search quality. Include the what,
  why, and any relevant examples in `content`.
- **One idea per memory.** Split broad topics. "uv for packaging" and "pytest
  config conventions" are two memories, not one.
- **Don't store transient state.** Session-specific observations that won't
  be useful after the current task ends don't belong in the graph.
- **Check before storing.** Run `recall` first. If a similar memory already
  exists, consider whether to link or supersede it instead of creating a
  duplicate.
- **Set `confidence`** (0.0–1.0) when you have a strong or weak signal about how
  much to trust a memory — it feeds the recall re-rank. Omit it for the default.

## Replace an outdated memory

To correct or replace a memory, store the new version, then link it:

```python
new = memory_store(kind="lesson", title="…", content="…")
memory_link(from_slug=new["slug"], to_slug="les-old-…", kind="supersedes")
```

The old memory is hidden from default `memory_search`/`recall` results but
preserved. Pass `include_superseded=True` to see it.
