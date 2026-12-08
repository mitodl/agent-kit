### Added

- A `ViewComplete` node in the bridge schema, one row per branch view keyed by the view's name, and a `view_complete` query in `bridge.gq` that reads it. Nothing writes it yet. It ships a release ahead of the writer that ends a branch write's load with it, as `ExternalUse` did, because a load carrying a type the `code-bridge` graph lacks fails the whole bridge write. The omnigraph-server image (the schema) and the witan image (the query) built from this release have to be deployed before that writer is released.

### Fixed

- The first branch run after a local bridge takes a schema change no longer leaves main's bindings on the branch's bridge view for the files the branch changed. The migration drops every bridge and repo view (or recreates the bridge, when the change cannot be applied in place), and it ran inside the bridge write, after the run had already skipped those files by the repo view's hashes. It now runs before the repo view is opened (`bridge.migrate_local`), so the run sees the dropped or recreated view and every file the branch changed is re-parsed.
