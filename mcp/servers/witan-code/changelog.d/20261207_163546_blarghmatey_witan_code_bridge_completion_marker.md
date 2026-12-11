### Changed

- A branch write ends its bridge load with the view's `ViewComplete` row, so it lands in the load's last batch, after every binding, symbol and use row. Bridge `main` never holds one. The `code-bridge` graph has to carry the `ViewComplete` schema, and a deployed witan the `view_complete` query, before this release indexes a branch through them: a load carrying a type the graph lacks fails the whole bridge write, and an older witan answers that the view is not lost, so a retry after a failed bridge load runs incrementally. Both shipped a release earlier. A default-branch index writes bridge `main`, carries no row and is unaffected. A branch view written before this release has no row, so the next index of each such branch re-parses the whole checkout once.

### Fixed

- A served graph's bridge view that a run forked from `main` again and then failed to load makes the next run re-parse the whole checkout. A user cannot delete the view there, so before this the next run found it present and ran incrementally, and every file it skipped as unchanged kept whatever the failed run left on the view (`main`'s bindings and uses, less what its purge removed) until the file changed again. `bridge.view_lost` now treats a view without its `ViewComplete` row as lost, on a local store as well, so a forced run whose bridge write fails no longer deletes the view to force the next one (`bridge.drop_view` is gone).

### Notes

- This covers a view forked again from `main`, which starts without the row. Nothing deletes the row yet, so a view that finished one write and then has a run whose purge commits and whose load fails still reads as complete, and the next run leaves the purged bindings missing until those files change.
