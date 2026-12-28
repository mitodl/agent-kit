# witan deployment images

Container images for running witan as a shared, multi-user service
(WorkflowProject `wp-witan-multi-user-service-deployment`, ADR-0009 in
ol-infrastructure). Two images make up the deployment:

| Image | Dockerfile | What it runs |
| --- | --- | --- |
| `witan` | [`witan.Dockerfile`](./witan.Dockerfile) | The MCP tier — `witan serve --transport streamable-http`, hosted behind the ToolHive operator. |
| `omnigraph-server` | [`omnigraph-server.Dockerfile`](./omnigraph-server.Dockerfile) | The data tier — the S3-backed omnigraph graph server the MCP tier talks to over the cluster network. |

Both are **built from the repository root** (the build context must reach the
whole uv workspace and `mcp/servers/witan/schema/schema.pg`):

```bash
GIT_TAG=$(git rev-parse --short HEAD)
docker build -f docker/witan.Dockerfile            -t witan:${GIT_TAG} .
docker build -f docker/omnigraph-server.Dockerfile -t omnigraph-server:${GIT_TAG} .
```

## `witan` image

- Installs the `witan` umbrella CLI plus `witan-code` from the top-level uv
  workspace (`uv sync --frozen --all-packages`), so `witan code …` and the
  `code_*` tools are available alongside `memory_*` / `task_*` / `workflow_*`.
- Bakes the pinned `omnigraph` **client** binary on `PATH`. witan's
  `OmnigraphClient` shells out to it for every graph call (local *and* remote)
  and constructs one at import time, so the binary must be present or the
  server will not start. Baking it in also removes the `witan setup` download
  from the container's cold-start path.
- `ENTRYPOINT ["witan"]`; the default `CMD` is the deployed invocation
  (`serve --transport streamable-http --host 0.0.0.0 --port 8000`). The
  `witan` stack's `MCPServer` overrides `args`; env (`WITAN_OIDC_ISSUER`,
  `WITAN_OIDC_AUDIENCE`, `WITAN_ACTOR_TOKENS_FILE`, `WITAN_MEMORY_URI`,
  `WITAN_MEMORY_TOKEN`) is supplied by the stack.
- Installs `git`. witan-code shells out to it to resolve a checkout's repo URI,
  branch, and root (`witan_code/repo.py`), and the CI indexer below clones with
  it.
- Also carries [`witan-ci-index`](./witan-ci-index.sh), the **CI code-graph
  indexer** — see below. Same image, different entrypoint.

### `witan-ci-index` (CI code-graph indexer)

Every repo's shared code graph has exactly one writer entitled to its default
(`main`) view, and this script is it: witan-code refuses that write, and the
stale-file purge that goes with it, from any process that has not declared
`WITAN_CODE_INDEX_ROLE=ci`. Run as a Kubernetes CronJob by ol-infrastructure's
`applications/witan/ci_indexer.py`, overriding this image's entrypoint.

It sweeps `WITAN_CODE_CI_REPOS` (whitespace-separated canonical repo URIs),
shallow-cloning each repo's default branch in turn and running
`witan code index .` against the cluster graph. A repo that fails to clone or
index does not abort the sweep; the script exits non-zero if any did.

It runs **in-cluster** rather than in GitHub Actions because omnigraph-server
is ClusterIP-only and deliberately has no HTTPRoute — outside the cluster a
code graph is reachable only through the MCP tier, at one round trip per store
operation, and a full-repo index makes thousands of them. Shipping it in the
`witan` image rather than its own keeps the process writing a shared graph on
the same build as the one serving it.

Required env: `WITAN_CODE_CI_REPOS`, `WITAN_CODE_SERVER` (the omnigraph-server
base URL), `WITAN_CODE_TOKEN` (the `svc-witan-ci` bearer token). The last two
are required rather than defaulted because witan-code's response to a missing
server is to index into a local `.omni` directory and report success — inside
a pod whose filesystem is then discarded, while the shared graph goes stale.
`WITAN_CODE_CI_ALLOW_LOCAL_STORE=1` waives them for testing the script itself.

#### Cloning repos (GitHub App)

