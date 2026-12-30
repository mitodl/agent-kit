### Added

- The Cedar bundles and the omnigraph-server renderer know a `witan-sync` group, whose actor `svc-witan-sync` can read and write the memory graph and nothing else (ADR 0014). Deploy the omnigraph-server image before provisioning that token: an older image refuses to boot on it.
