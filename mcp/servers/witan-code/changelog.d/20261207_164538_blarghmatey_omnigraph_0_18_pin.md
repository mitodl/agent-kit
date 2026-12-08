### Changed

- `witan-code reindex --rebuild` also rebuilds a local code graph that omnigraph 0.18 opens but cannot search (a full-text index an older release built) or whose branch view it cannot open (one 0.17 created). It rebuilt only a graph that failed to open.
- `witan-code setup` reports each local code graph that needs that rebuild under the omnigraph it just installed. It changes nothing itself.
