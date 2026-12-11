# Changelog

All notable changes to `witan-code` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/) (pre-1.0:
a MINOR bump may include breaking changes).

<!-- scriv-insert-here -->

## [0.39.0] - 2026-12-11

### Added

- Calls through a generated OpenAPI client are endpoint consumers. A TypeScript/JavaScript `receiver.method()` call counts when `receiver` is an instance built with `new` from a class imported out of an `@mitodl/` package (any `/vN` subpath), either in the same file or in the file a relative named import brings it from (mit-learn's hooks importing `programEnrollmentsApi` from `clients.ts`). Such a call holds no path, so both sides are keyed on the operation: `key_norm` is `op:<client package>:<operation>`, with the operation lowercased and stripped of non-alphanumerics so the spec's `v3_program_enrollments_list` and the client's `v3ProgramEnrollmentsList` match, and `sub_kind` is `operation`. Each OpenAPI spec provides every operation with an `operationId` once per client package of its repo: `@mitodl/<package name>-api-axios`, plus each `npm:` entry in `witan-code.toml`'s `provides`. The client package is part of the key because operationIds repeat across providers (`users_me_retrieve` is in both mit-learn's and mitxonline's specs). The rows join on exact `key_norm`, so they form precise Stage-2 edges whichever repo is indexed first. A call's confidence is the file's endpoint-consumer score plus 0.3, and a repo's calls to its own client stay under the edge cutoff through the self-provided penalty.
- `code_interface_consumers("endpoint", <path>)` and `code_cross_repo_impact` also return the client calls of the operations a spec serves at that path, read through the new `operation_bindings_for_path` query in `bridge.gq`. Two repos' specs can serve the same path (mit-learn and mitxonline both serve `/api/v0/users/me` as `users_me_retrieve`), so each `code_interface_consumers` row found this way carries `operation_providers`, the repos whose spec serves its operation. A deployed witan older than this release lacks the query, so through one these answer for the path alone and log a warning.

- `bridge.gq` gains `delete_view_complete`, which deletes a branch view's `ViewComplete` row. Nothing calls it yet. A later release runs it first in a branch write's purge, so a view whose load fails after that purge commits reads as lost and the next run re-parses the whole checkout, instead of skipping the purged files with their bindings missing. A served client runs the server's copy of `bridge.gq`, so the witan image from this release (which bundles the query; the omnigraph-server image carries only schemas) has to reach QA and Production before the release that calls it.

### Changed

- A branch write ends its bridge load with the view's `ViewComplete` row, so it lands in the load's last batch, after every binding, symbol and use row. Bridge `main` never holds one. The `code-bridge` graph has to carry the `ViewComplete` schema, and a deployed witan the `view_complete` query, before this release indexes a branch through them: a load carrying a type the graph lacks fails the whole bridge write, and an older witan answers that the view is not lost, so a retry after a failed bridge load runs incrementally. Both shipped a release earlier. A default-branch index writes bridge `main`, carries no row and is unaffected. A branch view written before this release has no row, so the next index of each such branch re-parses the whole checkout once.

- `INDEX_VERSION` is 4, so each repo's next index of its default branch re-parses every file and writes its generated-client calls.

### Fixed

- A served graph's bridge view that a run forked from `main` again and then failed to load makes the next run re-parse the whole checkout. A user cannot delete the view there, so before this the next run found it present and ran incrementally, and every file it skipped as unchanged kept whatever the failed run left on the view (`main`'s bindings and uses, less what its purge removed) until the file changed again. `bridge.view_lost` now treats a view without its `ViewComplete` row as lost, on a local store as well, so a forced run whose bridge write fails no longer deletes the view to force the next one (`bridge.drop_view` is gone).

### Notes

- This covers a view forked again from `main`, which starts without the row. Nothing deletes the row yet, so a view that finished one write and then has a run whose purge commits and whose load fails still reads as complete, and the next run leaves the purged bindings missing until those files change.

## [0.38.0] - 2026-12-08

### Added

- A `ViewComplete` node in the bridge schema, one row per branch view keyed by the view's name, and a `view_complete` query in `bridge.gq` that reads it. Nothing writes it yet. It ships a release ahead of the writer that ends a branch write's load with it, as `ExternalUse` did, because a load carrying a type the `code-bridge` graph lacks fails the whole bridge write. The omnigraph-server image (the schema) and the witan image (the query) built from this release have to be deployed before that writer is released.

### Fixed

- The first branch run after a local bridge takes a schema change no longer leaves main's bindings on the branch's bridge view for the files the branch changed. The migration drops the bridge's views (or recreates the bridge, when the change cannot be applied in place), and it ran inside the bridge write, after the run had already skipped those files by the repo view's hashes. It now runs before that hash read (`bridge.migrate_local`), so the run finds its bridge view missing and re-parses the whole checkout (`bridge.view_lost`), an edit-hook batch included. When that early migration fails, the run re-parses the whole checkout too, since the migration in the bridge write may still drop the view.
- A bridge schema change no longer drops every local code store's views along with the bridge's. A branch whose code view was dropped too came back as a new branch, so an edit-hook batch, often the first run after an upgrade, indexed only its own files and left both views on `main`'s data for the rest of the branch's changes until the next full index.

## [0.37.0] - 2026-12-08

### Changed

- Requires witan-core 0.63, for `OmnigraphError`.

- `witan-code reindex --rebuild` also rebuilds a local code graph that omnigraph 0.18 opens but cannot search (a full-text index an older release built) or whose branch view it cannot open (one 0.17 created). It rebuilt only a graph that failed to open.
- `witan-code setup` reports each local code graph that needs that rebuild under the omnigraph it just installed. It changes nothing itself.

### Fixed

- A branch view that an interrupted `branch create` or `branch delete` left half made no longer stops the reaper. On a format-18 graph (omnigraph 0.17) such a view is still listed, but every read, write and `commit list` on it answers 409 `branch_not_ready` or `branch_deleted` until a `branch delete` ends it. The reaper's survey raised on the first one and abandoned the whole graph's sweep. It now selects these views for deletion whatever their age, and the report says why.
- Indexing into a half-made view on a local store deletes the view, creates it again from `main` and carries on. On a shared graph the user cannot delete it, so the index fails as before and the reaper removes the view on its next sweep. A bridge view that is missing (reaped) or half made (deleted on a local store) under a repo view that already existed makes the run re-parse the whole checkout, because the bridge view forked from `main` again would otherwise keep `main`'s bindings for every file the content-hash skip passes over. The reaper ages a local half-made view again under the store's write lock before deleting it, and spares one an indexer has created again since the survey.
- `ensure_branch` tells a duplicate `branch create` apart by omnigraph's `branch_exists` code on a format-18 graph, and stops retrying a name that overlaps a live branch in the `/` hierarchy. The message match stays for the CLI, whose writes carry no code, and format-17 graphs still answer both 409s with `conflict`, which the existing re-list handles.

## [0.36.0] - 2026-12-07

### Added

- The indexer records each use of a name imported from a shared package namespace (today `mitol.*`, the namespaces package consumers are extracted for) whose module is not a file of the repo, as `ExternalUse` rows in the bridge: every load of the name (a call, a base class, a constant), with its line and enclosing symbol. A reindex replaces a re-parsed file's uses, and a full-repo index drops the uses of a file that left the repo.
- `code_find_references` on a definition in a shared package namespace also returns its uses in other indexed repos (at most 200), matched by its module path and by the parent package that re-exports it (`mitol.common.utils.now_in_utc` as well as `mitol.common.utils.datetime.now_in_utc`). A package's name for a definition counts only when the package's `__init__` re-exports it from that submodule. The language server's references therefore cross repos, and hovering a definition's own line names its uses in repos no workspace folder has open. This replaces the 0.34.0 limit of references to the definition's own repo. When the bridge cannot answer the uses read (a bridge or deployment from before `ExternalUse`), references log a warning and return the definition repo's own rows.
- The indexer writes an `Imports` edge from a Python package's `__init__` to each definition it re-exports from one of its own submodules: a `from .sub import name` or `from pkg.sub import name` at the top level of the `__init__` (not inside a function, `if` or `try`) (an `as` alias to another name is not followed, since the edge cannot carry it), or `from .sub import *`. A star import takes the submodule's public top-level definitions when it declares no `__all__`, the names of a single literal `__all__ = [...]` when it does, and nothing for any other `__all__` (`+=`, a computed value). As at runtime, whatever binds a name last wins: a later import, a star import of another module of the repo, or a definition in the `__init__`. `importing_files` in `code_read.gq` reads them. Before this, `Imports` edges only linked a file to its own definitions.

- `code_find_references` takes an optional `consumer_branches` (`{repo URI: git branch}`). Each repo named there whose branch has a bridge overlay has its uses of the definition read from that overlay instead of from the view the definition's repo is read at, before the 200-row cap. The language server passes the branch of every workspace folder on a non-default branch, so Find References on a library definition lands on the line a consumer's feature branch has, rather than the default branch's line. An overlay is a copy of bridge main from when the branch was first indexed, so one forked before main had the repo's uses lists them only in files the branch has re-indexed since. Against a deployment older than this release, which refuses the argument, the language server reads the references again without it.

### Changed

- `INDEX_VERSION` is 3, so each repo's next index of its default branch re-parses every file and writes its uses and re-exports. The `code-bridge` graph has to carry the `ExternalUse` schema (0.35.0) before this release indexes into it, because a load carrying a type the graph lacks fails the whole bridge write. A branch index through a deployed witan older than this release still writes its bindings and uses, but deletes uses in every re-parsed file rather than only where some are stored, and a full-repo index leaves the uses of a file that left the repo carrying no package binding, because that server lacks the new `external_use_files` query.

### Fixed

- Indexing a repo's default view no longer leaves a re-parsed file's symbols and edges missing while the run is in progress. The indexer used to delete each changed file's rows and then load them again, so readers of a shared graph saw those files empty until the load committed, which on a `--force` run or the first CI run after an `INDEX_VERSION` bump was every file of the graph. The default view now loads first, then reads what the changed files held before the run (their symbols and outgoing edges, and the `Calls`, `References` and `Imports` edges that re-linked files point into them) and deletes only what the new parse no longer produces. The content hashes of a run that has rows to prune are committed after the prune, so a run that dies in between parses those files again next time. Files that left the repo are still purged before the load. Branch views still delete first, since their per-edit runs would pay the extra reads. The new reads and deletes are in `code_read.gq` and `delete.gq`.

## [0.35.0] - 2026-11-24

### Added

- An `ExternalUse` node in the bridge schema, one row per use of a name imported from another repo's package namespace (repo, file, line, enclosing symbol, full dotted target, language), with `bridge.gq` queries to insert one, purge a file's rows by (repo, file), and look rows up by a list of targets. Nothing writes or reads it yet. The `code-bridge` graph has to take this schema before any witan-code release writes the node, because a load carrying a type the graph lacks fails the whole bridge write.

- The language-server plugin declares `code_repo_dependencies`, so the host can relay the web UI's Bridge tab reads for an editor webview. Against a witan-core from before the relay it is left out and the plugin loads as before.

## [0.34.0] - 2026-11-23

### Added

- The code features of the witan language server (ADR 0012): a callers lens on each function, method and class and a cross-repo impact lens on each symbol with interface bindings (both resolved lazily, with `witan.listCallers` and `witan.listCrossRepoImpact` returning the rows behind them); hover on an env var, endpoint, package or service binding listing its providers and consumers; definition across indexed repos and references within the definition's repo, with a location in a repo no workspace folder has checked out named in the hover instead; and one Information diagnostic when the folder's repo or branch has no index. It also resolves a position to a symbol id for witan-council's symbol-scoped features. Every read passes the folder's repo and current checkout branch, and a folder on the repo's default branch reads the main view. A definition not in the folder's own repo is looked up in the other open repos at their checkout branches, and at main only in repos no folder has open.
- `code_interface_bindings_in_file(path, repo, branch)` lists one file's interface bindings with their kind, key and line.
- `code_find_references` takes `branch`, like `code_callers`.
- `server.use_config(..., follow_checkout=False)` detaches the in-process server from its cwd checkout: a read that names no repo fans out, one that names no branch reads main, and a path is relativised against its own checkout rather than the cwd's.

