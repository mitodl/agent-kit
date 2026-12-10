# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
#
# omnigraph-server — witan's data tier (ADR-0009 decision point 2 / option 3).
#
# A minimal container around the upstream omnigraph release
# (https://github.com/ModernRelay/omnigraph, an external Rust project not
# vendored in this repo). It bakes BOTH release binaries: `omnigraph-server`
# (the HTTP server the witan MCP tier talks to over the cluster network) and
# `omnigraph` (the CLI, used by the entrypoint to converge the cluster catalog
# on boot). All three cluster schemas are baked under ${OMNIGRAPH_CLUSTER_DIR}/:
# schema.pg (the `council` memory/work graph), code-schema.pg (per-repo
# `code-<repo>` graphs), and bridge-schema.pg (the shared `code-bridge` graph).
# The `omnigraph` Pulumi stack mounts a generated cluster.yaml alongside them
# via a ConfigMap `subPath` (single-file overlay) precisely so it does not
# shadow these baked-in schemas.
#
# Build (from the repo root, so schema.pg is in the build context):
#   docker build -f docker/omnigraph-server.Dockerfile \
#     -t omnigraph-server:$(git rev-parse --short HEAD) .
#
# The pinned OMNIGRAPH_VERSION MUST match witan_core's installer pin
# (packages/witan-core/witan_core/omnigraph_install.py :: _OMNIGRAPH_VERSION)
# and docker/witan.Dockerfile's. omnigraph uses strict single-version storage:
# a binary refuses a graph written by a different on-disk format, in either
# direction, so a client and a server on different releases cannot talk to the
# same store at all.
#
# Renovate's custom manager covers all three files (renovate.json), and
# `just check-omnigraph-pins` fails CI if they ever drift — the second belt
# exists because this file went a full release cycle claiming the manager
# covered it when it did not, and a partial bump is silent until deploy.
#
# The entrypoint, the maintenance window and force-unlock all address the S3
# cluster root inline with the server stopped. The stock CLI accepts that from
# 0.15 on (upstream #1189, docs/user/operations/s3-cluster-roots.md); 0.14
# needed a patched build, which this file carried until the 0.15 pin.

ARG OMNIGRAPH_VERSION=0.18.0
# Upstream tag to fetch from. A real release is `v${OMNIGRAPH_VERSION}`; `edge`
# is the rolling build of upstream main, republished on every push there.
# Kept separate because on a moving tag the two differ — see
# witan_core/omnigraph_install.py :: _OMNIGRAPH_RELEASE_TAG, which also records
# why this is a release tag again and what Lance 11 asks of an existing graph.
ARG OMNIGRAPH_RELEASE_TAG=v0.18.0
ARG OMNIGRAPH_SHA256_X86_64=5a74293aed06c90f43783eb70f9a3a553e1851e72f3d267cb9c2cb3e49ff1997
ARG OMNIGRAPH_SHA256_ARM64=ab5729fa1c02c1fb407d94179d288c2a0bb369a190250b739dacddc5a5db1615
# The on-disk storage format the pinned binary reads, mirrored from witan_core's
# declaration (packages/witan-core/witan_core/omnigraph_install.py ::
# _OMNIGRAPH_INTERNAL_SCHEMA) and stamped onto the image below as
# `edu.mit.ol.omnigraph.internal-schema`.
#
# WHY THE IMAGE HAS TO CARRY IT: ol-infrastructure deploys this image by digest
# and has no access to this repo, so the format it reads is opaque to the
# Pulumi program — its own preview check says it "does NOT verify either value
# against the image actually being deployed". Merging a format-bumping image
# into a cluster still serving the old root therefore surfaced as a
# cluster-apply Job dying mid-deploy (CI 2026-09-16, builds 187/188/189) rather
# than as a refused preview. Reading this label back out of ECR is what lets
# that preview compare the deploying image against the stack's committed
# `omnigraph:internal_schema_version`.
#
# The label name is a cross-repo contract: renaming it on either side turns the
# check off silently. `just check-omnigraph-pins` covers this value, the
# runtime stage's re-declaration of it, and the LABEL line that emits it — an
# ARG not re-declared in the stage expands to empty, which builds a clean image
# advertising no format at all.
ARG OMNIGRAPH_INTERNAL_SCHEMA=20
# The oldest format the binary opens in place (0.18 serves 14 to 20, 0.17
# served 14 to 18, 0.16 14 to 17, 0.14 and 0.15 14 to 16), mirrored from
# _OMNIGRAPH_MIN_INTERNAL_SCHEMA and stamped as
# `edu.mit.ol.omnigraph.min-internal-schema`. ol-infrastructure's preview
# accepts this image against any served root from this number up to the one
# above, so an in-place upgrade isn't refused as if it needed a rebuild.
ARG OMNIGRAPH_MIN_INTERNAL_SCHEMA=14
# The oldest format this binary serves as a CLUSTER, mirrored from
# _OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA and stamped as
# `edu.mit.ol.omnigraph.min-cluster-internal-schema`. From 0.18 a cluster needs
# a v5 ledger and a `main` at format 19 or later, which `version --json` does
# not report, so without this label ol-infrastructure's preview would accept a
# 0.18 image against a format-14 v2-ledger root (14 <= 14 <= 20) and the pod
# would crashloop. ol-infrastructure requires the stack's
# `internal_schema_version` to be at least this number.
ARG OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA=19
# The HTTP contract the server speaks (witan_core.omnigraph_http ::
# HTTP_API_CONTRACT), stamped as `edu.mit.ol.omnigraph.http-api-contract`.
# ol-infrastructure's preview refuses this image while the deployed witan image
# can't speak it, so a contract bump can't land before the client that
# negotiates it. `just check-omnigraph-pins` holds it to witan-core.
ARG OMNIGRAPH_HTTP_API_CONTRACT=0.14

