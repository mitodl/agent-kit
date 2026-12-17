# AGENTS.md

## Project Overview

A shared toolkit of AI agent utilities for the mitodl team: reusable skills,
custom agent definitions, MCP server configurations, and sample agent configs.
The primary artifact is a catalog of `SKILL.md` files, plus MCP server
registrations, installed declaratively via
[`agent-config-kit`](./packages/agent-config-kit/README.md) (`agent-kit`) and
this repo's [`agent-config.toml`](./agent-config.toml) manifest.

## Repository Layout

```text
skills/          # Reusable skills (SKILL.md per skill), organized by category
  python/        # uv, cyclopts CLI conventions
  dagster/       # dg-based code location structure
  infrastructure/ # Pulumi IaC, Vault K8s auth
  containers/    # Docker image builds with uv
  workflow/      # validate-before-commit, skill authoring
  process/       # GitHub issues/PRs/RFCs, standup, dependency management
custom-agents/   # Agent definitions for Claude Code and GitHub Copilot
mcp/             # MCP server install helpers and config snippets
  servers/witan/         # Graph-structured memory MCP server (Python)
    ui/                  # Its web UI (TypeScript/Vite) -- built into witan/ui_dist,
                         # shipped inside the wheel, NOT independently versioned
  servers/witan-code/    # Tree-sitter code-graph MCP server (Python)
  servers/toolhive-swe/  # ToolHive SWE MCP config (per-tier: ci/qa/prod)
packages/        # Standalone, independently-versioned Python libraries
  agent-config-kit/      # Cross-agent MCP/skill/hook registration library
  agent-kit/              # PyPI meta-package (ol-agent-kit): agent-config-kit[cli] + witan + witan-code
  witan-vscode/           # VS Code extension (mitol.witan, TypeScript): the witan language-server
                          # client; npm, not uv; Marketplace + Open VSX via publish-witan-vscode.yml
configs/         # Sample / reference agent configurations
docs/            # The witan-context documentation site (Zensical -> Read the Docs)
  getting-started/  # Tutorials (handwritten)
  guides/           # How-to (mostly MIRRORED from the packages by bin/gen_docs.py)
  reference/        # GENERATED from live code by bin/gen_docs.py -- never edit
  explanation/      # Architecture, memory model, coordination, ADRs
  internals/        # Historical design docs and implementation specs
```

## Dev Setup

No build step for skills — they are plain Markdown. For the MCP servers:

```bash
cd mcp/servers/witan && uv sync
cd mcp/servers/witan-code && uv sync
```

Install the git hooks (`prek`, pinned in the root `pyproject.toml` and locked in `uv.lock`):

```bash
uv sync                 # installs the pinned prek
uv run prek install -f  # -f replaces a pre-commit git hook if one is installed
```

## Key Commands

| Command | Purpose |
|---------|---------|
| `uv tool install 'agent-config-kit[cli]'` | Install the `agent-kit` CLI |
| `agent-kit apply agent-config.toml` | Install all MCP servers/skills into every detected platform |
| `agent-kit apply agent-config.toml --profile <name>` | Install just one profile's skills (+ `universal`) |
| `agent-kit validate agent-config.toml` | Check for drift between the manifest and on-disk config |
| `agent-kit profiles agent-config.toml` | List profiles and their resolved entry counts |
| `uv run prek run --all-files` | Run all hooks (`prek.toml`), as CI's `prek` check does |
| `just test-all` (alias `just test`) | Run every workspace package's tests, each isolated, all in parallel |
| `just test-agent-activity` | Tests for the standalone `bin/` scripts under `tests/bin` (not a workspace package): `bin/agent_activity_index.py`, the monthly Agent Activity Index published to GitHub Pages by `.github/workflows/agent-activity.yml`, and `bin/check_omnigraph_image.py`, which `.github/workflows/omnigraph-cli-s3.yml` runs against the built omnigraph-server image |
| `just test-witan-core` / `test-witan-council` / `test-witan-code` / `test-agent-config-kit` / `test-ol-agent-kit` | Run one package's tests in isolation (`*args` forwards to pytest, e.g. `just test-witan-council -k merge`) |

CI runs on push/PR: skill ZIP packaging (on tags), per-package tests, and the `autofix.ci` workflow
(`.github/workflows/autofix.yml`), whose `prek` job is the `prek` check. It runs every hook twice:
a fixing pass, then a pass that must converge. If a hook only needs to rewrite files, `autofix-ci[bot]`
pushes one commit to the PR and the check re-runs; a fix under `.github/` is refused, so run prek locally
for those. The workflow trusts its own copy in the PR, so review any `autofix.yml` diff as a change to the gate.

## Adding a Skill

