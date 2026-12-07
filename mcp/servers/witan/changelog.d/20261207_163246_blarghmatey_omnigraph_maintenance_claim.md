### Changed

- The maintenance window runs `optimize --claim` and `cleanup --claim`. A
  0.18 cluster server claims each graph's `main` writer epoch when it starts,
  and a direct command that holds no epoch is fenced ("writer fenced on
  branch 'main'") with nothing published, so without the flag every graph's
  maintenance fails on 0.18. The 0.17.1 CLI refuses `--claim`, so this needs
  the 0.18 image.
- The Cedar bundles grant `witan-admin` `branch_claim` on `main` on the
  memory, code and bridge graphs. 0.18 checks it for a direct command's
  `--claim`, and without it the window's commands are denied.
