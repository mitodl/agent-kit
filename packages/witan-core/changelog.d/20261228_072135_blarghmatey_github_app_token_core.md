### Added

- `witan_core.github_app`: GitHub App JWT signing and installation token
  fetch, moved from `witan_code.github_app`. `from_env(prefix)` reads
  `<prefix>_ID`, `<prefix>_INSTALLATION_ID` and `<prefix>_KEY_FILE`, so each
  App has its own variables.
- A `github-app` extra carrying `joserfc` and `httpx2`.
