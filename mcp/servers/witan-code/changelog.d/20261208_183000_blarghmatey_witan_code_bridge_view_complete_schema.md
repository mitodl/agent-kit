### Added

- A `ViewComplete` node in the bridge schema, one row per branch view keyed by the view's name, and a `view_complete` query in `bridge.gq` that reads it. Nothing writes it yet. It ships a release ahead of the writer that ends a branch write's load with it, as `ExternalUse` did, because a load carrying a type the `code-bridge` graph lacks fails the whole bridge write. The omnigraph-server image (the schema) and the witan image (the query) built from this release have to be deployed before that writer is released.

### Fixed

- The first branch run after a local bridge takes a schema change no longer leaves main's bindings on the branch's bridge view for the files the branch changed. The migration drops the bridge's views (or recreates the bridge, when the change cannot be applied in place), and it ran inside the bridge write, after the run had already skipped those files by the repo view's hashes. It now runs before that hash read (`bridge.migrate_local`), so the run finds its bridge view missing and re-parses the whole checkout (`bridge.view_lost`), an edit-hook batch included. When that early migration fails, the run re-parses the whole checkout too, since the migration in the bridge write may still drop the view.
- A bridge schema change no longer drops every local code store's views along with the bridge's. A branch whose code view was dropped too came back as a new branch, so an edit-hook batch, often the first run after an upgrade, indexed only its own files and left both views on `main`'s data for the rest of the branch's changes until the next full index.
