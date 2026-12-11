### Fixed

- `witan --target <name>` now selects the store for local commands too. The
  in-process server builds its client from the config when it is first
  imported, which happens after the launcher reads `--target`, so a command
  such as `witan --target personal migrate storage` acted on the untargeted
  store. The launcher now exports the flag as `WITAN_TARGET`, which every
  later config read in the process sees. `witan setup`'s store-upgrade notes
  print `witan --target <name> migrate storage` instead of the
  `WITAN_TARGET=<name>` form.
- `witan setup` run with `WITAN_TARGET` set (or `--target`) reports the
  untargeted store's upgrade note again. The untargeted entry it checks
  resolved through `WITAN_TARGET` to the named target's store, so setup
  listed that store twice, kept one, and never named the untargeted one.
