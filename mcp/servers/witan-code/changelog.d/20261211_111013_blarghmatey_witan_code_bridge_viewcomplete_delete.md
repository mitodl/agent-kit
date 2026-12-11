### Added

- `bridge.gq` gains `delete_view_complete`, which deletes a branch view's `ViewComplete` row. Nothing calls it yet. A later release runs it first in a branch write's purge, so a view whose load fails after that purge commits reads as lost and the next run re-parses the whole checkout, instead of skipping the purged files with their bindings missing. A served client runs the server's copy of `bridge.gq`, so the witan image from this release (which bundles the query; the omnigraph-server image carries only schemas) has to reach QA and Production before the release that calls it.