Public repos clone anonymously and need no credential. To authenticate clones,
set all three of `WITAN_CODE_GITHUB_APP_ID`,
`WITAN_CODE_GITHUB_APP_INSTALLATION_ID`, and `WITAN_CODE_GITHUB_APP_KEY_FILE`
(a mounted PEM). A partial set is an error, not a fallback to anonymous — the
latter fails only on private repos, which reads like a GitHub-side permissions
problem rather than a missing mount.

A GitHub App rather than a deploy key or a PAT: a deploy key is scoped to one
repository, so a fleet sweep would need one per repo; a PAT is long-lived and
carries everything its owner can read. An App issues tokens that expire in an
hour and needs only `contents: read` to clone plus `metadata: read` to answer
the visibility check below.

#### Private repos are refused

A shared code graph grants `read` to every actor holding a bearer token, so a
private repo indexed into one is readable by every witan user. The sweep
therefore asks GitHub whether each repo is private **before** cloning it and
refuses the private ones, counting the refusal as a failure so it reaches the
job summary. A visibility question that cannot be answered (a 404, or GitHub
unreachable) refuses too.

`WITAN_CODE_CI_ALLOW_PRIVATE_REPOS=1` waives it. That is the explicit opt-in,
not the fix — the fix is per-repo read scoping, designed in
`mcp/servers/witan/docs/adr/0010-private-code-graph-read-scoping.md` and not
built yet.

Do not read the App's *installation* as a second control here. As installed on
mitodl it is `repository_selection: "all"`, so it already reaches every private
repo in the org and adding one to `managed_repos` is the only step there is.
The refusal above is what makes that step visible.

The token is minted **per repo**, not per sweep: it lasts an hour and a cold
run is allowed three, so a single token would expire partway through the first
real run. It reaches git through a credential helper reading the environment,
never through the clone URL — git echoes remote URLs in its error messages, so
a URL-embedded credential would print itself into the job log on the first
failed clone.

`WITAN_CODE_GITHUB_API_URL` overrides the API host (GitHub Enterprise, or a
stub in tests). See `witan_code/github_app.py`.

## `omnigraph-server` image

- Bakes **both** upstream release binaries (`omnigraph-server` to serve,
  `omnigraph` for the boot-time cluster convergence), checksum-verified against
  the release `.sha256`.
