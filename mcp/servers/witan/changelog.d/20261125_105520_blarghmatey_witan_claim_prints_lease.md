### Changed

- `witan task claim` prints the lease the server granted alongside the
  assignee, e.g. `(assignee=alice, lease 120 minutes)`. A lease that is not
  whole minutes is printed in seconds, as the `witan task run` prompt states
  it. The claim confirmations from `witan task run` and from a consolidated
  multi-task run print it the same way.
