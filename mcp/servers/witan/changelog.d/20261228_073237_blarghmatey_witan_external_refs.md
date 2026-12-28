### Added

- External references ([ADR 0014](https://github.com/mitodl/agent-kit/blob/main/mcp/servers/witan/docs/adr/0014-tracker-sync.md)). `task_create`, `task_update`, `workflow_project_create` and `workflow_project_update` take `tracker_url`, the issue or other URL a record is the work for, as a single http(s) URL. One issue links to one record; a web link may be shared. `tracker_url=""` on an update removes the link, and a removed or replaced item stops syncing unless another record still holds it. `external_uri`/`github_issue` naming that item is emptied on removal and takes the new URL on replacement. The two task tools also take `change_urls`, the pull requests that deliver the task. `live_pr`, the context hook and the run prompts read both, `live_pr` adds `live_prs` when there are several, and `task_list`, `task_ready`, `task_for_branch` and `workflow_project_list` return them for records that have them.
- `witan migrate external-refs` carries `external_uri` and `github_issue` over to the new fields. Records sharing a web link are all linked. A shared issue goes to the only project naming it, else the only live record, and the choice is printed (`--dry-run` previews). One neither rule settles is listed and the command exits non-zero until `--keep <url>=<slug>` picks. `external_uri` and `github_issue` keep working. `witan migrate merge` and `migrate external-refs` report any issue linked to two records and exit non-zero. A merge now writes projects the target already holds as fenced mutations, as it does tasks.

- `witan migrate merge` keeps the target's issue links and `ExternalRef` sync state, and lists each incoming link it did not make.

### Notes

- The `council` graph's schema gains `ExternalRef`, `ProjectComment` and new fields on tasks, projects and task comments. A local store applies it on start. For a deployment, roll the omnigraph-server image before the witan image.