### Changed

- Requires witan-core 0.60.0.

### Fixed

- Hovers from the language-server plugin escape `/`, `@`, `&` and the rest of ASCII punctuation in keys, paths and repo URIs, through witan-core 0.60.1's `escape_markdown`. Requires witan-core 0.60.1.

## [0.33.0] - 2026-11-20

### Added

- `CodeFile.index_version: I32?` in `code-schema.pg`, for recording which indexer version wrote a file's rows. Nothing writes or reads it yet. It ships ahead of the indexer change that uses it so that every store has the field before any client writes it. On omnigraph 0.15 `schema plan` and `cluster plan` both report it as one supported `add_property` step.

- `witan-code lsp` starts the same witan language server as `witan lsp` (ADR 0012), so with only witan-code installed an editor still gets the code features once they land. It needs the new `lsp` extra (`uv tool install 'witan-code[lsp]'`). witan-code registers a plugin under `witan.lsp.plugins` that provides no features yet; it routes each workspace folder to a `RemoteServerProxy` for a deployed target, or points the in-process server at that folder's local stores.
- `config.load` and `load_remote_config` take `project_path=`, which routes by that checkout instead of the process's.

### Changed

- Requires witan-core 0.58.0, whose `stamp_schema_applied` writes the stamp for a plan with no steps, so that path and `schema_apply` record the same thing.

- Requires witan-core 0.59.0.

### Fixed

- An index of the default branch now parses a file again when the stored rows came from an indexer that extracts different ones, even if the file's content has not changed. Each `CodeFile` row records `INDEX_VERSION` in `index_version`. A null value counts as version 1. The version moves to 2 for the cross-file `Calls` edges of 0.32.0. Before this, the content-hash skip kept an unchanged file on the old indexer's rows indefinitely. The CI indexer has no force switch, so the shared graphs never got cross-file edges for files nobody edited (e.g. on production, `bridge.py`'s call into `graph.check_writable` had no edge). The first CI run after this release parses every file of every shared graph once. A local store does the same on its next index of any branch. A shared graph's branch views still compare content only, so a version change never makes a client re-parse a whole repo onto a view through the MCP tier. `content_hash` stays a bare sha256, so clients older than this release compare it as before.

- A local store with branch views now takes a schema change. omnigraph 0.15 refuses `schema apply` on a graph with any branch but `main` ("schema apply requires a graph with only main") while its plan still reports the change as supported. The apply failed quietly on every index, so such a store never gained a new field or index (e.g. the `Symbol.docstring` index of 0.31.0). When the plan has steps and the apply fails with that refusal, the store's views are deleted and the apply runs again. Any other failure leaves them. A plan with no steps (a reinstall rewrites the schema file's mtime but not its content) marks the store current without an apply, which omnigraph would refuse too. A view is a cache, and the next full index of its branch rebuilds it from `main`. The bridge store follows the same rule, and when it drops its views every local code store drops its views too, so the next index of each branch parses the files it changed and writes their bindings again. If the apply still fails once the views are gone, they are not dropped again until the schema file changes, so a broken store does not lose its views on every index.

### Notes

- Deploying an omnigraph-server image built with this schema deletes every branch view on every `code-<repo>` graph. The plan gate does this through the serving pod (#663), as it did for the `Symbol.docstring` index.

## [0.32.1] - 2026-11-18

### Fixed

- A TS/JS import that names the repo root (`import { f } from '.'` or `'./'` in a root-level file, `'..'` from one directory down) resolves to the root `index.ts`/`index.js`. It used to resolve to the path `.`, which matched no file, so those calls had no `Calls` edge and `code_callers` missed them. Existing stores get the edges when the importing file is next indexed, or with one `witan-code reindex`.

## [0.32.0] - 2026-11-17

### Added

- `code_callers` accepts an optional `branch`, with the semantics `code_impact` and `code_find_definition` already have. A deployed server has no checkout to follow, so a remote caller could only read the default view; `branch="feature/x"` reads that branch's callers or callees. Omitted, the tool follows the checkout's branch view for the current repo as before.

- `code_find_definition` takes `symbol_id` in place of `name` to look up one exact id: it returns that symbol alone, or `[]` when the id's repo has no index or the index has no such symbol. A name lookup is capped at 50 rows, so it could not answer "is this id still defined" for a name that repeats across files (every `<module>`, Django's `Command.handle`). The lookup is routed by the id's repo like the other id-routed tools, and `branch` selects the view as it does for a name lookup. Passing both `name` and `symbol_id`, or neither, is refused.

