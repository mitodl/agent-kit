# Linking memories

## Linking Memories to Code Symbols

When a memory is about a specific function or class, attach the code-graph
**symbol id** so it can be found from the code later. Get the id from the
`witan-code` tools — `code_find_definition` / `code_search_symbol` return it in
the `symbol_id` field, of the form `<repo>#<path/to/file.py>::<QualifiedName>`:

```python
memory_store(
    kind="lesson",
    title="Service.run must not be called before init",
    content="...",
    symbol_refs=["https://github.com/mitodl/ol-django#app/svc.py::Service.run"],
)
```

To go the other way ("what lessons or tasks concern this symbol?"), call
`recall(symbol_id=…)` before editing it. Its memories are the ones whose
`symbol_refs` include that id, and its `symbol` section lists the tasks that
do. The forward direction ("what code does this memory concern?") is the
`symbols` list in `recall(memory=slug)`'s `memory` section. (Symbol ids come
from the witan-code server, and are soft references, so a stale one simply
resolves to nothing.)
`memory_stale_refs()` lists the memories whose refs no longer resolve, with
same-named symbols as rename candidates. It only reports: fix the refs with
`memory_update`, or supersede the memory if the code it described is gone.

## Linking & Organizing Memories

Memories are a graph. Connect them with `memory_link(from_slug, to_slug, kind)`:

- `supersedes` — `from` (newer) replaces `to` (older); `to` is hidden from
  default reads.
- `refines` — `from` sharpens `to` without replacing it.
- `applies_to` — a pattern/lesson (`from`) applies in the context of a
  project_fact (`to`).
- `contradicts` — the two conflict; surfaced for review, never hidden.
- `related_to` — soft association.
- `tagged` — `from` is about a Topic (`to` is a `tp-…` slug or a `name:kind`
  spec like `uv:topic` or `DATABASE_URL:contract`, auto-created).

Tags you pass to `memory_store` are also dual-written as `topic` Topics, so two
memories sharing a tag are one hop apart. Explore the graph with
`recall(memory=slug)` (its `memory` section holds the memory's links by kind)
and `recall(topic="uv:topic")` (everything tagged to a topic, across repos).

**Pass `role=` whenever the kind alone does not say why.** The edge carries it,
and `recall(memory=…)` hands it back, so a later reader sees "both configure the
Vault sidecar" instead of guessing from a bare `related_to`. Add
`confidence="inferred"` when the link is a hunch worth recording but not worth
ranking on — `recall` prefers asserted edges when it expands, so an unmarked
guess pulls its neighbour into everyone else's results:

```python
memory_link(a, b, kind="related_to", role="both configure the Vault sidecar")
memory_link(
    a, c, kind="related_to", role="might share a root cause", confidence="inferred"
)
```
