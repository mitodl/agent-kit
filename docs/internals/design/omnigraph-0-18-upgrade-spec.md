# omnigraph 0.18 upgrade: v5 cluster cutover (spec)

Status: draft (spec phase). Two decisions are reserved for tmacey: how long
each old root is kept before deletion, and the Production cutover itself.
Project: `wp-omnigraph-0-17-and-0-18-upgrade-and-feature-adop-259c3d`
Repos: agent-kit, ol-infrastructure
Precedent: [omnigraph-0-14-upgrade-spec.md](omnigraph-0-14-upgrade-spec.md),
[omnigraph-0-13-upgrade-spec.md](omnigraph-0-13-upgrade-spec.md),
[omnigraph-0-11-upgrade-spec.md](omnigraph-0-11-upgrade-spec.md)

Claims were checked on 2026-12-07 in three ways, and each is labelled with the
one it got:

- "Verified (binary)": run against the released linux-x86_64 tarballs, each
  matching its published `.sha256`: v0.16.0
  (`9b080f761e3d0ec7679a5cb60d479ba2e8982bf9797420a2b75ce99c2b029779`), v0.17.1
  (`758e0ea99b021242b2ddf949ca937fd25d2387a5f8bd4221f1423c5abad01807`) and
  v0.18.0 (`5a74293aed06c90f43783eb70f9a3a553e1851e72f3d267cb9c2cb3e49ff1997`).
  The runs used local `file://` cluster roots and standalone stores built from
  witan's council schema (`mcp/servers/witan/schema/schema.pg`), under a
  scratch `HOME`. One run pointed 0.16.0 and 0.17.1 at an `s3://` root whose
  endpoint was a closed local port, to see which binary attempts the request.
- "Verified (source)": read in ModernRelay/omnigraph at the v0.18.0 tag
  (`e888cf7`).
- Repository claims cite agent-kit at `07edd5f3` and ol-infrastructure at
  `8e853f8ff`. ol-infrastructure paths are relative to
  `src/ol_infrastructure/applications/`.

Nothing was run against S3, a deployed tier, or the real Production data.

Release notes: <https://github.com/ModernRelay/omnigraph/releases/tag/v0.17.0>,
<https://github.com/ModernRelay/omnigraph/releases/tag/v0.17.1>,
<https://github.com/ModernRelay/omnigraph/releases/tag/v0.18.0>.

## Goal

Move witan-core, witan-council, witan-code, the omnigraph-server image and the
ol-infrastructure omnigraph stack to omnigraph 0.18.0, then adopt the 0.18
features that bear on known witan limits, each measured before a speedup is
claimed.

0.18 is a cluster cutover, like 0.11 and 0.13 and unlike 0.14. Serving and
writing a cluster graph require a v5 ledger that only a fresh bootstrap
creates, and a `main` at format 19 or later (`docs/releases/v0.18.0.md:42`,
`docs/user/operations/upgrade.md:44`). Our deployed roots hold a v2 ledger,
and `omnigraph upgrade` can't stamp cluster graphs (`upgrade.md:35-36`). So
every deployed graph is exported with the old toolchain and loaded into a new
root, and commit history, branch topology and old snapshots start fresh
(`upgrade.md:208-216`).

## Where we start

