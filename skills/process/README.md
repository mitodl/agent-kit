# Process Skills

Workflow skills for interacting with external services and developer processes
(GitHub, project management, etc.).

| Skill | Description |
|-------|-------------|
| [`create-ol-github-issue`](./create-ol-github-issue/SKILL.md) | Create mitodl GitHub issues using org standard templates |
| [`create-ol-pull-request`](./create-ol-pull-request/SKILL.md) | Create mitodl pull requests using the org's standard PR template, after an independent goal/security review and a claim audit |
| [`create-ol-rfc-discussion`](./create-ol-rfc-discussion/SKILL.md) | Write and post an RFC to mitodl/hq: an executive summary of a proposal plus real questions on what is still undecided |
| [`generate-standup`](./generate-standup/SKILL.md) | Generate and post a daily standup from GitHub activity to the mitodl/hq Check-ins discussion |
| [`screenshot-pr`](./screenshot-pr/SKILL.md) | Capture UI changes for a PR with a re-runnable Playwright script, each shot asserting on page content so a 5xx, an expired login or a stale build fails the run |
| [`dependency-updates`](./dependency-updates/SKILL.md) | Triage and apply dependency updates safely across Python, JS/TS, Helm, Apt, and database ecosystems, including emergency bumps blocked by a release-age cooldown |
| [`dependency-pruning`](./dependency-pruning/SKILL.md) | Audit dependencies to find unused ones to remove and underused ones to vendor or rewrite |
| [`github-issue-triage`](./github-issue-triage/SKILL.md) | Audit open GitHub issues to identify stale, completed, or superseded items by cross-referencing the codebase (parallel subagents where available, sequential batches otherwise) |
| [`github-pr-triage`](./github-pr-triage/SKILL.md) | Report your open PRs across GitHub (including upstream projects) or chosen orgs/repos in one command, grouped by whose move it is (ready to merge, unaddressed feedback, waiting on others, no human reviewer), and optionally act on them |
| [`address-pr-feedback`](./address-pr-feedback/SKILL.md) | Fetch, categorize, address, and resolve GitHub PR review feedback, with pagination for large/long-running PRs and a draft-only mode that posts nothing until approved |
| [`code-review`](./code-review/SKILL.md) | Review a diff, branch, path, or PR for correctness bugs, gaps against stated goals, security issues, and reuse/simplification/efficiency cleanups, with a verify-before-reporting pass and an optional skeptic pass that tries to refute each finding |
| [`renovate-security-triage`](./renovate-security-triage/SKILL.md) | Rank open Renovate PRs in your active repos by security urgency using advisory severity, CVSS, and EPSS (read-only) |
| [`deploy-verification`](./deploy-verification/SKILL.md) | Verify a merged config/infra change actually took effect — CD pipeline, pod rollout, running config, before/after metrics, and unintended-environment scope |
| [`run-canary-locally`](./run-canary-locally/SKILL.md) | Get a passing local run of the ol-infrastructure Playwright canaries, without risking the account lockout, and read a failed run's trace |
| [`add-canary-journey`](./add-canary-journey/SKILL.md) | Add a canary journey to an existing property, or onboard a new property into the canary fleet (two list edits) |
| [`ol-local-dev`](./ol-local-dev/SKILL.md) | Work in ol-infrastructure's k3d/Tilt local-dev without breaking the developer's stack: what to confirm first, `tilt trigger`'s destructive side, kubectl exec targets, logins, and a worktree's tests and frontend slot |
