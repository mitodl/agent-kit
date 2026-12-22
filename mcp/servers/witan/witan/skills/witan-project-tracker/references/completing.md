# Completing a project and mining its trace

## Completing a Project

Complete a project only when its work is delivered. If work stopped without an
outcome, use `workflow_project_update(slug="wp-...", status="abandoned")`
instead, since completing writes an immutable trace. When it is delivered:

```text
workflow_project_complete(
    slug="wp-add-vault-k8s-auth-a3f912",
    outcome="Vault K8s auth fully wired. hvac reads secrets at pod startup via env injection. Static env secrets removed. Merged in PR #892. Integration tests passing in CI.",
    github_pr="github.com/mitodl/ol-django/pull/892",
)
```

This creates a `WorkflowTrace` — the immutable corpus record — and marks the
project `completed`. The trace node aggregates the project's `session_count`,
the distinct `phases` its sessions traversed, the total `duration` (hours), and
the `outcome` narrative (plus title/description/repos/tags). Per-session detail
like tools used and files changed lives on the individual `WorkflowSession`
nodes, not on the aggregate trace.

## Parallel Sessions

Two agent sessions working on the same project simultaneously: each calls
`workflow_session_start` independently with the same `project_slug`. Sessions
are linked via separate `BelongsTo` edges — no coordination needed. Both sessions
will see the same project in their injected context.

When `workflow_project_complete` is called (by either session, after all sessions
have called `workflow_session_end`), all sessions are included in the trace. The
call is idempotent: the second call returns the existing trace without error.

## Corpus and Pattern Mining

Completed projects accumulate as `WorkflowTrace` nodes:

```text
workflow_project_list(status="completed")   # list finished projects
```

Reading and mining traces is a CLI job, not an MCP one: the `workflow_trace_*`
tools are listed only to the `witan` CLI. Run these through your shell:

```bash
witan traces --all-repos                                  # discover traces
witan trace wp-add-vault-k8s-auth-a3f912                  # one trace; wp- or wt- slug
witan trace mine wp-add-vault-k8s-auth-a3f912             # print the material to mine
witan trace mine wp-add-vault-k8s-auth-a3f912 \
  --proposals proposals.json --session-slug ws-...       # create the memories
witan trace annotate wp-add-vault-k8s-auth-a3f912 --lesson les-...   # record existing ones
```

`witan trace` accepts either the project slug (`wp-…`) or the trace slug
(`wt-…`), and reports no trace until the project has been completed.
`proposals.json` is `{"patterns": [...], "lessons": [...]}`, each entry with a
`title` and `content`.

Traces record: phases traversed, session count, total duration, and the outcome
narrative (tools-used/files-changed are per-session, not on the trace). These
are the inputs for extracting reusable patterns and generating new skills.