- The pin on main is 0.16.0, not 0.17.1: `_OMNIGRAPH_VERSION = "0.16.0"` and
  `_OMNIGRAPH_INTERNAL_SCHEMA = 17` (`packages/witan-core/witan_core/omnigraph_install.py:66,146`),
  `ARG OMNIGRAPH_VERSION=0.16.0` in both Dockerfiles
  (`docker/omnigraph-server.Dockerfile:38`, `docker/witan.Dockerfile:30`).
  The 0.17.1 bump is in progress (tk-upgrade-the-omnigraph-pin-from-0-16-0-to-0-17-1-6fd94d,
  #762).
- All three stacks serve `storage_prefix: fmt14` with
  `internal_schema_version: 14` (`omnigraph/Pulumi.CI.yaml:92,100`,
  `omnigraph/Pulumi.QA.yaml:77,80`, `omnigraph/Pulumi.Production.yaml:80,83`). Those roots were
  bootstrapped by 0.13, which wrote the v2 ledger the entrypoint's lock
  handover was built for (`omnigraph_install.py:566-571`). Branches written
  since 0.14 are stamped 16 (the format-16 stamp in the 0.14 spec's "Storage
  format 16 and the one-way stamp"). The per-graph stamp today is unverified.
- The HTTP contract does not move. `omnigraph version --json` on 0.18.0
  reports `"http_contract": "0.14"`, `"internal_schema": {"writes": 20,
  "serves": [14, 20]}` (Verified (binary)). So, unlike the 0.14 cutover, there
  is no contract reason to roll witan before omnigraph, and the council
  probe's `SUPPORTED_HTTP_API_CONTRACTS = ("0.14", "0.13")`
  (`omnigraph/scripts/check_council_health.py:141`) already covers it.

## Decisions

### The data tier exports with 0.17.1, so 0.17.1 reaches each environment's data tier before its 0.18 cutover

Verified (binary): 0.18.0 refuses every access to a v2-ledger root. `snapshot`
and `export --target <root> --graph <id>` fail with "cluster graph access
requires a v5 ledger with recorded graph roots; this root has v2", disposition
`effects: none`, and so do `omnigraph-server --cluster <root>`, `cluster
plan`, `cluster apply` and `optimize --claim`. Verified (source): the refusal
is `require_current_version` (`crates/omnigraph-cluster/src/admission/stamps.rs:105-116`),
called before admission (`crates/omnigraph-cluster/src/admission.rs:769`).
Upstream says an existing v1 to v4 root stays usable only with its original
build (`docs/user/clusters/index.md:211-213`).

Verified (binary): 0.16.0 can't export from an S3 cluster root either.
`export` and `snapshot` with `--target s3://<root> --graph council` refuse with
"inline access supports local storage only; configure a server or managed
target" before any request. 0.17.1 accepts the same target, binds
`provider=S3` and sends the request (inline S3 reads arrived in 0.17.0 with
upstream #1557). A full 0.17.1 export from a real S3 root is unverified.

So the export binary is 0.17.1. Two ways to get there:

- (a) Land the 0.17.1 pin (the task to upgrade the omnigraph pin from 0.16.0
  to 0.17.1) and roll it to each environment's data tier before that
  environment's 0.18 cutover. The migration Job then stages the 0.17.1 CLI
  from the running image, as it stages the old binary today
  (`omnigraph/storage_migration.py:390-406`). Cost: one more data-tier rollout
  per environment, and 0.17 creates any new graph at format 18, which 0.16
  can't open (`docs/releases/v0.17.0.md:36`). The Job's export call changes
  shape too: it runs `export --store {old_root}/graphs/{graph}.omni`
  (`migrate_storage_format.py:857`), and 0.16.0, 0.17.1 and 0.18.0 all refuse
  `--store` (Verified (binary): "unexpected argument '--store' found"). 0.17.1
  takes the same graph URI as `--target` (Verified (binary): it binds S3 and
  sends the request).
- (b) Export through the old server's `POST /graphs/{id}/export` route (served
  since 0.13, per the 0.14 spec's "witan stops using the CLI against a
  deployed server") before scaling it down. No dependency on 0.17.1, but the
  Job would export while omnigraph-server still serves, and the Job's export
  step would change from a CLI call to HTTP. omnigraph-server is then the one
  writer left running, so (b) needs its own quiesce: witan-server at zero, the
  maintenance window and witan CronJobs suspended, and the migrations Job held
  back, all before the export, with omnigraph-server scaled to zero after it
  and before the bootstrap. Arming the migration can't provide that order,
  because arming is what scales omnigraph-server to zero (see "Writers stop
  for the window" below), so (b) would add a second arming step.

I recommend (a). The 0.17.1 pin is already in flight, and its export is a CLI
call in the Job's own pod against a stopped server, so it needs only the
`--store` to `--target` rewrite every other Job call needs anyway (next
decision). (b) exports from a live server and is the fallback if 0.17.1
stalls.

### Each environment moves to a parallel v5 root at prefix `fmt20`, keeping every graph ID

Upstream offers two cutovers (`upgrade.md:320-342`): a new graph ID in the
same cluster, or the same graph ID in a parallel root. The first needs a
running 0.18 owner on the existing root, which 0.18 refuses (previous
decision). So it is the parallel root.

The new root is `s3://ol-data-witan-<env>/fmt20`. ol-infrastructure builds the
root from the bucket and `omnigraph:storage_prefix`
(`omnigraph/data_tier.py:480,649-651`, `omnigraph/storage.py:174-180`).
`validate_internal_schema_version` requires a `fmt<N>` prefix to match
`internal_schema_version` (`omnigraph/storage.py:152-171`), and fresh 0.18
graphs are format 20 (`crates/omnigraph-catalog/src/migrations.rs:192`;
Verified (binary): `snapshot` reports `"internal_schema_version": 20` after a
load), so the pair is `fmt20` / `20`. The prefix-progression guard allows
moving up (`omnigraph/storage.py:318-390`).

Bootstrap. Verified (binary): on an empty `file://` root, 0.18 `cluster apply
--target <root> --config <dir> --as <actor>` writes a version-5
`__cluster/state.json` with an `admission_stamp`, creates each graph at
`graphs/<id>.<ULID>.omni`, and leaves no `lock.json`. Upstream documents the
same release for S3 (`docs/user/operations/s3-cluster-roots.md:22-24`,
`docs/user/deployment.md:301-303`). The migration Job already bootstraps a new
root by a direct apply (`omnigraph/scripts/migrate_storage_format.py:938-946`),
but the wrapper around it doesn't carry over. `run_and_unlock` (`:869-906`)
calls `cluster force-unlock --config <dir> <id>` without `--target`, which 0.18
refuses ("force-unlock requires an explicit --target",
`crates/omnigraph-cli/src/commands/cluster/mod.rs:191-192`). And 0.18's apply
still prints `Admission lock: <id>` after releasing that lock (Verified
(binary)), so the wrapper would try to unlock a lock that is gone. On 0.18 the
bootstrap apply runs bare, and the Job checks with `cluster status` that no
lock is held.

The entrypoint would bootstrap an empty root too, which is the hazard.
Verified (binary): 0.18 `cluster plan` on an empty root reports
`state_found: false` and no error diagnostics, so `Cluster.lock()` passes
(`docker/omnigraph_server_entrypoint.py:917-922`) and `converge` applies
(`:1575-1609`), creating empty graphs and then serving them. A Deployment
repointed before the load would serve an empty council. The repoint therefore
comes after load and verification, when boot converge is a no-op.

Repoint. The storage URI reaches the pod only through the `storage:` line of
the generated `cluster.yaml` ConfigMap (`omnigraph/data_tier.py:658-694`).
There is no storage env var on the server. The config hash of that file plus
the image is the pod template's `ol.mit.edu/config-hash`
(`data_tier.py:719-725,1004`) and the strategy is `Recreate`
(`data_tier.py:972-984`). So setting `storage_prefix: fmt20` and
`internal_schema_version: 20` in one committed change rolls the server onto
the new root, and the maintenance window follows the same ConfigMap
(`omnigraph/__main__.py:229-237`). The change has to be committed, not only
`pulumi config set` (les-pulumi-config-set-without-a-commit-is-a-cutover--39c411).

The per-creation layout breaks anything that builds `graphs/<id>.omni`:

- ol-infrastructure's version census matches
  `graphs/(?P<graph>[^/]+)\.omni/` (`omnigraph/scripts/count_store_versions.py:43`).
  On a v5 root the captured `graph` becomes `council.<ULID>`, so the
  `graph=` label in `infrastructure/grafana_alerting/log_rules/omnigraph_versions.py`
  changes on every cutover and on every remove-and-redeclare.
- The migration Job names every graph with `--store`: snapshot
  (`migrate_storage_format.py:396,415`), export (`:857`), load (`:969`),
  optimize (`:1022`) and the verify step's table snapshot (`:1049`). 0.16.0,
  0.17.1 and 0.18.0 all refuse `--store` (Verified (binary)). The format-14
  run used 0.11 and 0.13, which still took it. The migration-Job task rewrites
  every one of these calls: old-root reads become `--target
  {old_root}/graphs/{graph}.omni` on 0.17.1, and new-root calls become
  `--target <root> --graph <id>` or go through the loopback server.
- The teammates' note pf-omnigraph-cli-addressing-store-for-data-commands-f704d6
  (`--store s3://<root>/graphs/<graph-id>.omni`) is stale for v5 roots.

### Every graph, council and code graphs alike, is exported from `main` and loaded through a 0.18 server

Council holds the only copy of what it knows, so it is exported. For the
per-repo code graphs and `code-bridge` the choice is export/load or a reindex.
I pick export/load for all of them, by estimate rather than measurement:

- The format-14 cutover's Job exported and loaded all 18 graphs in each
  environment with an `ok` verdict (CI 880,733 rows, Production 879,294;
  comment of 2026-10-15 on tk-run-the-omnigraph-format-14-cutover-per-environm-d2c278).
- A reindex leaves each code graph empty until witan-ci-indexer reaches its
  repo. The CronJob runs every 4 hours by default (`witan/ci_indexer.py:76`).
- Neither the format-14 Job's per-graph wall time nor a full reindex time was
  recorded anywhere I found.

So the CI dry run (tk-adapt-the-storage-format-migration-job-to-bootst-1bf396)
must measure first: per-graph export, load and index-build wall time, and
witan-ci-indexer's per-repo run time from its Job history. If a code graph's
export/load is slower than its reindex, that graph moves to reindex for QA and
Production.

Only `main` is exported. Per-actor witan-code views and any other branch start
fresh. The next index of a view recreates it, by `branch create … from main`
(`mcp/servers/witan-code/witan_code/graph.py:386`) or `load --branch <b>
--from main` (`graph.py:478`). The format-14 cutover dropped Production's 47
views the same way. A view "loses its view, not its work".

Load through a 0.18 server on loopback inside the Job pod, not by direct CLI
load:

- Upstream's parallel-root recipe loads through the new root's server
  (`upgrade.md:333-342`).
- Ordinary direct writes on a cluster root take and keep the admission lock;
  only `cluster apply` releases it (`s3-cluster-roots.md:22-30`). Verified (binary): direct `optimize --claim`
  and `cleanup --confirm --claim` each end with "cluster admission retained …
  use exact-ID cluster force-unlock". The Job unlocks after every direct write
  today (`migrate_storage_format.py:869-906`). A server takes admission once
  and claims `main` itself.
- The entrypoint already starts a loopback server for branch drops
  (`loopback_server`, `docker/omnigraph_server_entrypoint.py:1107-1176`, used
  by `drop_views_on_loopback` at `:1561`), so the pattern exists.

Batches stay as the Job cuts them, at most 8,000 rows and 16 MiB
(`migrate_storage_format.py:105-117`). That is under 0.18's 32 MiB
`load_source_max_bytes` (Verified (binary): a 34,604,334-byte JSONL is refused
with "resource limit exceeded for load_source_bytes … limit 33554432") and
under the 8,192 keyed rows per type per load that 0.16 already enforces
(Verified (binary): "actual 8193, limit 8192").

A load builds no index (`docs/user/operations/index-status.md:6-12`).
Verified (binary): after loading the export through a 0.18 server, every
`node:Memory` index reads `missing` in `index status`. After a direct
`optimize --claim` with the server stopped, all eleven read `current`. The Job
builds indexes that way before verifying: once the loopback server has
stopped, a direct `optimize --claim --target <root> --graph <id>` per graph,
then `cluster force-unlock --target <root>` with the exact ID it reports. That
is the path I ran. Submitting `optimize` to the loopback server as a recorded
operation (`docs/user/operations/maintenance.md:11-13`) would skip the unlock,
but I didn't run it, so it isn't the plan.

`--claim` is a policy action that needs `branch_claim` (`maintenance.md:34-35`).
The Job's comment says a direct apply authorizes as the storage owner whatever
the bundles' group membership says (`migrate_storage_format.py:938-946`).
Whether that also covers `--claim` is unverified. The dry run shows it, and the
`branch_claim` grant in the maintenance decision covers the Job's actor if not.

### Losing history costs witan the reaper's idle clocks and nothing else

Readers of commit history:

- `OmnigraphClient.commit_list` (`packages/witan-core/witan_core/omnigraph.py:3400-3451`;
  HTTP `PooledTransport.commits`, `omnigraph_http.py:1259-1274`) has one
  consumer, witan-code's `branch_last_write` (`witan_code/graph.py:424-461`).
  It takes the newest `created_at` among commits whose `graph_branch` (or
  `manifest_branch`) is the view, and returns `None` when the view has none.
- The reaper survey calls it for every non-`main` branch
  (`witan_code/reaper.py:190-220`). `select_stale` skips `None` and reaps views
  idle for 14 days (`reaper.py:71,151-160`).

What a fresh history does to them:

- Views recreated by an index write get a `last_write` at that write, so every
  idle clock restarts and nothing is reaped for 14 days.
- A view forked from `main` and never written has no commits of its own,
  reads `None`, and is never reaped until someone writes to it. That is
  already true today and only becomes more common right after the cutover.
- 0.18's commit rows still carry `created_at` and `graph_branch` (Verified
  (binary), `GET /graphs/{id}/commits` on a 0.18 server), so the reaper doesn't
  silently read `None` for every view, which `graph.py:446-454` warns about.

Nothing stores an omnigraph commit id or branch head durably:

- `Task.outcome_commits` (`mcp/servers/witan/schema/schema.pg:318`) and
  `CodeBranch.branch` hold git commits and branch names.
- witan-code indexes by content hash (`witan_code/indexer.py:625-627`), not
  by a last-indexed omnigraph commit.
- Journal entries are `{id, ts, tool, args, context, holder}`
  (`packages/witan-core/witan_core/remote/journal.py:60-81`), and the merge
  watermark keeps record timestamps (`mcp/servers/witan/witan/merge_watermark.py:40`,
  `server.py:2846-2890`).
- The task compare-and-swap reads a `graph_commit_id` and writes with
  `--if-commit` / `Omnigraph-If-Graph-Commit` within one request or retry loop
  (`omnigraph.py:2394-2416,2502-2583`; `witan/server.py:1278-1310`). The
  group-commit lanes' superseded heads are per process
  (`group_commit.py:307-345`). A restart empties both.

No witan query reads at a past commit: the maintenance modules say so
(`witan/maintenance.py:53-58`, `witan_code/maintenance.py:60-65`), and there is
no `--snapshot` or commit-addressed read in code.

### Writers stop for the window, and witan-server goes to zero so the client journal holds task writes

The suspend list in les-rebuild-omnigraph-full-text-indexes-with-the-new-3fcb2f
is out of date. `omnigraph-optimize` and `omnigraph-cleanup` exist only below
format 14 (`omnigraph/data_tier.py:1383-1401`). Every stack now runs one
stop-window CronJob, `omnigraph-maintenance` (`omnigraph/maintenance.py:474,674-683`).
There is no witan-council Deployment. The only witan Deployment is
`witan-server` (`witan/deployment.py:107,548-551`). The writers to stop:

- `omnigraph-maintenance` (omnigraph namespace);
- `witan-ci-indexer` and `witan-view-reaper` (witan namespace);
- the witan pre-deploy migrations Job (`witan/migrations.py`, created at
  `witan/__main__.py:897`), which runs `migrate topics` and `migrate
  repo-keys` against the council on every witan deploy;
- Deployments `omnigraph-server` and `witan-server`.

Also suspend `witan-council-probe` so it doesn't alert through a planned
outage. `omnigraph-version-census` only lists objects and can run.

Arming the migration already covers most of this. It suspends the maintenance
window, scales omnigraph-server to 0 (`omnigraph/__main__.py:1183,1186`;
`data_tier.py:941,972`), and exports `writers_frozen`, which suspends the two
witan CronJobs (`witan/__main__.py:263-265,1092,1114`). Nothing scales
witan-server or holds back the migrations Job. That is the gap.

witan-server's `replicas=1` is a literal (`witan/deployment.py:567`) with no
config knob, and a `kubectl scale` would be undone by the next witan deploy,
the trap `omnigraph/data_tier.py:960-971` records for omnigraph-server.
Decided: the witan stack sets witan-server's replicas to 0 while
`writers_frozen` is set and skips its migrations Job then, so arming stays one
knob (`witan/__main__.py:255-259` gives that reason for the CronJobs). The
migration Job's writer pre-flight, which already waits for the CronJobs to
show `suspend: true` (`migrate_storage_format.py:258-278`), also waits for
witan-server to have no pods.

Queue or refuse. The journal sits on the client side of the client to
deployed-witan hop (`witan_core/remote/journal.py:44-57`). It queues only task
writes, in two cases. When the MCP connection can't be opened (`RemoteNotSent`,
`witan_core/remote/proxy.py:1189-1200`), it queues the five in
`_BUFFERED_WRITES` (`task_comment`, `task_create`, `task_update`, `task_close`,
`task_release`; `mcp/servers/witan/witan/remote/proxy.py:344-346`). When a
gateway answers 502/504 on a dispatched write
(`witan_core/remote/proxy.py:313-324`), it queues only the idempotent three in
`_IDEMPOTENT_WRITES` (`task_update`, `task_close`, `task_release`;
`mcp/servers/witan/witan/remote/proxy.py:352,493`), since a comment or create
that did land would be duplicated on replay. `task_claim` and
`task_record_outcome` are deliberately excluded (`:333-343`). Everything else
fails.

- witan-server left running against a stopped omnigraph retries each graph
  call for up to 150 s (`_UNAVAILABLE_MAX_WAIT`, `omnigraph.py:479`), then
  returns a tool error. A tool error reaches the client as `RemoteToolFailed`
  (`witan_core/remote/proxy.py:960-962`), which is never journaled. Every
  write hangs and is lost.
- witan-server at zero makes the connection fail, which the proxy journals for
  the five task writes. The proxy's docstring counts "a 5xx from an ingress"
  as not sent (`witan_core/remote/proxy.py:1104-1107`). Replay sends entries
  oldest first after the outage (`witan_core/remote/proxy.py:1329-1447`). It
  isn't fenced on a graph head, and the file is keyed by the deployment URL
  (`journal.py:54-57`), which doesn't change. So the entries land on the new
  root.

Decided: the export runs only after both servers are at zero (the HTTP export
fallback in the first decision is the one exception, and it stops every other
writer first), and clients
journal the task writes the journal covers. Memory writes, claims and agents'
direct MCP writes fail fast and are redone after the window, so the window is
announced. `writers_frozen` is an omnigraph stack output, so omnigraph-server
stops in the omnigraph deploy that arms the migration and witan-server in the
witan deploy after it. Writes in the minutes between the two wait out the
150 s retry and are lost. I accept that gap rather than add a second knob that
stops witan-server first, because the window is announced and those writes are
redone with the rest. Which status the deployed ingress returns with no witan
endpoints was not observed, so that the CLI proxy actually journals in this
state is unverified until the CI cutover shows it.

### A graph is verified by counts per type, sampled rows, the BM25 stem pairs and a clean index status

Per graph, on the new root, before the repoint:

1. Row counts per type equal the old root's. The Job has this check
   (`migrate_storage_format.py:1031-1070`), with types new to the schema
   expected at 0. It reads counts through `snapshot --store`, so it runs again
   once those calls take `--target`.
2. Sampled rows. For each type, export a sample of ids from the old export
   and the new root and compare the full JSON rows, nulls included. No witan
   schema declares a vector property (no `Vector` or `@embed` in
   `mcp/servers/witan/schema/*.pg` or `witan_code/schema/*.pg`), so there are
   no vectors to sample.
3. Format and ledger. `snapshot` reports `internal_schema_version: 20` for
   every graph (the Job's `check_format_moved`,
   `migrate_storage_format.py:615-636`, compares against the old format), and
   `__cluster/state.json` has `"version": 5`.
4. Index status. `omnigraph index status --json` on `main` shows every
   declared index `current`, apart from `unsupported` rows. Checked right after
   the index build, with writers stopped. `unsupported` is a schema fact, not
   a fault (`index-status.md:23-29`). Verified (binary): council's `@index`
   edge properties (e.g. `Supersedes.confidence`) report it. Zero `missing`,
   `lagging` or `incompatible`.
5. BM25 stem pairs on council, the check from the Lance 11 cutover
   (les-rebuild-omnigraph-full-text-indexes-with-the-new-3fcb2f,
   les-a-green-witan-council-probe-does-not-mean-bm25-s-58eb3f): the top-5 slug
   lists for `cluster`/`clusters`, `write`/`writes` and
   `migration`/`migrations` are identical within each pair, and a
   `search(...)` returns rows rather than a 409. Compare slugs, never hit
   counts. Expect one analyzer difference: Lance 15 indexes negation, so a
   query for `not` now matches (`upgrade.md:165-166`). Verified (binary): on a
   0.17.1 store, `not` matched 0 rows. After a 0.18 full-text rebuild it
   matched 1.

After the repoint, the per-environment checks of the format-14 cutover still
apply, in two groups, because witan-server's return is what releases the
client journals. The CLI proxy replays the journal on its first successful
connection, before it dispatches the call (`witan_core/remote/proxy.py:1208`),
so a write replayed onto `fmt20` has left the client and is lost if a later
check sends us back to `fmt14`.

- omnigraph-level, with witan-server still at zero: `/readyz`
  `ready_graph_count` equals the declared count, `index status` is still
  clean on the served root, the council probe passes (it queries
  omnigraph-server directly as `svc-witan-probe`,
  `applications/omnigraph/scripts/check_council_health.py` in
  ol-infrastructure), and one maintenance window completes with `--claim`.
  A failure here rolls back with nothing replayed.
- witan-level, after the witan deploy: a write and a search round-trip
  through witan. The journals replay from this point, so a rollback decided
  here loses the replayed writes along with every other write on `fmt20`
  (see the rollback decision).

### `--base` cannot rehearse against our roots, so the rehearsal runs on a copy of CI's root

Verified (binary): `omnigraph-server --cluster file://<clone> --base
file://<0.17.1-created root>` exits 1 with `[unsupported_state_version] …
this root has v2` before taking any lock. It writes only a `__clone/created`
marker in the clone root and leaves the base byte-identical. Verified
(source): the clone store reads the base's state through
(`crates/omnigraph-cluster/src/store.rs:263-282`) and admission runs
`require_current_version` on it (`admission.rs:769`).

It would not fit even on a v5 base. The base has to be "a cluster at rest:
applied, its server stopped" (`docs/user/operations/shallow-clone-server.md:25-26`),
so rehearsing against Production's base means stopping Production. And the
option "has no test on S3 yet" (`:44-46`).

So the migration-Job task's dry run copies CI's `fmt14` root to a scratch prefix and runs the
reworked Job against the copy, with the real 0.17.1 and 0.18.0 images on the
two sides (les-a-rehearsal-that-runs-the-same-binary-on-both-si-fdcd7f). After
the cutover every root is v5, so `--base` becomes an option for rehearsing
later changes, at the cost of a stopped base.

### Rollback is a repoint to the untouched old root with the old image, and the old root is kept 30 days (owner's call)

0.18 never writes to the old root. Verified (binary): against a
0.17.1-created v2 root, `omnigraph-server`, `cluster plan`, `cluster apply`
and `optimize --claim` all refuse, and a sha256 of every file under the root
is the same before and after.

Rollback for one environment:

- set `storage_prefix: fmt14`, `internal_schema_version: 14` and
  `storage_rollback_from` naming `fmt20`, which the progression guard requires
  for a move down (`omnigraph/storage.py:318-390`);
- roll the image that served `fmt14` (0.17.1 under the first export decision).

Writes accepted on `fmt20` after the repoint are lost by a rollback, and that
includes task writes the client journals replayed when witan-server came back.
That is why the omnigraph-level checks run before the witan deploy. 0.17.1
can't open a v5 root or a format-20 graph. The way to carry them back would be
a 0.18 export of the new root merged into the old one through the 0.17.1
server. That is unverified.

Retention, reserved for tmacey. I recommend keeping each environment's `fmt14`
root for 30 days after Production's cutover verifies, and in any case until
the next environment has cut over cleanly (the runbook's rule,
`docs/omnigraph-storage-format-upgrade-runbook.md:1061-1116` in
ol-infrastructure). Nothing expires it before then: the bucket has no
current-version expiration, only `noncurrent_version_expiration_days=30`
(`omnigraph/data_tier.py:481-495`). That gives a further 30 days of
version-id undelete after the root is deleted by hand.

### Local stores: `witan migrate storage` rebuilds full-text indexes per branch, and `witan setup` names the command

Verified (binary), with standalone stores created by each older binary,
loaded, optimized and given a branch `feat`:

- A 0.16.0 store (format 17) opens under 0.18. `search(...)` on `main` and
  `feat` fails with "full-text index 'content_idx' requires rebuild: index
  analyzer generation differs from this engine", and `index status` reports
  every full-text index `incompatible` with remedy `full_text_rebuild`. `index
  rebuild --kind full-text` on each branch fixes search. The store stays at
  format 17, and `upgrade --check` passes to 19.
- A 0.17.1 store (format 18) behaves the same on `main`, but 0.18 cannot open
  `feat` at all: "branch 'feat.…' has stored versions but its native ref could
  not be verified … export a graph created without refs with the binary that
  wrote it". `upgrade --check` fails on the same finding. 0.17 unlinks branch
  ref files on format 18 (`docs/releases/v0.17.0.md:36`) and Lance 15 needs
  one (`v0.18.0.md:44`).
- After a 0.18 rebuild, 0.17.1 refuses search on that store again. The
  analyzer change is one-way per index, even though the format number doesn't
  move.

What that means per store:

- The council store (`~/.local/share/witan/graph.omni`) uses no omnigraph
  branches (the 0.14 spec's "Checked and not applicable"). It needs a
  full-text rebuild on `main` and nothing else.
- Code stores are re-derivable and get branches when a non-default git branch
  is indexed (`docs/guides/branch-indexing.md:85-88`). `witan code reindex
  --rebuild` covers both the analyzer and a 0.17.1-created branch.

Decided:

- `witan migrate storage` handles the analyzer. Today, when the new binary
  opens the store it returns `migrated: False` and does nothing
  (`mcp/servers/witan/witan/server.py:2376-2386`). It will copy the store to
  `.pre-migrate` as the in-place path does (`:2257-2316`), read `index status`
  on each live branch, and run `index rebuild --kind full-text` on each branch
  that reports an `incompatible` full-text index.
- `witan migrate storage`'s export/rebuild path sends the whole export as one
  `load --mode overwrite` into a freshly `init`ed store (`server.py:2464-2476`).
  0.18 refuses a JSONL source over 32 MiB at every door, local direct loads
  included (Verified (binary)). So the load is split with
  `witan_core.chunking.chunk_records` at `LOAD_MAX_BYTES` (8 MiB,
  `chunking.py:58`) and `LOAD_MAX_ROWS`, and each chunk loads with `--mode
  merge`. Overwrite can't be chunked: it replaces whole tables, so each chunk
  would wipe the last (`chunking.py:97-100`). A merge into an empty store is a
  full load, which is how ol-infrastructure's Job loads too
  (`migrate_storage_format.py:958`).
- `witan setup` stays read-only on stores. After it installs 0.18 over an
  older binary, it runs `index status` on the default council store and each
  code store and prints `witan migrate storage` or `witan code reindex
  --rebuild` for each one that reports an `incompatible` index or a branch it
  can't open. It doesn't rebuild by itself, because a rebuild is a write and a
  running `witan serve` may have the store open. Upstream says to stop
  overlapping writers first (`maintenance.md:182-183`).
- The local full-text refusal already matches `_FULL_TEXT_REBUILD_REQUIRED`
  (`omnigraph.py:196-200` carries "index rebuild --kind full-text", the
  0.18 wording) and is terminal on the first attempt (`omnigraph.py:3835-3847`).
  On a local store its message should name `witan migrate storage`, not the
  raw command.

The 0.17.1 pin doesn't need holding back from developer installs for this.
The only stores it can strand are code stores, which a reindex rebuilds.

### witan declares format 20 written and 14 served, and the images gain a cluster floor of 19

- `_OMNIGRAPH_INTERNAL_SCHEMA = 20`, from `internal_schema.writes` (Verified
  (binary)) and `INTERNAL_MANIFEST_SCHEMA_VERSION = 20` (`migrations.rs:192`).
- `_OMNIGRAPH_MIN_INTERNAL_SCHEMA` stays 14. It means the oldest format the
  binary opens in place, and `bin/check_omnigraph_format.py:97-102` requires
  it to equal `internal_schema.serves[0]`, which is 14 on 0.18 (Verified
  (binary); `MIN_SUPPORTED_INTERNAL_SCHEMA_VERSION`, `migrations.rs:201`).
  Local stores at 16 and 17 depend on that.
- The cluster floor is a separate fact. A managed branch claim needs format 19
  (`ADMISSION_CLAIM_STAMP = 19` and its refusal, `migrations.rs:290,301-303`),
  and a cluster needs a v5 ledger. `version --json` reports neither (Verified
  (binary)). Without it ol-infrastructure's steady-state guard
  (`omnigraph/storage.py:269-293`, `min <= internal_schema_version <= image`)
  accepts a 0.18 image against `fmt14` (14 <= 14 <= 20), and that pod
  crashloops on the v2 ledger. Add `_OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA =
  19` in `omnigraph_install.py`, an `OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA=19`
  build arg and `edu.mit.ol.omnigraph.min-cluster-internal-schema` label on
  both images, and the value to `just check-omnigraph-pins`. ol-infrastructure
  then requires `internal_schema_version` to be at least that label. Every root
  we have below 20 is a v2 ledger, so the format floor also stands in for the
  ledger check. The floor is 19 while every v5 root is format 20, because 0.18
  creates every graph at 20. No format-19 root exists, so 19 and 20 refuse the
  same roots today. The label carries 19 because that is the engine's own
  claim threshold.
- Dockerfile args in both images: `OMNIGRAPH_INTERNAL_SCHEMA=20`,
  `OMNIGRAPH_MIN_INTERNAL_SCHEMA=14`, the new cluster floor 19, and the HTTP
  contract args unchanged (`0.14` on omnigraph-server, `0.14,0.13` on witan;
  `docker/omnigraph-server.Dockerfile:67,73,79`,
  `docker/witan.Dockerfile:45,49,56`).

### Maintenance passes `--claim`, still unlocks its own lock, and its actor gains `branch_claim`

Verified (binary), on a v5 `file://` root after a 0.18 server served and
stopped cleanly:

- `optimize` without `--claim` fails with "writer fenced on branch 'main': the
  branch is at writer epoch 1 and this process held no epoch there; nothing
  was published". It still leaves its `graph_operation` lock, which then blocks
  every later command until an exact-ID unlock.
- With `--claim`, `optimize` and `cleanup --confirm --claim` succeed. Each
  leaves its lock ("cluster admission retained"), so the window's per-command
  `cluster force-unlock` (`docker/omnigraph_maintenance.py:524-536`) stays.
- `branch list --detailed` reports `writer_epoch: 1, held: false` for `main`
  after the served writes. A restarted server served and accepted writes after
  the claimed runs.
- A clean `TERM` of the 0.18 server left no `lock.json`.

So `omnigraph optimize|cleanup --target <root> --graph <g>` gains `--claim`
(command built at `omnigraph_server_entrypoint.py:958-969`, called from
`omnigraph_maintenance.py:466,476-483`). Cleanup already passes `--confirm
--yes`, which an S3 target needs (`s3-cluster-roots.md:40-41`).

The claim is a policy action. The actor needs `branch_claim` as well as
`maintain` or `reclaim` (`maintenance.md:34-35,225`;
`docs/user/operations/policy.md:22`). Our bundles grant the admin group
`maintain` and `reclaim` (`mcp/servers/witan/policy/memory.policy.yaml:135-143`,
and the same in the code-graph and bridge bundles) but no `branch_claim`, so
under the deployed policies the window's `--claim` would be denied. Each bundle
gains `branch_claim` on `main` for the admin group, with a policy test case.
My policy-free runs didn't exercise this, so the denial is unverified.

The entrypoint's other direct calls:

- Boot converge's apply releases admission on 0.18 (above), so the unlock that
  followed it found nothing to release and was removed.
- Branch drops go through a loopback server, which claims `main` itself.
- Graph removal is a `cluster apply` (next decision).

### Removing and redeclaring a graph gives it a fresh root, so the removal allowlist needs no change

The entrypoint has no separate remove-and-redeclare path. `check_plan` refuses
a plan that deletes a graph unless `OMNIGRAPH_GRAPH_REMOVAL_ALLOWLIST` names it
(`omnigraph_server_entrypoint.py:1210-1253`). An allowed deletion is an ordinary
apply, and redeclaring is a later apply. On a v5 ledger the later apply
creates a new `graphs/<id>.<ULID>.omni` root, and late writes from the removed
creation can reach only its old files (`v0.18.0.md:46`; Verified (binary) for
the naming). A redeclared code graph starts empty and is reindexed, as today.
The census label change in the parallel-root decision applies here too.

0.18 refuses a local root whose path contains `?` or isn't UTF-8
(`v0.18.0.md:45`). Our S3 prefixes are `fmt<N>`
(`omnigraph/storage.py:16,30-69`), and local stores live under
`~/.local/share/witan`. A developer whose home path has a `?` would be
refused. Whether anyone has one is unverified.

### witan-core classifies `snapshot_released` as terminal and `staged_object_expired` as retryable, and keeps loads under 32 MiB

- `snapshot_released`: HTTP 410 for a fork, merge or branch start that needs a
  commit cleanup released (`crates/omnigraph-api-types/src/lib.rs:2849-2851`).
  Verified (binary): `POST /graphs/{id}/branches` with `from_commit` naming
  the first commit after `cleanup --keep 1` answers 410 with disposition
  `effects: none, action: fix`. Today `classify_disposition` maps `fix` to
  `FATAL` (`omnigraph_http.py:452-453`), which ends as a generic
  `RuntimeError` (`omnigraph.py:3885`). Give it its own terminal kind, with a
  message to pick a retained commit or a branch head. Only a fork from an
  explicit old commit, or a merge whose base was released, can meet it. witan-code
  forks views from `main` by name.
- `staged_object_expired`: HTTP 409, disposition `effects: none, action: retry`
  (asserted by a unit test, `crates/omnigraph-server/src/lib.rs:2392-2407`). `classify_disposition`
  reads `retry` as `ADMISSION_CAP` (`omnigraph_http.py:441-445`), so it would
  be retried with admission-cap backoff. That is safe, but the right kind is
  plain `RETRYABLE`, since nothing was written and resending is the remedy
  (`v0.18.0.md:107`).
- Load size. witan's chunked paths are under 32 MiB: `LOAD_MAX_BYTES` 8 MiB
  and `MCP_LOAD_MAX_BYTES` 2 MiB (`witan_core/chunking.py:58,80`). One record
  larger than the cap is still sent alone (`chunking.py:151-153`), and only
  one over 32 MiB would be refused. The unbounded sends are: witan-code's
  `overwrite` loads (`witan_code/graph.py:310-311`,
  `witan_code/remote/store.py:515`), which no in-repo caller uses; the
  server's `store_merge`, bounded by the client's 2 MiB batches
  (`witan/server.py:3705`); and `witan migrate storage`'s rebuild, which the
  local-stores decision chunks.

### The lock handover stays, less the unlock after the boot's own apply

0.18 fences a replaced server's writes to `main` (`v0.18.0.md:15-17,47`) and
releases on clean shutdown (Verified (binary), above). Upstream still says
read replicas and overlapping writers are unsupported and to prefer
stop-then-start (`deployment.md:322-324`), and direct writes still keep
admission (`deployment.md:301`). The maintenance window's exact-ID unlocks and
the Lease therefore stay.

One entrypoint step went: the force-unlock after the boot's own `cluster
apply`. A converged apply has released its own lock since 0.16 (upstream PR
1360), so the step only re-read the ledger. The pre-0.14 CLI path went with it,
and the entrypoint now refuses a CLI older than 0.16, because before 0.16 that
apply keeps its lock and the server would refuse to start behind it. Write fencing retires nothing else. The boot's direct
apply still refuses any held lock, so a crashed server's lock has to be
removed first, and removing it is safe only under the Lease and after the pod
check. That follows from the engine's lock rules, so no CI rollout with
overlapping pods was run for it.

### Features adopted after the cutover, each measured before a speedup is claimed

- `index status` (#1628). The council probe follow-up should fail on
  `incompatible` and `missing`, and not on a full-text index reading `lagging`.
  Upstream calls a `String` key's full-text `lagging` after later loads "its
  steady state, not a fault" (`index-status.md:43-46`). In my run one merged
  row after an optimize left every council index `current`, so the probe task
  should observe what a write-heavy day reports before choosing its states.
- id-index merge loads above 4,096 rows per batch key (#1641,
  `v0.18.0.md:121`), concurrent reads past four readers (#1631), point lookups
  planned once (#1645), and cheaper branch delete and branched writes. These
  are re-measured on the fresh cluster against the pre-cutover baselines.
- Traversal-scoped `bm25()` (#1623, `v0.18.0.md:98`) changes nothing for us.
  Every `search`/`bm25` query is a top-level scan of one type with property
  filters: the 14 in `mcp/servers/witan/queries/read.gq`, the four in
  `witan_code/queries/code_read.gq` and the two in `witan_code/queries/bridge.gq`.
  The measurement task can drop that item.
- `load --check` and `--on-error skip` (#1636) for witan-code ingest, verified
  on `/load/ndjson` first.
- Resumable cleanup on format-20 graphs (#1597, #1618) is the case for
  re-enabling scheduled cleanup in QA and Production. Their
  `cleanup_iso_weekdays: []` turns it off today (`omnigraph/Pulumi.QA.yaml:174`,
  `omnigraph/Pulumi.Production.yaml:139`).
- Served `optimize` as a recorded operation (`maintenance.md:11-13`) could
  keep the server up through optimize-only nights. Cleanup has no served form.
  Not adopted here.
- Explain cost decisions (#1638) is a debugging aid and needs no task.

## Follow-up tasks and the decisions they implement

| Task | Implements |
| --- | --- |
| Pin omnigraph 0.18.0: release tag, digests, format declarations, and the new 410 / staged_object_expired / load-size refusals (tk-pin-omnigraph-0-18-0-release-tag-digests-format--c7a0cb) | the format declarations and cluster floor; the `snapshot_released` / `staged_object_expired` classification; the local-stores changes to `witan migrate storage` and `witan setup` |
| Pass --claim in the omnigraph maintenance window's optimize and cleanup under 0.18's main-writer fencing (tk-pass-claim-in-the-omnigraph-maintenance-window-s-e98d85) | the maintenance `--claim` decision, including the `branch_claim` grant in each policy bundle |
| Adapt the storage-format migration Job to bootstrap a v5 omnigraph cluster root and load each graph through a 0.18 server (tk-adapt-the-storage-format-migration-job-to-bootst-1bf396) | the parallel `fmt20` root, the export-with-0.17.1 route, rewriting every `--store` call and the bootstrap's unlock wrapper, load through a loopback 0.18 server, the index build, the verification list, the CI-copy rehearsal and its timing measurements, and stopping `witan-server` and the witan migrations Job under `writers_frozen` |
| Run the omnigraph 0.18 cluster cutover per environment: CI, then QA, then Production (tk-run-the-omnigraph-0-18-cluster-cutover-per-envir-4e270a) | writer quiesce and journal order, the repoint, post-repoint checks, rollback, and recording each old root's retention end date |
| Fail the witan council probe when omnigraph index status reports a full-text index needing work (tk-fail-the-witan-council-probe-when-omnigraph-inde-d260af) | `index status` adoption: alarm on `incompatible`/`missing`, not steady-state `lagging` |
| Re-measure the witan write ceiling, concurrent reads and branch-view cost on a fresh omnigraph 0.18 cluster (tk-re-measure-the-witan-write-ceiling-concurrent-re-c4a572) | the measured features; drop the traversal-scoped `bm25` item |
| Re-enable scheduled omnigraph cleanup in QA and Production on resumable v20 cleanup (tk-re-enable-scheduled-omnigraph-cleanup-in-qa-and--8c47b7) | resumable cleanup; it depends on the `--claim` task |
| Decide what the omnigraph-server entrypoint's lock handover keeps once 0.18 fences replaced writers (tk-decide-what-the-omnigraph-server-entrypoint-s-lo-07a234) | the lock handover decision |
| Use omnigraph load --check and --on-error skip in witan-code bulk ingest (tk-use-omnigraph-load-check-and-on-error-skip-in-wi-84295c) | `load --check` adoption |
| Upgrade the omnigraph pin from 0.16.0 to 0.17.1 (tk-upgrade-the-omnigraph-pin-from-0-16-0-to-0-17-1-6fd94d) | the export binary: 0.17.1 on each data tier before its cutover |

Work none of these covers:

- ol-infrastructure's steady-state format guard reading the new
  `min-cluster-internal-schema` label (the cluster-floor decision). The label
  side is in the 0.18 pin task. The guard is an ol-infrastructure change that
  has to land before any 0.18 image can reach a stack, so it needs a task
  before sequencing step 1 can finish.
- The version census and its alert rules keying on the graph ID without the
  `.<ULID>` incarnation (`count_store_versions.py:43`). Also a sequencing
  step 1 prerequisite with no task.

## Sequencing

1. Before any 0.18 image exists, in any order:
   - the 0.17.1 pin, rolled to each environment's data tier, QA and
     Production included (see step 3 for why this has to come first);
   - the 0.18 pin task's classification and local-store changes, which are safe on 0.16
     and 0.17 because they key on codes those servers never send;
   - the `branch_claim` grants, inert until a `--claim` is sent;
   - ol-infrastructure's cluster-floor guard and the census fix.
2. The migration-Job task: rework the Job, then dry-run against a copy of CI's root and record
   the timings and the reindex comparison.
3. Per environment, CI, then QA, then Production (the cutover task). The 0.18
   pin (with the `--claim` task's change) merges in CI's window, because
   merging ships the images. Merging it and the Production cutover are
   reserved.

   The omnigraph pipeline auto-deploys only CI. QA and Production deploy by
   hand an image that has passed the stage before
   (`ol_concourse/pipelines/infrastructure/omnigraph/pipeline.py:13-16,141`).
   So once the 0.18 image passes CI, the image a QA or Production deploy
   picks up is 0.18, which is why the 0.17.1 rollout to both comes first.
   Between CI's cutover and their own, QA and Production aren't deployed; a
   deploy would take the 0.18 image, and the cluster-floor guard refuses it at
   preview. A config change needed in that time deploys with the stage's
   image resource pinned to the 0.17.1 digest.
   1. Arm the migration with `migrate_to_prefix: fmt20` and the 0.17.1 image
      as `migrate_from_image`, which stops omnigraph-server and the
      maintenance window. Deploy the witan stack, which reads
      `writers_frozen` and stops witan-server, its CronJobs and its
      migrations Job. Suspend the council probe.
   2. The Job exports each graph's `main` with 0.17.1, bootstraps `fmt20`,
      loads through a loopback 0.18 server, builds indexes and verifies.
   3. In one committed change, set `storage_prefix: fmt20` /
      `internal_schema_version: 20` and clear both `migrate_from_image` and
      `migrate_to_prefix`, with the 0.18 image. Clearing `migrate_from_image`
      is what scales omnigraph-server back to 1 (`data_tier.py:960-971`), and
      the stack refuses `migrate_to_prefix` left behind without it
      (`omnigraph/__main__.py:236-265`). Resume the probe.
   4. The omnigraph-level post-repoint checks, with witan-server still at
      zero so no journal replays yet. The witan pipeline deploys on a fresh
      agent-kit build, not on the omnigraph stack
      (`ol_concourse/pipelines/infrastructure/witan/pipeline.py:122,161`), so
      nothing brings witan-server back early as long as no agent-kit change
      merges to `main` during CI's window.
   5. Deploy the witan stack, which brings witan-server and its CronJobs
      back and lets the journals replay. Then the witan-level checks. Record
      the write-outage length.
4. Local stores follow the pin release: `witan setup`, then the command it
   names.

## Open questions

- Whether 0.17.1 exports a whole graph from a real S3 root. Only the request
  was observed.
- The per-graph stamp of the deployed graphs today (16 or 17). Read it with
  `snapshot` in the dry run.
- Export/load vs reindex wall time for the code graphs. Measured in the
  migration-Job task's dry run.
- Whether the Job's direct `optimize --claim` passes policy as the storage
  owner without a `branch_claim` grant.
- What the deployed ingress answers with no witan-server endpoints, and so
  whether the CLI proxy journals in the window.
- Whether the deployed policies deny `--claim` without `branch_claim` (not run
  with policies).
- Carrying writes from a rolled-back `fmt20` root back to `fmt14` (0.18 export,
  merge load through 0.17.1). Not tried.
- Retention of each old root: reserved for tmacey.
