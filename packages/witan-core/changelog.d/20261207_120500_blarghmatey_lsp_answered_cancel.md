### Fixed

- `witan lsp` no longer logs a warning when the editor cancels a request the
  server has already answered. The LSP spec has clients cancel requests whose
  answer they no longer need, and VS Code does so for hover and CodeLens as
  the cursor moves, so pygls's "Cancel notification for unknown message id"
  showed as an `[error]` line in a healthy session's witan output.
  `WITAN_LOG_LEVEL=debug` keeps it.