- **Addresses the S3 cluster root inline with the server stopped.** The
  entrypoint, the maintenance window and force-unlock all need that, and the
  stock CLI accepts an inline `s3://` root for cluster and maintenance commands
  from 0.15 on
  ([#1189](https://github.com/ModernRelay/omnigraph/pull/1189)). 0.15 also
  carries [#1188](https://github.com/ModernRelay/omnigraph/pull/1188):
  `cleanup` takes `__manifest` version numbers from the listing, so `--keep N`
  planning no longer grows with history, and the maintenance window's
  `--older-than` cleanup reads the manifests it decides concurrently. Under
  the 0.14 pin the image built a patched CLI carrying backports of both. The
  `omnigraph CLI S3 root` workflow qualifies the image's CLI against a copy of
  a cluster root on S3 (RustFS in CI).
- Bakes `schema.pg` at `/etc/omnigraph/cluster/schema.pg`. The `omnigraph`
  stack mounts its generated `cluster.yaml` alongside it via a ConfigMap
  `subPath` (single-file overlay) so it does not shadow the baked-in schema.
- **Auto-bootstraps the cluster on start**
  ([`omnigraph_server_entrypoint.py`](./omnigraph_server_entrypoint.py)):
  renders policy group membership, runs `omnigraph cluster apply`, then
  `exec`s the server. This is the remote analogue of witan's local
  `_ensure_graph` auto-bootstrap — it is what creates the cluster's declared
  graph(s) under the S3 storage root and applies their schemas, so `Pulumi up`
  alone produces a *queryable* graph with no manual runbook step. (Graph names
  are set in the deployment's `cluster.yaml`, not in this image; the
  convention is to name them after the owning package — `council`, `code` —
  overridable per env.) A direct apply on an empty root creates the ledger,
  and on a converged root it is a no-op.
- **Hands the cluster lock over on every restart.** A server that crashed or
  was killed, an interrupted `cluster apply`, and every `optimize` and
  `cleanup` leave an exclusive lock in the storage root, and the next writer is
  refused until it is force-unlocked. The entrypoint unlocks the previous
  owner's `serve` or `deployment` lock, and only after it holds the unlock
  Lease and the Kubernetes API shows no other live server pod. It refuses to
  start (exit 1) on a `graph_operation` lock, on an interrupted apply, and on a
  `cluster.yaml` that drops a graph (0.13 deletes a dropped graph's storage).
  The module docstring has the sequence;
  [the 0.13 upgrade spec](../docs/internals/design/omnigraph-0-13-upgrade-spec.md)
  (D3, D4) has the reasoning. A server that shut down cleanly leaves no lock,
  so the unlock only runs after a crash or a kill; the boot's direct apply
  still refuses any held lock. A converged apply releases its own lock (since
  0.16, upstream #1360), so the boot unlocks nothing after it.
- **Drops code-graph branch views before a schema change that needs it.**
  omnigraph 0.15 applies a schema change only to a graph whose sole branch is
  `main`, and the code graphs always carry per-writer branch views
  ([BRANCH_INDEXING.md](../mcp/servers/witan-code/docs/BRANCH_INDEXING.md)).
  When the plan is refused for that reason alone, and only on graphs listed in
  `OMNIGRAPH_BRANCH_DROP_ALLOWLIST`, the views are deleted through the HTTP
  API as `OMNIGRAPH_VIEW_DROP_ACTOR`, then the plan is made again and anything
  left refuses. The 0.15 CLI cannot do this on S3: `branch list`, `branch
  delete` and `schema plan` refuse an inline `s3://` root ("inline access
  supports local storage only"), and it sends a token only over HTTPS. The
  pre-deploy gate does the bulk of it through the serving pod, so a drop of
  any size (Production's 1006 views took 25 minutes) happens while the old pod
  still serves. The boot finds only views written since, and deletes them
  through an `omnigraph-server` it runs on loopback against the root after
  taking over the lock, with nothing else serving. A boot that plans no
  schema change keeps every view. Only allow-listed graphs are listed, since
  the view-drop actor holds the stale-view reaper's grants and may read
  nothing else, so a graph with a schema change and branches that is not on
  the list (the council graph) shows up as the refusal that outlasts the
  drop, in the gate while the old pod serves. The branch refusal can also
  hide another one in `cluster plan`, which shows up the same way: `schema
  plan` cannot reach an S3 root to check the migration first. Either way the
  views are already gone, which costs a reindex and nothing else. A boot
  SIGTERMed mid-drop lets the in-flight delete return, stops the loopback
  server (at most 10s, inside the pod's termination grace less 20s) and exits;
  a loopback server killed anyway leaves a `serve` lock, which the next boot
  takes over. A SIGTERM that lands after the last delete, or during the plan
  after the drop, ends the boot before the apply, which the SIGKILL could
  otherwise cut off. A failed delete or a lost Lease ends the boot the same
  way, and the next one carries on from the views left.
- **Refuses a schema change that drops a type or property**, unless
  `OMNIGRAPH_SCHEMA_DROP_ALLOWLIST` names it, because the apply deletes the
  stored values. The schemas are baked into the image, so rolling the image back
  plans the older schema, and omnigraph reports the types and properties only
  the newer one has as an ordinary drop. This covers every graph, code graphs
  included. The gate refuses while the old pod still serves. A plan blocked by
  branch views lists no drops for any graph, so while a pod answers
  `/healthz` the gate passes only when no view blocks the plan. It fails when
  the pod fails a request, or when CI is still writing views after five rounds
  of deletes, and the deploy has to be run again. When the gate can reach no
  pod, the boot is what refuses. Fix forward rather than rolling back past a
  schema addition. A rollback boots the older image's own entrypoint and gate, so an image built before this check still deletes that data: never
  roll back to one once a newer schema has been applied. A change omnigraph
  refuses outright (a changed property type, a removed index) is reported as
  that refusal, without the drops beside it. Take an entry off the list after
  the drop it allowed has been deployed everywhere.
- **Needs omnigraph 0.16 or later.** Before 0.16 a converged apply keeps its
  lock, which the boot does not remove. The scripts read `omnigraph version
  --json` and refuse an older CLI or one with another target protocol. They
  address the root as `--config <dir> --target <root>`, where the root is
  `cluster.yaml`'s `storage`. `cluster status` reports no lock operation, so the lock is
  read from `cluster plan`. The CLI takes the S3 region from `AWS_REGION` or
  `AWS_DEFAULT_REGION` and refuses `AWS_PROFILE` without an explicit endpoint.
  See [the 0.14 upgrade spec](../docs/internals/design/omnigraph-0-14-upgrade-spec.md)
  (D3).
- **Carries the two commands that run beside the server**, for the
  `omnigraph` stack to use as a Job's `command`:
  - [`omnigraph_plan_gate.py`](./omnigraph_plan_gate.py) runs the
    entrypoint's plan check and nothing else. As a pre-deploy Job it fails a
    deploy on a schema or policy change the next boot would refuse, while the
    old pod is still serving. It reads the entrypoint's
    `OMNIGRAPH_SERVER_BEARER_TOKENS_FILE`, `OMNIGRAPH_APPLY_ACTOR`,
    `OMNIGRAPH_GRAPH_REMOVAL_ALLOWLIST`, `OMNIGRAPH_SCHEMA_DROP_ALLOWLIST`,
    `OMNIGRAPH_BRANCH_DROP_ALLOWLIST` and `OMNIGRAPH_VIEW_DROP_ACTOR`, plus
    `OMNIGRAPH_VIEW_DROP_SERVER_URL`, the serving pod's Service URL, and needs
    no Kubernetes access. When a schema change is refused only because
    allow-listed graphs have branch views, it deletes them through that URL and
    plans again. With no pod answering, it leaves them all to the boot.
  - [`omnigraph_maintenance.py`](./omnigraph_maintenance.py) is the nightly
    maintenance window. `optimize` and `cleanup` are refused while the server
    holds its lock, so it scales the server Deployment to 0, takes over the
    `serve` lock, maintains each graph in `cluster.yaml` (every `optimize`
    before any `cleanup`, whose pass starts one graph further along each
    cleanup night), and restores the replica count. It also restores on
    SIGTERM. The module docstring has the cases where it leaves the server
    down on purpose.
- `ENTRYPOINT` is the bootstrap wrapper; the default `CMD`
  (`--cluster /etc/omnigraph/cluster --bind 0.0.0.0:8080`) matches the stack's
  `args`.

The entrypoint reads these from the environment:

| Variable | Required | Purpose |
|---|---|---|
| `OMNIGRAPH_SERVER_BEARER_TOKENS_FILE` | with policy bundles | Actor-token map the group membership is rendered from (also read by the server). |
| `OMNIGRAPH_APPLY_ACTOR` | with policy bundles | Actor passed to `cluster plan`/`apply` as `--as`. With policy installed, omnigraph refuses a schema change that names no actor. |
| `OMNIGRAPH_UNLOCK_LEASE` | in Kubernetes | Name of the pre-created `coordination.k8s.io` Lease every force-unlocker takes. The ServiceAccount needs `get` and `update` on it. |
| `OMNIGRAPH_POD_SELECTOR` | in Kubernetes | Label selector of the server Deployment's pods. The ServiceAccount needs `list` on pods. |
| `POD_NAME` | no | This pod's name. Defaults to `HOSTNAME`. |
| `OMNIGRAPH_PEER_WAIT_SECONDS` | no | How long to wait for another server pod to exit before giving up (default `OMNIGRAPH_TERMINATION_GRACE_SECONDS` plus 15, since that pod gets the same grace). |
| `OMNIGRAPH_TERMINATION_GRACE_SECONDS` | no | The pod's `terminationGracePeriodSeconds` (default 125, the `omnigraph` stack's). Stopping the loopback server after a SIGTERM during the branch-view drop ends 20s inside it. At 30 or below the boot refuses. |
| `OMNIGRAPH_GRAPH_REMOVAL_ALLOWLIST` | no | Comma-separated graph ids that `cluster.yaml` is allowed to drop, which deletes them. |
| `OMNIGRAPH_SCHEMA_DROP_ALLOWLIST` | no | Comma-separated types and properties a schema change may drop, which deletes their stored values: `<graph>:<Type>` or `<graph>:<Type>.<property>`, e.g. `council:Task.external_uri`. The refusal prints the exact entries. Any other drop fails the plan, and so does an entry of another shape or on a graph `cluster.yaml` does not declare. |
| `OMNIGRAPH_BRANCH_DROP_ALLOWLIST` | no | Comma-separated graph ids whose non-main branches are derived views the boot may delete so a schema change can apply: the code graphs and the bridge, never the council graph. An id that does not start with `code-`, or that `cluster.yaml` does not declare, fails the plan. Unset, a schema change on a graph with branches refuses the boot as before. |
| `OMNIGRAPH_VIEW_DROP_ACTOR` | when a drop is needed | The actor in the token map whose token deletes the views: one the code-graph and bridge policies grant `read` and `branch_delete` on unprotected branches (`svc-witan-ci`). |
| `OMNIGRAPH_UNLOCK_WITHOUT_PEERS` | outside Kubernetes | `1` allows force-unlock with no Lease or pod check. Ignored in Kubernetes. |

The maintenance window reads `OMNIGRAPH_UNLOCK_LEASE` and `POD_NAME` as above,
and these. It takes the pod selector from the Deployment itself, and its
ServiceAccount needs `list` on pods too.

| Variable | Required | Purpose |
|---|---|---|
| `OMNIGRAPH_SERVER_DEPLOYMENT` | yes | Name of the server Deployment. The ServiceAccount needs `get` on it and `get` and `update` on its `scale`. |
| `OMNIGRAPH_WINDOW_SECONDS` | yes | How long after the start a new command may still begin. The Job's `activeDeadlineSeconds` has to be longer by one command's timeout and the restore. |
| `OMNIGRAPH_MAINTENANCE_ACTOR` | with policy bundles | Actor passed to `optimize --claim` and `cleanup --claim` as `--as` (`svc-witan-admin`, which the bundles grant `maintain`, `reclaim` and `branch_claim` on `main`). From 0.16 a direct maintenance command on a cluster graph is judged by the graph's applied policy, which denies one that names no actor (upstream #1423). With bundles in the config directory and this unset, the run fails before the server is stopped. |
| `OMNIGRAPH_CLEANUP_OLDER_THAN` | one of these two | Retention passed to `cleanup --older-than`, e.g. `30d`. |
| `OMNIGRAPH_CLEANUP_KEEP` | one of these two | Commits per live branch passed to `cleanup --keep`, e.g. `1`. Since 0.15 (upstream #1188) it reads no manifest for an older commit it drops; `--older-than` reads one per older commit. Setting both fails the run before the server is stopped, because with both, cleanup reads the commit time of every version below the newest `N`. After a `--keep 1` run, a wider policy that still retains an older commit finds the table versions it pins deleted and refuses the table's sweep, which stops data-file reclamation for the whole graph on that run: until those commits age out of an `--older-than` window, or until `N` newer commits exist for a larger `--keep` (upstream #644, `docs/dev/versioning.md`). |
| `OMNIGRAPH_CLEANUP_ISO_WEEKDAY` | no | Comma-separated UTC days `cleanup` also runs on (1 is Monday, 7 is Sunday), e.g. `7` for Sundays or `1,2,3,4,5,6,7` for every night. Unset or empty, it never runs. A day outside 1-7 or listed twice fails the run before the server is stopped. |
| `OMNIGRAPH_COMMAND_TIMEOUT_SECONDS` | no | Longest one `optimize` or `cleanup` may run before it is stopped (default 600). |
| `OMNIGRAPH_SERVER_STOP_SECONDS` | no | How long to wait for the server pods to exit after the scale-down (default 180: the server's default 125s grace plus 55s for the kubelet and the Deployment controller). |
| `OMNIGRAPH_TERMINATION_GRACE_SECONDS` | no | This pod's own `terminationGracePeriodSeconds` (default 120, the `omnigraph` stack's). The close after SIGTERM ends 40s inside it. At 50 or below the run fails before the server is stopped. |

Its pod needs `terminationGracePeriodSeconds: 120`. After SIGTERM it stops the
running command (up to 10s), removes that command's lock and scales the server
back up, all inside `OMNIGRAPH_TERMINATION_GRACE_SECONDS` less 40s, so that has
to be the pod's real grace. A step that does not fit is skipped and leaves the
server down for the runbook. It exits 0
only when every graph was maintained and the server is back (or left down for
a migration).

The Deployment carries the annotation `ol.mit.edu/migration-armed` while a
storage-format migration is armed. The window skips its run when it sees it,
and does not scale the server back up if it appears during the window.

Outside Kubernetes (no `KUBERNETES_SERVICE_HOST`) the Lease and the pod check
are skipped, and the entrypoint refuses to force-unlock unless
`OMNIGRAPH_UNLOCK_WITHOUT_PEERS=1` is set. `cluster apply` always leaves a lock,
so a local `docker run` needs it even on an empty root. Set it only when this
container is the only writer of the cluster root.

## Base image / glibc

Both images use **Debian trixie** bases (`debian:trixie-slim`,
`python:3.14-slim-trixie`). The upstream omnigraph release binaries require
glibc ≥ 2.39; the older bookworm bases (`debian:12-slim`, `python:*-slim`,
glibc 2.36) cannot run them.

## Version pin

The omnigraph version is pinned in three places, and they are one decision
spelled three times:

| Where | What it governs |
|---|---|
| `packages/witan-core/witan_core/omnigraph_install.py :: _OMNIGRAPH_VERSION` | what `witan setup` puts on a developer's PATH |
| `docker/witan.Dockerfile :: ARG OMNIGRAPH_VERSION` | the CLI baked into the MCP tier image |
| `docker/omnigraph-server.Dockerfile :: ARG OMNIGRAPH_VERSION` | the deployed data tier |

They **must** agree. omnigraph uses strict single-version storage: a binary
refuses a graph written by a different on-disk format, in either direction, so
a client and a server on different releases cannot share a store at all.

Renovate's custom manager (`renovate.json`) bumps all three together, and
`just check-omnigraph-pins` fails CI if they drift. Both exist because the
manager silently covered only the installer for a full release cycle while
this file claimed otherwise, and nothing caught it.

## Publish pipeline (ol-infrastructure)

Both images are built and deployed by Concourse pipelines in ol-infrastructure:
`src/ol_concourse/pipelines/infrastructure/omnigraph/pipeline.py` and
`.../witan/pipeline.py` (pipeline sets `ol-infrastructure-pulumi-omnigraph` and
`ol-infrastructure-pulumi-witan`). Each builds its Dockerfile here, pushes to
ECR, then runs the matching Pulumi stack gated on that build.

The **ECR repository is created by the build job**, idempotently on every push
— not by Pulumi. There is one repo per image (`witan`, `omnigraph-server`, no
`-<env>` suffix), shared across CI/QA/Production in the same AWS account, since
a single repo cannot be owned by three independent per-env stacks. The Pulumi
stacks only *consume* it, pinning the Deployment image by digest from
`{WITAN,OMNIGRAPH}_DOCKER_SHA` (or `_DOCKER_TAG`), supplied by the build job
via the pulumi-provisioner's `env_vars_from_files`. Pinning by digest is what
makes a new push actually change the pod spec and trigger a rollout. There is
no `:latest` fallback: with neither variable set the stack raises
`Either <APP>_DOCKER_TAG or <APP>_DOCKER_SHA must be set` rather than deploying
something unpinned.

Because the build context is this repo, each pipeline's `agent-kit` git
resource already filters `paths:` to `docker/`, `pyproject.toml`, `uv.lock`,
`packages/`, `mcp/servers/witan/`, and `mcp/servers/witan-code/`, so a change
to either image triggers a rebuild.