1. Create `skills/<category>/<skill-name>/SKILL.md` with frontmatter:

   ```yaml
   ---
   name: your-skill-name
   description: >
     Use this skill when...  (triggers + what it does; max 1024 chars)
   license: BSD-3-Clause
   metadata:
     category: <category>
   ---
   ```

2. Add the skill to its category `README.md` table and to `skills/README.md`.
3. Register it in [`agent-config.toml`](./agent-config.toml)'s `[skills]` table (and the relevant `[profiles.*]` entry) so `agent-kit apply` picks it up.
4. Open a PR.

See [`skills/workflow/creating-skills/SKILL.md`](./skills/workflow/creating-skills/SKILL.md) for the full authoring guide.

## Conventions & Gotchas

- **Cite a spec or ADR section by what it says, not only its number.** The ADRs and design specs here number their decisions (D1, D2…) and sections (§7.2), which is fine inside the document. Anywhere else (a code comment, another doc, a PR, a task title), "spec §7.2" or "(D3, D4)" makes the reader open the file to learn what is meant. Name it and point at it: "the composite memory score (`graph-structured-memory-spec.md` § 7.2 Ranking formula)", or "ADR 0006's rule that only CI deletes shared-graph branches". New ADR and spec headings say what they decide (`### D3 — branch_delete on a shared graph is CI's alone`), so the name is there to cite. Existing bare references are fixed when the surrounding code is touched, not in a sweep.
- Skill `name` in frontmatter must exactly match the directory name.
- `description` is what the agent reads to decide when to load the skill — make it trigger-rich, not just a label.
- MD013 (line length) and MD033 (inline HTML) are disabled in markdownlint; long lines in code blocks are fine.
- `witan` MCP servers use `uv` exclusively — never `pip` directly.
- This repo is one `uv` workspace with a single shared `.venv` at the root (`packages/agent-config-kit`, `packages/agent-kit`, `packages/witan-core`, `mcp/servers/witan`, `mcp/servers/witan-code`) — running `uv sync --package X` then testing package Y against the same env risks cross-contamination (Y sees X's deps, or a stale build of a sibling you just edited). Use the `just test-*` recipes (`justfile`, repo root): each runs `uv run --isolated --package <name> --group test pytest <path>` in its own throwaway venv, so results can't leak between packages. `just test-all` runs all five concurrently via just's native `[parallel]` recipe attribute.
- **State that anyone reads back later lives in a durable store, not in process memory or the temp dir alone.** That covers audit records, logs, resolved config, and queued or in-flight work. Memory or `$TMPDIR` is fine for a cache in front of a durable store, or for state that is cheap to re-derive (a throttle stamp, a repo/branch detection cache, a per-actor client object). Every deploy replaces the witan pod (old and new overlap during a rollout), so anything else is gone on the next rollout. The precedents to follow: queued writes for an unreachable deployment go to `$XDG_DATA_HOME/witan/journal` (`witan_core/remote/journal.py`), not tmp, and the workflow-session file (`witan/session_state.py`) is a client-side pointer to a record that lives in the graph, which a deployed server never writes.
- **Tests never touch the machine they run on.** Every package's rootdir `conftest.py` loads `testsupport/hermetic.py` (repo root), which redirects `HOME`, the XDG dirs, the witan state files and both graph stores into a throwaway directory, clears the ambient `WITAN_*` selectors, and pins the terminal width — **at import time, not in a fixture**, because importing `witan.server` creates a graph and that happens during collection, before any fixture body runs. A suite that needs one of those values sets it itself; a suite that does not must not inherit yours. The one deliberate exception is `PATH`, which keeps its entry for the real `~/.local/bin` so the omnigraph binary stays findable — a binary is a tool, not state. A `pytest_sessionfinish` hook reports anything that reached the real home anyway: a warning locally (your machine may legitimately be writing there from another session), a failure on CI, inferred from `CI` rather than set per-workflow. Override with `AGENT_KIT_STRICT_HERMETICITY=1|0`. **A new package needs its own rootdir `conftest.py`** — nothing else will supply one, and without it the suite runs against your real home.
- **The witan UI is a build output that ships in the Python wheel.**
  `mcp/servers/witan/ui/` builds to `mcp/servers/witan/witan/ui_dist/`, which
  git ignores; `artifacts` in that package's `pyproject.toml` declares it into
  the sdist and the wheel. It sits at the `[tool.hatch.build]` level, not on
  the wheel target alone, because `uv build` builds the wheel FROM the sdist,
  so a path the sdist drops never reaches the wheel. (Hatch resolves
  `.gitignore` from the package directory, and the repo-root entry is written
  anchored, so the declaration is not what makes the bundle ship *today* — it
  is the correct declaration and becomes load-bearing as soon as anyone adds a
  `.gitignore` under `mcp/servers/witan/`.) The failure mode is silent: hatch
  omits a missing `artifacts` path without complaint, so `witan-ui.yml`'s
  `packaging` job and `publish-witan.yml` both assert `witan/ui_dist/` is in
  the built wheel. Three places build the bundle: `witan-ui.yml` on PRs,
  `publish-witan.yml` before `uv build`, and `docker/witan.Dockerfile`'s
  `ui-builder` stage. **The node version is pinned twice** and nothing asserts
  the two agree: `mcp/servers/witan/ui/.node-version` has the exact version
  and both workflows read it, while the Dockerfile's `NODE_VERSION` arg tracks
  the major line. Bumping across a major means bumping both.
- Skills are distributed as ZIPs on GitHub releases (tagged `v*`) — the publish workflow handles this automatically.
- Each publishable package (`agent-config-kit`, `mcp/servers/witan`, `mcp/servers/witan-code`, `packages/agent-kit`, `packages/witan-core`) carries a `[tool.bumpversion]` config and a `[tool.scriv]` config, plus its own `changelog.d/` fragment directory. The VS Code extension (`packages/witan-vscode`) releases the same way with its version in `package.json`, `just bump`'s copy in `.bumpversion.toml` and scriv's config in `changelog.d/scriv.ini`; `0.0.0` there means never released, and its publish workflow skips it. Changelogs are written incrementally, not at release time: **`just changelog <package>`** (e.g. `just changelog witan-core`) creates a fragment file in `changelog.d/` for a single change, named with a timestamp/author/branch so parallel branches never edit the same line of `CHANGELOG.md` — that per-file shape is what replaced the version/changelog drift `check-versions` exists to catch. Fill in whichever category section applies and commit the fragment alongside the change; it does not need a version yet. Cut a release with **`just bump <package> patch|minor|major`** (repo root), then commit and push to `main`; each package's `publish-*.yml` workflow tests, builds, publishes to PyPI, and tags the release automatically whenever its `pyproject.toml` version line changes. `just bump` refuses to run if `changelog.d/` has no pending fragments, then bumps the version (wrapping the pinned `uvx bump-my-version@1.8.7`) and folds every fragment into `CHANGELOG.md` under that version (wrapping the pinned `uvx scriv@1.8.2 collect`), deleting them — so the changelog and the version are written together, by the same command, and cannot drift apart. Commit `pyproject.toml`, `CHANGELOG.md`, the now-empty `changelog.d/` **and `uv.lock`** together — the lockfile records workspace member versions and moves with the bump (a witan-council bump also rewrites `docker/witan.Dockerfile`'s `WITAN_VERSION`, the image's version label, so commit that too). `just check-versions` asserts version/bumpversion-config/CHANGELOG (and the witan image label) agree and runs in CI on every PR touching a `pyproject.toml`, `CHANGELOG.md` or `docker/witan.Dockerfile`. **If a change adds a `witan_core` symbol AND a caller of it in `witan`/`witan-code`, raise that server's `witan-core>=X` floor in the same change** — the workspace resolves `witan-core` by path, so the new symbol imports fine everywhere except an external `pip install`, which then fails at import rather than at use. `just check-core-floor` is what catches that: it installs each server's wheel into a clean venv with `witan-core` pinned to exactly its declared floor and imports every module, and it runs in CI on every PR touching either server or `witan-core`. `packages/agent-kit`'s `dependencies` on `agent-config-kit[cli]`/`witan-council`/`witan-code` are open-ended floors (no upper bound), so a new release of any of the three is picked up by a fresh install without `ol-agent-kit` itself needing a release.

## Further Reading

- [`README.md`](./README.md) — Quick Start for installing/applying `agent-kit`
- [`packages/agent-config-kit/README.md`](./packages/agent-config-kit/README.md) — `agent-kit` manifest schema and command reference
- [`skills/README.md`](./skills/README.md) — full skill catalog with descriptions
- [`mcp/README.md`](./mcp/README.md) — MCP server structure and available servers
- [`mcp/servers/witan/README.md`](./mcp/servers/witan/README.md) — witan graph-memory server
- [`mcp/servers/witan/ui/README.md`](./mcp/servers/witan/ui/README.md) — the witan web UI and how its bundle is packaged
- [`custom-agents/README.md`](./custom-agents/README.md) — agent definitions for Claude/Copilot
- [`docs/`](./docs/) — the **witan-context** documentation site (set up to publish on Read the Docs once that project is registered). `docs/reference/` is GENERATED and `docs/guides/` is mostly MIRRORED from the packages — do not hand-edit either; run `just docs-gen` and commit. `just docs-check` gates this in CI, and `just docs-serve` previews locally. Historical specs live in `docs/internals/`.
