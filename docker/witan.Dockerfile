# syntax=docker/dockerfile:1@sha256:572cebbc2b15e6f84c077742952674889cb63cd5e9b80abdffcbe587b6f19183
#
# witan — the MCP tier (ADR-0009). Packages the `witan` umbrella CLI (which
# mounts `witan code` from witan-code) and runs it as a streamable-HTTP MCP
# server. The `witan` Pulumi stack hosts this behind the ToolHive
# operator and points it at the omnigraph-server data tier over the cluster
# network (WITAN_MEMORY_URI).
#
# The image bakes the pinned `omnigraph` CLI binary on PATH: witan's
# OmnigraphClient shells out to it for EVERY graph call (local and remote alike
# — witan_core/omnigraph.py), and constructs one at import time, so the binary
# must be present or the server fails to start. Baking it in also removes the
# runtime `witan setup` download from the cold-start path.
#
# Built from the repo root so the whole uv workspace (root pyproject.toml +
# uv.lock + the five member packages) is in the build context:
#   docker build -f docker/witan.Dockerfile -t witan:$(git rev-parse --short HEAD) .

ARG PYTHON_VERSION=3.14
# The tag of the node image the UI stage builds in. The exact version is pinned
# in mcp/servers/witan/ui/.node-version, which the GitHub workflows read; this
# is the major line that pin lives on (26 = Lithium, the current LTS). Renovate
# bumps .node-version but not this arg, so a major bump moves it by hand.
ARG NODE_VERSION=26
# Keep in lockstep with witan_core's installer pin
# (packages/witan-core/witan_core/omnigraph_install.py :: _OMNIGRAPH_VERSION)
# and docker/omnigraph-server.Dockerfile's — see that file for why a split
# version is an outage. Renovate covers all three; `just check-omnigraph-pins`
# is the CI backstop.
ARG OMNIGRAPH_VERSION=0.18.0
# Upstream tag to fetch from. A real release is `v${OMNIGRAPH_VERSION}`; `edge`
# is the rolling build of upstream main, republished on every push there.
# Kept separate because on a moving tag the two differ — see
# witan_core/omnigraph_install.py :: _OMNIGRAPH_RELEASE_TAG, which also records
# why this is a release tag again and what Lance 11 asks of an existing graph.
ARG OMNIGRAPH_RELEASE_TAG=v0.18.0
ARG OMNIGRAPH_SHA256_X86_64=5a74293aed06c90f43783eb70f9a3a553e1851e72f3d267cb9c2cb3e49ff1997
ARG OMNIGRAPH_SHA256_ARM64=ab5729fa1c02c1fb407d94179d288c2a0bb369a190250b739dacddc5a5db1615
# The storage format the pinned binary reads, stamped onto the image as
# `edu.mit.ol.omnigraph.internal-schema` for ol-infrastructure's preview check.
# See docker/omnigraph-server.Dockerfile for why the image has to carry it and
# what `just check-omnigraph-pins` covers; mirrored from
# packages/witan-core/witan_core/omnigraph_install.py ::
# _OMNIGRAPH_INTERNAL_SCHEMA.
ARG OMNIGRAPH_INTERNAL_SCHEMA=20
# The oldest format the binary opens in place, stamped as
# `edu.mit.ol.omnigraph.min-internal-schema`. See
# docker/omnigraph-server.Dockerfile.
ARG OMNIGRAPH_MIN_INTERNAL_SCHEMA=14
# The oldest format the binary serves as a cluster, stamped as
# `edu.mit.ol.omnigraph.min-cluster-internal-schema`. See
# docker/omnigraph-server.Dockerfile.
ARG OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA=19
# Every HTTP contract witan-core speaks, comma-separated
# (witan_core.omnigraph_http :: SUPPORTED_HTTP_API_CONTRACTS), stamped as
# `edu.mit.ol.omnigraph.http-api-contracts`. ol-infrastructure's witan stack
# reads it off this image while deploying it and exports the list, and the
# omnigraph stack refuses a server image whose contract isn't in it.
# `just check-omnigraph-pins` holds it to witan-core.
ARG WITAN_HTTP_API_CONTRACTS=0.14,0.13
# witan-council's version, for the image's org.opencontainers.image.version
# label. `just bump witan-council` rewrites it (a [[tool.bumpversion.files]]
# entry in mcp/servers/witan/pyproject.toml) and `just check-versions` fails
# when it disagrees, so don't edit it by hand.
ARG WITAN_VERSION=0.57.0

# ── Fetch the pinned omnigraph CLI binary (checksum-verified) ─────────────────
FROM debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0 AS omnigraph-fetch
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
    found="$(find /stage -type f -name omnigraph | head -n1)"; \
    [ -n "$found" ] || { echo "omnigraph binary not found in ${base}.tar.gz" >&2; exit 1; }; \
    install -m 0755 "$found" /out/omnigraph; \
    /out/omnigraph --version

# ── Build the witan UI bundle ─────────────────────────────────────────────────
# The bundle is a gitignored build output, so the source tree copied in below
# never carries it. Building it here rather than expecting one on the host
# keeps the image reproducible from a clean checkout.
#
# This stage tracks the MAJOR LINE (the NODE_VERSION arg at the top of the
# file); mcp/servers/witan/ui/.node-version pins the exact version and is what
# the GitHub workflows read. They are two pins, not one, and nothing asserts
# they agree, so bumping .node-version across a major means bumping the arg
# too. Within a line they can differ by a patch release, which has not
# mattered for a bundler.
FROM node:${NODE_VERSION}-trixie-slim AS ui-builder
WORKDIR /ui
# package*.json first, so a source-only change reuses the install layer.
COPY mcp/servers/witan/ui/package.json mcp/servers/witan/ui/package-lock.json ./
RUN npm ci
COPY mcp/servers/witan/ui/ ./
# vite.config.ts writes to ../witan/ui_dist; give it that directory to land in.
RUN mkdir -p /witan && npm run build

