### Changed

- GitHub App signing and token fetch come from `witan_core.github_app`
  (witan-core 0.65.0, `github-app` extra). `joserfc` is no longer a direct
  dependency. `python -m witan_code.github_app` and its environment variables
  are unchanged.

### Security

- A failing `python -m witan_code.github_app` logs the error without a
  traceback, so credentials do not reach the job log.
- Refusals of a repository URI or API URL do not echo credentials in them.
- An API URL with userinfo is refused, including by `--check`.
