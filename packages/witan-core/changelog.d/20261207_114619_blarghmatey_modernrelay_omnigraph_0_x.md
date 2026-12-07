### Changed

- `witan setup` installs omnigraph 0.17.1 (tag `v0.17.1`). Its
  `omnigraph version --json` reports storage format 18, serving 14 to 18, and
  HTTP contract 0.14, so `_OMNIGRAPH_INTERNAL_SCHEMA` moves to 18 and the
  contract negotiation is unchanged. An existing format-16 or format-17 store
  opens and is written in place and keeps its format, so nothing is rebuilt. A
  store 0.17 creates is born at 18, which 0.16 refuses, so going back to 0.16
  after `witan setup` creates a store means rebuilding that store.
