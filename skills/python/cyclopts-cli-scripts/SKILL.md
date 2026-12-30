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

Write every CLI with `cyclopts` (5 or later), not `argparse`, `click`, `typer`
or bare `sys.argv`.

A tool that people will keep using belongs in the organization's command. At MIT
Open Learning that is `ol`, built on [gerefa](https://github.com/mitodl/gerefa).
Each repo declares its own commands in `pyproject.toml`, and `ol` runs them in
that repo's environment from any directory. Don't add new tools to `bin/`: nobody
finds them there, and each one ends up with its own login and flags.

## Decide what it is

- A command, if the organization has a gerefa distribution such as `ol`, people,
  pipelines or agents will keep using the tool, a repo owns it, and it uses
  something `ol` provides (being found and run from anywhere, environments,
  credentials).
- A one-time script, if it is done after it has run. Keep it out of `ol`, use
  `cyclopts` with [inline dependencies](https://docs.astral.sh/uv/guides/scripts/),
  and delete it when the job is finished.
- Part of a pipeline or image, if it runs only in CI or inside a cluster. Keep it
  there. The rest of this skill doesn't apply to it.
- Anything else, including any tool in an organization with no gerefa
  distribution: write an importable module, expose it with `[project.scripts]`,
  and follow [Write it](#write-it), skipping what `ol` provides. If no repo owns
  the tool, settle that first.

## Look for an existing command first

Run `ol commands` (`--json` for the details). Extend a command that already does
most of the job instead of adding a second one. If `ol` isn't installed:

```sh
uv tool install \
  --with "gerefa @ git+https://github.com/mitodl/gerefa#subdirectory=packages/gerefa" \
  "ol-cli @ git+https://github.com/mitodl/gerefa#subdirectory=packages/ol-cli"
```

`ol` lists only the repos it finds checked out, and names the ones it can't find.
Many older tools aren't declared yet, so search the repo too.

## Declare it in the repo that owns it

Put the code in an importable module in the repo's CLI package, e.g.
`src/my_tools/cli/prune_images.py`, not in a loose file. The project needs a
`[build-system]` that installs the package, and a current `uv.lock`. Then add an
entry to the `pyproject.toml` at the repo root:

```toml
[tool.gerefa.commands."image prune"]
run = "my_tools.cli.prune_images:app"
help = "Delete images that nothing uses"
effect = "destructive"
```

- `effect` is `read`, `write` or `destructive`. Use `destructive` for anything
  that deletes or overwrites what it can't put back.
- `project = "src/my_tools"` is needed when the code has its own `pyproject.toml`
  below the root. `ol` reads only the root file, and says nothing about entries
  anywhere else.
- `env` says which environments the command accepts, e.g.
  `env = { mode = "single", allowed = ["qa", "production"], default = "qa" }`.
  Leave it out if the command has none.
- `credentials` names the ones it needs, e.g. `credentials = ["warehouse"]`. Each
  must be in the distribution's `registry.toml`.

The [gerefa README](https://github.com/mitodl/gerefa/blob/main/packages/gerefa/README.md)
has every key and the variables a command receives.

## Name it by what it acts on

The name is an existing group, then the action: `ol pr where`, not
`ol where-is-my-pr`. The groups, and the repos that can add to each, are in the
distribution's `registry.toml`
([`ol`'s](https://github.com/mitodl/gerefa/blob/main/packages/ol-cli/src/ol_cli/registry.toml)).
A new group, or a new repo for a group, needs a PR to that file.

## Write it

```python
"""Delete images that nothing uses."""

import json
import subprocess
import sys
from typing import Annotated

import cyclopts

COULD_NOT_RUN = 2

app = cyclopts.App()


@app.default
def prune_images(
    repository: str,
    *,
    apply: Annotated[bool, cyclopts.Parameter(negative="")] = False,
    as_json: Annotated[bool, cyclopts.Parameter(name="--json", negative="")] = False,
) -> None:
    """Delete a repository's images that no tag, image index or deployment uses.

    :param repository: The image repository to clean up.
    :param apply: Delete them. Without this, only list them.
    :param as_json: Print the result as JSON.
    """
    try:
        images = find_unused_images(repository)
        if apply:
            delete_images(repository, images)
    except (FileNotFoundError, subprocess.CalledProcessError) as error:
        # The helpers run programs with text=True, so this isn't bytes.
        reason = getattr(error, "stderr", None) or error
        print(f"Can't prune {repository}: {reason}", file=sys.stderr)
        sys.exit(COULD_NOT_RUN)
    if not apply:
        print("Preview only. Add --apply to delete.", file=sys.stderr)
    if as_json:
        print(json.dumps({"images": images, "applied": apply}))
    else:
        print("\n".join(images))
```

- Output: `--json` prints one JSON document on stdout, with everything the
  readable output says. Logs, progress and warnings go to stderr.
- Exit codes: 0 for success, 1 when a check found a problem, 2 for a usage error
  or a run that couldn't finish. An uncaught exception exits 1, which reads as a
  finding, so catch the failures you expect (a missing tool, an API error) and
  exit 2. cyclopts 5 exits 2 for bad arguments. cyclopts 4 exits 1, so upgrade a
  project that still uses it.
- Destructive commands change nothing unless the caller passes `--apply`. Define
  that flag in the command. `ol` can't enforce the preview, so test that nothing
  changes without the flag.
- Environment: don't define `--env`, `--from` or `--to`, or hardcode hostnames.
  `ol` handles those options before the command runs. Read `GEREFA_ENV` (or
  `GEREFA_ENV_FROM` and `GEREFA_ENV_TO` in `pair` mode) and the endpoints in
  `GEREFA_CONTEXT`.
- Credentials: declare them and read the variables `ol` sets. Never write a new
  Vault or browser login. `ol status` lists the ones `ol` has, e.g. `vault`, which
  sets `VAULT_ADDR` and `VAULT_TOKEN`. If yours isn't there, reuse the login the
  repo already has and leave `credentials` out.

## Check it

1. Test the function in the repo's own suite. Include a test that imports the
   module named in `run`, so moving the module fails CI.
2. Make `ol` use your branch. It looks for a folder with the repo's exact name, so
   from a worktree with another name it would run the main checkout instead and
   the check would mean nothing. Link the worktree under the right name:

   ```sh
   scratch="$(mktemp -d)"
   ln -s "$(git rev-parse --show-toplevel)" "$scratch/<repo name>"
   export OL_WORKSPACE_ROOT="$scratch"
   ```

   A path for the repo under `repos` in `~/.config/ol/config.toml` overrides
   this. If there is one, tell the user instead of editing it.

3. From a directory outside the repo, run `ol commands` and `ol image prune --help`.
4. Run a `read` command, or a destructive one without `--apply`, once as it is and
   once with `--json | jq .`, against a non-production environment. Don't run a
   `write` command or `--apply` to test it unless the user asked for that change.