- The indexer resolves calls into other files of the repo through each file's imports, for Python (absolute and relative imports, `from pkg import mod`, `import pkg.mod as m`) and TS/JS (relative `import { f }` and `import * as ns`). A call whose callee is an imported name or an attribute chain rooted at one (`f()`, `mod.f()`, `Cls.method()`) gets a `Calls`/`References` edge to the symbol in the other file, so `code_callers`, `code_impact` and `witan code diff-impact` now list callers in other modules, on main and branch views alike. Calls through an instance (`obj.method()`), re-exports, star imports, `require()` and path aliases are not followed. Existing stores need one `witan-code reindex` (or a forced CI index) to get these edges for files that have not changed since.
- Indexing a file re-links the stored files that mention its module name (and, for a package `__init__.py` or an `index.ts`, the names it defines, since `from . import f` or `from './index'` reaches it without its directory's name), found with one `git grep` over the work tree. Re-indexing a file deletes its symbols and every edge into them, so without this the edit hook's one-file run dropped a module's cross-file callers. It also links a caller written before the module or function it calls. The re-linked files' own rows are not rewritten.

- Every tool carries MCP annotations. The `code_*` queries and the read-only
  `code_store_*` tools are `readOnlyHint`; `code_store_open` is
  non-destructive and idempotent; `code_reindex` is destructive and
  idempotent, because it deletes a changed file's rows before loading their
  replacements; the `code_store_mutate*` and `code_store_load` tools are
  destructive.

### Changed

- `code_search_symbol` returns `{"symbols": [...]}` instead of a bare list, so the result has room for the `note` below. A caller that read the list now reads `result["symbols"]`.

- `witan code diff-impact` takes "tests to run" from a symbol's callers when the graph can reach them (a module-level Python function or class, or a module-level TS/JS function). The `git grep` name search now runs only for methods and nested defs, TS/JS classes, interfaces and type aliases, languages without import resolution, and a repo with no code graph, and the label drops "(stand-in)".

- The cluster graph-id function moved to witan-core as `witan_core.graph_ids.code_graph_id`, along with `CODE_GRAPH_PREFIX`, `BRIDGE_GRAPH_ID` and `GRAPH_ID_RE`. `witan_code.config` no longer defines them. The ids it returns are unchanged. Requires witan-core 0.57.0.

- Parameter descriptions are cut to what an agent needs to choose a value.
  `repo`, `branch`, `symbol_id` and `min_precision` point at the server
  instructions instead of repeating them. The manifest drops from 25,598 to
  21,157 characters.

### Fixed

- A file named directly to the indexer (the edit hook's case) is held to the full walk's path rules as well as git's ignore rules, under the name the walk would list it by. An edit under an excluded directory (e.g. `build/`, `node_modules/`), below a nested checkout, or below a symlinked directory was indexed, and the next full index purged it again. Such a file now writes nothing, and rows it already has are dropped on that edit unless the walk still collects the file under its own resolved path (e.g. an excluded `build/alias.py -> ../a.py` leaves `a.py` alone). `witan code why` reports it as `not indexed: <rule>`, and points rows a rule now excludes at a full index of the repo.

- `code_search_symbol` says when it skipped the docstring search. A store whose schema has no `Symbol.docstring` index, or a deployed witan-code tier older than the docstring query, answers with name matches only, and the only sign was a warning in the server's log, which a client of a deployed store never sees. The result now carries a `note` starting `docstring search unavailable` that gives the reason and, in a cross-repo fan-out, how many of the stores searched skipped it. The tool docs also say that only the first 500 characters of a docstring are indexed.

## [0.31.0] - 2026-11-13

### Added

- `witan code why <path>` says whether a file is in the code graph, in the view the `code_*` tools read from its checkout, and if not, which indexer rule left it out (unsupported language, skipped directory, nested checkout, symlinked directory, gitignored) with the fix. An empty `code_*` result reads the same for an unused symbol and for a file the indexer never wrote; this tells the two apart. The rules are the indexer's own filter, now one function both the git-listing and disk-walk paths call, so the explanation cannot drift from what gets indexed. It reads the `--target`'s stores, and refuses (naming `code_transport`) when a remote URL sends the `code_*` reads to a deployment while the code-graph stores are local, since its answer would describe a graph those reads never use.

- `code_search_symbol` matches symbol docstrings as well as qualified names, so a query like "rate limiting" finds a symbol whose docstring describes it even when its name does not. A second BM25 run over `Symbol.docstring` is appended after the name run, keeping only the symbols the name run did not return, so a docstring-only match never outranks a name match, across a cross-repo fan-out too. Each run returns up to 50 symbols per store.

- `code_callers` takes `direction="callees"` to list the symbols a function calls, following the same `Calls` edges outward. The default, `direction="callers"`, is unchanged. Like the callers query it reads the checkout's branch view for the current repo.

- `witan code diff-impact --base origin/main` maps a branch's diff to the symbols it changes, by parsing both sides of each changed file with the indexer's parser (a decorator-only edit maps to the decorated symbol), then lists each symbol's callers, the bindings in other repos that share its env vars, endpoints and packages, the test files that name it (a stand-in for "tests to run", since the graph has no test-to-code edges), and the witan tasks and memories that cite it, plus the tasks claimed on the head branch. Every list carries its total next to what is shown (`--limit`, `--max-items`), changed test files are listed by file rather than looked up, renamed files are listed with a note that every symbol id in them moved, and the notes say what the answer cannot see: an unindexed repo, symbols missing from the index, callers in other files, and callers only this branch adds. Tasks and memories are skipped, with a note, when witan (council) is not installed. Honors `--output-format`. Its in-process lookups are pinned to the base branch's view, so a symbol the branch removed resolves against main even after the branch is indexed.
- `code_impact`, `code_cross_repo_impact` and `code_symbols_in_file` accept an optional `branch`, with the semantics `code_find_definition` already has: omitted, they follow the checkout's branch view for the current repo as before; `branch="main"` reads the default view from a checkout whose own branch is indexed. On `code_impact` it applies to the root symbol's repo, and on `code_cross_repo_impact` it selects that repo's bridge overlay. The server instructions now say which id-routed tools take `branch`.

### Changed

- `code_find_definition` and `code_search_symbol` docs no longer contrast their `repo=""` with the witan memory/task tools, which now refuse an empty `repo` and take `all_repos=True` instead. Behaviour is unchanged.

- The `witan-code` skill points at `recall(symbol_id=…)` for the memories and
  tasks attached to a symbol, since witan folded `symbol_context` into
  `recall`.
- `witan code diff-impact` reads each changed symbol's tasks and memories
  through `recall(symbol_id=…, hops=0, include_superseded=True)`. It still
  called the removed `symbol_context`, so it failed on every changed non-test
  symbol when witan was installed.

### Fixed

- The optimize and cleanup throttle stamps
  (`witan-code-{optimize,cleanup}-<digest>.json`) and the context hook's
  cached bridge verdict (`codegraph-bridge-<digest>.probe`) moved from the bare
  temp dir into witan-code's private per-user state dir, where the reindex
  queue already lives (0700 under `$TMPDIR` on POSIX,
  `%LOCALAPPDATA%\witan-code\state` on Windows). Another user could create a
  predictable name in a shared `TMPDIR` first, as a file pinning a wrong
  bridge verdict or as a symlink the write would follow. If the state dir is
  refused, the hook probes the bridge uncached instead of dropping its block.
  The first Stop hook after upgrading finds neither stamp, so it runs one
  optimize and one `--cleanup-older-than 2d` cleanup that the old stamps might
  have deferred (the cleanup by up to its 7-day window).

- `witan --target <name> code doctor` reads that target's code graphs. `doctor` used the config loaded when the server module was imported, which never sees a forwarded `--target`.

- `witan-code setup --agent codex` writes Codex's `witan-code` MCP entry as the installed `witan-code serve`, the same CLI its hooks call, instead of a `uvx --from git+…` entry. Which platforms get the CLI entry now follows agent-config-kit's registry: every platform it writes hooks for. Requires agent-config-kit 0.13, the first release with Codex hooks.
- `witan-code setup` warns when `witan-code` is not on PATH, since the hooks and the `witan-code serve` MCP entry it registers both need it.

- `code_repo_dependencies` and the bridge explorer draw the "ol-infrastructure
  deploys repo X" edge again. The extractor has written a repo service anchor
  as the bare repo URI with `sub_kind="repo"` since #7, but the graph builder
  still looked for a `repo:` key prefix and the `all_bindings` read did not
  return `sub_kind`, so no deployed graph ever had a service edge. Image and
  app-name anchors still draw no edge: nothing in the indexed repos yet says
  which repo builds an image.

### Notes

- `Symbol.docstring` gains `@index` in `code-schema.pg`. On omnigraph 0.15 both `schema plan` (a local store) and `cluster plan` (a cluster) report it as one supported `add_constraint` step, and the apply indexes the docstrings already stored, so no code graph needs a rebuild. A local store gains the index on its next index, through the schema apply that already runs when the schema file changes. A cluster's `code-<repo>` graphs gain it when an omnigraph-server image built with this schema boots and runs `cluster apply`. Until a store has the index, omnigraph 0.15 refuses the docstring run (`T27`). A client reading through a deployed MCP tier (`code_transport = "mcp"`) older than this release is refused too, because the tier looks the query up in its own bundled `code_read.gq`. In both cases `code_search_symbol` returns name matches only and logs `witan.code.search.docstring_search_unavailable`.

## [0.30.0] - 2026-11-12

### Added

- The remote store client names itself `witan-code <version>` in its MCP `clientInfo` instead of the SDK default `mcp 0.1.0`, so the deployment's tool-call logs record which witan-code release made each call.

### Changed

- The pending queue is guarded by its own `codegraph-<digest>.pending.lock` file instead of a lock on the queue file, because Windows locks are mandatory and would block the holder's own reads through another handle. A drainer from the previous version still running during an upgrade does not exclude the new lock, so one queued edit can be dropped, once; the next edit to that file reindexes it.
- Requires witan-core 0.52.0 or later, the first release with `witan_core._filelock`.

### Fixed

- `witan-code symbols` with no detectable repo now prints its refusal to stderr and exits 1. It printed to stdout and exited 0, so a consumer parsing `--output-format json|toml|yaml` got a sentence instead of a document and could not tell the refusal from success.
- `witan-code branches --prune` against a remote deployment, a misconfigured remote (e.g. `WITAN_REMOTE_URL` without `WITAN_OIDC_ISSUER`), and a remote failure on any command (deployment unreachable, credential rejected, tool refused) print to stderr instead of stdout. All of them already exited 1. The umbrella `witan code ...` path prints remote failures through `witan`'s own handler instead, which goes to stderr from witan-council 0.48.0 and to stdout before it.

- The code-graph hooks (`session-init`, `reindex-hook` and the drainer they spawn) run on Windows. `witan_code.hooks` imported `fcntl` and `context.state_dir` called `os.getuid`, so every hook command failed there. The queue and checkout locks now go through `witan_core._filelock` (`flock` on POSIX, unchanged; `msvcrt.locking` on Windows). Windows cannot hand a lock to a child process, so there the hook checks the lock is free and the drainer takes it itself. The state directory on Windows is `%LOCALAPPDATA%\witan-code\state`, which only its owner can write to, rather than the temp dir, which `TEMP` can point at a shared directory.

- Error messages keep a long path on one line (e.g. the `reindex
  --rebuild` refusal naming a subdirectory).
  Rich hard-wrapped them at 80 columns when no standard stream is a
  terminal (an agent's shell, a CI job), which put a newline inside any
  longer path. Tables still wrap to the width.

- The edit and SessionStart hooks skip a repo the cluster does not serve instead of indexing it. Each attempt was refused with `ClusterGraphMissing`, which the hook discarded, but the server logged it and counted it as a failed tool call against its error-ratio alert. The drainer asks the cluster for its served graphs once per process (`code_store_graphs` through the MCP tier, `GET /graphs` direct) and indexes as before when that listing fails or comes back empty. An explicit `witan-code index` still reports the refusal.

## [0.29.0] - 2026-11-10

### Changed

- With witan-core's packed `chunk_records`, an index whose records fit one
  load batch sends its nodes and edges as one `code_store_load` instead of
  two, so a paced PostToolUse flush to a deployed graph is three commits on
  the branch view (delete, load, content-hash load) instead of four.
- Through an `OmnigraphClient` (a local store, omnigraph over HTTP, or an
  in-cluster index), a load that fits one batch carries the files' content
  hashes in the same commit instead of a second load, so the flush is two
  commits. One batch commits atomically, so a failed load still leaves the
  files without a hash and the next run re-indexes them. A
  `RemoteStoreClient` keeps the content-hash load, because the store tier
  re-chunks what it receives, and one running an older witan-core splits
  nodes from edges into separate commits.
- Requires `witan-core>=0.51.1`, the release with the packed
  `chunk_records`. 0.51.0 still works, but adds a commit per flush.

### Fixed

- `--help` for `reap-views`, `setup` and the global options shows each
  parameter's description. They were documented as `name: text` on one
  line, which cyclopts' numpydoc parser reads as a parameter type.
- Indexing inside a git work tree collects git's listing (`git ls-files
  --cached --others --exclude-standard`) instead of walking the disk, so
  files git ignores no longer reach the code graph. The fixed skip list
  only caught a virtualenv named `.venv` or `venv`: a dry estimate of
  open-edx-plugins with `uv sync` into `env/` came to 703,408 records in
  108 2 MiB loads, against 14,661 records in 5 loads now. The skip list,
  nested-checkout exclusion and extension filter still apply on top. The
  PostToolUse hook holds the files it names to the same rule with one
  `git check-ignore` per batch, and the repo-level bridge extractors read
  the same listing. Outside a work tree, or without a `git` binary, the
  disk is walked as before. A full-repo index purges rows already stored
  for files that are now ignored, wherever the run is allowed to purge, and
  an edit to an ignored file drops that file's existing rows. A repository
  git cannot list (a corrupt index, dubious ownership) is reported and
  indexes nothing rather than falling back to the walk, and a listed path
  under a symlinked directory is skipped.

### Security

- The "no code graph yet, index it now?" offer is no longer made to a token-authenticated remote caller. It indexed the server's own checkout, so a remote caller (including the web UI, whose token is limited to read tools) could turn a read such as `code_interface_consumers` into a write by accepting the prompt. A local stdio server still makes the offer.

## [0.28.0] - 2026-11-09

### Changed

- Requires `witan-core>=0.51`, which pins omnigraph 0.14 (storage format 16)
  and speaks HTTP contract 0.14 or 0.13, whichever the server stamps. A 0.14
  data tier refuses an older client's requests. The floor also covers
  `store_cli_args(..., binary=)`, `OmnigraphClient.commit_list`, the branched
  HTTP transport and `OmnigraphClient(actor=)`.
- The `schema plan` check on a local code store addresses the store with
  `store_cli_args`, so it takes `--target` on omnigraph 0.14 (which removed
  the positional store URI) and `--store` before it. Code and bridge store
  `init` passes the generated operator config on 0.14 (`init_cli_args`).
- A branch view on a deployed server reads, writes and lists its commits
  over HTTP, with the branch as a request field, instead of through the
  omnigraph CLI, which 0.14 refuses for a plain-http server.
  `branch_last_write` (the reaper's idleness check) uses
  `OmnigraphClient.commit_list`.
- A deployment's ingest client asserts the caller's actor to the data tier
  (`Omnigraph-If-Actor`), so on omnigraph 0.14 a token mapped to the wrong
  actor is refused instead of writing under someone else's name. `StoreRef`
  carries the `actor`.
- The PostToolUse drainer indexes its whole queue as one batch
  (`indexer.index_paths`) and waits `FLUSH_INTERVAL_SECONDS` (30s) since the
  checkout's last flush before starting the next. An edit-heavy session now
  runs at most one index per 30s per checkout (three commits on the branch
  view when the batch is at most 64 changed files and fits one load chunk),
  instead of one index run per edit back to back. The first edit after a
  quiet spell still flushes at once, and edits made during the wait join the
  next flush, so the last edit of a session is still indexed.
- The Pi extension queues edits through `witan-code reindex-hook` and seeds
  through `witan-code session-init`, the commands the Claude and Codex hooks
  run, instead of a detached `witan-code index` per edit that bypassed the
  drainer.

### Removed

- `RemoteStoreClient.change_many` no longer falls back to one
  `code_store_mutate` per statement when the deployment's tool list lacks, or
  fails to return, `code_store_mutate_many`. A failed listing was cached for
  the connection's lifetime, which turned a reindex's deletes into one commit
  per statement. A store tier without `code_store_mutate_many` (served since
  witan-code 0.12.0) now fails the call instead. `StoreSession.has_tool` is
  gone with it.

## [0.27.1] - 2026-10-26

### Changed

- Requires witan-core 0.46.0, whose device login sends PKCE (`S256`). The
  `witan-cli` Keycloak client will require PKCE, and `witan-code login` on an older
  witan-core will then fail.

### Fixed

- `reindex-hook` purges files a Codex `apply_patch` deletes or renames away. It
  read only the headers naming a file left on disk, so a `*** Delete File:`
  path and the `*** Update File:` source of a `*** Move to:` kept their symbols
  in the graph until the next SessionStart full refresh, and
  `code_find_definition` went on returning the old path. The hook now queues
  those paths too, and indexing a file that is no longer on disk
  (`index_path`, which the hook's drainer calls) drops its rows and its
  cross-repo bindings. The drainer used to skip a queued file deleted before it
  ran; it now purges it the same way. (Shipped in 0.27.1, left out at release.)
- `inject-context` gives Codex guidance for tools Codex has. `witan-code setup`
  registers one bare `UserPromptSubmit` hook for Claude Code and Codex, so
  Codex got Claude's block, which says to load the `code_*` tools with
  `ToolSearch` and to run `/witan-code`; Codex has neither. Without
  `--client`, the command now reads the hook's stdin payload, and a Codex
  payload (it carries `turn_id`) gets Codex's `tool_search` call and a pointer
  to the `witan-code` skill. Any other payload, or none, gets the Claude block
  as before. `--client codex` selects the Codex block explicitly. (Shipped in
  0.27.1, left out at release.)

## [0.27.0] - 2026-10-21

### Changed

- The cleanup that rides a background optimize now keeps 2 days of versions
  instead of 30, matching the deployed nightly cleanup. Nothing reads older
  history, and on omnigraph 0.13 a cleanup's cost grows with every version
  still present ([ModernRelay/omnigraph#1095](https://github.com/ModernRelay/omnigraph/issues/1095)).
- `witan-code cleanup --yes` with neither `--keep` nor `--older-than` now keeps 2 days
  as well, since it shares the default. Pass `--older-than 30d` to keep the
  old window.
- A local `_bridge.omni` whose schema omnigraph reports it cannot migrate in
  place (`schema plan` answers `supported: false`) is now deleted and recreated
  instead of failing every apply. It comes back empty. Run
  `witan-code reindex <repo root>` in each indexed repo to restore its
  cross-repo bindings. A local bridge created by 0.26.x hits this on the
  first index after upgrading, because of the schema change under Removed.
  (Shipped in 0.27.0, left out at release.)
- A bridge write clears the repo's symbol table in the same commit as its
  per-file bindings purge, instead of a separate one. Every index that writes
  bindings now costs the bridge one commit fewer, on a graph whose main branch
  every repo shares and whose commits serialize. (Shipped in 0.27.0, left out
  at release.)

### Removed

- `InterfaceBinding.repo_file` is gone from the bridge schema. The per-file
  purge deletes on `repo` and `file` directly, which GQ 2.1 allows. omnigraph
  0.13 cannot drop the column in place, so a deployed `code-bridge` graph has
  to be recreated and every repo reindexed. Until then, this release's bridge
  writes to that graph fail, because its schema still requires `repo_file`.
  (Shipped in 0.27.0, left out at release.)

## [0.26.0] - 2026-10-16

### Fixed

- `reindex-hook` reindexes files Codex edits. Codex's `Edit|Write` matcher selects its `apply_patch` tool, whose payload carries the patch text instead of a file path, so the hook would find nothing to index. It now reads the `*** Add File:`, `*** Update File:` and `*** Move to:` headers and reindexes each file the patch leaves on disk.

## [0.25.0] - 2026-10-15

### Changed

- `witan-code cleanup` no longer defaults to `--keep 10`. From omnigraph 0.12
  `--keep` counts graph commits per live branch, not versions per table, so
  that default would cut a store to its last ten writes. With neither bound
  it now keeps the last 30 days, as the Stop hook does. The help text
  describes both bounds in graph commits. `--older-than` on its own
  no longer adds an implicit `--keep 10`.
- The refusal for a shared cluster graph notes that from omnigraph 0.12
  compaction is also refused while the server holds the cluster's `serve`
  lock.

- Requires witan-core 0.41 or later, the first release on omnigraph 0.13.
  Every deployed omnigraph server is on 0.13 and refuses a client that does
  not send `Omnigraph-Http-Api: 0.13`.

### Fixed

- `reap-views` ages a graph's views concurrently, `WITAN_CODE_VIEW_SURVEY_WORKERS` at a time (default 8; `1` is serial). Ageing a view is one `commit list --branch` that returns its whole reachable history, and serially production's 309-view bridge graph took 327s on its own, pushing the reaper CronJob past its 600s deadline; 8 workers take it to 50s. Each graph now also prints a `surveying views` line before its survey, so a job killed mid-sweep shows which graph it was on.

- A cluster graph that is not served is recognised on omnigraph 0.13, whose
  404 says `graph not found` without the quoted id. It was reported as an
  unreachable cluster.

## [0.24.0] - 2026-10-02

### Added

- `witan-code setup --force` replaces a symlink or non-directory occupying an install destination (e.g. a stale symlink under `~/.pi/agent/extensions`). Without it, `witan-code setup` now exits 2 with the conflicting path instead of a `FileNotFoundError` traceback.

- `witan-code inject-context --client pi-builtin` renders the code-tool
  discovery line for Pi's built-in MCP: a `codemode` script that finds the
  `mcp__<server>__code_*` name with `searchTools()` and calls it as
  `tools.<name>()`. The Pi extension passes it unless pi-mcp-adapter's `mcp`
  tool is registered, in which case it still passes `--client pi`, whose
  output is unchanged.

### Changed

- The `witan-code` skill describes calling the `code_*` tools under Pi's
  built-in MCP as well as under pi-mcp-adapter, and `witan-code setup --agent
  pi` no longer warns that pi-mcp-adapter is missing when Pi's built-in MCP
  will read the witan-code entry.
- Requires `agent-config-kit>=0.12`, which has that check; with an older one,
  `witan-code setup --agent pi` still printed the pi-mcp-adapter warning.

### Fixed

- `witan-code checkpoint`'s background `optimize` now also runs `cleanup --older-than 30d` at most once per `WITAN_CODE_CLEANUP_INTERVAL` (default weekly; `0` disables). On omnigraph 0.11 `optimize` no longer reclaims the storage of branches deleted by `branches --prune` or `reap-views --apply`, and nothing ran `cleanup` unless done by hand. `witan-code optimize` gains `--cleanup-older-than` to run both in one process.

## [0.23.0] - 2026-09-28

### Added

- **Python package providers.** A `pyproject.toml` whose directory holds a
  `mitol/<pkg>/__init__.py` namespace child now provides `mitol.<pkg>`, so
  `mitol.*` imports join to ol-django. Previously only `@mitodl/*` npm
  packages had a provider extractor and no Python import could form an edge.
  An existing graph gains these providers on ol-django's next full-repo
  `witan-code index` (the provider files are not source files, so the
  unchanged-file skip does not apply to them); `witan-code reindex` on it
  works too.

- **Repo-level provider files that stop producing bindings lose their old
  rows.** A `pyproject.toml`, `package.json`, Pulumi config or OpenAPI spec
  that emitted nothing on this run was never purged, so on a run that could
  not purge by the collected file list (e.g. indexing outside a repository
  root) its previous bindings stayed. Every such file scanned is now purged
  before its fresh bindings are written.

### Changed

- Allow cyclopts 5 (`cyclopts>=4,<6`). Under cyclopts 5, `--help` shows a
  value placeholder after each option (e.g. `--target STR`), and a usage error
  such as an unknown option exits with code 2 instead of 1.

### Fixed

- **`witan code` listings emit `rows: []` on an empty result under
  `--output-format`.** `symbols`, `stitch`, `stitch --unresolved` and `repos`
  each returned early with a Rich sentence on stdout before the format was
  consulted, so an empty result was not JSON/TOML/YAML. `_render_table` now
  takes the empty message and prints it in `txt` mode only. `branches` never
  consulted the format at all and now dumps `{repo, views, error}` rows, with
  `--prune`'s progress lines on stderr under a structured format; the `repos`
  unreadable-store warning and `doctor`'s summary and error lines move to
  stderr there too.
- **Table titles and cells are escaped for Rich.** A symbol, path or title
  containing `[...]` was read as markup and lost from the rendered table.

- **Endpoint bindings form cross-repo edges again.** Every endpoint consumer
  scored 0.0 because the extractor only matches relative paths and the
  `relative_url` heuristic subtracted 0.5 from the 0.5 baseline, so
  `code_repo_dependencies` and the other heuristic-tier views filtered every
  one out at their 0.5 cutoff. The `relative_url` penalty, its unreachable
  `explicit_hostname` boost, and the `generated_file` penalty are removed. A
  generated client for a repo's own API is still suppressed by
  `self_provided_key`. Stored confidences are computed at index time, so
  existing graphs need `witan-code reindex` (not `index`, which skips
  unchanged files) on the consumer repos before these edges appear.

## [0.22.0] - 2026-09-25

### Added

- **`witan-code inject-context --client pi`.** The status block told every
  agent to run Claude's `ToolSearch` and then call `code_*` tools directly,
  including under Pi, which has no `ToolSearch` and reaches MCP tools only
  through pi-mcp-adapter's `mcp` proxy under a server-prefixed name. With
  `--client pi` the block instead says to find the exact name with
  `mcp({ search: "code_find_definition callers impact" })` and call it with
  `mcp({ tool: "<name>", args: {...} })`, and points at `/skill:witan-code`.
  The default (`--client claude`, what the Claude hook runs) is unchanged.

### Changed

- **The Pi extension passes `--client pi`**, so a Pi install needs a
  `witan-code` CLI from this release or later: an older one rejects the flag
  and the extension, as with any failure, injects no block.
- **The `witan-code` skill's tool reference is client-neutral**, with short
  notes on reaching the tools from Claude Code (`ToolSearch`) and Pi (the
  `mcp` proxy).

- `witan-code setup --agent pi` (and `--agent all` when Pi is detected) now
  warns when the pi-mcp-adapter Pi package is not declared in Pi's settings,
  since Pi ignores the witan-code MCP entry in `~/.pi/agent/mcp.json` without
  it. The warning comes from agent-config-kit's preflight via
  `witan_core.cli.report_install`. The README and the `setup` help document
  the prerequisite (`pi install npm:pi-mcp-adapter`).

- The `agent-config-kit` floor is raised from `>=0.7` to `>=0.10`, the first
  release whose `InstallResult` carries the `prerequisites` that warning is
  built from; on an older agent-config-kit the warning silently never
  appeared.

- The `witan-core` floor is raised from `>=0.39` to `>=0.40`, the first
  release whose `report_install` prints those `prerequisites`; on 0.39 the
  server still runs but the warning is silently dropped.

### Fixed

- **The Pi extension now waits as long for the code-graph status block as
  Claude does.** `codegraph.ts`'s `before_agent_start` gave `witan-code
  inject-context` 5s, against the 15s the Claude `UserPromptSubmit` hook gets,
  so a cold store read that ran past 5s was killed before it could fill the
  cache, and that prompt, and the next cold one, got no block. Both
  now read one value (`INJECT_CONTEXT_TIMEOUT_SECONDS` in `witan_code.setup`,
  `INJECT_CONTEXT_TIMEOUT_MS` in the extension), and a test fails if they, or
  the `configs/pi/extensions` mirror, drift. Every other Pi handler stays
  detached, and a timeout still degrades to no context.

## [0.21.0] - 2026-09-23

### Added

- **`code_repo_dependencies` marks each contract `generic`.** A stoplisted key
  (DEBUG, PORT, ...) still makes its edge, as before, but its entry in the
  edge's `contracts` now carries `"generic": true`, so a reader can hide the
  keys that couple every repo to every other without the tool deciding for
  them. Additive: every other field is unchanged.
- **`code_interface_providers`, `code_interface_consumers` and the
  `cross_repo` rows of `code_cross_repo_impact` return each binding's
  `confidence`.** An endpoint
  consumer under 0.5 makes no `code_repo_dependencies` edge, but these tools
  return every row, so without the score a reader could not tell the rows that
  made an edge from the phantoms. Additive.
- **`code_interface_providers` and `code_interface_consumers` take
  `in_repo`**, an exact repo URI to narrow to. It is applied in the query, so
  the 500-row limit counts that repo's rows: a key bound in more than 500
  places across every repo could otherwise cut off the repo being asked about.
  Named `in_repo` rather than `repo` because the remote proxy fills an omitted
  `repo` with the caller's detected one, which would have narrowed every
  existing call. Omitted, every repo, as before.

### Changed

- **Requires witan-core 0.39 or later.** Nothing new is imported, so an older
  witan-core loads, but it runs without 0.39.0's fewer lost writes between
  parallel agents (jittered conflict retries and `WriteContention`, and
  in-process serialisation of `s3://` writes), and without the refusal text
  that `log_safe_message` puts on the `mcp.tool_call` log line. The floor
  makes an external install pick them up.

## [0.20.1] - 2026-09-22

### Fixed

- **Parallel agents in one worktree no longer race each other's code-graph
  writes.** The PostToolUse `reindex-hook` indexed each edited file in the
  foreground, one process per Edit/Write, so a session fanning out subagents
  in one worktree put that many uncoordinated writers on one branch view.
  Against a deployed graph they lost each other's optimistic-concurrency races
  until the retry budget ran out (Sentry WITAN-12). Both hooks now put their
  target on a per-checkout queue (SessionStart queues the project dir,
  PostToolUse the edited file) and a single detached drainer applies it,
  indexing each queued target once however many times it was queued.

  The index now lands a few seconds after the edit instead of before the hook
  returns. Outside a git checkout the hook still indexes in the foreground.

  The per-checkout state is keyed on the git toplevel rather than
  `CLAUDE_PROJECT_DIR`, so a session started in a monorepo subdirectory shares
  its edits' lock. A SessionStart refresh that finds an indexer already
  running is queued rather than dropped.

  The lock is now a kernel `flock` handed to the drainer, so a killed indexer
  no longer leaves the checkout locked until someone removes the lock by hand.
  The lock, the queue and the last drainer's log live in a private 0700
  `$TMPDIR/witan-code-<uid>/` rather than loose in a shared `/tmp`.

## [0.20.0] - 2026-09-21

### Changed

- **Branch work goes through omnigraph 0.11 GQ statements, not the branch
  CLI.** `list_branches`, `ensure_branch` and `delete_branch` now issue
  `branch list` / `branch create` / `branch delete` on the same query and
  mutate routes as every other read and write, so they share its transport,
  retry policy and error classification. Against the cluster that removes a
  subprocess per call, including on a branched client, which the named-query
  path still cannot route over HTTP. Cedar still scopes these as branch
  actions rather than as the route's `change`, so no actor gains authority it
  did not have (verified against a 0.11.0 server running the code-graph
  bundle).

  Three behaviours of 0.11 this depends on, all measured against the 0.11.0
  binary and server:

  - A branch name must be QUOTED in the statement; an unquoted `act-x/v` is a
    parse error. A `"` inside the quotes, on the other hand, PARSES fine (GQ
    honours `\"`) and is then refused by the storage layer, so the guard is
    against a statement that means something other than what was asked, not
    against a syntax error. Names are checked against omnigraph's own rule,
    which is Unicode `Alphabetic` or numeric plus `.`, `-`, `_` per
    `/`-separated segment. That admits `café`, `act-x/дом`, and the combining
    vowel signs of Indic, Hebrew and Arabic scripts (`कि`, `אָ`) that Python's
    `\w` and `str.isalnum` both reject. A narrower charset would have made the
    reaper refuse to delete views omnigraph created quite happily.
  - A duplicate `branch create` answers HTTP 409, which `classify_status`
    reads as retryable by status. So does the transient write-authority
    precondition, and the two are indistinguishable. `ensure_branch` surfaces
    conflicts and does its own re-list-and-retry, which resolves the first
    without giving up the retry the second needs. That retry carries its own
    backoff, because the engine's does not run under `surface_conflict`.
  - `branch list` returns a `rows` envelope of `{"name": ...}`, not the old
    `{"branches": [...]}`.

- **Require `witan-core>=0.38`**, for `OmnigraphClient.statement`. The failure
  without it is a runtime `AttributeError` on the first `list_branches()`, not
  an import error, so `just check-core-floor` cannot catch it.

## [0.19.1] - 2026-09-18

### Changed

- **Require `witan-core>=0.37`.** This keeps fresh `witan-code` installs on the
  current shared core release alongside `witan-council`.

## [0.19.0] - 2026-09-16

### Changed

- **Every code-graph edge type is keyed on `(@src, @dst)`.** A repeated
  `Calls`/`References`/`Imports` pair upserts instead of appending. Needs
  omnigraph 0.11; code graphs are rebuilt by reindexing. The indexer's
  `_dedupe` stays, because a duplicate pair inside one load now fails the whole
  batch.

- **`ClusterGraphMissing` and `IngestRefused` are logged at WARNING, not
  reported to Sentry.** Both are now `witan_core.refusal.Refusal`s, so fastmcp
  logs them at WARNING with no traceback and the client receives the message
  unchanged. Both are still `RuntimeError`s. Requires witan-core 0.35.

- **Indexing a target with no resolvable repo key is refused, not guessed.**
  When no `origin` remote resolved, the indexer fell back to the target's
  directory name and wrote a permanent store into the shared per-repo store
  directory under it. That key is neither unique — two `/tmp/*/tests` layouts
  collide on `tests`, one silently overwriting the other's index — nor
  recognizable next to real repo graphs; 36 such stores accumulated on one
  machine, named `out2`, `tmp`, `data`, `sf`. Indexing something with no remote
  is nearly always accidental (a scratch checkout, a temp repro layout), so the
  write path now raises `repo.RepoNotDetected` naming the two opt-ins.
  `witan code index`/`reindex` gained `--repo <uri>` alongside the existing
  `WITAN_REPO`. **Reads of a local store are unaffected**: `repo.detect()` keeps
  the directory fallback by default, so local stores already created under a
  bare name stay reachable. Reads against a cluster drop it (see Fixed). The
  hook paths (`session-init`, the PostToolUse reindex) already
  swallow indexing errors, so this degrades to a no-op there rather than
  surfacing.

- **`reindex --rebuild` resolves the repo key before it deletes anything, and
  deletes the store that key names.** `--rebuild` runs ahead of the index, and
  it used to resolve its own key with the directory-name fallback — so
  `--rebuild --repo <uri>` on a remoteless checkout checked and deleted the
  legacy bare-name graph rather than the one it was told to use. Worse, the
  refusal above lived only inside `index_path`, which runs afterwards: with
  `--yes` skipping the confirmation prompt, a run that was about to be refused
  could still drop the shared bridge graph first. The key is now resolved once,
  up front, by `indexer.resolve_repo_key` and passed into the rebuild.

### Fixed

- **Reads against a cluster no longer probe a graph named after the checkout's
  directory.** In a checkout with no `origin` remote, `repo.detect()` falls back
  to the directory name, and reads used that key against shared graphs too,
  where no graph is keyed that way. Every prompt in a scratch directory sent
  `code_store_views` for a graph like `code-scratchpad`, `code-tmp` or
  `code-memory`, which made up most `ClusterGraphMissing` events in Sentry.
  `store.detect_repo(cfg)` turns the fallback off when `cfg.is_cluster`. The
  server's read path, the `inject-context` hook and `symbols` use it, and
  `symbols` also turns it off whenever it dispatches to a deployment, which a
  target with only `remote_url` does while keeping a local code store. Local
  stores keep the fallback.

- **Two concurrent `code_store_open` calls for one view no longer fail the
  second.** `ensure_branch` listed branches and then ran `branch create`, so two
  callers could both see the view missing, and the loser failed with `branch
  '<view>' already exists`. A create that fails that way now counts as success,
  once a fresh listing confirms the branch is there. Any other create failure
  still raises.

## [0.18.0] - 2026-09-02

### Added

- **`witan --target <name> code index` reaches this package.** witan-council's
  launcher gained an app-level `--target`, and `witan code …` mounts this
  package's cyclopts App but *not* its meta launcher, so the value is forwarded
  into `witan_code.selected_target` and read by `_srv()`. Before this the flag
  was bound but never routed: `cli._srv()` called `load_remote_config()` with no
  argument, so `witan --target ci code repos` answered from the ambient target
  while appearing to work. Standalone `witan-code --target <name> …` works too.

- **`witan code index` prints the store it wrote to, unconditionally.** The one
  command whose entire output is about where symbols went was silent about which
  graph received them — and memory and code graphs are routed by separate
  settings, so a target whose memory is deployed can still index onto the
  laptop. Printed for local and shared alike: a line that appears only in the
  bad case is one nobody has learned to look for. Carried on `IndexStats` rather
  than recomputed by the printer, so a *failed* run reports the same
  destination — the run where "which graph was this?" is actually open.

### Fixed

- **`witan-code doctor` could not say which graph was broken under
  `code_transport = "mcp"`.** The identifying column took `os.path.basename` of
  the store address, which is right for a local path and wrong for an
  MCP-routed one — those end in the endpoint URL, so all of production's
  per-repo cluster graphs rendered as the identical string `mcp)`. `StoreRef`
  gained a `label` that answers "which graph is this row" for all three address
  forms, and `code_store_health` returns it alongside the full `store`.

- **A failed index did not always name its destination.** `IndexStats` was built
  *after* `ensure_branch()` and the existing-hash read, both of which are remote
  calls, so an unreachable endpoint or a rejected token raised before the stats
  existed and the summary had nothing to print. Stats are now built straight
  after the store resolves, and those two setup calls are wrapped so a failure
  arrives as `IndexFailed` carrying the destination. `check_writable` is
  deliberately left outside: it raises `SharedGraphWriteRefused`, a clean
  self-explanatory refusal that callers assert on by type, not the unattributed
  failure the phases exist to annotate.

- **`code_transport` is parsed off a target block.** A target registered with
  `--remote-url` now carries `code_transport = "mcp"`, so branches indexed from
  a checkout land on the cluster where another session — and another developer —
  can see them, instead of in a directory on one laptop.

## [0.17.0] - 2026-09-01

### Fixed

- **A failed cross-repo bridge write is reported instead of swallowed.** The
  production bridge wedged for ~15 hours on 2026-08-25 and nothing said so:
  every CI cycle logged the failure, printed `bindings=0 errors=0`, exited 0,
  and raised no Sentry issue. Two independent causes.

  The site logged at `warning`. `configure_sentry` installs
  `LoggingIntegration(event_level=ERROR)` so a call site needs no
  `capture_exception`, which makes the level the entire mechanism — and by that
  contract a warning declares the failure "expected and already handled". A
  throwing bridge write is neither. It logs at `error` now; verified end to end
  against a recording transport (warning → 0 events, error → 1 issue with the
  exception attached).

  Sentry was also never initialised on that path: `configure_observability()`
  ran only in `serve`, and the CI indexer runs `witan code index`. It now runs
  in the CLI's meta launcher for every command, with `instrument=False` to keep
  the OTel auto-instrumentors out of a short-lived CLI. Everything there no-ops
  without its env var, so a developer with no `SENTRY_DSN` pays nothing.

  The failure is now counted (`errors`) and flagged (`bridge=FAILED` in the
  summary). `bindings=0` previously meant both "nothing to write" and "the
  write threw". Deliberately still non-fatal — the per-repo index succeeds and
  is worth keeping — but "non-fatal" and "unreported" are different claims.

- **The test suite no longer asserts an environment.** Four tests
  (`test_branches.py`'s three branch-view assertions and
  `test_graph.py::test_a_shared_branch_view_needs_an_identity_to_own_it`)
  failed on any machine whose `witan login` had resolved an actor, and passed
  in CI, where a GitHub runner has none. They asserted un-namespaced view
  names and the logged-out refusal prose — the shape identity resolution
  happens to take when there is no identity — because nothing stopped
  `identity.actor_id()` from reading the real `~/.config/witan/config.toml`
  and OIDC token cache.

  The `_fresh_identity` fixture now points `WITAN_CONFIG` and
  `WITAN_TOKEN_CACHE` at `tmp_path` and clears the four env vars that
  short-circuit ahead of them, so logged-out is deterministic everywhere. A
  new `logged_in_actor` fixture opts back in through `WITAN_ACTOR`, and
  `test_a_logged_in_writer_owns_the_views_it_indexes` uses it to cover the
  half of `witan_code.views` a CI runner cannot reach: on a logged-in machine
  the views carry their owner, on the local store too.

### Changed

- **Floor raised to `fastmcp>=4,<5`; the optional `tasks` extra moves to
  `fastmcp-tasks>=4,<5`.** FastMCP 4.0 went GA, so the `fastmcp>=3.4.2,<5`
  straddle is dropped, along with the `witan-code[tasks]`-only reason that
  extra used to also need `--prerelease=allow` under uv. No behavior change on
  this package's own code — witan-core's version-sniffing shims are what
  actually moved (see its changelog); this is a dependency-floor release,
  breaking only for a caller still resolving fastmcp 3.4.x, which pre-1.0
  semver treats as a MINOR bump. Closes
  `tk-move-the-fastmcp-floor-to-4-when-4-0-goes-ga-454f78`.

- **`graph.check_writable` requires `actor`; `None` now means "no identity",
  full stop.** It used to fall back to `identity.actor_id()`, which gave the
  parameter two meanings depending on the caller. Every call site
  (`indexer`, `bridge`, `ingest`) already resolves an actor — it needs one to
  *name* the view it is about to write — so nothing relied on the fallback,
  and for `ingest` it was wrong: a request arriving with no actor was judged
  against the serving process's identity rather than being refused for having
  none.

## [0.16.0] - 2026-08-25

### Added

- **`witan-code doctor` and the `code_store_health` tool — a readiness check
  that covers the bridge store.** Every per-repo graph *and* the shared
  `_bridge.omni`, probed with the cheapest query that has to open a store to
  answer. The bridge is the point: it belongs to no repo, so it appears in no
  repo listing, and `code_interface_search` / `code_interface_providers` /
  `code_interface_consumers` / `code_cross_repo_impact` all read it and
  nothing else does. A bridge that cannot be opened breaks all of them while
  `code_indexed_repos` still lists every repo happily.

  That is not hypothetical. On the machine this was written on, all 54 local
  stores had been unreadable since an omnigraph upgrade — the bridge for six
  weeks — and nothing reported it: the failure surfaced only as an identical
  Rust backtrace per tool call, and the prompt hook went on asserting
  "N other repos indexed, so cross-repo `code_interface_*` resolve" on every
  single prompt while none of them could run.

- **`witan-code reindex --rebuild`.** Deletes this repo's store, and the
  bridge store if it is also unreadable, then indexes from scratch. Only the
  stores that actually fail to open: `--rebuild` on a healthy store would
  throw away a working index, and dropping a healthy bridge would take every
  other repo's cross-repo bindings with it.

  Deliberately not witan's `migrate storage` shape (export with the
  pre-upgrade binary, reload with the new one, keep a `.pre-migrate` copy). A
  memory graph holds the only copy of what it knows; a code graph holds a
  derivation of a checkout that is still on disk. So this needs no old binary
  and keeps no backup — a copy no installed binary can open is just disk, and
  one of these stores is 27 GB.

  Refuses a path that is not the repo root, since it deletes the whole store:
  `reindex src/ --rebuild` would empty the store and refill only `src/`,
  leaving the rest of the repo unindexed with nothing afterwards reporting it.
  The root is resolved from the parent directory when the path is a FILE —
  `index`/`reindex` accept one, and `git -C <file>` exits 128, which read as
  "not a repo" and skipped the guard on the argument shape most likely to be
  typed by accident.

  A failed deletion raises instead of being swallowed. `ignore_errors=True`
  left an unreadable store in place while the sidecars went anyway and the CLI
  printed "Deleted … (N freed)", announcing a recovery that had not happened.

### Changed

- **A stale on-disk format now fails with a remedy instead of a Rust
  backtrace.** witan-code's `OmnigraphClient` sets the `_STORAGE_MISMATCH_HINT`
  that witan-core has always supported and witan has always set; without it
  the client re-raised omnigraph's raw error — ANSI escapes, `Location:`,
  backtrace boilerplate — once per tool call, advising an export path that
  needs a binary the upgrade replaced.

- **`code_indexed_repos` distinguishes "unreadable" from "empty".** New
  `unreadable` field carrying the reason; `files` stays `null`. The two used
  to render identically, so a code graph that had been dead for weeks read as
  a repo nobody had indexed much.

- **The `UserPromptSubmit` block no longer claims cross-repo resolution works
  without checking.** It probes the bridge and says plainly when
  `code_interface_*` will fail. A store the current repo cannot read replaces
  the size/freshness line with a warning rather than rendering "? files" —
  unless an index is in flight, which is the one benign way to see a store
  that will not open yet.

  The verdict is cached on disk, not in the process: `witan-code
  inject-context` is a fresh process per prompt, so a module-level memo would
  cache nothing and the block would cost a second store query on every prompt.

  The bridge is probed with `bridge.gq/count_bindings`, not the per-repo
  `code_read.gq/count_files` — the bridge schema has no `CodeFile` node, so
  the per-repo probe condemns a perfectly healthy bridge. That is not a
  cosmetic misreport, because `--rebuild` keys off the same verdict: it was
  caught deleting each freshly-rebuilt bridge on the very next repo of a
  rebuild sweep, taking every other repo's bindings with it each time.

  A REMOTE bridge is always probed rather than gated on `StoreRef.exists`,
  which degrades every failed remote probe to `False` by design. Gating on it
  dropped an unreachable cluster bridge out of the report entirely and let
  `code_store_health` answer `ok: true` while every `code_interface_*` tool
  was failing — the exact condition the check exists to detect. A missing
  LOCAL bridge is still absence, not failure: a repo with no contracts yet has
  none, and reporting that as red would fail a healthy fresh install. The
  prompt hook's own bridge probe carried the same defect and is fixed with it.

## [0.15.0] - 2026-08-21

### Changed

- **Raised the `witan-core` floor to `>=0.32` — a RUNTIME floor.** `setup` now
  calls `install_omnigraph(dry_run, strict=False)` to keep the old
  keep-going-on-a-refusal behaviour, which witan-core 0.32.0 made opt-in when
  it started raising `OmnigraphInstallFailed` by default (see witan-core's
  CHANGELOG for why the CI callers needed that default). Anything below 0.32
  has no `strict` parameter, so resolving below it is a `TypeError` **when
  setup runs** — the module imports fine and every test passes, which is
  exactly the case `just check-core-floor` documents itself as unable to catch.

  No behaviour change for anyone: `setup` keeps going on a refused binary and
  keeps printing the reason, as before.

  0.32, not the 0.31 this branch was authored against: agent-kit#276 took
  0.31.0 while this was open. This floor has now moved twice on rebase and the
  pyproject line auto-merged silently both times, since both sides named the
  same number — re-check it by hand on every rebase.

## [0.14.0] - 2026-08-21

### Fixed

- **A failed index now reports at least as much as a successful one.** On
  success `witan code index` prints `scanned=… indexed=… skipped=… symbols=…`;
  on failure the exception replaced that line entirely, so the run you most
  need numbers from was the only one that produced none. Attributing the CI
  indexer's `ol-infrastructure` timeout (0.13.3) therefore took five days and
  needed a traceback line number, a source read to find the batch constant, row
  counts from three graphs, an ECR check, and a live timing experiment —
  nearly all of it answerable from numbers the process already had.

  `index_path` now raises `IndexFailed`, carrying the partial `IndexStats`, the
  write phase that died (the stale-row delete, or either of the two loads), how
  long it ran, and the sizes it was working with — statements composed, chunk
  size in use, records loaded. The CLI prints those stats under `partial …` and
  re-raises, so the exit code and traceback are unchanged. The session hooks
  and the store-missing fallbacks already catch broadly and are unaffected;
  `code_reindex` still propagates, and its caller now gets a message carrying
  the phase and the sizes rather than a bare transport error.

  Requires `witan-core>=0.31` for the transport and batching halves of the same
  change: a timeout that names its budget, and a chunk failure that names its
  position. (0.31, not 0.30 — agent-kit#280 took 0.30.0 for unrelated work while
  this was open, so the release carrying those halves is 0.31.0.)

### Changed

- **The CI sweep's last line names the failed repos, not just the count.**
  `indexed 13, failed 1` is the first thing an operator reads and did not say
  which of fourteen repos was a run staler than it should be, so answering that
  meant scrolling back through fourteen repos' output.

  The exit status stays non-zero for a partial sweep, and the reasoning is now
  recorded next to it: a Job that reports Complete with one repo stale is a Job
  nothing can alert on, and a stale index has no other symptom — which is why
  three consecutive failures from 2026-08-07 went unnoticed for two days.

## [0.13.5] - 2026-08-21

### Changed

- Raised the `witan-core` floor to `>=0.28` for the refreshed omnigraph
  `edge` digest (see witan-core's CHANGELOG) — a version below it fails
  `witan-code setup`'s checksum and leaves the indexer with no binary to
  shell out to.

## [0.13.4] - 2026-08-19

### Changed

- **Every `code_*` tool parameter now carries a description in its JSON
  Schema.** Seven parameters across seven tools had none — the `symbol_id`
  argument of `code_callers`, `code_find_references`, `code_impact`, and
  `code_cross_repo_impact`, the `repo` filter on `code_find_definition` and
  `code_search_symbol`, and `branch` on `code_indexed_branches`. FastMCP
  sends these schemas to the model, so an undescribed parameter leaves the
  calling agent guessing. `symbol_id` in particular now says where the value
  comes from (the `symbol_id` field of `code_find_definition` /
  `code_search_symbol`) and what shape it has.

## [0.13.3] - 2026-08-18

### Changed

- **Raised the `witan-core` floor to `>=0.24`** and requested its new
  `sentry` extra. 0.23 has no `sentry` extra published, so a lower floor
  would let an external install resolve a witan-core that silently lacks
  Sentry support (or errors on the unknown extra) rather than getting the
  `SENTRY_DSN`-gated reporting this release adds.

## [0.13.2] - 2026-08-17

### Changed

- **Raised the `witan-core` floor to `>=0.23`**, continuing the behavioural
  floor added in 0.13.1 and for a reason specific to this package's write path.

  0.22 retried `recovery_required` on a write; 0.23 makes it terminal, because
  the same response can also mean the write's table effects already landed. The
  ambiguous half of that is a **foreign writer** winning after local
  arbitration — and this package's branched clients are exactly that, falling
  back to the embedded CLI subprocess rather than going through the single
  served writer process. So an index write racing another writer is precisely
  where a wrong retry would duplicate rows.

## [0.13.1] - 2026-08-17

### Fixed

- **Raised the `witan-core` floor to `>=0.22`, so an index write that loses a
  race retries instead of failing outright.** 0.22 classifies a write-authority
  conflict (HTTP 409, and the CLI's equivalent wording) as retryable rather
  than fatal.

  That matters here for a different reason than it does in `witan-council`, and
  the difference is worth stating: `RemoteStoreClient.change` never sets
  `surface_conflict`, so the compare-and-swap half of that fix is irrelevant to
  the code graph. The ordinary-writer half is not. This package's **branched**
  clients deliberately fall back to the CLI subprocess — `_transport()` returns
  `None` whenever `_extra_args` is non-empty, because omnigraph's HTTP API has
  no request-side branch selector — so every write from a branch view is
  classified by `_classify_cli_error`, which treated the conflict as fatal.

  On witan-core 0.21, a branch-view write that merely raced another writer on
  the shared graph fails; on 0.22 it retries and commits.

  A **behavioural** floor, and a deliberate exception to this package's stated
  "floors track what this package actually imports" rule — the same rule under
  which the 0.19/0.20 trace-context releases were explicitly *not* pinned. The
  difference is that those changed nothing on this package's write path.

## [0.13.0] - 2026-08-13

### Fixed

- **An index write cut off by a gateway is no longer retried.**
  `RemoteStoreClient` reconnects and retries on a transport fault, which is
  right for a dropped connection and wrong for a 502/504: measured against the
  deployed service, most writes cut that way had already committed — one run of
  4-, 8- and 16-writer bursts committed all 28 of its writes, and a later
  standalone 16-writer burst committed 14 of 16 — so the blind retry writes
  those rows a
  second time. `_refuse_if_indeterminate` now stops it and says the outcome is
  unknown, matching `_refuse_if_too_large` beside it
  ([#225](https://github.com/mitodl/agent-kit/pull/225)).
  ★ This transport is separate from the CLI proxy, and had to be fixed
  separately. `RemoteServerProxy._writes()` returns `False` because nothing
  *that proxy* dispatches writes — `code_reindex` is refused as local-only —
  which is easy to misread as "witan-code never writes remotely". Index writes
  go out over `code_store_mutate` / `code_store_mutate_many` /
  `code_store_load`, on this client, and it does its own classification.
- The CI indexer's per-repo delete no longer times out. The batch was sized
  against the argv length limit while the real constraint is time: a
  500-statement delete chunk takes ~181s against a 120s client timeout
  ([#223](https://github.com/mitodl/agent-kit/pull/223)).

## [0.12.3] - 2026-08-07

### Fixed

- A server-side tool error against the deployed cluster reads as a sentence
  rather than a traceback. `witan-code`'s entrypoint already classified the
  four remote failures the `witan` CLI does, but a tool that ran and *refused* —
  a Cedar denial on a code graph the caller may not read, a branch the cluster
  does not have — came back as `fastmcp.exceptions.ToolError`, which is not a
  `RuntimeError` and so escaped as a traceback out of `witan-code symbols`.
- ★ Fixed on **both** of this package's transports, not just the proxy.
  Index and write commands reach the deployment through `StoreRef.client()` and
  `StoreSession`, which holds its own connection and does its own
  classification — so classifying in `RemoteMCPProxy` alone would have left
  every refusal on the store path escaping exactly as before. `StoreSession.call`
  now raises `RemoteToolFailed` on both of its arms: the first attempt, and the
  re-invoke after a reconnect, so a refusal that happens to follow a dropped
  socket is not left as the one uncovered case.

### Changed

- Floor bumped to `witan-core>=0.14` for `remote.proxy.RemoteToolFailed`, which
  `witan_code/remote/proxy.py` re-exports at module scope. Bumped in the same
  change that adds the caller, per the pin comment.

## [0.12.2] - 2026-08-07

### Fixed

- An oversized index batch is refused **once**, as a sentence, instead of being
  retried and then raising a traceback. A direct 413 is an httpx error, so
  `StoreSession.call`'s generic arm read it as a dropped socket and did what it
  does for one: reconnect and send the same multi-MiB body again, to be refused
  identically. Retrying cannot help — the payload is the thing being rejected.
  Both faces of a 413 are now classified: relayed through the vMCP as a
  `ToolError`, and direct as an httpx status error.
- The refusal message is per-operation rather than one claim for all of them.
  Every store call comes through one helper, but most are not chunked loads:
  reads, `code_store_views`, and single mutations carry no byte budget and apply
  nothing incrementally; `load(mode="overwrite")` is sent whole and cannot be
  chunked at all; `change_many` chunks by statement COUNT, so `chunk_size` is
  its knob and no byte budget bounds it. A chunked `load` reports the budget
  actually in play — `max_bytes` comes from the caller, so a hardcoded "2 MiB"
  was wrong for any non-default — plus which batch was refused and how many
  already landed.

### Changed

- `witan-core` floor raised to `>=0.12` for `RemotePayloadTooLarge` /
  `payload_too_large`, imported at module scope in `remote/store.py`. Third time
  this floor has been tripped; the pin comment now says so.

## [0.12.1] - 2026-08-07

### Fixed

- **`RemoteStoreClient.load` sized its batches by the wrong ceiling.** The same
  defect found in witan's `migrate merge`, latent here: `load` defaulted to
  `LOAD_MAX_BYTES` (omnigraph's 8 MiB buffered-body budget) while this transport
  ships records as a JSON tool parameter, where the MCP SDK caps request bodies
  at 4 MiB. A large enough index over `code_transport = "mcp"` would have failed
  with `413 Request body too large` — from the SDK rather than from omnigraph.
  Now defaults to `witan_core.chunking.MCP_LOAD_MAX_BYTES`.

  Not hit in practice before now, which is why it is recorded as a fix rather
  than a regression: the deployed indexer does not use this transport.

### Changed

- **Requires `witan-core>=0.11`** — `remote/store.py` evaluates
  `MCP_LOAD_MAX_BYTES` as a default argument, so it resolves at import time and
  0.10 does not export it.

## [0.12.0] - 2026-08-07

> Also covers 0.11.0 and 0.11.1, published from the workspace without their own
> entries; their content is folded in below.

### Changed

- **Requires `witan-core>=0.10`.** `chunk_records` and the batch-loading half
  of `OmnigraphClient` moved *out* of this package and into
  `witan_core.chunking` / `OmnigraphClient.load_batch`, so a code index and a
  memory merge share one split rule instead of two copies. Behaviour is
  unchanged; this is a breaking change only for anyone importing
  `witan_code.chunking` directly, which is why it is a minor bump.

### Fixed

- **`code_indexed_repos` returned nothing against a multi-graph server.**
  Enumerating a server's graphs is not something the CLI can answer — it now
  goes over HTTP to the server's own `/graphs`, whose envelope the previous
  parser did not match.

### Performance

- **Per-graph listing queries now fan out** rather than running in sequence:
  6.4s → 0.70s across the deployed graph set.

### Added

- **`code_store_mutate_many` — batched writes for the MCP transport.**
  `RemoteStoreClient.change_many` was the last per-row writer in witan-code:
  every other write path collapses N rows into one `omnigraph mutate` and
  therefore one Lance version, while this one looped `code_store_mutate`
  because that tool takes a query *file* the server resolves against its own
  `queries_dir` and there was no way to hand it a composed body. The new tool
  takes the same `(query, name, params)` steps `mutate` takes one at a time and
  calls the real `change_many` server-side, so the splice stays where
  `queries_dir` lives and the wire payload stays params rather than GQ — a
  client still cannot send arbitrary GQ through a surface Cedar scopes by named
  query. The concrete win is the reindex delete path: `_delete_file_steps`
  emits 2 steps per changed-or-purged file, so a 200-file reindex over this
  transport was 400 sequential MCP calls and 400 Lance versions and is now one
  of each. `chunk_size` keeps meaning statements-per-commit, applied as one
  call per chunk, so commit granularity is identical to the subprocess
  transport's. **Feature-detected**, since this is a deployed contract: a
  client meeting a server that predates the tool falls back to the per-step
  loop, which is slow rather than broken.

## [0.10.0] - 2026-08-01

### Added

- **Index onto a cluster code graph from outside the cluster —
  `code_transport = "mcp"` (ADR-0005 path c).** The omnigraph-server holding
  the code graphs is ClusterIP-only and stays that way, so until now a
  developer's checkout could reach it only through `kubectl port-forward`.
  Set the transport (env `WITAN_CODE_TRANSPORT`) and every store operation
  travels to the deployed witan MCP endpoint — the one exposed boundary —
  which performs it against the cluster graph **as the caller**: it resolves
  the actor from the validated JWT, looks up that actor's own omnigraph token,
  and applies the branch-view ownership guard server-side. The client keeps
  everything that needs a working tree; `indexer`/`bridge` are unchanged, and
  `RemoteStoreClient` stands in for an `OmnigraphClient`. It holds one
  connection open for the run rather than one per call, since an index is
  thousands of store operations, and reconnects once on a dropped one.
  Deliberate consequences: a write through this route can only target a view
  the caller's own actor owns, and can never target the shared
  default-branch view — that one's writer is the CI indexer, in-cluster over
  `code_server`, which is unchanged. Compaction and view reaping refuse here
  too; they belong to the cluster's own scheduled jobs.
- **`code_store_*` tools** — the server half of the above: `read`, `mutate`,
  `load`, `open`, `views`, `graphs` (`mutate_many` joined them later),
  mirroring the store operations the write
  path performs rather than modelling indexing itself, so indexing policy
  stays with the client that has the checkout. Mediated, not arbitrary:
  `query` may only name a query file bundled with the server, and the graph is
  resolved from a repo URI against the server's own configuration. Registered
  **only on a deployment** (`WITAN_OIDC_ISSUER` set; override with
  `WITAN_CODE_STORE_TOOLS`) — a local stdio server writes its stores directly,
  so serving them there would add six machine-facing tools to every agent's
  tool list to serve a caller that cannot exist.

- **`witan-code reap-views` — a stale branch-view reaper for the shared graph.**
  With per-writer views on one cluster graph, every developer's every git branch
  gets a view and nothing ever removes one. This sweeps views nobody has written
  in `WITAN_CODE_VIEW_MAX_IDLE_DAYS` (default 14; `0` disables). It is not
  `branches --prune` with a wider scope: prune asks whether *this checkout* still
  has the git branch, which is unanswerable about a store every user writes, and
  it keeps refusing there. This asks the store's own commit log how long ago a
  view was last written. `main` is never reaped (idle by design between merges),
  and neither is a view with no commits of its own — it holds nothing that isn't
  already on its fork point, and omnigraph records no branch-creation time to
  age it by, so reaping it would race the indexer that just made it. Reports by
  default; `--apply` deletes, and refuses on a shared graph unless
  `WITAN_CODE_INDEX_ROLE=ci`. Unparseable `commit list` output raises rather
  than reading as "never written" — `None` is what tells the reaper to leave a
  view alone, so degrading a parse failure to it would turn an omnigraph output
  change into a reaper that reports success forever while sprawl grows. A
  disabled window (`0`) skips the per-view aging entirely instead of scanning
  and discarding, and a graph that cannot be surveyed is reported and
  non-zero-exited without stranding the other stores in the sweep. See
  `docs/BRANCH_INDEXING.md` § Reaping stale views and witan `docs/adr/0006`.

### Changed

- **`graph.check_writable` takes `is_remote: bool`, not a `client`.** It only
  ever read that one bit off the client, and the MCP tier serving somebody
  else's write has no client of its own to read it from — the answer there is
  "shared, by construction", since that is the only reason the request exists.
  Taking the bit lets both sides ask the same question.
- **Cedar can gate `main` vs WIP, but not view ownership** — corrected from
  0.9.0's claim that one rule could. omnigraph 0.8.1 compiles a bundle rule to a
  bare `permit(...)` with no `when {}` clause, and its only branch predicate is
  the three-valued protected/unprotected scope: there is no branch-name pattern
  and no `principal.actor` to compare a prefix against. The `act-<sub>/` prefix
  is therefore enforced by the client write guard alone. The policy bundle now
  pins this gap with a deliberately-`allow` test case, so an omnigraph release
  that closes it fails the build instead of passing unnoticed.

- **Requires `witan-core>=0.7`.** The mtime-stamped schema re-apply
  (`_schema_apply` / `_schema_apply_if_changed` / `_schema_stamp` in
  `witan_code/store.py`) moved up into `witan_core.omnigraph` as
  `schema_apply` / `schema_apply_if_changed` / `schema_stamp_path`, so
  witan-council can pick up additive schema changes on an existing store the
  same way. No behavior change here — `ensure_store` and `ensure_bridge_store`
  call the shared functions with the same arguments — but the floor moves,
  because resolving witan-core 0.6 would now fail at import.

## [0.9.0] - 2026-07-31

### Added

- **Branch views are namespaced per writer, and the purge follows view
  ownership.** A git branch is not a unique key for an index: two checkouts on
  `feature-x` — two developers, one developer in two worktrees, an agent and
  its human — are two working trees, and a view named for the branch alone
  meant the second writer silently overwrote the first with a different
  uncommitted state. A view is now named `[<actor>/]<branch>` on a per-repo
  graph and `[<actor>/]<repo-slug>/<branch>` on the bridge, where `<actor>` is
  the ADR-0004 `act-<sub>` id resolved from the `witan login` session (shared
  derivation with the deployed server, `witan_core.identity`; never `$USER`,
  which is not what the cluster's tokens and Cedar policies are written
  against). Set `WITAN_ACTOR`, or `actor` on a `[targets.<name>]` block, for a
  writer with no interactive login. The actor comes first in both schemes on
  purpose: ownership is then a *prefix*, so one comparison, one reaper sweep,
  and one Cedar rule cover both stores.

  Isolation did not cost visibility, which is the whole reason branch views
  live on the shared graph: `code_indexed_branches(branch=<git branch>)` (CLI:
  `witan code branches --branch <b>`) lists every writer's view of a branch
  with its owner, and any listed view name goes straight back as `branch=` to
  `code_find_definition` / `code_search_symbol` / `code_symbols_in_file`.
  Default reads follow the checkout's branch to *this* actor's view first,
  then any other writer's, then `main`.

  `graph.owns_view` is now the single predicate behind both `check_writable`
  and `indexer._may_purge`, replacing two separate approximations of the same
  question: a local store has one user who is its writer, CI owns the shared
  default view, and every actor owns its own branch views. A developer may
  therefore purge their own branch view again — under the old "remote and not
  the designated writer" rule they could not, so files they had deleted
  lingered in their own view. Writing a view owned by another actor, or an
  un-owned branch view, is refused on a shared graph. Purely local use is
  unchanged: no identity, no prefix, no migration, and no login needed to
  index offline. `branches --prune` remains refused against a shared graph —
  no client can tell whose views are live. See
  [docs/BRANCH_INDEXING.md](docs/BRANCH_INDEXING.md#per-writer-branch-views).

  **Breaking (tool surface):** `code_indexed_branches` returns
  `{repo, views: [{view, branch, actor}]}` instead of
  `{repo, branches: [str]}`, and no longer lists `main` (the default view is
  not an in-flight branch view).

- **`WITAN_CODE_INDEX_ROLE` — an explicit writer role for the shared
  default-branch view.** On the deployed cluster a per-repo code graph is one
  graph for the whole team, and its `main` view — the one every reader falls
  back to — had no owner. It has one now: CI indexes the default branch,
  everyone else reads it. Indexing a shared graph's default-branch view is
  refused unless the process declares itself the writer
  (`WITAN_CODE_INDEX_ROLE=ci`, or `index_role = "ci"` on a `[targets.<name>]`
  block); an unrecognized value is an error rather than a silent demotion to
  reader, which would freeze the shared view with nothing to explain it.
  Authority is deliberately a **role, not a transport**: the CI indexer is
  remote too, so the blanket "refuse writes when remote" that 0.8.1 shipped as
  a down payment would have blocked the one writer the design depends on.
  `_may_purge` now reads "not remote **or** designated writer" accordingly —
  dropping rows for files deleted from the default branch is precisely CI's
  job. Local stores are unaffected (one user, who is their writer), and branch
  views stay writable by anyone: they are branch-scoped, so in-flight work
  never lands on the shared view. That exemption is deliberate — per-user
  branch views live *on* the shared graph, so isolated agents can see each
  other's work as it happens. The two follow-ups that decision required
  (namespacing views per writer, and re-scoping the purge to "this actor owns
  the view being written") landed in the entry above. See
  [docs/BRANCH_INDEXING.md](docs/BRANCH_INDEXING.md#who-may-write-the-shared-default-branch-view).

### Changed

- **The `inject-context` block now names a call instead of stating a
  preference.** The old block ended with "prefer `code_search_symbol` /
  `code_find_definition` / ... over grep", which measured badly: across 50
  sessions in `agent-kit` that received it, the block was injected 248 times
  and produced 5 `code_*` calls against 802 Grep/Read/Glob/Explore calls, with
  46 of the 50 sessions never calling a `code_*` tool at all. The cause is that
  the `code_*` tools reach the agent **deferred** — name only, no schema, a
  `ToolSearch` round-trip short of callable — in 50 of 50 of those sessions,
  while Grep/Read/Glob are always loaded. Preferring a tool that is not in the
  tool list is not an actionable instruction. The block now leads with the
  `ToolSearch(query="+code_ find_definition callers impact")` that makes them
  callable (the `+code_` form is used because `select:` needs the full
  `mcp__<server>__` prefix, which depends on the user's MCP config), gives a
  `code_find_definition` → `symbol_id` → `code_callers`/`code_impact` template
  to fill in, reports how many *other* repos are indexed so an empty
  `code_interface_*` result is not misread as "nothing consumes this", and
  points at the `/witan-code` skill. Net cost is ~110 chars per prompt; a
  regression test caps the whole block at 600.

### Fixed

- **`branches --prune` no longer prunes a shared graph.** It deletes store
  branches whose git branch is absent from *this machine's* refs — against a
  graph shared by the team, "this checkout doesn't have that branch" and "that
  branch is gone" are indistinguishable, so one user pruning would delete
  another user's in-flight branch view. Now refused per-repo when the store is
  remote, with the repo named. This is a **separate** check from the ADR-0005
  guard added in 0.8.1: that one refuses `--prune` in remote MCP-*client* mode
  (`WITAN_REMOTE_URL`), which is about where the read tools dispatch, whereas
  cluster addressing is the data tier — either can be remote without the other.

## [0.8.1] - 2026-07-31

### Fixed

- **Nested checkouts are no longer indexed as part of the parent repo.** The
  walk skipped `.git` *directories*, but a linked worktree or submodule marks
  itself with a `.git` **file**, so `.claude/worktrees/<name>/` was descended
  into and every file there was attributed to the parent repo — at a different
  path, at whatever revision that worktree happened to be on. In this repo's
  own store that was **732 of 990 indexed files (74%)**, spread across every
  branch view. The practical damage was to `code_search_symbol` and friends:
  a query returned the same function many times over with *different, older
  signatures*, so reading the first hit gave a confidently wrong answer, and
  `code_impact` inflated blast radius with callers that only exist on an
  abandoned branch. Any subdirectory holding a `.git` entry is now skipped.
  Indexing from *inside* a worktree is unaffected — only descending into one
  from the parent is refused — so the hooks keep working on a branch.
- **A full-repo index now purges files the repo no longer has**, reported as
  `purged=N`. Nothing removed a `CodeFile`/`Symbol` once written unless that
  same file was re-indexed, so deletions leaked forever: this repo's store
  still held `_detach.py` and its tests, moved out to `witan-core` several
  releases ago. This is also what clears the worktree rows above — excluding a
  path stops adding rows but cannot retract the ones already written, so
  without it the fix would only have stopped the bleeding.

  Purging never runs against a shared cluster graph (`is_remote`): there the
  default branch is indexed by CI and everyone else gets a read-only view, so
  one developer's working tree must not reconcile it for everybody. Inert
  today — code stores are still local — and load-bearing once witan-code
  addresses `--server`/`--graph`.

  Membership is decided by the set of files just collected, **not** by whether
  the file still exists on disk: a linked worktree's files are on disk and
  still must go. Purging requires a confirmed git root and a full-repo target;
  a subpath, a single file (the reindex hook), or a non-git directory never
  purges — without a git root `base` falls back to the target directory, which
  would make every stored path look stale.

### Changed

- An unreadable directory now suppresses the purge for that run (and is
  reported on stderr, counting toward `errors`). `os.walk` hands such a
  directory to `onerror` and otherwise continues silently, so a subtree the
  walk could not enter is indistinguishable from one that was deleted — which
  would have taken its still-present files' rows with it. Indexing still
  proceeds with whatever was readable; only the destructive half backs off.
- The file walk prunes as it goes (`os.walk`) instead of walking everything and
  filtering afterwards, so `node_modules`/`.venv` subtrees are no longer
  traversed in full. Collection order is now sorted, making a run reproducible.
- `code_reindex` returns a `purged` count alongside the existing counters.

## [0.8.0] - 2026-07-31

### Added

- **Remote MCP-client mode for the CLI (ADR-0005 parity).** With
  `WITAN_REMOTE_URL` + `WITAN_OIDC_ISSUER` set (or `remote_url`/`oidc_*` on the
  matched `[targets.<name>]` block), the read commands — `symbols`, `deps`,
  `stitch`, `repos`, `branches` — dispatch over `streamable-http` to a deployed
  witan service instead of this machine's stores, authenticated with a per-user
  Keycloak JWT. Previously only witan-council's CLI could reach a deployment,
  even though `witan serve` has always mounted this server's `code_*` tools onto
  the same endpoint. Indexing and store maintenance stay local unconditionally:
  they need the checkout and the store files on disk.
- **`witan-code login` / `logout` / `whoami`** — the OIDC device grant against
  the configured deployment. The token cache and default client id are shared
  with the `witan` CLI and keyed by `(issuer, client id)`, so a prior
  `witan login` already covers witan-code and vice versa.
- **Four MCP tools** backing the commands above, so both the CLI and an agent
  reach the same data: `code_repo_symbols` (a repo's contract surface — what it
  exports, what it expects), `code_repo_dependencies` (the whole "repo A depends
  on repo B" graph), `code_indexed_repos` and `code_indexed_branches` (coverage:
  which repos and branch views exist, and how fresh).

### Changed

- **The read commands route through the tool surface, not `OmnigraphClient`.**
  The CLI and the MCP server used to be two disconnected implementations of the
  same queries; the commands now dispatch through a `_srv()` indirection that is
  the in-process server module locally and an MCP proxy remotely. Output is
  unchanged in local mode.
- **Requires `witan-core>=0.6`** and pulls its `remote` extra — the shared
  `RemoteConfig` and OIDC client stack live there. No new transitive weight:
  `fastmcp` was already required and itself depends on `httpx2`.
- `witan-code branches --prune` refuses to run in remote mode (it deletes from
  the local stores, comparing against this machine's git refs). Listing works
  against a deployment.

## [0.7.0] - 2026-07-30

### Changed

- **Requires `witan-core>=0.5`** (was `>=0.2`) — the server now imports
  `witan_core.caching` and `elicit.MRTRElicitationMiddleware`, neither of which
  exists below that.
- **`code_reindex` is now async and no longer blocks the event loop.** It was a
  plain `def`, so a multi-minute index stalled every other request on the server
  for its whole run; the indexer now runs on a thread.
- **`tools/list` declares a cache directive** — `ttlMs=300000`,
  `cacheScope=private`.
- **Elicitation works on the stateless protocol era again** — the index-now
  confirms and the repo prompt had been silently returning their
  non-interactive defaults on any MCP 2026-07-28 connection. See the
  `witan-core` 0.5.0 entry.

### Added

- **`code_reindex` accepts task-augmented execution** (`io.modelcontextprotocol/tasks`,
  SEP-2663) via the new optional `witan-code[tasks]` extra: a client can take a
  handle and poll rather than holding the tool call open for the whole rebuild.
  Opt-in per call — a client that does not ask gets the same completed result as
  before. Without the extra the tool stays synchronous; the extra is separate
  because it pulls a Docket/Redis stack most installs never need, and because it
  requires FastMCP 4 while this package still supports 3.4.x. Note that while
  4.0 is still a pre-release, `witan-code[tasks]` needs `--prerelease=allow`
  under uv; the base package does not.

## [0.6.0] - 2026-07-21

### Fixed

- **`repo.detect(override=...)` and the `WITAN_REPO` env var now route
  through `normalise`** (issue #142), same as an auto-detected git remote —
  matching the fix in witan-council 0.6.0. Previously an explicitly-passed
  `repo=` (or `WITAN_REPO`) was stored verbatim, bypassing
  canonicalization. `graph_id` (the shared-cluster graph id) already
  case-folded unconditionally and needs no change; a repo whose canonical
  key changes case after this fix should be re-indexed (`witan-code
  reindex`) so its per-repo store lands under the new key.
- Depends on `witan-core[cli]>=0.2,<1` (unchanged range; picks up 0.4.0's
  repo-key case-fold in `normalise`, which this package's `repo.detect`
  relies on).

## [0.5.0] - 2026-07-20

### Added

- `config.toml` + `[targets.<name>]` support (previously env-var only):
  `WITAN_CONFIG` / `~/.config/witan/config.toml`, a global `code_dir`/
  `author`, and named targets overriding `code_dir`/`author`, selected by
  `WITAN_TARGET` env var, an explicit `load(target=...)`, or auto-detection
  via `match_paths`/`match_repos`/`match_hosts`/`match_orgs` (same
  precedence and file as witan — see `witan_core.target_config` and
  `witan.config.load()`'s docstring). A target can carry witan's
  `server`/`graph`/`token` alongside this server's `code_dir` under one
  name; witan-code reads only the fields it knows. `Config` gained
  `target_name`. `load()` now optionally takes a `target` argument (was
  zero-argument only). New dependency: `pydantic>=2,<3`.

### Changed

- Now depends on `witan-core[cli]>=0.2,<1` (unchanged range; picks up
  0.3.0, which adds the shared target-routing logic this release uses).

## [0.4.0] - 2026-07-16

### Added

- **`witan-code --output-format`**: `repos`, `symbols`, and `stitch` can now
  render their table data as `json`, `toml`, or `yaml` in addition to the
  default Rich table output. The same option is honored when mounted as
  `witan --output-format … code …`.

### Changed

- Adopted the shared `witan-core` package for the CLI scaffolding
  (`make_app`/`report_install`/`resolve_author` + agent-name constants),
  replacing the previously duplicated copies. No user-facing behavior change.
  Now depends on `witan-core[cli]>=0.2,<1`.

## [0.3.0] - 2026-07-10

### Added

- **`witan-code --version`**: prints the installed package version,
  appending a git short ref when installed editable (local workspace) or
  directly from a VCS URL (`uvx --from git+...`), via the new
  `agent_config_kit.resolve_version()` helper.

### Changed

- `agent-config-kit` dependency bumped to `>=0.4,<1` (was `>=0.1,<1`) to
  require the version that ships `resolve_version`, which backs the new
  `--version` flag.

## [0.2.1] - 2026-07-09

### Fixed

- **Pinned `tree-sitter` to `0.25.x`**: `0.26.0` has a use-after-free in its
  pyo3 `Node` binding that segfaults (exit 139) under the heavy
  `.parent()`/`.children()` churn `_walk_defs` does on real-world-sized
  files — deterministically on the 2nd-3rd parse in one process, so
  `witan-code index` hard-crashed on any real repo. `0.25.0`-`0.25.2` are
  crash-free with the same ABI-15 grammar wheels.

## [0.2.0] - 2026-07-09

Initial PyPI release. `witan-code` is a tree-sitter-based code graph MCP
server (Layer 2): indexes a repo's symbols (functions, methods, classes,
modules) and their relationships, then exposes `code_search_symbol` /
`code_find_definition` / `code_find_references` / `code_callers` /
`code_impact` queries to the agent. Includes the Layer 2.5 cross-repo bridge,
linking SOA repos by shared `env_var`/`endpoint`/`package`/`service` contract
keys. Mounts standalone as `witan-code` or under `witan code …` when the
`witan` umbrella CLI is installed alongside it.
