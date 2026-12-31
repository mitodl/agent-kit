### Security

- A graph or GitHub token that cannot go in an HTTP header is refused with an
  error that does not quote it. Before, a token with a newline in it was quoted
  in the graph client's error.
- Console log tracebacks do not show frame locals, which can hold a token or
  key. JSON logs never did.

### Changed

- Whitespace around a graph or GitHub token is trimmed. A blank graph token,
  including an empty entry in the actor token map, is refused, and does not fall
  back to `OMNIGRAPH_BEARER_TOKEN`.