# ── Fetch + checksum-verify the release, extract both binaries ────────────────
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS fetch
ARG OMNIGRAPH_VERSION
ARG OMNIGRAPH_RELEASE_TAG
ARG OMNIGRAPH_SHA256_X86_64
ARG OMNIGRAPH_SHA256_ARM64
ARG TARGETARCH=amd64
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
# The tarball is checked against the digest pinned IN THIS REPO, not against the
# .sha256 published beside it. On a moving tag (`edge`) that published file only
# attests to whichever build was current at download time, so it cannot tie this
# image to the build the repo was tested against — and the installer and the two
# image builds could each resolve the same tag to a different commit while every
# version/tag check still passed. Keep these in step with
# witan_core/omnigraph_install.py :: _OMNIGRAPH_ASSET_SHA256;
# `just check-omnigraph-pins` enforces it.
RUN set -eux; \
    case "${TARGETARCH}" in \
        amd64) arch=x86_64 ;; \
        arm64) arch=arm64 ;; \
        *) echo "unsupported TARGETARCH=${TARGETARCH}" >&2; exit 1 ;; \
    esac; \
    base="omnigraph-linux-${arch}"; \
    url="https://github.com/ModernRelay/omnigraph/releases/download/${OMNIGRAPH_RELEASE_TAG}"; \
    cd /tmp; \
    case "${arch}" in \
        x86_64) want="${OMNIGRAPH_SHA256_X86_64}" ;; \
        arm64)  want="${OMNIGRAPH_SHA256_ARM64}" ;; \
    esac; \
    [ -n "${want}" ] || { echo "no pinned sha256 for ${base}" >&2; exit 1; }; \
    curl -fsSL -o "${base}.tar.gz" "${url}/${base}.tar.gz"; \
    echo "${want}  ${base}.tar.gz" > "${base}.sha256"; \
    sha256sum -c "${base}.sha256"; \
    mkdir -p /out /stage; \
    tar -xzf "${base}.tar.gz" -C /stage; \
    for b in omnigraph omnigraph-server; do \
        found="$(find /stage -type f -name "$b" | head -n1)"; \
        [ -n "$found" ] || { echo "binary $b not found in ${base}.tar.gz" >&2; exit 1; }; \
        install -m 0755 "$found" "/out/$b"; \
    done; \
    /out/omnigraph --version

# ── Runtime ───────────────────────────────────────────────────────────────────
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS runtime
ARG OMNIGRAPH_VERSION
ARG OMNIGRAPH_RELEASE_TAG
ARG OMNIGRAPH_INTERNAL_SCHEMA
ARG OMNIGRAPH_MIN_INTERNAL_SCHEMA
ARG OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA
ARG OMNIGRAPH_HTTP_API_CONTRACT
LABEL org.opencontainers.image.title="omnigraph-server" \
      org.opencontainers.image.description="witan data tier — S3-backed omnigraph graph server" \
      org.opencontainers.image.source="https://github.com/mitodl/agent-kit" \
      org.opencontainers.image.version="${OMNIGRAPH_VERSION}" \
      edu.mit.ol.omnigraph.internal-schema="${OMNIGRAPH_INTERNAL_SCHEMA}" \
      edu.mit.ol.omnigraph.min-internal-schema="${OMNIGRAPH_MIN_INTERNAL_SCHEMA}" \
      edu.mit.ol.omnigraph.min-cluster-internal-schema="${OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA}" \
      edu.mit.ol.omnigraph.http-api-contract="${OMNIGRAPH_HTTP_API_CONTRACT}"

