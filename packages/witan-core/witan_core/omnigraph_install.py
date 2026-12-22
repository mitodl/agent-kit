"""The omnigraph binary installer, shared by both witan servers.

Neither server bundles the omnigraph binary at build time; ``witan setup`` /
``witan-code setup`` fetch the pinned release into ``~/.local/bin/`` at
install/runtime instead, so every install converges on the same version.

``_OMNIGRAPH_VERSION`` was previously duplicated verbatim in
``witan/setup.py`` and ``witan-code/setup.py`` and kept in lockstep by a
Renovate custom manager spanning both files. Now that it lives here once, the
custom manager targets this single file and the lockstep hack is gone.

``rich`` is imported lazily inside ``_download_omnigraph`` so merely importing
this module stays dependency-free; only actually running an install needs it
(both servers already depend on ``rich``).

THE OUTGOING BINARY IS KEPT, not overwritten into oblivion. omnigraph uses
strict single-version storage: a release that bumps the on-disk format makes
every store written by the old binary unopenable, and the only sanctioned
recovery (``witan migrate storage`` → :func:`witan.server.migrate_storage_format`)
has to *export with the old binary* first. An installer that replaced the
binary in place therefore deleted the one tool needed to rescue the data it had
just orphaned, and told the user to go find it again on GitHub. So an upgrade
sets the previous version aside as ``omnigraph-<version>`` beside ``dest``, and
:func:`preserved_binary` is how the migration path finds it.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

#: 0.10.0, from the real ``v0.10.0`` release — no longer the `edge` re-test.
#: 0.10.0 was reverted on 2026-08-14 for halving the write ceiling
#: (agent-kit#233); three witan-side confounds were fixed and the measurement
#: repeated on `edge` (tk-omnigraph-0-10-0-edge-halved-the-write-ceiling-r-7ba7c2).
#: Upstream cut ``v0.10.0`` on 2026-08-31T21:29Z, which ended the re-test by
#: giving the build under test an immutable tag: the paragraph that used to
#: stand here said the pin should go back to 0.9.0/v0.9.0 if the experiment had
#: concluded, and pinning the released 0.10.0 is that same instruction answered
#: forwards rather than backwards. The write-ceiling task holds the measurement.
#:
#: 0.11.0 (2026-09-15) moves the storage format to 9, which rebuilds every graph.
#: See ``_OMNIGRAPH_INTERNAL_SCHEMA`` and
#: docs/internals/design/omnigraph-0-11-upgrade-spec.md.
#:
#: 0.13.0 (2026-10-07) moves it again, to 14, and 0.12 was never pinned. See
#: docs/internals/design/omnigraph-0-13-upgrade-spec.md.
#:
#: 0.14.0 (2026-10-22) writes 16. See
#: docs/internals/design/omnigraph-0-14-upgrade-spec.md.
#:
#: 0.15.0 (2026-11-09) still writes 16 and serves 14 to 16.
#:
#: 0.16.0 (2026-11-20) writes 17 and serves 14 to 17. It opens a format-16
#: graph in place and never stamps it 17, so nothing is rebuilt.
#:
#: 0.17.1 (2026-11-26) writes 18 and serves 14 to 18. Like 0.16 it opens an
#: older graph in place and never stamps it 18. 0.17.0 was never pinned.
#:
#: 0.18.0 (2026-12-04) writes 20 and serves 14 to 20, but a cluster needs a v5
#: ledger and a format-19 ``main``, so every deployed graph is exported and
#: reloaded. See ``_OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA`` and
#: docs/internals/design/omnigraph-0-18-upgrade-spec.md.
#:
#: 0.18.1 (2026-12-10) keeps the formats and the cluster floor of 0.18.0.
_OMNIGRAPH_VERSION = "0.18.1"

#: WHICH UPSTREAM TAG THE BINARY IS FETCHED FROM. Normally ``v`` + the version
#: above; ``edge`` selects the rolling build of upstream ``main``, which
#: ``release-edge.yml`` force-updates and re-publishes on every push there.
#:
#: Kept as its own constant even now that it is just ``v`` + the version: the
#: two genuinely diverge on a moving tag, and collapsing them would break
#: either the URL or the "already installed, skipping" check, which compares
#: against what ``omnigraph --version`` actually prints.
#:
#: ★ OFF THE MOVING TAG AS OF 2026-08-31, AND THAT IS THE POINT OF THIS LINE.
#: ``edge`` is force-updated on every push to upstream main, so a pinned digest
#: describes a build that stops being downloadable the moment upstream merges:
#: it moved twice in the seven hours after the 2026-08-31 refresh (#305), and
#: each move turned `witan-code (code graph)` red on every open PR and left a
#: fresh ``witan setup`` unable to fetch a binary at all. A release tag is
#: immutable, so the digests below stay valid until someone deliberately moves
#: them.
#:
#: There is no flag or environment override for this — the tag is a property of
#: the repo, not of a run, precisely because all three tiers must agree on it
#: (``just check-omnigraph-pins``). To be certain which build you are on:
#: delete the binary and re-run ``witan setup``, which re-downloads and verifies
#: against the digest pinned below. To go BACK to a moving tag, set this to
#: ``edge`` and refresh those digests in the same commit — and expect the red
#: check described above to return with it.
#:
#: Renovate manages the VERSION line only (see renovate.json). Now that this is
#: a real ``v<version>``, a Renovate bump here IS meaningful — it must move this
#: tag, the three digests, and both Dockerfiles together, which is what
#: ``just check-omnigraph-pins`` enforces.
_OMNIGRAPH_RELEASE_TAG = "v0.18.1"

#: The on-disk storage format ``_OMNIGRAPH_VERSION`` is expected to read, as
#: reported by ``omnigraph version --json``'s ``internal_schema.writes`` (the
#: number on the text output's ``internal-schema`` line). 0.8.x reads 4;
#: 0.9.x and 0.10.x read 6; 0.11.x reads 9 (and opens 8, which we never wrote);
#: 0.13.x reads 14 and nothing else ("serves v14 to v14"); 0.14.x and 0.15.x
#: write 16 and read 14 to 16 ("serves v14 to v16"); 0.16.x writes 17 and
#: reads 14 to 17 ("serves v14 to v17"); 0.17.x writes 18 and reads 14 to 18;
#: 0.18.x writes 20 and reads 14 to 20.
#:
#: 6 -> 9 is planned: every deployed graph is exported with 0.10 and rebuilt
#: under a keyed schema (``omnigraph upgrade`` refuses cluster-managed roots),
#: and local stores go through ``witan migrate storage``. The PR carrying this
#: line merges only in the cutover window, because merging it ships 0.11
#: images.
#:
#: 9 -> 14 is planned the same way: a deployed cluster root is rebuilt by
#: ol-infrastructure's storage-migration Job, and a local store goes through
#: ``witan migrate storage``.
#:
#: 14 -> 16 needs no rebuild. 0.14 opens a format-14 graph in place, but the
#: first publish under it stamps that branch 16 and a 0.13 binary refuses it
#: from then on, so there is no way back once a 0.14 server has written. The
#: witan clients don't have to wait for the data tier: the pooled transport
#: speaks whichever of ``omnigraph_http.SUPPORTED_HTTP_API_CONTRACTS`` the
#: server stamps.
#:
#: 16 -> 17 needs no rebuild either, and unlike 14 -> 16 nothing is stamped:
#: 0.16 reads and writes a format-16 graph and leaves every branch at 16. Only
#: an offline ``omnigraph upgrade`` moves a branch to 17, and it refuses
#: cluster graphs, so every deployed graph stays at 16. A graph 0.16 CREATES is
#: born at 17 (a new local store, or a code graph a 0.16 ``cluster apply``
#: adds), and 0.15 cannot open it. That is the way back this closes: after the
#: first graph is created under 0.16, rolling the fleet back to 0.15 strands
#: that graph. Upstream: docs/user/operations/upgrade.md § Storage upgrade at
#: v0.16.0.
#:
#: 17 -> 18 is the same shape as 16 -> 17. 0.17.1 reads and writes a format-17
#: graph, branch create included, and leaves it at 17 (checked: a store 0.16
#: created, written and branched by 0.17.1, still reports format 17 to
#: ``omnigraph upgrade --check`` and reopens under 0.16). A graph 0.17 creates
#: is born at 18, which 0.16 refuses ("__manifest is stamped at internal
#: schema v18 but this binary reads only v14 to v17"). Format 18 records each
#: branch as an entry in ``main``'s catalog instead of a ref file; only an
#: offline ``omnigraph upgrade`` of a standalone graph converts one. Upstream:
#: docs/user/operations/upgrade.md § Storage upgrade at v0.17.0.
#:
#: 18 -> 20 is a rebuild for every DEPLOYED graph and none of the local ones.
#: 0.18.0 opens a standalone format-16, 17 or 18 store in place and leaves its
#: format alone (checked against stores 0.16.0 and 0.17.1 created), but its
#: Lance 15 full-text analyzer refuses every older full-text index until
#: ``omnigraph index rebuild --kind full-text`` runs on each branch, and it
#: cannot open a branch 0.17 created on a format-18 store, because 0.17 wrote
#: no native ref for it (``witan migrate storage`` and ``witan code reindex
#: --rebuild`` handle both). A cluster is another matter: serving one needs a
#: v5 ledger, which only a fresh bootstrap writes, and a ``main`` at 19 or
#: later, so each deployed graph is exported with 0.17.1 and loaded into a new
#: root. A graph 0.18 creates is born at 20. Upstream:
#: docs/user/operations/upgrade.md § Storage upgrade at v0.18.0; ours:
#: docs/internals/design/omnigraph-0-18-upgrade-spec.md.
#:
#: THIS IS A DECLARATION, NOT A CACHE. Renovate bumps the version pin above and
#: cannot know about this line, so a release that moves the storage format
#: leaves the two disagreeing — which is exactly the signal
#: ``bin/check_omnigraph_format.py`` turns into a failing check. Editing this
#: number is how a human says "yes, I know this rebuilds every graph, and the
#: migration is planned".
#:
#: Do not update it to make CI green. Updating it is the last step of a format
#: migration, not the first: every local store and every deployed graph written
#: under the old number has to be rebuilt, and a 0.8.x binary refuses a 0.9.x
#: graph in both directions, so there is no gradual path and no downgrade.
_OMNIGRAPH_INTERNAL_SCHEMA = 20

#: The oldest format ``_OMNIGRAPH_VERSION`` still opens in place, the low end
#: of the same report's ``internal_schema.serves`` range. Both images carry it as
#: ``edu.mit.ol.omnigraph.min-internal-schema``, so ol-infrastructure's preview
#: can accept a 0.14 image against a root that still holds format 14 instead of
#: demanding a rebuild the upgrade doesn't need. A declaration like the one
#: above, and ``bin/check_omnigraph_format.py`` checks both.
_OMNIGRAPH_MIN_INTERNAL_SCHEMA = 14

#: The oldest format ``_OMNIGRAPH_VERSION`` serves as a CLUSTER graph, which
#: is not the same as the oldest it opens. 0.18 claims a managed branch only at
#: format 19 (``ADMISSION_CLAIM_STAMP``, crates/omnigraph-catalog/src/
#: migrations.rs at v0.18.0) and serves only a v5 ledger, and ``omnigraph
#: version --json`` reports neither. Both images carry this as
#: ``edu.mit.ol.omnigraph.min-cluster-internal-schema`` so ol-infrastructure's
#: preview refuses a 0.18 image against a root below it. Without the label that
#: preview reads the open range above (14 to 20), accepts the image against the
#: format-14 v2-ledger roots, and the pod crashloops.
#:
#: 19, not 20, because 19 is the engine's own threshold. Every root below 20
#: that we hold is a v2 ledger, and 0.18 bootstraps every graph at 20, so the
#: two numbers refuse the same roots today. Not checked against the binary by
#: ``bin/check_omnigraph_format.py``, which has nothing to read it from;
#: ``just check-omnigraph-pins`` holds the images to it.
_OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA = 19

_OMNIGRAPH_ASSETS: dict[tuple[str, str], str] = {
    ("linux", "x86_64"): "omnigraph-linux-x86_64.tar.gz",
    ("darwin", "arm64"): "omnigraph-macos-arm64.tar.gz",
}

#: SHA-256 of each asset, pinned in-repo. Keyed by asset NAME rather than by
#: platform so the two Dockerfiles — which select by ``TARGETARCH``, not by
#: ``platform.system()`` — can carry the identical values and
#: ``just check-omnigraph-pins`` can compare them across all three tiers.
#:
#: ★ THIS IS WHAT MAKES A MOVING TAG REPRODUCIBLE, AND IT IS NOT OPTIONAL WHILE
#: WE ARE ON ONE. ``edge`` is force-updated on every push to upstream main, so
#: the tag alone guarantees nothing: the installer and the two image builds can
#: each resolve it to a different commit and every version/tag check still
#: passes. A load-test result measured that way cannot be attributed to a build.
#: Downloading the published ``.sha256`` alongside the tarball does not fix that
#: either — it only attests to whichever build was current at download time.
#:
#: So the digest is recorded here, and a mismatch is a hard failure. When
#: upstream pushes, the next fetch FAILS LOUDLY rather than silently installing
#: a different binary; refreshing these values is then a deliberate act that
#: says "I am moving to a new build", exactly as editing
#: ``_OMNIGRAPH_INTERNAL_SCHEMA`` says "I know this rebuilds every graph".
#:
#: Refresh with, for each asset — note the published digest file drops the
#: `.tar.gz`, so it is `omnigraph-linux-x86_64.sha256`, not
#: `omnigraph-linux-x86_64.tar.gz.sha256` (that spelling 404s):
#:     curl -fsSL https://github.com/ModernRelay/omnigraph/releases/download/\
#: <tag>/<asset-without-.tar.gz>.sha256
#: and confirm it against the tarball you actually downloaded (`sha256sum`) in
#: the same sitting — on a moving tag the two assets can be republished a
#: minute apart, and a digest read across that gap describes neither build.
#: ★ THE DIGESTS BELOW ARE THE RELEASED `v0.10.0` (2026-08-31T21:29Z), NOT an
#: `edge` build and not v0.9.0's. THAT IS THE ONLY LINE HERE STATING WHICH
#: BUILD IS PINNED — everything after it is the refresh history in order,
#: appended rather than rewritten, and each block describes the build CURRENT
#: AT ITS OWN DATE. Read the last block for what is pinned now; read the
#: earlier ones for what was checked and what it cost to learn.
#:
#: The "confirm it against the tarball you actually downloaded in the same
#: sitting" instruction above was written for the moving tag and is now belt
#: and braces rather than load-bearing: a release tag cannot be republished
#: under you mid-refresh. It was still done for this one.
#:
#: ── 2026-08-24, the `edge` build through bb0e3dc8bf ──
#: Refreshed from the 2026-08-24T12:50Z triple (972f1666c5) after CI failed
#: the checksum check on agent-kit#283 — the SECOND refresh in one day, which
#: is the moving tag behaving as documented below rather than anything going
#: wrong.
#:
#: Two commits landed in between and only ONE carries behaviour:
#:   #545 `feat(azure): implement RFC-0029 Blob storage preview` — 82 files,
#:        +8904/-465. A new `omnigraph-azure-admission` crate and Container
#:        Apps reference, plus the scheme-dispatch refactor it needed.
#:   #547 `docs: rebuild guides and normalize RFC corpus` — 111 markdown
#:        files and 8 `.rs`, but every one of those Rust hunks is a doc
#:        comment: RFC renumbering (`RFC-010` -> `RFC 0010`) and doc-path
#:        fixes in identity.rs/planes.rs/table_store.rs/exec/query.rs. Read
#:        line by line, not inferred from the subject.
#:
#: ★ #545 IS A MUCH LARGER SURFACE THAN THE LAST REFRESH AND IT DOES TOUCH
#: WITAN'S PATHS — cluster config/serve/store/sweep, the CLI, server settings,
#: manifest, table_store. It is NOT confined to a feature witan ignores the
#: way #522's change feed was. The three things that make it safe anyway were
#: each checked rather than assumed:
#:   1. s3 root parsing was refactored out of an inline `strip_prefix("s3://")`
#:      into `omnigraph_storage::normalize_root_uri`, but for `StorageKind::S3`
#:      that function returns `trim_trailing_slashes(uri)` — literally the old
#:      `trim_end_matches('/')`, plus an empty-guard. `s3://` still classifies
#:      as S3 in `storage_kind_for_uri`. A deployed root like
#:      `s3://ol-data-witan-production/fmt6/...` normalises identically.
#:   2. The container entrypoint gained an Azure admission wrapper, but it is
#:      gated on the scheme: `case "$cluster_root" in az://*) ...wrapper... ;;
#:      *) exec "$SERVER_BIN" "$@" ;;`. An s3 root takes the unchanged branch.
#:   3. Azure is explicitly NOT production-supported in this release (the
#:      v0.10.0 notes say so), so nothing here is a path we can reach.
#:
#: The tarball now ships THREE binaries — `omnigraph`, `omnigraph-server` and
#: the new `omnigraph-azure-admission` — where it shipped two. Inert for us,
#: but it is why the assets grew.
#:
#: Checked the two things every refresh here checks — the `_RETRYABLE` /
#: `_NEEDS_REPAIR` / `_PRECONDITION_FAILED` substrings in omnigraph.py and the
#: `"storage: "` prose prefix witan's classifier keys on — and found no
#: rename. Counted tree-wide at BOTH refs rather than only reading the diff:
#: 9 of the 11 substrings are non-zero and identical, and `precondition
#: failed` grew by 2, both of those being HTTP 412 fixtures in the new Azure
#: crate's tests. The `"storage: "` hits in the diff are cluster.yaml CONFIG
#: keys (`storage: "az://..."`), not the prose error prefix — same literal,
#: different thing. Confirmed against the artifact with `strings` too.
#:
#: ★ A TRAP IN SCANNING THAT DIFF, AND IT COST A WRONG ANSWER ONCE. GitHub's
#: commit API omits `patch` for a file too large to inline, and #545's
#: `crates/omnigraph-storage/src/lib.rs` (+2476/-45) is exactly that file —
#: the single likeliest home for the error vocabulary. A diff scan therefore
#: reported "no vocabulary change" while being structurally blind to the one
#: file that mattered. Fetching both versions of that file and grepping THEM
#: then returned all-zeros for 10 of 11 substrings, which reads like a clean
#: result and is worse: those strings do not live in that file at all. Only a
#: tree-wide `git grep` at both refs is an instrument that can see the data.
#: Check that a scan returns a NON-zero count somewhere before believing a
#: zero anywhere.
#:
#: ★ AND A TRAP IN THE `strings` CONFIRMATION, WORTH KNOWING BEFORE RE-RUNNING
#: IT. `manifest table version` and `ahead of manifest` do NOT appear in the
#: binary — and did not in the previous build either. They are assembled at
#: runtime from fragments, so their absence from `strings` says nothing about
#: this refresh. Re-confirmed on THIS build: the same 9 present, the same 2
#: absent. Check a suspicious absence against the OLD binary before reading it
#: as a regression; two of the eleven substrings look alarming and always have.
#:
#: ★ AND `edge` MOVED AGAIN WHILE THIS REFRESH WAS BEING PREPARED. The first
#: attempt captured the digests of the 17:24-17:35Z build (0f1a50d0be) — but
#: the `edge` TAG had already advanced to bb0e3dc8bf and its Release Edge run
#: was still building, so those digests would have been stale within the hour.
#: Read `refs/tags/edge` directly (`git ls-remote`, or the git-ref API) rather
#: than inferring the build from asset timestamps, and check whether a Release
#: Edge run is in flight before capturing anything. Note also that
#: `release-edge.yml` has `paths-ignore` for `**/*.md` — but a "docs" commit
#: that also touches one `.rs` file, as #547 did, still rebuilds.
#: That is the cost of the moving tag, not a mishap: upstream merges several
#: times a day and each push republishes `edge`, so a digest here can be stale
#: before CI runs. Expect to refresh this on a red witan-code job rather than
#: on a schedule, and prefer a real `v<version>` tag the moment 0.10.x has one
#: (there is no v0.10.0 release yet, which is the only reason this is still on
#: `edge` — `docs/releases/v0.10.0.md` exists upstream but is marked
#: unreleased).
#:
#: The digests below were taken by downloading all three tarballs and hashing
#: them locally, then cross-checking each against the release's published
#: `.sha256` in the same sitting — all three matched. Upstream head, the `edge`
#: ref, and all three asset timestamps+sizes were read before AND after the
#: downloads and were identical (head/edge bb0e3dc8bf, assets 19:47-19:58Z),
#: so this triple describes one build rather than a window. Still the 0.10.0
#: re-test (tk-omnigraph-0-10-0-edge-halved-the-write-ceiling-r-7ba7c2);
#: version reports 0.10.0 and internal-schema 6, both read off THIS binary via
#: `bin/check_omnigraph_format.py` ("omnigraph 0.10.0 reads storage format 6,
#: as declared."), so this is not a rebuild-every-graph event — the v0.10.0
#: notes independently confirm the manifest schema stays at v6.
#:
#: ★ REFRESHED AGAIN 2026-08-26, after `witan-code (code graph)` went red on
#: agent-kit#289 with the by-now-familiar checksum mismatch. `edge` had moved
#: from bb0e3dc8bf to f714e5961147, two commits later:
#:   #551 `feat(engine): expose branch-merge table-walk timing` — confined to
#:        `crates/omnigraph/src/exec/merge.rs` and `instrumentation.rs`, plus
#:        tests/docs. Opt-in developer instrumentation
#:        (`MergeWriteProbes::merge_timing_snapshot`); the release notes say
#:        outright "Production leaves the task-local probe unset and performs
#:        no timing clock reads," and separately reconfirm "Internal manifest
#:        schema remains v6."
#:   #553 `ci: move Azure and vocabulary audits off PRs` — workflow files
#:        only (`.github/workflows/*`, a new gating script). Ships nothing in
#:        the binary.
#: Re-ran the same vocabulary check as every prior refresh — a tree-wide `git
#: grep` for every `_RETRYABLE`/`_NEEDS_REPAIR`/`_PRECONDITION_FAILED`/
#: `_RECOVERY_REQUIRED` substring and the `"storage: "` prefix, at both refs —
#: and every match count came back identical; no rename, no removal.
#: `bin/check_omnigraph_format.py` against the freshly-installed binary again
#: read "omnigraph 0.10.0 reads storage format 6, as declared."
#:
#: Each digest below was independently confirmed twice: against the release's
#: published `.sha256`, and against a tarball downloaded fresh and hashed
#: locally, in the same sitting. Worth naming why that second check matters —
#: the first `omnigraph-linux-arm64.tar.gz` download here truncated
#: mid-transfer (a plain connection reset, `curl` exit 56) and hashed to a
#: THIRD value, distinct from both the published digest and the one below; a
#: retry matched. A truncated download can produce a stable, wrong hash
#: rather than an obvious error — check the transfer actually completed
#: before trusting a locally-computed digest, not just that `curl` printed
#: something.
#:
#: ★★ REFRESHED AGAIN 2026-08-31, and THIS ONE IS NOT LIKE THE OTHERS. Red
#: `witan-code (code graph)` again (agent-kit#298, and every other open PR),
#: but `edge` had moved f714e5961147 -> ac620eea87e8a91cc5349276c3afc58f40fe4308:
#: 29 commits, 160 files. Every previous refresh here was two or three commits.
#: Read the six that reach witan rather than the subject lines:
#:
#:   #561 `fix(recovery): heal stranded effect-free intents without a reopen`
#:        ★ THIS CLOSES OUR OWN UPSTREAM ISSUE #554 — the pending-Mutation
#:        recovery barrier that wedged the production code-bridge graph for
#:        ~15 hours (tk-production-code-bridge-graph-is-wedged-on-a-pend-8318a4,
#:        whose only remaining item was "upstream response on #554; that is
#:        the real fix"). A write dying between arming its recovery sidecar
#:        and its first table commit stranded an Armed, effect-free intent,
#:        and the heal deferred every Armed intent to the next ReadWrite open
#:        — which a long-lived server never performs, so the barrier refused
#:        every write until a restart. Now re-proven effect-free from the live
#:        heal and retired. ★ DO NOT BUILD THE ROLLOUT-RESTART STOPGAP that
#:        task holds in reserve; this is the actual fix.
#:
#:   #569 `fix(query): fail closed on missing required parameters`
#:        ★ THE ONE BEHAVIOUR CHANGE THAT COULD BREAK US, and it is a change
#:        in our favour. Previously an unresolved parameter in a node-property
#:        match caused the pushdown filter to be OMITTED — silently widening
#:        the query to every row. Now it errors before scanning. So any read
#:        that ever omitted a declared parameter was quietly returning
#:        over-broad results and will now fail loudly instead.
#:        Note `omnigraph.py`'s read path does NOT validate that every
#:        declared parameter is supplied, the way `change`/`_compose_steps`
#:        do — it just `json.dumps(params)`. Nothing in 2172 tests trips this
#:        (see below), so no such caller exists today, but the read path has
#:        no guard keeping it that way.
#:
#:   #579 `fix(branch): name every branch life by an incarnation-suffixed
#:        native ref` — deleting a branch and recreating it under the SAME
#:        NAME reused the same storage paths, so a warm handle's path-keyed
#:        cache served the dead life's metadata to the new one ("all columns
#:        in a record batch must have the same length", or stale rows).
#:        witan-code does exactly that: `reaper` deletes a stale branch view
#:        and `GraphStore.ensure_branch` recreates it under the git branch's
#:        name. Latent bug we had not hit yet, now fixed upstream.
#:
#:   #531 `perf(mutate): stage independent tables at the loader's write
#:        concurrency` — `stage_all` now stages at `OMNIGRAPH_LOAD_CONCURRENCY`
#:        (default 8) instead of a pinned 1. ★ THIS INVALIDATES EVERY
#:        WRITE-CEILING NUMBER THIS PROJECT HOLDS: they were all measured on
#:        pinned-1 staging. Re-measure before trusting
#:        tk-the-write-gate-is-sized-against-a-3-45s-solo-wri-73fc2b's EWMA
#:        sizing or tk-omnigraph-0-10-0-edge-halved-the-write-ceiling-r-7ba7c2.
#:        Publication, ordering and failure semantics are untouched upstream.
#:
#:   #542 `perf(engine): reclaim deleted branch forks in the background` —
#:        `branch_delete` now returns at ref removal, with the per-dataset
#:        Lance fork reclaim continuing asynchronously. The reaper's deletes
#:        get faster; anything that deletes and then measures storage, or
#:        immediately recreates, is now racing physical cleanup. Safe in
#:        combination with #579, which stops a recreated branch sharing paths
#:        with its predecessor. SUPERSEDED in 0.11, which moved fork reclaim
#:        into `cleanup` (see the v0.11.0 entry below). That is why the
#:        Stop-hook optimize in each server's `maintenance` now also runs a
#:        throttled cleanup.
#:
#:   #571 `perf(query): enable projection pushdown for node scans` — a node
#:        scan read every column of every row regardless of what the query
#:        referenced; the projection came from the schema alone and RETURN was
#:        applied in memory afterwards. Now derived from the query.
#:        ★ THE HEADLINE UPSTREAM NUMBER DOES NOT APPLY TO US, and it is worth
#:        saying so rather than quoting it: their ~13 GB/OOM case is a
#:        never-referenced `Vector(3072)` column dominating the read, and
#:        witan has no embeddings: `recall` seeds from BM25 only and no
#:        schema declares a `Vector` column, so our rows carry no vector to
#:        skip. What we get is the narrower win of not reading unreferenced
#:        scalar columns. The big version of this only arrives if embeddings
#:        are ever implemented, at which point re-read this.
#:
#: The rest is benchmark/DST harness work (#527, #555-#560, #568/#570/#577),
#: merge-lineage internals (#540/#541, #573), CI, and docs.
#:
#: CHECKS RUN, same as every refresh here plus one this jump earned:
#:   * Vocabulary — tree-wide `git grep` at BOTH refs (never a diff scan; see
#:     the trap recorded above) for all 13 `_RETRYABLE`/`_NEEDS_REPAIR`/
#:     `_PRECONDITION_FAILED`/`_RECOVERY_REQUIRED` substrings. ALL 13
#:     IDENTICAL. `storage:` moved 66 -> 80 files, and every one of the 14 is
#:     in the NEW `omnigraph-bench`/`omnigraph-dst` crates; none is in a
#:     shipping crate, and the tarball still contains exactly `omnigraph`,
#:     `omnigraph-server`, `omnigraph-azure-admission`. Zero files lost a hit.
#:     The instrument returned non-zero for 13 of 14 rows, so a zero here is
#:     readable as data rather than as a broken scan.
#:   * Version/format — `omnigraph version` on THIS binary reads 0.10.0 and
#:     internal-schema 6, unchanged. NOT a rebuild-every-graph event.
#:   * ★ THE WHOLE TEST SUITE AGAINST THIS BINARY, which no previous refresh
#:     here did and a 29-commit jump with a query-semantics change warrants:
#:     witan-core 584, witan-council 1008, witan-code 580 — 2172 passed. (One
#:     failure, `test_pre_upgrade_candidates_exclude_the_current_binary`, was
#:     an artifact of putting a second `omnigraph` on PATH to run this at all;
#:     it passes without the override, and the function under test is pure
#:     PATH-scanning Python that never invokes the binary.)
#:
#: Digests taken by downloading all three tarballs and hashing them locally,
#: cross-checked against each published `.sha256` in the same sitting — all
#: three matched. `refs/tags/edge` read directly before AND after every
#: download and identical throughout (ac620eea87), so this triple describes
#: one build rather than a window.
#:
#: Reverting the experiment means restoring the v0.9.0 triple, which was:
#:     linux-x86_64  507a36f385bea073e7f284fe476befbb4cd788b32bfa85d6f4cd5e943b663197
#:     linux-arm64   6742a7fcf2761cb5841a38990c38383d7a884da2c65e3e7cc884afbbf2b2d881
#:     macos-arm64   69f78c93e661e8ea2b92deafe6330650a0921a003c2099b75b226482a90dc03e
#:
#: ★★ 2026-08-31, THE SECOND ENTRY OF THIS DATE, AND IT LEAVES THE MOVING TAG.
#: Not a refresh: `_OMNIGRAPH_RELEASE_TAG` goes `edge` -> `v0.10.0`.
#:
#: WHY NOW — THE PIN BROKE TWICE IN ONE DAY, and the second time is this entry.
#: `witan-code (code graph)` is uncached precisely to report this, so its
#: history dates the breakage:
#:   * 11:32Z — red on agent-kit#300 and #302, against the PRE-#305 pin.
#:   * 14:44Z — #305 refreshes to ac620eea87. Green again at 14:45-14:53Z
#:     (#298, #138, #304), and still green at 16:36Z (#306) and 18:35Z (#307).
#:   * Four commits then land upstream (18:28Z, 19:05Z, 19:36Z, 20:16Z), each
#:     force-updating `edge` and republishing its assets.
#:   * 20:13Z — red again on #308 and #309, and 21:21Z on #310. PRs still
#:     showing green are holding results from before the move, not passing now.
#: So the refresh above held roughly six hours. A fresh `witan setup` fails the
#: same way and for the same reason: the pinned digest names a tarball upstream
#: has already replaced. The block above spent its length on which 29 commits
#: arrived; the recurring cost was never the reading, it was the half-life.
#:
#: Upstream cut `v0.10.0` at 21:29Z tagging
#: a625748c8bf41e21654c48321fa31d295add7621 — EXACTLY the commit the
#: then-current `edge` build was cut from (`compare` reports identical) — so
#: this pins the same source under a name that cannot move. The re-test the
#: header paragraph described is over by virtue of its subject shipping.
#:
#: WHAT ARRIVED since the pinned ac620eea87: 4 commits, 67 files.
#:   #581 `feat(storage): upgrade to Lance 11 with safe full-text rebuilding`
#:        — the only one carrying operator consequence. See the ★ below.
#:   #582 `fix(compiler): reject undeclared variables in property matches`
#:        A `$var` used in a match property must now be a declared query
#:        parameter, or typecheck fails with T3. This is about QUERY TEXT, not
#:        about the params dict a caller passes: an extra key the query does not
#:        declare is still accepted and ignored. `queries/*.gq` are clean under
#:        it — the suites below exercise every one of them.
#:   #585 `release: qualify v0.10 upgrade and isolate FTS test counters`
#:        Upstream's own cross-version v0.9->v0.10 suite plus release notes.
#:   #586 `test(bench): remove synthetic worker timing race` — tests only.
#:
#: ★ LANCE 11 CHANGES THE ANALYZER, AND FULL-TEXT SEARCH FAILS CLOSED UNTIL
#: EACH BRANCH IS REBUILT. `_OMNIGRAPH_INTERNAL_SCHEMA` stays 6 and `omnigraph
#: version` on this binary agrees, so `bin/check_omnigraph_format.py` is green
#: — correctly, because the on-disk format did not move. What moved is the
#: full-text analyzer.
#:
#: The silent-under-return that motivated upstream #581 (their regression cites
#: `organism` and `university`) is what RAW Lance does on a generation
#: mismatch. 0.10.0 does NOT ship that behaviour: it added a guard. A selected
#: index whose analyzer generation cannot be proven compatible raises
#: `OmniError::FullTextIndexRebuildRequired` — HTTP 409 with a
#: `full_text_index_rebuild_required` detail, and upstream's own doc comment
#: says "Ordinary reads remain available; do not return a partial indexed
#: result". So search is UNAVAILABLE, not quietly worse, and non-search reads
#: are untouched.
#:
#: Every `search()`/`bm25()` query in `read.gq` sits on such an index — memory
#: search and the Task/WorkflowProject BM25 search both — so on any graph
#: written before this binary, those queries are refused until:
#:     omnigraph rebuild-full-text-indexes <URI> --branch <branch>
#: (0.15 deprecates that command for `omnigraph index rebuild --kind
#: full-text`, upstream #1150.) Upstream calls it a controlled cutover, not a rolling upgrade: stop old
#: readers/writers and keep a recoverable backup first. A local store is one
#: command; the DEPLOYED graph needs scheduling, which is
#: tk-rebuild-full-text-indexes-on-the-deployed-witan--076eb6. Nothing here
#: performs it — this constant only decides which binary a future install or
#: image build fetches.
#:
#: ★ AND THE CLIENT HAD TO LEARN THAT 409 FIRST, which is why this commit is
#: not digests alone. `classify_status` treats a bare 409 as RETRYABLE on the
#: status, so an un-taught client would retry every refused search the full
#: budget and then report a timeout-shaped failure, burying the remedy the
#: server already printed. `_http.FULL_TEXT_REBUILD_REQUIRED` classifies it
#: terminal on both transports.
#:
#: CHECKS RUN, against the v0.10.0 binary (downloaded, digest-verified, run
#: from a scratch dir):
#:   * Vocabulary — all 14 `_RETRYABLE`/`_NEEDS_REPAIR`/`_PRECONDITION_FAILED`/
#:     `_RECOVERY_REQUIRED` substrings against the 4-commit range. Every PROSE
#:     marker (`stale view`, `omnigraph repair`, `refresh and retry`,
#:     `reprepare from the current branch`, `write authority`, `ahead of
#:     manifest`, ...) is untouched. `recovery_required`/`precondition_failure`
#:     appear on both sides of `omnigraph-server/src/lib.rs` (+149/-271), a
#:     refactor that preserves the HTTP field names rather than renaming them.
#:   * Version/format — reads 0.10.0, internal-schema 6, unchanged.
#:   * Suites against this binary: witan-core 588, witan-council 1009,
#:     witan-code 580 — 2177 passed, NO failures and no artifact exclusions.
#:
#:     ★ GETTING THAT NUMBER HONESTLY TAKES ONE STEP, and skipping it silently
#:     tests the wrong binary. `testsupport/hermetic.py` PREPENDS the real
#:     `~/.local/bin` to PATH (deliberately — see its docstring), so putting a
#:     candidate binary earlier on PATH does NOT make the suite use it: the
#:     machine's installed omnigraph still wins, and everything passes while
#:     proving nothing about the new one. Run with `HOME` pointed at a scratch
#:     dir holding the candidate at `$HOME/.local/bin/omnigraph`, with the real
#:     `~/.local/bin` OFF PATH so only one omnigraph is reachable — otherwise
#:     `test_pre_upgrade_candidates_exclude_the_current_binary` correctly
#:     reports the second one and looks like a failure.
#:
#: Digests taken by downloading all three tarballs and hashing them locally,
#: cross-checked against each published `.sha256` — all three matched. On an
#: immutable tag the same-sitting caveat no longer bites.
#:
#: Going back to the moving tag means restoring the `edge` triple superseded
#: here, which was the ac620eea87 build:
#:     linux-x86_64  6a0fba8842a2071c558abf2c1a399ce5e11d359dff78b6ae6ff3676617f95680
#:     linux-arm64   dd40fa4169a89af41cddbdeb8fe441b714438633297e153876b4889ec0af3a86
#:     macos-arm64   990fcab686922f885f959a0f6204f61d0770ef7af6f058bac9df14cc587a2248
#:
#: ★★ 2026-09-15, v0.10.0 -> v0.11.0, AND THIS ONE REBUILDS EVERY GRAPH.
#: `omnigraph version` on this binary reads 0.11.0 and internal-schema 9, so
#: `_OMNIGRAPH_INTERNAL_SCHEMA` moves 6 -> 9 in the same commit (0.11 opens
#: only 8 and 9). The migration, the keyed-edge schema that rides it, and the
#: export transforms a 0.10 export needs are in
#: docs/internals/design/omnigraph-0-11-upgrade-spec.md.
#:
#: CHECKS RUN:
#:   * Digests — all three tarballs downloaded, `gzip -t` clean, hashed locally
#:     and matched against each published `.sha256` and the release API digest.
#:   * Format — `bin/check_omnigraph_format.py` reads "omnigraph 0.11.0 reads
#:     storage format 9, as declared."
#:   * Vocabulary — tree-wide `git grep -c` at both tags for every
#:     `_RETRYABLE`/`_NEEDS_REPAIR`/`_PRECONDITION_FAILED`/`_RECOVERY_REQUIRED`/
#:     `_FULL_TEXT_REBUILD_REQUIRED`/`_STORAGE_VERSION_MISMATCH_MARKERS`
#:     substring. Three counts DROPPED, each read file by file:
#:     `stale view` 13 -> 12 (a skills doc), `expected published dataset
#:     version` 8 -> 7 (a failpoint test), `refresh and retry` 10 -> 7 (a
#:     failpoint test, a doc comment, and table_ops.rs's orphaned-fork
#:     "could not verify whether branch ... still owns" manifest conflict,
#:     whose code path is gone: 0.11 moved fork reclaim into `cleanup`,
#:     optimize.rs). The stale-view error itself (error.rs) still prints all
#:     three markers. `manifest table version` is 0 at both tags, assembled at
#:     runtime as recorded above. Everything else is unchanged or grew.
#:
#: 2026-10-13, v0.11.0 -> v0.13.0. This one moves the format too.
#: `omnigraph version` on this binary reads 0.13.0 and "internal-schema 14
#: (serves v14 to v14)", so `_OMNIGRAPH_INTERNAL_SCHEMA` moves 9 -> 14 in the
#: same commit. 0.12.0 was skipped. The cutover, the cluster lock every writer
#: now leaves in the storage root, and the ledger-v2 entrypoint that hands it
#: over are in docs/internals/design/omnigraph-0-13-upgrade-spec.md.
#:
#: CHECKS RUN:
#:   * Digests: all three tarballs downloaded, `gzip -t` clean, hashed locally
#:     and matched against each published `.sha256` and the release API digest.
#:   * Format: `bin/check_omnigraph_format.py` against the 0.13.0 binary.
#:   * Vocabulary: not repeated here. The error classification was re-derived
#:     against this binary in agent-kit#466.
#:
#: The v0.11.0 triple this supersedes:
#:     linux-x86_64  da192e1a050875a93ee642b9df485203a00d8c0d44ca39204439463ad41a766d
#:     linux-arm64   af6be5f1069d7591985285871450bc0d68d4dc363bf7c2c0a7cca33915a8f4bb
#:     macos-arm64   64ed446169e01d2aceb9e8635b73a593681d71414e73dc0d67b0f6700048e4c0
#:
#: 2026-10-29, v0.13.0 -> v0.14.0 (tag commit 60bfd19db780). `omnigraph
#: version` on this binary reads 0.14.0, "internal-schema 16 (serves v14 to
#: v16)" and http-contract 0.14, so `_OMNIGRAPH_INTERNAL_SCHEMA` moves 14 -> 16
#: and `omnigraph_http.HTTP_API_CONTRACT` moves to 0.14 in the same commit. The
#: release notes say 15; the binary is what counts. The cutover is in
#: docs/internals/design/omnigraph-0-14-upgrade-spec.md.
#:
#: CHECKS RUN:
#:   * Digests: all three tarballs downloaded, `gzip -t` clean, hashed locally
#:     and matched against each published `.sha256` and the release API digest.
#:   * Format: `omnigraph version` and `bin/check_omnigraph_format.py` against
#:     the 0.14.0 binary.
#:
#: The v0.13.0 triple this supersedes:
#:     linux-x86_64  0123daa64f0f2db9860284200bd71c79a22a6ad2c6f5501b6fca24cac86a7a30
#:     linux-arm64   e61e7379131a05056bfeace206c8c5bcdf185d169d1ce86bc192d52f13693f96
#:     macos-arm64   0a1c7f013e18465254fb925dc177f3089bf6e0cfe4a0ecfc9908a180ab84cc72
#:
#: 2026-11-10, v0.14.0 -> v0.15.0 (tag commit 373834b4c1c4). `omnigraph version
#: --json` on this binary reads 0.15.0, internal_schema writes 16 and serves 14
#: to 16, and http_contract 0.14, so neither declaration moves and no graph is
#: rebuilt. It carries upstream #1188 and #1189, which the omnigraph-server
#: image's patched CLI backported onto 0.14, so that image takes the release
#: CLI again.
#:
#: CHECKS RUN:
#:   * Digests: all three tarballs downloaded, `gzip -t` clean, hashed locally
#:     and matched against each published `.sha256` and the release API digest.
#:   * Format: `omnigraph version --json` and `bin/check_omnigraph_format.py`
#:     against the 0.15.0 binary.
#:
#: The v0.14.0 triple this supersedes:
#:     linux-x86_64  02bde3e3a2c6c8cf50dc9739a8b1041df87cfeaa6ab59f620e1d8e32acffd4d9
#:     linux-arm64   f7e731cbd1d6c1e13548d5995c0abff74a86b0efdd4367b457ada9a884b855ff
#:     macos-arm64   91c8af54b859f023c42e2d3db37a2f3a361def0d6bb093530d53d3357986db83
#:
#: 2026-11-23, v0.15.0 -> v0.16.0 (tag commit 00b8cca842f2). `omnigraph version
#: --json` on this binary reads 0.16.0, internal_schema writes 17 and serves 14
#: to 17, and http_contract 0.14. `_OMNIGRAPH_INTERNAL_SCHEMA` moves 16 -> 17
#: because a graph 0.16 creates is born at 17; a format-16 graph stays at 16
#: (see that declaration), so no graph is rebuilt. The HTTP contract does not
#: move.
#:
#: CHECKS RUN:
#:   * Digests: all three tarballs downloaded, `gzip -t` clean, hashed locally
#:     and matched against each published `.sha256` and the release API digest.
#:   * Format: `omnigraph version --json` and `bin/check_omnigraph_format.py`
#:     against the 0.16.0 binary.
#:
#: The v0.15.0 triple this supersedes:
#:     linux-x86_64  d7312ce49abca47a6bb47956b6987d32f650fa91678be1abd10e02824937bb15
#:     linux-arm64   fa1082636bb3927d61dcf9d22bb4e08eb0fb446d08e746738869e40c363b4755
#:     macos-arm64   c783dc9d0e3660b74a9c2e6c5591bf1e4df9a763ce322958526c0872e9ca1aec
#:
#: 2026-12-07, v0.16.0 -> v0.17.1 (tag commit 5b40a68fc0b2). `omnigraph version
#: --json` on this binary reads 0.17.1, internal_schema writes 18 and serves 14
#: to 18, and http_contract 0.14. `_OMNIGRAPH_INTERNAL_SCHEMA` moves 17 -> 18
#: because a graph 0.17 creates is born at 18; a format-16 or format-17 graph
#: keeps its format (see that declaration), so no graph is rebuilt. The HTTP
#: contract does not move.
#:
#: CHECKS RUN:
#:   * Digests: all three tarballs downloaded, `gzip -t` clean, hashed locally
#:     and matched against each published `.sha256` and the release API digest.
#:   * Format: `omnigraph version --json` and `bin/check_omnigraph_format.py`
#:     against the 0.17.1 binary.
#:   * In place: a store 0.16 created, written and branched by 0.17.1, still
#:     reports format 17 and reopens under 0.16; a store 0.17.1 creates is 18.
#:   * test_binary_contract.py against the 0.17.1 binary. The only surface
#:     that moved is the wording that refuses a `"` in a branch name.
#:
#: The v0.16.0 triple this supersedes:
#:     linux-x86_64  9b080f761e3d0ec7679a5cb60d479ba2e8982bf9797420a2b75ce99c2b029779
#:     linux-arm64   98030e3bdb8843765a556fddcf926904bade4cfaa3e3affd324fcd9e99990651
#:     macos-arm64   f398bbfd1c00d0229bf6c8ca50a33d8245e9ae050ca55e11f355db7fca4941e8
#:
#: 2026-12-07, v0.17.1 -> v0.18.0 (tag commit e888cf7024ae). `omnigraph version
#: --json` on this binary reads 0.18.0, internal_schema writes 20 and serves 14
#: to 20, and http_contract 0.14. `_OMNIGRAPH_INTERNAL_SCHEMA` moves 18 -> 20,
#: the minimum stays 14, `_OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA` is new at 19,
#: and the HTTP contract does not move. Deployed graphs are rebuilt (see the
#: 18 -> 20 note on `_OMNIGRAPH_INTERNAL_SCHEMA`).
#:
#: CHECKS RUN:
#:   * Digests: all three tarballs downloaded, `gzip -t` clean, hashed locally
#:     and matched against each published `.sha256` and the release API digest.
#:   * Format: `omnigraph version --json` and `bin/check_omnigraph_format.py`
#:     against the 0.18.0 binary.
#:   * Local stores: a store 0.16.0 created and one 0.17.1 created, each
#:     loaded, indexed and branched, then opened by 0.18.0 (the full-text
#:     refusal on both, and the unverifiable native ref on 0.17.1's branch).
#:   * test_binary_contract.py against the 0.18.0 binary.
#:
#: The v0.17.1 triple this supersedes:
#:     linux-x86_64  758e0ea99b021242b2ddf949ca937fd25d2387a5f8bd4221f1423c5abad01807
#:     linux-arm64   428b19999f8bc3bb6b9e80c934a2333de75718eacc484d6cbaf236d04eba1335
#:     macos-arm64   96f6f56c8520dfb43030a83da447c857823a9b419bc7100b274a1b174f246a5f
#:
#: 2026-12-22, v0.18.0 -> v0.18.1 (tag commit d0d3d7ea56fa). `omnigraph version
#: --json` on this binary reads 0.18.1, internal_schema writes 20 and serves 14
#: to 20, and http_contract 0.14, so no declaration moves. The cluster floor
#: stays 19: ``ADMISSION_CLAIM_STAMP`` is unchanged at the v0.18.1 tag. Nothing
#: is rebuilt.
#:
#: CHECKS RUN:
#:   * Digests: all three tarballs downloaded, `gzip -t` clean, hashed locally
#:     and matched against each published `.sha256` and the release API digest.
#:   * Format: `omnigraph version --json` and `bin/check_omnigraph_format.py`
#:     against the 0.18.1 binary.
#:   * test_binary_contract.py and the witan-core, witan-council and witan-code
#:     suites against the 0.18.1 binary.
#:
#: The v0.18.0 triple this supersedes:
#:     linux-x86_64  5a74293aed06c90f43783eb70f9a3a553e1851e72f3d267cb9c2cb3e49ff1997
#:     linux-arm64   ab5729fa1c02c1fb407d94179d288c2a0bb369a190250b739dacddc5a5db1615
#:     macos-arm64   a8f6c8f56f5134d2a6051566017bfe3798c49bd1f0a5b52ba92773dd2c8b559c
_OMNIGRAPH_ASSET_SHA256: dict[str, str] = {
    "omnigraph-linux-x86_64.tar.gz": (
        "72a5e244b73a593c09d44aeb7e66812d8acbf9d76a32b03e2b10a36df539a10c"
    ),
    "omnigraph-linux-arm64.tar.gz": (
        "7974ba474c7f0e819e7e1a999d2d158d338327a1e5da299cf77bc8c84f10478d"
    ),
    "omnigraph-macos-arm64.tar.gz": (
        "4c603c11156a6a834d123d5d8b80f4282c8ad0986740cacdef1438f8c74ff67c"
    ),
}
_VERSION_RE = re.compile(r"\d+\.\d+\.\d+")
#: Anchored, and a full semver — so the sweep that prunes stale set-aside
#: binaries can never match something a user put on their own PATH by hand
#: (``omnigraph-dev``, ``omnigraph-patched``). Only what this module wrote.
_PRESERVED_RE = re.compile(r"^omnigraph-(\d+\.\d+\.\d+)$")


def _installed_version(dest: Path) -> str | None:
    """Return ``dest``'s reported version, or ``None`` if absent/unreadable.

    A hung, corrupted, or non-executable binary must degrade to "unknown
    version" (triggering a re-download) rather than crash `setup` —
    ``subprocess.TimeoutExpired`` is a ``SubprocessError``, not an
    ``OSError``, so both need catching, and a non-zero exit means the
    output isn't trustworthy version text even if something printed.
    """
    if not dest.exists():
        return None
    try:
        result = subprocess.run(
            [str(dest), "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    match = _VERSION_RE.search(result.stdout + result.stderr)
    return match.group(0) if match else None


def _version_key(version: str) -> tuple[int, ...]:
    """``0.10.0`` as ``(0, 10, 0)``, so it orders above ``0.9.0``."""
    return tuple(int(part) for part in version.split("."))


def default_install_path() -> Path:
    """Where :func:`install_omnigraph` puts the binary."""
    return Path.home() / ".local" / "bin" / "omnigraph"


@dataclass(frozen=True)
class OmnigraphBuild:
    """What ``omnigraph version --json`` says about a binary.

    :param version: The package version (``0.14.0``; an edge build appends
        ``-edge+<short commit>``).
    :param commit: The commit a packaged build was compiled from, ``None`` for
        any other build.
    :param http_contract: The ``omnigraph-http-api`` value it speaks.
    :param writes: The storage format its publications stamp.
    :param serves: The inclusive range of formats it opens in place, lowest
        first.
    """

    version: str
    commit: str | None
    http_contract: str
    writes: int
    serves: tuple[int, int]


def reported_build(binary: str | Path = "omnigraph") -> OmnigraphBuild:
    """Read ``binary``'s version, HTTP contract and storage formats.

    The storage format decides whether an upgrade is a rebuild-everything
    event. It is read from the binary rather than inferred from its release
    number, because the mapping is upstream's to change and has no published
    table.

    From ``omnigraph version --json``, which 0.14 added and which answers
    without contacting a server. Upstream's own test pins the document's whole
    field set, so a rename fails here as a ``KeyError`` turned into the
    ``RuntimeError`` below rather than as a regex quietly matching less.

    NO TEXT FALLBACK FOR A PRE-0.14 BINARY. The caller is
    ``bin/check_omnigraph_format.py``, checking the pinned binary, and the pin
    has been 0.14 since storage format 16. A 0.13 binary
    reaching this is a stale install, so it fails with that said rather than
    being read through a second parser kept alive for it.
    ``_installed_version`` stays on ``--version``, which every release prints,
    because the installer has to name whatever binary it replaces.

    :param binary: The omnigraph binary to run.
    :returns: The binary's report.
    :rtype: OmnigraphBuild
    :raises RuntimeError: when the binary can't be run, exits non-zero, or
        prints a document this can't read. Never a sentinel: every caller
        compares the result against a declared value, and a comparison against
        "unknown" that quietly passes is the failure this exists to prevent.
    """
    command = f"`{binary} version --json`"
    try:
        result = subprocess.run(
            [str(binary), "version", "--json"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"could not run {command}: {exc}") from exc
    if result.returncode != 0:
        # 0.13 exits 2 with "unexpected argument '--json' found".
        raise RuntimeError(
            f"{command} failed ({result.returncode}):\n{result.stderr}\n"
            "omnigraph added `version --json` in 0.14, so an older binary "
            f"fails here. `witan setup` installs the pinned {_OMNIGRAPH_VERSION}."
        )
    try:
        doc = json.loads(result.stdout)
        schema = doc["internal_schema"]
        lowest, highest = schema["serves"]
        return OmnigraphBuild(
            version=doc["version"],
            commit=doc["commit"],
            http_contract=doc["http_contract"],
            writes=int(schema["writes"]),
            serves=(int(lowest), int(highest)),
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(
            f"{command} printed a document this can't read ({exc!r}):\n"
            f"{result.stdout}\nThe storage-format checks depend on it; upstream "
            "may have renamed a field."
        ) from exc


def preserved_binaries(dest: Path | None = None) -> list[Path]:
    """Every pre-upgrade binary this installer set aside, newest version first.

    Named ``omnigraph-<version>`` beside ``dest`` by :func:`_preserve_outgoing`.

    ALL OF THEM, NOT JUST THE NEWEST, and the caller is expected to try each in
    turn. There is no single "the previous binary", because there is no single
    store: witan keeps one memory graph, but witan-code keeps a separate
    ``<slug>.omni`` per repository (``witan_code.config.Config.code_dir``), and
    those are only ever migrated when someone next opens that repo. Cross two
    format versions while a repo sits untouched and its store is two releases
    behind — older than the newest set-aside binary, and readable only by one
    further back.

    Ordering is by parsed version rather than filename, so ``0.10.0`` sorts
    above ``0.9.0`` instead of below it.
    """
    target = dest or default_install_path()
    found: list[tuple[tuple[int, ...], Path]] = []
    for entry in target.parent.glob("omnigraph-*"):
        match = _PRESERVED_RE.match(entry.name)
        if match and entry.is_file() and os.access(entry, os.X_OK):
            found.append((_version_key(match.group(1)), entry))
    return [path for _, path in sorted(found, reverse=True)]


class OmnigraphInstallFailed(RuntimeError):
    """The installer declined to put a binary in place, and said why.

    ★ RAISED SO THE STEP THAT ASKED FOR THE INSTALL IS THE STEP THAT FAILS.
    Every path below used to print its reason and return, so a workflow step
    running `install_omnigraph(dry_run=False)` exited 0 with the refusal buried
    in its log. The refusal then resurfaced ten tests later as `RuntimeError:
    omnigraph binary not found. Install via: witan-code setup` — which reads as
    a broken test environment rather than as a supply-chain check doing exactly
    its job, and cost real time to trace on 2026-08-20.

    A moved `edge` tag is the common cause and the one worth naming: the digest
    check catching it is the system working, and it should look like it.
    """


def install_omnigraph(dry_run: bool = False, *, strict: bool = True) -> None:
    """Fetch the pinned omnigraph release into ``~/.local/bin/``.

    Skips the download when a binary is already present and reports the
    pinned version via ``--version``, so re-running always converges on the
    current pin without refetching an already-correct binary.

    ``strict`` (the default) raises :class:`OmnigraphInstallFailed` when no
    binary ends up installed. Pass ``strict=False`` to keep the old
    print-and-return behaviour.

    ★ THE DEFAULT IS THE STRICT ONE ON PURPOSE. The callers that most need the
    failure are the seven workflow steps invoking this through `python -c`, and
    they cannot pass an argument without being edited — so the default has to
    be the loud one or they keep swallowing it. The two callers that legitimately
    want to continue are `witan setup` and `witan code setup`, which are
    interactive, ask for several unrelated things in one run, and would
    otherwise abort before writing config.toml and the agent bundles over a
    binary the user can install separately. Those two opt out explicitly.

    NOT AN ERROR EITHER WAY: an unsupported platform, and a binary already at
    the pinned version. Neither is a failure to install — the first is a
    platform this installer does not build for (witan works fine with an
    omnigraph put on PATH by other means), and the second is the converged
    state re-running is supposed to reach.

    A BINARY NEWER THAN THE PIN IS LEFT IN PLACE, and that is a refusal like
    any other, so ``strict`` raises it. A newer binary may already have stamped
    local stores with a storage format the pinned one refuses, and the stamp
    can't be undone, so replacing it would leave those stores unopenable until
    someone noticed. Deleting the binary and re-running is the way to install
    the pin anyway.
    """
    _download_omnigraph(default_install_path(), dry_run, strict=strict)


def _preserve_outgoing(dest: Path, version: str | None, console) -> None:
    """Set the outgoing binary aside as ``omnigraph-<version>`` beside ``dest``.

    Copied rather than moved: the copy runs *before* the atomic replace, and a
    move would leave the user with no working ``omnigraph`` at all in the
    window between the two, or permanently if the replace then failed.

    ★ EVERY PREVIOUS VERSION IS KEPT. Nothing is pruned here, and that is
    deliberate — an earlier revision of this function swept all but the newest,
    on the reasoning that a store has exactly one writer. True per store, and
    irrelevant: there are many stores. witan-code keeps one ``<slug>.omni`` per
    repository, each migrated only when someone next opens that repo. Upgrade
    across two format versions while a repo lies untouched and its store is two
    releases behind — so the sweep would delete the only binary able to export
    it, permanently, with no warning and no way back.

    The cost of not pruning is disk (these binaries are ~220 MB each) bounded
    by how many format versions a machine traverses, which is small. The cost
    of pruning is unrecoverable data. Retiring old copies is safe only once
    every store is known migrated, which this function cannot know and should
    not guess.

    Best-effort: failing to set the old binary aside must not abort an
    otherwise-working upgrade, so an ``OSError`` here warns and returns rather
    than raising. The user is left exactly where they were before this
    function existed, which is survivable; a failed install is not.
    """
    if not version or version == _OMNIGRAPH_VERSION or not dest.is_file():
        return
    keep = dest.with_name(f"omnigraph-{version}")
    try:
        shutil.copy2(dest, keep)
        keep.chmod(0o755)
    except OSError as exc:
        console.print(
            f"  [yellow]omnigraph[/yellow] — could not set v{version} aside "
            f"({exc}); `witan migrate storage` will need it passed by hand"
        )
        return
    console.print(f"  [dim]omnigraph[/dim] — previous v{version} kept at {keep}")


def _download_omnigraph(dest: Path, dry_run: bool, *, strict: bool = True) -> None:
    try:
        from rich.console import Console
    except ImportError as exc:  # pragma: no cover - depends on install extras
        raise RuntimeError(
            "the omnigraph installer needs `rich` for its progress output; "
            "install it via the witan-core[cli] extra (both servers already "
            "depend on rich, so this only bites a bare witan-core install)."
        ) from exc

    console = Console()

    def refuse(markup: str, plain: str) -> None:
        """Print the reason as before, then raise it unless the caller opted out.

        Two texts rather than one: the console gets Rich markup, and the
        exception must not — a `[red]` in an exception message is noise in a
        traceback and, worse, is swallowed whole by anything that renders it
        through Rich (`witan setup`'s own console does).
        """
        console.print(markup)
        if strict:
            raise OmnigraphInstallFailed(plain)

    # Read once and carry it: this is both the skip check and, further down,
    # the name the outgoing binary is set aside under. Re-reading after the
    # download would be reading the *new* binary.
    installed = _installed_version(dest)
    if installed == _OMNIGRAPH_VERSION:
        console.print(
            f"  [dim]omnigraph[/dim] — {dest} already at v{_OMNIGRAPH_VERSION}, skipping"
        )
        return
    if installed is not None and _version_key(installed) > _version_key(
        _OMNIGRAPH_VERSION
    ):
        # Earlier releases replaced it with their older pin, so a witan-core
        # pinned to 0.13 put 0.13 back over 0.14, which then refused every
        # store 0.14 had stamped format 16.
        consequence = (
            f"It may have stamped local stores with a storage format "
            f"v{_OMNIGRAPH_VERSION} can't open, and that can't be undone. "
            f"Upgrade witan to use it, or delete {dest} and re-run to install "
            f"v{_OMNIGRAPH_VERSION} anyway."
        )
        refuse(
            f"  [yellow]omnigraph[/yellow] — {dest} is v{installed}, newer than "
            f"this witan's pin v{_OMNIGRAPH_VERSION}; leaving it in place. "
            f"{consequence}",
            f"{dest} is omnigraph v{installed}, newer than the pinned "
            f"v{_OMNIGRAPH_VERSION}; not replacing it. {consequence}",
        )
        return

    key = (platform.system().lower(), platform.machine().lower())
    asset = _OMNIGRAPH_ASSETS.get(key)
    if asset is None:
        console.print(
            f"  [yellow]omnigraph[/yellow] — no pre-built binary for"
            f" {key[0]}/{key[1]}; install manually"
        )
        return

    url = (
        f"https://github.com/ModernRelay/omnigraph/releases/download"
        f"/{_OMNIGRAPH_RELEASE_TAG}/{asset}"
    )
    console.print(
        f"  downloading omnigraph {_OMNIGRAPH_RELEASE_TAG} "
        f"(expected v{_OMNIGRAPH_VERSION}) …"
    )

    if dry_run:
        console.print(f"  [green]omnigraph[/green] → {dest} [dim](dry-run)[/dim]")
        return

    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_dest = dest.with_name(dest.name + ".tmp")
    try:
        extracted = False
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / asset
            try:
                with (
                    urllib.request.urlopen(url, timeout=60) as resp,
                    open(archive, "wb") as fh,
                ):
                    fh.write(resp.read())
            except Exception as exc:  # noqa: BLE001
                refuse(
                    f"  [red]omnigraph download failed[/red] ({exc}); install manually",
                    f"omnigraph download failed: {exc}",
                )
                return
            # ★ VERIFY BEFORE EXTRACTING, and refuse rather than warn. Nothing
            # checked these bytes before this: the installer put whatever the
            # URL returned onto a developer's PATH. On a moving tag it is also
            # the only thing tying the binary to the build this repo was tested
            # against — see _OMNIGRAPH_ASSET_SHA256.
            expected = _OMNIGRAPH_ASSET_SHA256.get(asset)
            if expected is None:
                refuse(
                    f"  [red]omnigraph[/red] — no pinned checksum for {asset}; "
                    "refusing to install an unverified binary",
                    f"no pinned checksum for {asset}; refusing to install an "
                    "unverified binary. Add its digest to "
                    "_OMNIGRAPH_ASSET_SHA256.",
                )
                return
            actual = hashlib.sha256(archive.read_bytes()).hexdigest()
            if actual != expected:
                refuse(
                    f"  [red]omnigraph checksum mismatch[/red] for {asset}\n"
                    f"    expected {expected}\n    got      {actual}\n"
                    f"  The '{_OMNIGRAPH_RELEASE_TAG}' tag has moved, or the "
                    "download was corrupted. Refresh the pinned digest "
                    "deliberately — do not install this.",
                    f"omnigraph checksum mismatch for {asset}: expected "
                    f"{expected}, got {actual}. The "
                    f"'{_OMNIGRAPH_RELEASE_TAG}' tag has moved, or the download "
                    "was corrupted. Refresh the pinned digest in "
                    "witan_core/omnigraph_install.py deliberately — do not "
                    "install this.",
                )
                return
            with tarfile.open(archive) as tf:
                for member in tf.getmembers():
                    if member.name.split("/")[-1] == "omnigraph" and not member.isdir():
                        f = tf.extractfile(member)
                        if f:
                            tmp_dest.write_bytes(f.read())
                            extracted = True
                        break
        if extracted:
            tmp_dest.chmod(0o755)
            # Before the replace, never after: `replace` is what destroys the
            # old binary, and after it there is nothing left to preserve.
            _preserve_outgoing(dest, installed, console)
            tmp_dest.replace(dest)
            console.print(f"  [green]omnigraph[/green] → {dest}")
        else:
            refuse(
                "  [red]omnigraph[/red] — binary not found in archive; "
                "install manually",
                f"no omnigraph binary inside {asset}; the release asset layout "
                "changed.",
            )
    except OmnigraphInstallFailed:
        # Already reported by `refuse`; re-wrapping it in the catch-all below
        # would bury the specific reason under a generic "download failed".
        raise
    except Exception as exc:  # noqa: BLE001
        refuse(
            f"  [red]omnigraph download failed[/red] ({exc}); install manually",
            f"omnigraph install failed: {exc}",
        )
    finally:
        tmp_dest.unlink(missing_ok=True)