# ── Build the relocatable venv from the uv workspace ──────────────────────────
FROM python:${PYTHON_VERSION}-slim-trixie AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af /uv /uvx /usr/local/bin/

# build-essential is insurance for any dependency that ships only an sdist; the
# runtime stage discards it. UV_PYTHON_DOWNLOADS=never keeps uv on the image's
# own interpreter; UV_LINK_MODE=copy avoids hardlink warnings across layers.
RUN apt-get update \
    && apt-get install -y --no-install-recommends build-essential \
    && rm -rf /var/lib/apt/lists/*
ENV UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never

WORKDIR /src
# The whole workspace: root lock + every member's source. Editable workspace
# installs reference these paths at runtime, so the same tree is copied into the
# runtime stage below.
COPY pyproject.toml uv.lock ./
COPY packages/ packages/
COPY mcp/servers/witan/ mcp/servers/witan/
COPY mcp/servers/witan-code/ mcp/servers/witan-code/
# After the source copy rather than before it. TWO things keep a developer's
# stale local bundle out of the image, and either one alone is enough: this
# ordering, and .dockerignore excluding the host's ui_dist so the source copy
# carries no bundle to overlay in the first place. Verified by inverting the
# order with the ignore in place, which still produces a correct image.
# Removing BOTH is what lets a stale host build ride in.
COPY --from=ui-builder /witan/ui_dist/ mcp/servers/witan/witan/ui_dist/

RUN uv venv --relocatable /opt/venv
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --all-packages

# ── Runtime ───────────────────────────────────────────────────────────────────
FROM python:${PYTHON_VERSION}-slim-trixie AS runtime
ARG WITAN_VERSION
ARG OMNIGRAPH_INTERNAL_SCHEMA
ARG OMNIGRAPH_MIN_INTERNAL_SCHEMA
ARG OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA
ARG WITAN_HTTP_API_CONTRACTS
LABEL org.opencontainers.image.title="witan" \
      org.opencontainers.image.description="witan MCP server — agent memory, task, and code graph" \
      org.opencontainers.image.source="https://github.com/mitodl/agent-kit" \
      org.opencontainers.image.version="${WITAN_VERSION}" \
      edu.mit.ol.omnigraph.internal-schema="${OMNIGRAPH_INTERNAL_SCHEMA}" \
      edu.mit.ol.omnigraph.min-internal-schema="${OMNIGRAPH_MIN_INTERNAL_SCHEMA}" \
      edu.mit.ol.omnigraph.min-cluster-internal-schema="${OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA}" \
      edu.mit.ol.omnigraph.http-api-contracts="${WITAN_HTTP_API_CONTRACTS}"

RUN useradd --uid 1000 --user-group --create-home witan

# git is not optional here even for the MCP tier: witan-code shells out to it
# to resolve a checkout's repo URI, current branch, and root (witan_code/repo.py
# — git is the only correct parser of its own config, worktrees included). The
# CI indexer entrypoint below also clones with it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=omnigraph-fetch /out/omnigraph /usr/local/bin/omnigraph
# The CI code-graph indexer (ol-infrastructure `applications/witan/ci_indexer.py`
# runs it as a CronJob). Shipped in this image rather than its own so the
# process writing a shared code graph is the same build as the one serving it.
COPY --chmod=0755 docker/witan-ci-index.sh /usr/local/bin/witan-ci-index
COPY --from=builder /opt/venv /opt/venv
COPY --from=builder /src /src

# FASTMCP_ENABLE_SUBSCRIPTIONS_LISTEN=false: fastmcp 4.2.5 serves the
# 2026-07-28 `subscriptions/listen` stream by default, and nothing closes an
# open one on SIGTERM (uvicorn waits on connections before lifespan shutdown
# runs). One listening client then holds every terminating pod for the whole
# 120s grace window that exists for in-flight writes (DEFAULT_SHUTDOWN_GRACE_SECONDS
# in witan/cli/__init__.py). witan publishes no change notifications, so the
# stream carries nothing; off, `subscriptions/listen` answers METHOD_NOT_FOUND
# and `listChanged` is not advertised, as before 4.2.5. Read at server creation.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH \
    FASTMCP_ENABLE_SUBSCRIPTIONS_LISTEN=false
WORKDIR /src
USER witan

# omnigraph must resolve on PATH (OmnigraphClient constructs at import), and
# `witan code` must be mounted — the CI indexer entrypoint is nothing but that
# subcommand in a loop, and an image without witan-code installed would fail
# only once the CronJob first fired.
RUN witan --help >/dev/null && witan code --help >/dev/null && omnigraph --version && git --version

EXPOSE 8000
ENTRYPOINT ["witan"]
# Overridden by the `witan` stack's MCPServer `args`; this default documents the
# deployed invocation and keeps the image runnable standalone. The transport
# serves both protocol eras: a 2026-07-28 client is answered statelessly (no
# handshake, no Mcp-Session-Id, so replicas need no session affinity), an older
# one still gets the handshake. See mcp/servers/witan/docs/adr/0009.
CMD ["serve", "--transport", "streamable-http", "--host", "0.0.0.0", "--port", "8000"]
