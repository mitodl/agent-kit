# Working from a worktree

Tilt builds and syncs only the main checkouts, so nothing in a worktree reaches the app pods. Two scripts in ol-infrastructure's `local-dev/scripts/` bring a worktree to the stack without touching what the main checkout serves: `test-in-pod.py` for backend tests and `frontend-slot.py` for mit-learn's frontend. Both run from inside the worktree. `local-dev/README.md` documents their options and limits; this file is the order to use them in.

## 1. Create the worktree

Put it outside the main checkout, and lock it with a reason naming your session: the id your harness gives the session, plus a few words on the task. In the Claude desktop app the id is `$CLAUDE_CODE_HOST_SESSION_ID`, the same id its session list shows. For example:

```bash
git -C ~/dev/mit-learn worktree add --lock --reason "$CLAUDE_CODE_HOST_SESSION_ID: <task>" -b <branch> ~/dev/worktrees/<name> origin/main
```

`git worktree list -v` shows each lock's reason under its worktree, and `git worktree remove` refuses a locked worktree. Before using or removing a worktree you didn't create, check its lock: one that names another session belongs to that session, so ask instead of taking it over.

## 2. Install what the host tools need

- **Python:** `uv sync` in the worktree, for host tools such as ruff and mypy. Backend tests don't need it: `test-in-pod.py` installs the worktree's dependencies in its pod when `uv.lock` differs from the image's.
- **Node,** for frontend tests, typecheck and lint on the host: when the worktree's `yarn.lock` matches the main checkout's, macOS can clone each `node_modules` folder from the main checkout with `cp -Rc` (an APFS copy-on-write clone: seconds, and no extra disk). Otherwise, and on Linux, run `yarn install` in the worktree. Never symlink `node_modules`: some tools resolve through the link into the main checkout and fail to resolve modules.

A frontend slot installs its own dependencies and needs neither.

## 3. Backend tests

```bash
uv run <ol-infrastructure>/local-dev/scripts/test-in-pod.py -- <pytest arguments>
```

Paths are relative to the worktree's root. It starts a short-lived pod from the app's image, copies in the worktree's files (tracked and untracked, minus anything gitignored), runs pytest against the worktree's own databases and deletes the pod. README "Run tests → From a worktree" covers `-e` overrides, the databases and how many runs can go at once.

Don't copy a worktree into the running app pod instead: that pod serves the main checkout and is shared, and a test run there is what gets it OOM-killed.

## 4. Frontend checks

Jest, typecheck and lint run on the host from the worktree, as in the main checkout. When many failures trace back to one missing export or generated-client type, the `node_modules` is stale: reinstall before believing them.

## 5. See the UI (mit-learn)

```bash
uv run <ol-infrastructure>/local-dev/scripts/frontend-slot.py list         # which worktree each slot serves
uv run <ol-infrastructure>/local-dev/scripts/frontend-slot.py serve wt2    # prints the URL once it serves this worktree
```

- Use the printed `https://wtN.learn.mit.test` URL. `learn.mit.test` keeps serving the main checkout. For screenshots, give the `screenshot-pr` skill the slot URL as its base URL; login works as on `learn.mit.test`.
- Take a free slot. `serve` refuses a slot another worktree holds; don't `stop` someone else's slot to free it, ask.
- `serve` again after changes rebuilds the slot in place.
- The slot talks to the shared backend, which runs the main checkout's code. Backend changes in the worktree, such as a new endpoint or a migration, are not there; test those with `test-in-pod.py`.

## 6. Clean up

1. `frontend-slot.py stop wtN` for any slot you served.
2. `git worktree unlock <path>`, then `git worktree remove <path>`.

The databases `test-in-pod.py` created are dropped by later runs once their worktree is gone.
