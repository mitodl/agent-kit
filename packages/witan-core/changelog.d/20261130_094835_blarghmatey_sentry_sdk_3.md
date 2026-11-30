### Changed

- The `sentry` extra now requires sentry-sdk 3. `configure_sentry` replaces the removed `send_default_pii=False` with a `data_collection` setting that keeps MCP tool inputs and outputs, user identity, HTTP bodies and sensitive stack-frame locals out of Sentry events, and leaves Sentry Logs off, since witan's logs already reach Loki through stderr.
