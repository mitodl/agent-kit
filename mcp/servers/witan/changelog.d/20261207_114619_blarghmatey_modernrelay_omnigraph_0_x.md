### Changed

- The `witan` and `omnigraph-server` images bake omnigraph 0.17.1 and label
  storage format 18 (`edu.mit.ol.omnigraph.internal-schema`), still serving
  from 14. Deployed graphs keep their format: 0.17 never stamps an existing
  graph 18, and `omnigraph upgrade` converts only standalone graphs. A graph a
  0.17 `cluster apply` creates is born at 18, which a 0.16 image cannot open,
  so rolling back to 0.16 after one is created strands it. The HTTP contract
  stays 0.14, and upstream requires the bundled CLI and the server to move
  together. Under 0.17.1 a graph the caller holds no permission on answers
  403, not 0.17.0's 404, so witan-code still reports a policy gap as an
  unreadable graph rather than a missing one.
