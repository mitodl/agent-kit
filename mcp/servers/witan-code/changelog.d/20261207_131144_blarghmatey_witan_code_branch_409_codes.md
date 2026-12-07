### Fixed

- A branch view that an interrupted `branch create` or `branch delete` left half made no longer stops the reaper. On a format-18 graph (omnigraph 0.17) such a view is still listed, but every read, write and `commit list` on it answers 409 `branch_not_ready` or `branch_deleted` until a `branch delete` ends it. The reaper's survey raised on the first one and abandoned the whole graph's sweep. It now selects these views for deletion whatever their age, and the report says why.
- Indexing into a half-made view on a local store deletes the view, creates it again from `main` and carries on. On a shared graph the user cannot delete it, so the index fails as before and the reaper removes the view on its next sweep. A bridge view that is missing (reaped) or half made (deleted on a local store) under a repo view that already existed makes the run re-parse the whole checkout, because the bridge view forked from `main` again would otherwise keep `main`'s bindings for every file the content-hash skip passes over. The reaper ages a local half-made view again under the store's write lock before deleting it, and spares one an indexer has created again since the survey.
- `ensure_branch` tells a duplicate `branch create` apart by omnigraph's `branch_exists` code on a format-18 graph, and stops retrying a name that overlaps a live branch in the `/` hierarchy. The message match stays for the CLI, whose writes carry no code, and format-17 graphs still answer both 409s with `conflict`, which the existing re-list handles.

### Changed

- Requires witan-core 0.63, for `OmnigraphError`.
