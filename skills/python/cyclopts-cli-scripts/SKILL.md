---
name: cyclopts-cli-scripts
description: >
  Write Python command-line tools with cyclopts and put them where people will
  find them. Use this skill when creating or moving any CLI, developer utility
  or script, when adding an `ol` command or a `[tool.gerefa.commands]` entry,
  or when about to add a file to bin/ or scripts/. Covers when a tool should be
  an `ol` command rather than a script, how the owning repo declares it, how to
  name it, --json, exit codes, --apply previews and credentials. Use cyclopts,
  not argparse, click, typer or bare sys.argv.
license: BSD-3-Clause
metadata:
  category: python
---

# Command-line tools with cyclopts

Write every CLI with `cyclopts`, not `argparse`, `click`, `typer` or bare
`sys.argv`.

A tool that people will keep using belongs in the organization's command. At MIT
Open Learning that is `ol`, built on [gerefa](https://github.com/mitodl/gerefa).
Each repo declares its own commands in `pyproject.toml`, and `ol` runs them in
that repo's environment from any directory. Don't add new tools to `bin/`: nobody
finds them there, and each one ends up with its own login and flags.

## Decide what it is

- A command, if all three are true: people, pipelines or agents will use it, a
  repo owns it, and it uses something `ol` provides (being found and run from
  anywhere, environments, credentials).
- A one-time script, if it is done after it has run. Keep it out of `ol`, use
  `cyclopts` with [inline dependencies](https://docs.astral.sh/uv/guides/scripts/),
  and delete it when the job is finished.
- Neither, if it runs only in CI or inside a cluster. Keep it with the pipeline
  or image that runs it. The rest of this skill doesn't apply to it.

If the repo's organization has no gerefa distribution, still write an importable
module and follow the output, exit code and preview rules below. Expose it with
`[project.scripts]`.

## Look for an existing command first

Run `ol commands` (`--json` for the details). Extend a command that already does
most of the job instead of adding a second one.

## Declare it in the repo that owns it

Put the code in an importable module in the repo's CLI package, e.g.
`src/my_tools/cli/prune_branches.py`, not in a loose file. The project needs a
`[build-system]` that installs the package, and a current `uv.lock`. Then add an
entry to its `pyproject.toml`:

```toml
[tool.gerefa.commands."org prune-branches"]
run = "my_tools.cli.prune_branches:app"
help = "Delete branches whose PR has merged"
effect = "destructive"
```

- `effect` is `read`, `write` or `destructive`. Use `destructive` for anything
  that deletes or overwrites what it can't put back.
- `env` says which environments the command accepts. Leave it out if the command
  has none.
- `credentials` names the credentials it needs from the registry.

The [gerefa README](https://github.com/mitodl/gerefa/blob/main/packages/gerefa/README.md)
has every key and the variables a command receives.

## Name it by what it acts on

The name is an existing group, then the action: `ol pr where`, not
`ol where-is-my-pr`. `ol --help` lists the groups. Each group also lists the
repos that can add to it. A new group, or a new repo for a group, needs a PR to
the distribution's `registry.toml` (`packages/ol-cli` in mitodl/gerefa for `ol`).

## Write it

```python
"""Delete branches whose PR has merged."""

import json
import sys
from typing import Annotated

import cyclopts

app = cyclopts.App()


@app.default
def prune_branches(
    repo: str,
    *,
    apply: Annotated[bool, cyclopts.Parameter(negative="")] = False,
    as_json: Annotated[bool, cyclopts.Parameter(name="--json", negative="")] = False,
) -> None:
    """Delete the branches whose PR has merged.

    :param repo: The repo to clean up, as owner/name.
    :param apply: Delete them. Without this, only list them.
    :param as_json: Print the result as JSON.
    """
    branches = find_merged_branches(repo)
    if apply:
        delete_branches(repo, branches)
    else:
        print("Preview only. Add --apply to delete.", file=sys.stderr)
    if as_json:
        print(json.dumps({"branches": branches, "applied": apply}))
    else:
        print("\n".join(branches))
```

- Output: `--json` prints one JSON document on stdout, with everything the
  readable output says. Logs, progress and warnings go to stderr.
- Exit codes: 0 for success, 1 when a check found a problem, 2 for a usage error
  or a run that couldn't finish. An uncaught exception exits 1, which reads as a
  finding, so catch the failures you expect (a missing tool, an API error) and
  exit 2. cyclopts 5 exits 2 for bad arguments, cyclopts 4 exits 1.
- Destructive commands change nothing unless the caller passes `--apply`. Define
  that flag in the command. `ol` can't enforce the preview, so test that nothing
  changes without the flag.
- Environment: read `GEREFA_ENV` and the endpoints in `GEREFA_CONTEXT`. Don't
  define `--env` (`ol` handles it before the command runs) or hardcode hostnames.
- Credentials: declare them and read the variables `ol` sets. Never write a new
  Vault or browser login. If the credential isn't in the registry, add it there.

## Check it

1. Test the function in the repo's own suite. Include a test that imports the
   module named in `run`, so moving the module fails CI.
2. From a directory outside the repo, run `ol <group> <name> --help`, then the
   command itself, then the command with `--json | jq .`. `ol` runs the checkout
   under its workspace root, so point `OL_WORKSPACE_ROOT` at the folder that holds
   your branch's checkout.
