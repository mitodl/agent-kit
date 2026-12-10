### Added

- `witan task new` and `witan task edit <tk-slug>` open a compose-style terminal
  editor for tasks: type, priority, status, repo, assignee, tags, link, parent
  and blocked-by fields above a large description pane. `Ctrl-S` saves, `F2`
  edits the description in `$EDITOR`, `Esc` cancels. An edit writes only the
  fields you changed, re-links the parent and blockers through `task_link`, and
  asks whether to reload or overwrite when the task changed since you opened it.
  A server refusal keeps your text on screen, and unsaved work is autosaved as a
  draft under `$XDG_STATE_HOME/witan/drafts`. It goes through the same dispatch
  as the rest of the CLI, so it works against a deployed witan, including the
  offline write journal. It needs a terminal and the new `tui` extra
  (`pip install 'witan-council[tui]'`); `task create` and `task update` are
  unchanged for scripts and agents.

### Notes

- Clearing an assignee or a repo is not possible from the editor, because
  `task_update` reads a blank value as "leave alone". The staleness check
  re-reads the task just before writing, so a write landing in between still
  wins; closing that gap needs an `if_updated_at` guard on `task_update`.
