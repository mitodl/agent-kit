### Added

- A `ViewComplete` node in the bridge schema, one row per branch view keyed by the view's name, and a `view_complete` query in `bridge.gq` that reads it. A branch write puts the row last in the load that carries its bindings, and bridge `main` never holds one.

### Changed

- The `code-bridge` graph has to carry the `ViewComplete` schema before this release indexes a branch into it, because a load carrying a type the graph lacks fails the whole bridge write. A client indexing through a deployed witan also reads `view_complete` from that server's copy of `bridge.gq`, and one older than this release lacks it, so the check answers that the view is not lost and a retry after a failed bridge load runs incrementally. Both the omnigraph-server image (the schema) and the witan image (the query) built from this release have to be deployed before it indexes a branch through them. A default-branch index writes bridge `main`, carries no row and is unaffected. A branch view written before this release has no row, so the next index of each such branch re-parses the whole checkout once.

### Fixed

- A served graph's bridge view that a run forked from `main` again and then failed to load makes the next run re-parse the whole checkout. A user cannot delete the view there, so before this the next run found it present and ran incrementally, and every file it skipped as unchanged kept whatever the failed run left on the view (`main`'s bindings and uses, less what its purge removed) until the file changed again. `bridge.view_lost` now treats a view without its `ViewComplete` row as lost, on a local store as well, so a forced run whose bridge write fails no longer deletes the view to force the next one (`bridge.drop_view` is gone).
