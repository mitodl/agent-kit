### Fixed

- `witan lsp` no longer logs a warning when the editor cancels a request the
  server has already answered. A client cancels requests whose answer it no
  longer needs, and VS Code's cancel can arrive after the answer went out, so
  pygls's "Cancel notification for unknown message id" showed as an `[error]`
  line in a healthy session's witan output. `WITAN_LOG_LEVEL=debug` keeps it.
