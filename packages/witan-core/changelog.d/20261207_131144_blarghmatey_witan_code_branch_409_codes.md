### Added

- `OmnigraphError`, a `RuntimeError` carrying omnigraph's error `code` (e.g. `branch_exists`, `branch_not_ready`), raised where the retry loop gives up on a failure it has no more specific type for. The code comes from the HTTP error body's disposition, or from the JSON error object a CLI read prints. A CLI write prints prose with no code (0.17.1), so `code` is `None` there. Callers that caught `RuntimeError` are unaffected.