# ca-certificates: the omnigraph binaries talk to S3 over TLS.
# python3: the entrypoint (omnigraph_server_entrypoint.py) is Python and uses
# the standard library's urllib.request (for the Kubernetes API) and secrets,
# neither of which imports under python3-minimal.
# python3-yaml: the entrypoint renders the Cedar bundles' group membership from
# the mounted actor-token map before converging (see policy/render_groups.py).
# Deliberately a real YAML parser rather than a sed/awk rewrite of a file that
# decides who can write the graph — a silent mis-render here denies every user
# at once.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates python3 python3-yaml \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --uid 1000 --user-group --create-home omnigraph

COPY --from=fetch /out/omnigraph /usr/local/bin/omnigraph
COPY --from=fetch /out/omnigraph-server /usr/local/bin/omnigraph-server
COPY docker/omnigraph_server_entrypoint.py /usr/local/bin/omnigraph-server-entrypoint.py
# The maintenance window and the pre-deploy plan gate, which the `omnigraph`
# stack's CronJob and Job run as `command`. Both import the entrypoint for its
# Lease, pod check and CLI wrappers, hence the importable name beside them.
COPY docker/omnigraph_maintenance.py docker/omnigraph_plan_gate.py /usr/local/bin/
COPY mcp/servers/witan/policy/render_groups.py /usr/local/bin/render-policy-groups.py

# The cluster config dir holds the baked-in schema.pg, the ConfigMap-mounted
# cluster.yaml (added at deploy time), and the policy bundles the entrypoint
# re-renders in place on every boot — so it must be owned by the non-root
# runtime user. Keep this path in lockstep with CLUSTER_CONFIG_DIR in
# ol-infrastructure src/ol_infrastructure/applications/omnigraph/data_tier.py.
ENV OMNIGRAPH_CLUSTER_DIR=/etc/omnigraph/cluster
RUN mkdir -p "${OMNIGRAPH_CLUSTER_DIR}" \
    && chmod +x /usr/local/bin/omnigraph-server-entrypoint.py \
    && ln -s omnigraph-server-entrypoint.py /usr/local/bin/omnigraph_server_entrypoint.py \
    && chmod +x /usr/local/bin/omnigraph_maintenance.py /usr/local/bin/omnigraph_plan_gate.py \
    && chmod +x /usr/local/bin/render-policy-groups.py
# All three cluster schemas are baked in: schema.pg (witan memory/work graph →
# the `council` graph), code-schema.pg (per-repo `code-<repo>` graphs), and
# bridge-schema.pg (the shared `code-bridge` graph). The deploy-time cluster.yaml
# ConfigMap references each by these paths; all three are self-contained (soft
# refs only, no hard cross-store edges).
COPY mcp/servers/witan/schema/schema.pg /etc/omnigraph/cluster/schema.pg
COPY mcp/servers/witan-code/witan_code/schema/code-schema.pg /etc/omnigraph/cluster/code-schema.pg
COPY mcp/servers/witan-code/witan_code/schema/bridge-schema.pg /etc/omnigraph/cluster/bridge-schema.pg
# The four Cedar bundles, baked alongside the schemas for the same reason: the
# `omnigraph` Pulumi stack has no access to this tree at apply time, and these
# are agent-kit's tested deliverable (policy/tests/*.tests.yaml). The deploy-time
# cluster.yaml references them by these paths via its `policies:` block. Their
# committed `groups:` are fixtures — the entrypoint rewrites membership from the
# mounted actor-token map before `cluster apply`, so what ships in the image is
# never what is enforced.
COPY mcp/servers/witan/policy/memory.policy.yaml /etc/omnigraph/cluster/memory.policy.yaml
COPY mcp/servers/witan/policy/code-graph.policy.yaml /etc/omnigraph/cluster/code-graph.policy.yaml
COPY mcp/servers/witan/policy/bridge.policy.yaml /etc/omnigraph/cluster/bridge.policy.yaml
COPY mcp/servers/witan/policy/server.policy.yaml /etc/omnigraph/cluster/server.policy.yaml
RUN chown -R omnigraph:omnigraph /etc/omnigraph

USER omnigraph
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/omnigraph-server-entrypoint.py"]
# Overridden by the `omnigraph` stack's Deployment `args`
# (--cluster /etc/omnigraph/cluster --bind 0.0.0.0:8080); this default keeps the
# image runnable standalone and documents the expected invocation.
CMD ["--cluster", "/etc/omnigraph/cluster", "--bind", "0.0.0.0:8080"]
