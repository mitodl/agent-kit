### Added

- External references ([ADR 0014](https://github.com/mitodl/agent-kit/blob/main/mcp/servers/witan/docs/adr/0014-tracker-sync.md)). `task_create`, `task_update`, `workflow_project_create` and `workflow_project_update` take `tracker_url`, the issue or other URL a record is the work for, as a single http(s) URL, and one item links to one record. The two task tools also take `change_urls`, the pull requests that deliver the task. `live_pr` reads both, and adds `live_prs` when there are several.
- `witan migrate external-refs` carries `external_uri` and `github_issue` over to the new fields. When several records name one item it lists them, links none and exits non-zero until `--keep <url>=<slug>` picks one. `external_uri` and `github_issue` keep working.

### Notes

- The `council` graph's schema gains `ExternalRef`, `ProjectComment` and new fields on tasks, projects and task comments. A local store applies it on start. For a deployment, roll the omnigraph-server image before the witan image.
