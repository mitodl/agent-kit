### Changed

- GitHub App signing and token fetch come from `witan_core.github_app`
  (witan-core 0.65.0, `github-app` extra). `joserfc` is no longer a direct
  dependency. `python -m witan_code.github_app` and its environment variables
  are unchanged.
