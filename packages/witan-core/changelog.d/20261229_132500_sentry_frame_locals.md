### Security

- `configure_sentry` no longer sends stack-frame local variables to Sentry. They
  were filtered by variable name, which let a bearer token held in a local called
  `value` or `headers` through. Events keep the stack trace and source lines.
