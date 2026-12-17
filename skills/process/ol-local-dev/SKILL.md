---
name: ol-local-dev
description: >
  Work in ol-infrastructure's local-dev stack: the k3d cluster (kube context
  `local-dev`) that serves mit-learn, mitxonline, learn-ai, Open edX and more
  at `*.mit.test`. Use when a task runs tests, management commands or scripts
  in an app pod; reads pod or Tilt logs; logs in to a `*.mit.test` site; seeds
  data or changes per-developer config; finds the cluster or Tilt down; or
  works in a git worktree of an app (test-in-pod.py, frontend-slot.py). Covers
  what to confirm before touching a shared stack, what `tilt trigger`
  destroys, and why app commands go through `kubectl exec`, not docker compose.
license: BSD-3-Clause
metadata:
  category: process
---

# Working in local-dev

**Repository:** [`mitodl/ol-infrastructure`](https://github.com/mitodl/ol-infrastructure), directory `local-dev/`. Paths like `local-dev/scripts/…` are relative to the developer's ol-infrastructure checkout, which sits next to their app checkouts (or under `MITOL_WORKSPACE_ROOT`). If you can't find it, ask.

[`local-dev/README.md`](https://github.com/mitodl/ol-infrastructure/blob/main/local-dev/README.md) documents every command and URL. This skill holds only what it doesn't: rules for a stack others are using, and where to look for each task.

## The stack is shared

One cluster serves every app, built from the main checkouts. Expect others on it while you work: the session in those checkouts, sessions in worktrees, and the developer's browser. Whatever you restart, retrigger or reconfigure, you do to all of them.

- **Confirm before you start, stop, restart or recreate any of it** (`start.sh`, `stop.sh`, `teardown.sh`, `setup.sh`, `k3d cluster start|stop`, `tilt up|down`, deleting or restarting pods). A standing go-ahead ("restart local-dev as needed", common while working on local-dev itself) covers the session: act as the work needs and say what you did.
- **When something looks broken, wait, then report; don't restart it.** Rollouts and a gateway answering 502 usually settle within a few minutes, as does a container crash-looping while something it needs (Postgres, Keycloak, a migration) is still starting. One that keeps crashing with the same error won't recover on its own, and restarting won't help. Wait with a bounded check (`kubectl rollout status --timeout=5m`), then report the pod status, events, failing log lines and the matching README troubleshooting entry, and keep working on what doesn't need the cluster. A stopped or empty cluster is often deliberate: ask before starting it.
- **Know what `tilt trigger` does before you run it.** On `seed-*` and `kc-*` it re-runs the command (how the README seeds). On `local-infra-core` and `local-infra-apps` it re-runs `pulumi up` across the shared services or every app, and `prune-docker` can orphan running containers: confirm first. On anything that deploys Kubernetes objects it deletes and re-applies them, which for a Pulumi-rendered app (mitxonline, learn-ai, mit-learn's Next.js) is `pulumi destroy` plus `pulumi up`. `uncategorized` holds every YAML-applied app's ConfigMaps and Secrets and, with Open edX on, the `openedx` Namespace; triggering it once deleted that namespace and its databases. Never trigger it without a go-ahead.
- **Don't run Tilt from a shell that ends with your session.** Tilt dies with it, leaving the cluster with no file sync or UI. `start.sh` ends by running Tilt, so ask the developer to run it in their own terminal, even with a go-ahead.
- **Always pass `--context local-dev` to kubectl**: the current context can be a deployed cluster. Hand anything that needs another context to the developer.
- **Confirm before switching the branch of, or editing, a main checkout, unless asked.** The stack builds and syncs from them. In ol-infrastructure, a save to the stack's own definition applies within seconds, half-finished or not: `local-dev/infra/modules/` or `local-dev/infra/*/__main__.py` re-runs `pulumi up` on the shared services, and an app's definition (`local-dev/apps/<app>/pulumi/`, `src/ol_infrastructure/applications/<app>/`, the shared `src/ol_infrastructure/components/services` and `lib`) restarts its pods. Work in a [worktree](#worktrees) instead. The exception is per-app config (Tasks table), which the stack reads only from the main checkout: edit it there after confirming. When asked to switch, check `git status` and leave uncommitted work in place.
- **Keep scratch files out of app checkouts**: Tilt syncs new files into the pods.
- **Run app commands through `kubectl exec`, not docker compose**, even where the app's `AGENTS.md` says `docker compose run`. docker is fine for tooling that isn't an app (an OpenAPI generator, a one-off image build).
- **Don't add load to an app pod.** It serves everyone under a small memory limit (mitxonline's is 1Gi by default). A second Django process or a parallel pytest run OOM-kills it, losing everyone's in-flight work and its `/tmp`. Run suites with `test-in-pod.py`.
- **Never delete a stuck node, PV or PVC, or clean up disk with `docker system prune`, `docker volume rm` or `docker rm` on a `k3d-*` container**, even with a go-ahead: Postgres keeps its only copy of the data in a node container's volume. README "Disk Management" covers safe cleanup. Its troubleshooting entries "`kubectl exec` fails with a 502" and "k3s exits with `failed to find interface with specified node ip`" recover a stuck node safely: follow them with a go-ahead, otherwise point the developer at them.

## Tasks

| Task | How | More |
|------|-----|------|
| Run a command in an app | `kubectl --context local-dev -n <namespace> exec deploy/<deployment> -c <container> -- <command>` | Django deployments: the `APP_NAMESPACE`/`APP_DEPLOY` tables in `local-dev/scripts/seed.sh`; `get deploy` lists the rest |
| Run a script in an app | Pipe it in: `kubectl … exec -i deploy/<deployment> -c <container> -- python manage.py shell < script.py` | |
| Run tests | mitxonline and mit-learn (running from Tilt's image): `local-dev/scripts/test-in-pod.py`, from a worktree or the main checkout, in its own pod. Other apps: one test file at a time, without `-n`, in the app pod | README "Run tests"; [Worktrees](#worktrees) |
| Frontend tests, typecheck, lint | On the host, from the checkout | README "Run tests" |
| Read logs | `kubectl --context local-dev -n <ns> logs deploy/<deployment> -c <container>`, or Grafana at `https://grafana.mit.test` | README "Access logs" |
| Check Tilt | `tilt get uiresource <name> -o jsonpath='{.status.updateStatus} {.status.runtimeStatus}'`, `tilt logs <name>` | |
| Seed data | `tilt trigger seed-<name>`, `local-dev/scripts/seed.sh --list`, or the management command through `kubectl exec` | README "Seeding Data" |
| Log in | Seeded users from README "Test accounts" | [Logging in](#logging-in) |
| Change an app's env or secrets | The gitignored `local-dev/apps/<app>/pulumi/Pulumi.Dev.yaml` (Pulumi-rendered apps) or `app-env.local.yaml` (YAML-applied apps), never the tracked manifests. Saving restarts the app's pods: confirm first | README "Local Configuration Overrides" |
| Turn on a mit-learn feature flag | With a PostHog key, in PostHog for your test user. Without one (the default): `NEXT_PUBLIC_FEATURE_<flag>: "True"` under `nextjs:env_vars` in the Next.js stack file, a config change to confirm first | `local-dev/apps/mit-learn-nextjs/pulumi/Pulumi.Dev.yaml.example` |
| Something is broken | README "Troubleshooting" first; most failures have an entry | |

Running commands:

- **Target `deploy/<name>`, not a pod name**, which goes stale when Tilt replaces the pod. Right after a rollout, `container not found` and 502/503s are normal: wait with `kubectl rollout status --timeout=5m`, not a fixed sleep.
- **Use the pod's own environment**, without `env -i` or hand-built settings.
- **Files written in a pod stay there** (Tilt syncs host to pod only): `kubectl cp` them back and run formatters on the host.
- **Confirm an OOM kill** from `kubectl --context local-dev -n <ns> get pod <pod> -o jsonpath='{.status.containerStatuses[*].lastState}'` (`reason: OOMKilled`), not from exit code 137.
- **Don't keep a kubectl prefix in a string variable** (`$K exec …`): zsh runs the whole string as one command name. Use a shell function.

## Logging in

Agents may log in to `*.mit.test` sites with the README's seeded test users; `.test` never resolves publicly. Use Playwright (the `screenshot-pr` skill, where installed, has a login script that verifies the session). Watch for:

- Keycloak asks for username and password on separate pages, and a first login can add profile or email pages.
- mit-learn's login starts at `https://api.learn.mit.test/login`, not `learn.mit.test/login`.
- mit-learn and mitxonline hold separate sessions; check each with its own `users/me` endpoint.

## Worktrees

The pods see only the main checkouts, so worktree code reaches the stack through two scripts. [references/worktrees.md](references/worktrees.md) covers the workflow, including creating and locking the worktree, dependencies and cleanup:

- Backend tests from a worktree: `local-dev/scripts/test-in-pod.py`.
- A mit-learn worktree's frontend at `https://wt1.learn.mit.test` to `wt4`: `local-dev/scripts/frontend-slot.py`.
