### Added

- `_OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA` (19) declares the oldest format the pinned binary serves as a cluster graph. omnigraph 0.18 serves only a v5 ledger with a format-19 or later `main`, which `version --json` does not report, so both images label it as `edu.mit.ol.omnigraph.min-cluster-internal-schema` and `just check-omnigraph-pins` holds the labels to it.
- `witan_core.store_indexes`: `check_store_indexes` runs `index status` on every branch of a local store and reports the branches whose full-text indexes omnigraph 0.18 cannot search and the ones it cannot open (a branch 0.17 created with no native ref). `rebuild_full_text` rebuilds one branch's full-text indexes, and `upgrade_note` words the findings for `witan setup`.
- A client's `_FULL_TEXT_REBUILD_HINT` is appended to the full-text refusal on a local store, so the error names the witan command instead of the raw omnigraph one.

### Changed

- `witan setup` installs omnigraph 0.18.0 (tag `v0.18.0`). Its `omnigraph version --json` reports storage format 20, serving 14 to 20, and HTTP contract 0.14, so `_OMNIGRAPH_INTERNAL_SCHEMA` moves to 20 and the contract negotiation is unchanged. A local store at 16, 17 or 18 opens in place and keeps its format, but 0.18 refuses every full-text index an older release built, and cannot open a branch 0.17 created. `omnigraph upgrade` now converts to 19, not to the 20 a new store is born at.
- An HTTP 410 `snapshot_released` (a fork or merge naming a commit a cleanup released) is its own terminal kind, `SNAPSHOT_RELEASED`, raised as `OmnigraphError` with that code and a message to choose a retained commit or a branch head. It was a generic failure.
- A 409 `staged_object_expired` (a cleanup collected a write's staged files before it published) is retried as `RETRYABLE`. Its `retry` action had sent it to the admission-cap budget, which waits for a busy server that is not busy.
