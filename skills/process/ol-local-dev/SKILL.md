---
name: ol-local-dev
description: >
  Work safely in ol-infrastructure's local-dev environment: the k3d cluster
  (kube context `local-dev`) that Tilt and Pulumi run, serving mit-learn,
  mitxonline, learn-ai, Open edX and the rest at `*.mit.test`. Use whenever a
  task runs tests, management commands or scripts in an app pod, reads pod or
  Tilt logs, logs in to a `*.mit.test` site, seeds data, changes per-developer
  config, or finds the cluster or Tilt down — and whenever work happens in a git
  worktree of an app (running its backend tests with test-in-pod.py, serving its
  frontend in a wtN.learn.mit.test slot with frontend-slot.py, cleaning up).
  Covers what to confirm before touching the developer's stack, `tilt trigger`'s
  destructive side, kubectl exec targets, and keeping docker compose out of it.
license: BSD-3-Clause
metadata:
  category: process
---

# Working in local-dev

**Repository:** [`mitodl/ol-infrastructure`](https://github.com/mitodl/ol-infrastructure), directory `local-dev/`. Paths like `local-dev/scripts/…` are relative to the developer's ol-infrastructure checkout, which sits next to their app checkouts: Tilt finds `mit-learn`, `mitxonline` and the rest as its siblings (or under `MITOL_WORKSPACE_ROOT`). If you can't find it, ask.

[`local-dev/README.md`](https://github.com/mitodl/ol-infrastructure/blob/main/local-dev/README.md) is the reference for every command and URL. This skill does not restate it. It holds what the README doesn't: the rules that keep an agent from breaking a stack someone else is using, and where to look for each task.

## The stack is the developer's

One cluster serves everything, the developer is usually using it while you work, and other agent sessions may be using it too.

**If the developer has said the stack is yours for this work** ("restart local-dev as needed", common while working on local-dev itself), the confirmations below don't apply for that session: start, stop, restart, recreate, trigger and fix as the work needs, and say what you did. Without that, follow them.

- **Confirm before you start, stop, restart or recreate any of it**: `start.sh`, `stop.sh`, `teardown.sh`, `setup.sh`, `k3d cluster start|stop`, `tilt up|down`, deleting or restarting pods.
- **When something looks broken, wait a little, then report; don't fix it by restarting.** Pods mid-rollout, crash-looping containers and a gateway answering 502 usually recover on their own within a few minutes, since Kubernetes restarts containers and finishes rollouts by itself. Wait for that with a bounded check of about five minutes (`kubectl rollout status --timeout=5m`, or a loop with that limit), not indefinitely. If it hasn't recovered, tell the developer what you saw (pod status, recent events, the failing log lines) and the README troubleshooting entry that matches, and keep working on what doesn't need the cluster. A cluster that is stopped or empty is often deliberate (mid-teardown, mid-recreate): ask before starting it.
- **Know what `tilt trigger` does to a resource before you run it.** On a `seed-*` or `kc-*` resource it re-runs the command; that is how the README runs seeds. On `local-infra-core` and `local-infra-apps` it re-runs `pulumi up` across the shared services or every app, and `prune-docker` is a break-glass cleanup that can orphan running containers: confirm before either. On anything that deploys Kubernetes objects it is a force update: Tilt deletes the objects and applies them again. On a Pulumi-rendered app (mitxonline, learn-ai, mit-learn's Next.js) that is `pulumi destroy` plus `pulumi up`. `uncategorized` holds every YAML-applied app's ConfigMaps and Secrets, plus the `openedx` Namespace when Open edX is enabled; triggering it once deleted that namespace and its databases. Don't trigger `uncategorized` unless the stack is yours, and then only knowing it deletes that data.
- **Don't start Tilt from a shell that ends with your session** (a background command you launched, for one). Tilt stops when that shell does, and the cluster carries on with no file sync and no UI. `start.sh` ends by running Tilt in the foreground, so when the stack needs starting, ask the developer to run `start.sh` in their own terminal, even when the stack is yours.
- **Always pass `--context local-dev` to kubectl.** A bare `kubectl` goes to the current context, which can point at a deployed cluster. If a command needs any other context, stop and hand it to the developer.
- **Confirm before switching the branch of, or editing, a main checkout, unless the developer asked for it.** Tilt builds and syncs from the main checkouts, so their branch is what the stack serves. In the ol-infrastructure main checkout the same goes for the stack's own definition, half-finished edits included: a save under `local-dev/infra/modules/` or to a `local-dev/infra/*/__main__.py` runs `pulumi up` on the shared services within seconds, and a save to a Pulumi-rendered app's definition (`local-dev/apps/<app>/pulumi/`, `src/ol_infrastructure/applications/<app>/`, or the shared `src/ol_infrastructure/components/services` and `lib`) re-applies that app and restarts its pods. Do your own work in a worktree (see [Worktrees](#worktrees)). The exception is the developer's per-app config files (see the Tasks table): the stack reads them from the main checkout only, so changing config means editing them there, after confirming. When you are asked to switch, check `git status` first and leave the developer's uncommitted work where it is.
- **Keep scratch files out of a synced checkout.** Tilt copies new files in an app checkout into its pods. Put scratch output in your scratch directory or a worktree.
- **Run app commands in the cluster, not in docker compose.** When the app runs in local-dev, its tests, migrations and management commands go through `kubectl exec`, even where the app repo's `AGENTS.md` still documents `docker compose run`. docker or compose is still fine for tooling that is not one of the apps, such as an OpenAPI generator container or a one-off image build.
- **The app pods are shared.** The developer's browser, other sessions' commands and your own all run in the same pod, under a small memory limit (mitxonline's is 1Gi unless the developer raised it). A second Django process or a parallel pytest run gets the pod OOM-killed, which loses everyone's in-flight work and everything under its `/tmp`. Run suites with `test-in-pod.py` (below), not in the app pod.
- **Never delete a stuck node, PV or PVC to "unstick" it, and never clean up disk with `docker system prune`, `docker volume rm` or `docker rm` on a `k3d-*` container.** Postgres keeps its only copy of the data in a volume of one node's container (README "Disk Management" covers safe cleanup). This holds even when the stack is yours. The README troubleshooting entries "`kubectl exec` fails with a 502" and "k3s exits with `failed to find interface with specified node ip`" recover a stuck node without losing data (`heal-exec.sh`, `docker restart` of the node): follow them when the stack is yours, and otherwise report the problem and point the developer at them.

## Tasks

| Task | How | More |
|------|-----|------|
| Run a command in an app | `kubectl --context local-dev -n <namespace> exec deploy/<deployment> -c <container> -- <command>` | The Django web deployments are in the `APP_NAMESPACE`/`APP_DEPLOY` tables at the top of `local-dev/scripts/seed.sh`; `kubectl --context local-dev -n <namespace> get deploy` lists the rest (Celery workers, Next.js) |
| Run a script in an app | Pipe it in: `kubectl … exec -i deploy/<deployment> -c <container> -- python manage.py shell < script.py` | |
| Run tests | `local-dev/scripts/test-in-pod.py`, from a worktree or the main checkout: its own pod, so it can't OOM-kill the app's (mitxonline and mit-learn, which must be running from the image Tilt builds from their checkout). For the other apps, run one test file at a time, without `-n`, in the app pod through `kubectl exec`, as the README shows | README "Run tests"; [Worktrees](#worktrees) |
| Frontend tests, typecheck, lint | On the host, from the checkout | README "Run tests" |
| Read logs | `kubectl --context local-dev -n <ns> logs deploy/<deployment> -c <container>`, or Grafana at `https://grafana.mit.test` | README "Access logs" |
| Check Tilt | `tilt get uiresource <name> -o jsonpath='{.status.updateStatus} {.status.runtimeStatus}'`, `tilt logs <name>` | |
| Seed data | `tilt trigger seed-<name>`, `local-dev/scripts/seed.sh --list`, or the management command through `kubectl exec` | README "Seeding Data" |
| Log in | Seeded users from README "Test accounts" | [Logging in](#logging-in) |
| Change an app's env or secrets | The developer's gitignored `local-dev/apps/<app>/pulumi/Pulumi.Dev.yaml` (Pulumi-rendered apps) or `app-env.local.yaml` (YAML-applied apps), never the tracked manifests. Saving either restarts the app's pods within seconds, so confirm first | README "Local Configuration Overrides" |
| Turn on a mit-learn feature flag | With a PostHog key configured, in PostHog for the user you test as. Without one (the default), the flag takes its env default: `NEXT_PUBLIC_FEATURE_<flag>: "True"` under `nextjs:env_vars` in the Next.js stack file, which is a config change to confirm first | `local-dev/apps/mit-learn-nextjs/pulumi/Pulumi.Dev.yaml.example` |
| Something is broken | README "Troubleshooting" first; most failures have an entry | |

Running commands:

- **Target `deploy/<name>`, not a pod name.** Tilt replaces pods on rebuilds, so a pod name you looked up goes stale. Right after a rollout, `container not found` and gateway 502/503s are normal for a minute: wait with `kubectl rollout status --timeout=5m`, not a fixed sleep.
- **Use the pod's own environment.** Don't wrap the command in `env -i` or hand-built settings; the pod already has the database, cache and settings the app needs.
- **Files written in a pod stay there.** Tilt syncs host to pod only. Copy a generated file (an OpenAPI spec, say) back with `kubectl cp`, and run formatters on the host.
- **Confirm an OOM kill** with `kubectl --context local-dev -n <ns> get pod <pod> -o jsonpath='{.status.containerStatuses[*].lastState}'` (`reason: OOMKilled`) rather than reading it into exit code 137.
- **Don't keep a kubectl prefix in a string variable** (`K="kubectl --context local-dev …"; $K exec …`): zsh doesn't split it into words and runs a command named after the whole string. Use a shell function or write the command out.

## Logging in

Agents may log in to `*.mit.test` sites with the seeded test users from the README; `.test` never resolves publicly, so those credentials only ever reach the local stack. Drive the browser with Playwright (the `screenshot-pr` skill, where it's installed, has a login script that verifies the session). What trips logins up:

- Keycloak asks for the username and the password on separate pages, and a first login can add required-action pages (profile, email) before returning to the app.
- mit-learn's login starts at `https://api.learn.mit.test/login`, not `learn.mit.test/login`.
- mit-learn and mitxonline hold separate sessions. Being signed in to one says nothing about the other; check each with its own `users/me` endpoint.

## Worktrees

The pods only ever see the main checkouts, so code in a worktree reaches the stack only through two scripts. The workflow, including creating and locking the worktree, dependencies and cleanup, is in [references/worktrees.md](references/worktrees.md):

- Backend tests from a worktree: `local-dev/scripts/test-in-pod.py`.
- A mit-learn worktree's frontend at `https://wt1.learn.mit.test` to `wt4`: `local-dev/scripts/frontend-slot.py`.
