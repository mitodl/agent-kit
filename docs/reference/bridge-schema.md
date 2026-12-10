<!--
  GENERATED FILE — DO NOT EDIT BY HAND.
  Regenerate with `just docs-gen` (or `./bin/gen_docs.py`).
  Source of truth: mcp/servers/witan-code/witan_code/schema/bridge-schema.pg
-->

# Cross-repo bridge schema

The bridge store links repositories to each other by shared contract keys — an env var, an HTTP endpoint, a package name, a service name. It is what makes `code_interface_providers` and `code_cross_repo_impact` able to answer a question that spans two checkouts.

Source of truth: [`mcp/servers/witan-code/witan_code/schema/bridge-schema.pg`](https://github.com/mitodl/agent-kit/blob/main/mcp/servers/witan-code/witan_code/schema/bridge-schema.pg).

## Nodes

### `InterfaceBinding`

Cross-Repo Context Bridge (Layer 2.5) — one shared store across all repos.

Deployed as the `code-bridge` graph on the shared, S3-backed omnigraph-server
cluster (witan_core.graph_ids.BRIDGE_GRAPH_ID); locally it is the
`_bridge.omni` store.

One flat node per interface binding. Cross-repo linkages are computed by
GROUPING bindings on (kind, key_norm) where roles/repos differ — there are
NO link edges. An anchor-node + edge model would force every repo touching a
shared contract (e.g. env_var DATABASE_URL) to upsert the same node, maxing
write contention on a store with many concurrent writers (every repo's index
run + every PostToolUse reindex hook). Flat bindings are each scoped to their
own repo+file, so concurrent writers never touch the same row.

Re-derivable, like the per-repo Layer-2 graphs; seed the shared copy by
re-indexing on the server or export→load, never by copying a local store to S3.

Id convention:
InterfaceBinding.slug = repo|file|kind|key_norm|role|symbol_id
e.g. https://github.com/mitodl/mit-learn|main/settings.py|env_var|
MITOL_APP_BASE_URL|consumer|...settings.py::&lt;module&gt;

| Field | Type | Notes |
| --- | --- | --- |
| `slug` | `String @key` |  |
| `kind` | `enum(env_var, package, service, endpoint) @index` |  |
| `key` | `String @index` | raw as written (METHOD path, pkg name, env NAME) |
| `key_norm` | `String @index` | normalized join key (collapsed path params, …) |
| `role` | `enum(provider, consumer, shared) @index` |  |
| `repo` | `String @index` | canonical HTTPS repo URI (join key to Layer 2) |
| `file` | `String @index` | repo-relative source path of the binding |
| `sub_kind` | `String?` | service anchor variant: repo | image | name |
| `symbol_id` | `String?` | enclosing Symbol id (repo#path::Qn) when applicable |
| `line` | `I32?` |  |
| `language` | `String?` |  |
| `framework` | `String?` | django | drf | pulumi | npm | nextjs | … |
| `generic` | `String?` | "1" for stoplisted generic keys (DEBUG, PORT, …) |
| `confidence` | `F32?` | 0.0–1.0 endpoint-consumer trust score (phantom |
| `symbol` | `String? @index` | canonical symbol string (docs/SYMBOL_FORMAT.md): |
| `indexed_at` | `DateTime` |  |

### `RepoSymbol`

Per-repo symbol table (Stage 1 artifact — docs/SYMBOL_TABLE.md): one row per
(repo, role, symbol), aggregated from that repo's InterfaceBinding rows on
every bridge write. role=exported is the repo's public contract surface;
role=external is an unresolved reference to another repo's contract (a
RANGER-style import placeholder, redirected at read time by Stage 2 — no
cross-repo edges are ever written). Rows are repo-scoped, so concurrent
writers never touch the same row (same argument as InterfaceBinding).

| Field | Type | Notes |
| --- | --- | --- |
| `slug` | `String @key` | repo|role|symbol |
| `repo` | `String @index` | canonical HTTPS repo URI |
| `role` | `enum(exported, external) @index` |  |
| `symbol` | `String @index` | full canonical string (docs/SYMBOL_FORMAT.md) |
| `scheme` | `String @index` | http | env | pkg | svc |
| `descriptor` | `String @index` | precise Stage-2 join key (with scheme) |
| `key_norm` | `String @index` | coarse join key — descriptor minus the |
| `manager` | `String?` | "." = unknown |
| `package` | `String?` | "." = unresolved (typical for external) |
| `version` | `String?` |  |
| `kind` | `String` | binding kind: env_var | package | service | endpoint |
| `n_refs` | `I32` | occurrence count in this repo |
| `confidence` | `F32?` | max occurrence confidence; 1.0 for exported |
| `file` | `String?` | exemplar occurrence (deterministic: min file/line) |
| `line` | `I32?` |  |
| `indexed_at` | `DateTime` |  |

### `ExternalUse`

One row per use of a name imported from another repo's package namespace
(today `mitol.*`, the namespaces package consumers are extracted for): where
a repo loads e.g. `now_in_utc` from `mitol.common.utils.datetime`. A package
consumer InterfaceBinding records only the package (`mitol.common`) and one
row per enclosing symbol, so it cannot say which library symbol is used, or
every place it is. These rows back cross-repo find-references on a library
definition.

A separate node, not an InterfaceBinding kind: those rows are what
code_interface_consumers, the impact lens and the visualizations count, and
each package consumer would multiply into one row per use. Repo- and
file-scoped like InterfaceBinding, so concurrent writers never touch the same
row, and a reindex purges a file's rows by (repo, file).

`target` is the full dotted name as imported, e.g.
`mitol.common.utils.datetime.now_in_utc`. A reader matches a definition's
module path and, where the parent package re-exports it, the parent's
(`mitol.common.utils.now_in_utc`).

Id convention:
ExternalUse.slug = repo|file|line|target
e.g. https://github.com/mitodl/mitxonline|courses/models.py|12|
mitol.common.models.TimestampedModel

Several uses of one name on one line are therefore one row. A writer dedupes its
records by slug before loading, because a load with the same slug twice is
refused whole (and the bridge write shares one load with the bindings).

| Field | Type | Notes |
| --- | --- | --- |
| `slug` | `String @key` |  |
| `repo` | `String @index` | canonical HTTPS repo URI of the using repo |
| `file` | `String @index` | repo-relative path of the use |
| `line` | `I32` | 1-based line of the use |
| `symbol_id` | `String?` | enclosing Symbol id (repo#path::Qn) |
| `target` | `String @index` | full dotted name as imported |
| `language` | `String` |  |
| `indexed_at` | `DateTime` |  |

### `PackageMap`

One row per indexed repo: its declared (or fallback) package identity from
witan-code.toml (docs/PACKAGE_MAP.md). Overwritten on each full-repo index
(merge by slug). Qualifies provider symbols and backs the
known_provider_package confidence heuristic.

| Field | Type | Notes |
| --- | --- | --- |
| `slug` | `String @key` | canonical repo URI |
| `repo` | `String @index` |  |
| `name` | `String @index` | canonical package name |
| `manager` | `String` | pypi | npm | "." |
| `version` | `String` | "main" = trunk-tracking |
| `provides` | `String?` | JSON array of extra "manager:name" identities |
| `declared` | `String?` | "1" when read from witan-code.toml (vs fallback) |
| `indexed_at` | `DateTime` |  |

### `ViewComplete`

One row per branch view, keyed by the view's name, written last in the load
that carries a branch write's bindings (bridge.write_bindings). Bridge main
never holds one, so a view forked from main again starts without it and
gains it only once a write on it has landed whole. The indexer treats a view
without its row as lost and re-parses the whole checkout (bridge.view_lost):
on a served graph a user cannot delete a view whose write failed, and this
row is how the next run tells it from a finished one. Nothing deletes it, so
it says that some write on the view finished, not that the last one did: a
later failed load on a view that already holds it is not detected. Only
`view_complete` in bridge.gq reads it.

| Field | Type | Notes |
| --- | --- | --- |
| `slug` | `String @key` | the bridge view's name |
| `indexed_at` | `DateTime` |  |

## Edges

Edges are directional and typed. A traversal names the edge in lowercase (`supersedes`, `blocks`), while the schema declares it in PascalCase.

An edge with properties exposes them only through a **bound** traversal — `$src $w:supersedes $dst` binds the matched edge row, making `$w.confidence` a column you can project, filter, and order on. The unbound form (`$src supersedes $dst`) still only asserts the edge exists.

Every edge type is keyed `@key(@src, @dst)`, so there is at most one edge per (from, to) pair. Inserting an existing pair upserts it and replaces the whole row, so a re-link that omits a property clears it.

| Edge | From | To | Properties | Meaning |
| --- | --- | --- | --- | --- |
