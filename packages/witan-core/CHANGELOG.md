# Changelog

All notable changes to `witan-core` are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/) (pre-1.0:
a MINOR bump may include breaking changes).

<!-- scriv-insert-here -->

## [0.65.0] - 2026-12-28

### Added

- `witan_core.github_app`: GitHub App JWT signing and installation token
  fetch, moved from `witan_code.github_app`. `from_env(prefix)` reads
  `<prefix>_ID`, `<prefix>_INSTALLATION_ID` and `<prefix>_KEY_FILE`, so each
  App has its own variables.
- A `github-app` extra carrying `joserfc` (1.7.6 or later, which excludes
  GHSA-jpxq-7h8p-2q76 and GHSA-9pg5-8c7x-5hfx) and `httpx2`.

### Security

- Errors raised by `witan_core.github_app` do not quote keys or tokens.
- An installation id that is not ASCII digits is refused.
- An API URL with userinfo is refused before any request is made. Errors show
  an API URL as its scheme and host only.

## [0.64.0] - 2026-12-08

### Added

- `_OMNIGRAPH_MIN_CLUSTER_INTERNAL_SCHEMA` (19) declares the oldest format the pinned binary serves as a cluster graph. omnigraph 0.18 serves only a v5 ledger with a format-19 or later `main`, which `version --json` does not report, so both images label it as `edu.mit.ol.omnigraph.min-cluster-internal-schema` and `just check-omnigraph-pins` holds the labels to it.
- `witan_core.store_indexes`: `check_store_indexes` runs `index status` on every branch of a local store and reports the branches whose full-text indexes omnigraph 0.18 cannot search and the ones it cannot open (a branch 0.17 created with no native ref). `rebuild_full_text` rebuilds one branch's full-text indexes, and `upgrade_note` words the findings for `witan setup`.
- A client's `_FULL_TEXT_REBUILD_HINT` is appended to the full-text refusal on a local store, so the error names the witan command instead of the raw omnigraph one.

### Changed

- `witan setup` installs omnigraph 0.18.0 (tag `v0.18.0`). Its `omnigraph version --json` reports storage format 20, serving 14 to 20, and HTTP contract 0.14, so `_OMNIGRAPH_INTERNAL_SCHEMA` moves to 20 and the contract negotiation is unchanged. A local store at 16, 17 or 18 opens in place and keeps its format, but 0.18 refuses every full-text index an older release built, and cannot open a branch 0.17 created. `omnigraph upgrade` now converts to 19, not to the 20 a new store is born at.
- An HTTP 410 `snapshot_released` (a fork or merge naming a commit a cleanup released) is its own terminal kind, `SNAPSHOT_RELEASED`, raised as `OmnigraphError` with that code and a message to choose a retained commit or a branch head. It was a generic failure.
- A 409 `staged_object_expired` (a cleanup collected a write's staged files before it published) is retried as `RETRYABLE`. Its `retry` action had sent it to the admission-cap budget, which waits for a busy server that is not busy.

## [0.63.0] - 2026-12-07

### Added

- `OmnigraphError`, a `RuntimeError` carrying omnigraph's error `code` (e.g. `branch_exists`, `branch_not_ready`), raised where the retry loop gives up on a failure it has no more specific type for. The code comes from the HTTP error body's disposition, or from the JSON error object a CLI read prints. A CLI write prints prose with no code (0.17.1), so `code` is `None` there. Callers that caught `RuntimeError` are unaffected, and a group-commit member that fails with it is still replayed alone. The structured log field `error_type` now reads `OmnigraphError` for these failures instead of `RuntimeError`.

### Changed

- The `sentry` extra now requires sentry-sdk 3. `configure_sentry` replaces the removed `send_default_pii=False` with a `data_collection` setting that keeps MCP tool inputs and outputs, user identity, HTTP bodies and sensitive stack-frame locals out of Sentry events, and leaves Sentry Logs off, since witan's logs already reach Loki through stderr.

- `witan setup` installs omnigraph 0.17.1 (tag `v0.17.1`). Its
  `omnigraph version --json` reports storage format 18, serving 14 to 18, and
  HTTP contract 0.14, so `_OMNIGRAPH_INTERNAL_SCHEMA` moves to 18 and the
  contract negotiation is unchanged. An existing format-16 or format-17 store
  opens and is written in place and keeps its format, so nothing is rebuilt. A
  store 0.17 creates is born at 18, which 0.16 refuses, so going back to 0.16
  after `witan setup` creates a store means rebuilding that store.

### Fixed

- `witan lsp` no longer logs a warning when the editor cancels a request the
  server has already answered. A client cancels requests whose answer it no
  longer needs, and VS Code's cancel can arrive after the answer went out, so
  pygls's "Cancel notification for unknown message id" showed as an `[error]`
  line in a healthy session's witan output. `WITAN_LOG_LEVEL=debug` keeps it.

## [0.62.0] - 2026-11-24

### Added

- The language server host gives plugins `CommandContext.editor_environ` (and
  `Context.editor_environ`), the environment the editor started the server
  with. `serve()` drops `CLAUDE_PROJECT_DIR` and `WITAN_REPO` and sets
  `WITAN_TARGET` from `--target` before any plugin runs, so `os.environ` no
  longer shows what a chat-panel agent the editor starts would inherit.

- The language server relays the web UI's reads for an editor webview: `witan.uiRead` runs one read on the route of the open folder its `uri` names (exactly: a read for a folder since closed is refused, not served from a folder that contains it), through the plugin that declares the tool and inside that plugin's `Plugin.tool_calls()` (a new hook, a no-op by default, for the guard a plugin puts around its own tool calls), and `witan.uiTools` lists the reads that folder's routes serve with their arguments. Both refuse anything outside `witan_core.lsp.UI_READ_TOOLS`, ADR 0011's bound set, which joins `BOUND_TOOLS` (ADR 0012's 2026-11-24 amendment).

### Fixed

- lsp-mode got each CodeLens three times: as a lens, in the hover on its line,
  and as a code action. It renders lenses but advertises only
  `workspace.codeLens`, never `textDocument.codeLens`, so the language server
  took it for a client without CodeLens. Either capability now counts.

- Language-server hovers read with backslashes outside VS Code. Neovim's hover
  float shows every markdown escape, and `escape_markdown` escaped every ASCII
  punctuation character, so a path read `lib\/maths\.py\:1`. It now escapes
  only a character that can start markup (a link or image bracket, a `(` right
  after `]`, `*`, `~`, a backtick, `|`, a `_` that is not inside a word, and
  a block marker at the start of the text), and writes `<` as `&lt;` and an
  entity's `&` as `&amp;`, so paths, URLs and `snake_case` names read as themselves. A bare
  URL that needs no escape is left for a GFM client to autolink, as a link to
  exactly its own text; one that does need an escape has its `://` or `www.`
  escaped too, so no autolink carries a backslash.
- A client that lists plain text first in `hover.contentFormat` (eglot without
  markdown-mode) now gets a plain-text hover, with the escapes, `**` and the
  link syntax of the markdown taken out and a blank line in place of the `---`
  rule between two plugins' sections, instead of markdown it shows raw.

- `witan lsp` and `witan-code lsp` log at `WARNING` unless `WITAN_LOG_LEVEL`
  is set. They inherited the launcher's `INFO`, so VS Code showed every routine
  line as `[error]` (it labels a server's stderr that way) and pygls wrote each
  message body it sent, hover text and task titles included, to the editor's
  log files. `WITAN_LOG_LEVEL=info` or `debug` restores the verbose log; the
  bare `LOG_LEVEL` does not.
- The `httpx2` and `httpcore2` loggers join `httpx` and `httpcore` at
  `WARNING`. The mcp client and witan's remote proxy moved to the httpx2 fork,
  whose loggers are named for it, so every `witan` command against a
  deployment printed an `HTTP Request: POST ...` line for each request.

## [0.61.0] - 2026-11-23

### Added

- The remote proxy sends an `X-Witan-Client-Instance` header on every request,
  an id fixed for the proxy process (`witan_core.client_instance`), or the
  `WITAN_CLIENT_INSTANCE` a launcher set in the agent's environment. A
  deployed witan logs it on memory surfacing and read lines, so a read can be
  joined to the surfacing that preceded it when the agent passed no
  `session_id`. The proxy negotiates MCP 2026-07-28, which has no transport
  session to fall back on.
- `workflow_project_run_memories` joins the language server's `BOUND_TOOLS`,
  so an editor project launch can put team memories in its prompt.

### Changed

- `witan setup` installs omnigraph 0.16.0 (tag `v0.16.0`). Its
  `omnigraph version --json` reports storage format 17, serving 14 to 17, and
  HTTP contract 0.14, so `_OMNIGRAPH_INTERNAL_SCHEMA` moves to 17 and the
  contract negotiation is unchanged. An existing format-16 store opens and is
  written in place and stays at 16, so nothing is rebuilt. A store 0.16
  creates is born at 17, which 0.15 refuses, so going back to 0.15 after
  `witan setup` creates a store means rebuilding that store.

## [0.60.1] - 2026-11-23

### Fixed

- `witan_core.lsp.escape_markdown` escapes every ASCII punctuation character, the set CommonMark lets a backslash escape, and collapses whitespace runs to one space. It used to leave `&`, `@`, `/`, `=` and others alone, so teammate-written text in a hover could form an entity (`&amp;` rendered as `&`), and an indented line could start a code block.

## [0.60.0] - 2026-11-20

### Added

- A language-server plugin can return a `Lens` with only `data` and fill in its title and command in `Plugin.resolve_lens`. The host sends it unresolved and resolves it on `codeLens/resolve`, so a lens that costs a read is only computed for the lines a client shows.
- For a client with no CodeLens (eglot; Zed by default), the host puts the resolved lenses on a hovered line into the hover and offers their commands as code actions, per ADR 0012's per-editor fallbacks.
- A plugin's `Context` has `folders` (every workspace folder) and `text(uri)` (the editor's buffer for an open document, else the file on disk).
- `witan_core.lsp.escape_markdown`, for rendering text a plugin does not control as plain text inside a hover.
- Hover, definition and references hand plugins the cursor column in code points, converted from whatever position encoding the client negotiated (UTF-8 for Neovim, UTF-16 by default), so a multibyte character earlier on the line no longer shifts the column a plugin indexes.

### Changed

- The language server makes stdin read as an empty non-terminal while it runs, as it already did for stdout, so no prompt can read a JSON-RPC message as its answer, even when the server is started by hand in a terminal.

## [0.59.0] - 2026-11-19

### Added

- The witan language server host, behind a new `lsp` extra on pygls 2.x (ADR 0012). `witan_core.lsp.server.serve` runs it on stdio; `witan_core.lsp.run_language_server` is the body both servers' `lsp` commands share. It loads plugins from the `witan.lsp.plugins` entry-point group, advertises the union of their capabilities, merges their hover sections, CodeLens lists and diagnostics in entry-point order, and owns a `witan.status` command reporting the plugins found and each workspace folder's repo, branch and target. Plugin calls run on one worker thread, with stdout redirected to stderr and a plugin's `SystemExit` turned into a failed request.
- `witan_core.lsp` is the plugin interface (`Plugin`, `Capability`, `Folder`, `Route`, `Lens`, `Note`, `Location`, `BOUND_TOOLS`). It is stdlib only, so a server imports it without the extra. A plugin declares symbol resolution as a capability, and `BOUND_TOOLS` is the ADR's enumerated tool list; the host refuses a plugin that names a tool outside it or a command outside `witan.*`. Bound tools take keyword arguments only, as a deployment's `RemoteServerProxy` does, and `Plugin.references` receives the request's `includeDeclaration`.
- Each workspace folder routes to its own target: `--target` or `WITAN_TARGET`, else `match_*` against the folder's own path and remote. The host opens one tool provider per deployment and serves one local store per plugin per process, anchored by the first folder that plugin routes to one; a folder routed to a second local store gets one Information diagnostic and no features. A `Route.guard` gives folders that share a store their own provider, for witan-council's per-folder write guard.
- `witan_core.lsp.testing` runs the server in-process over OS pipes against a real pygls client, for the language-server tests in all three packages.
- `witan_core.target_config.match_target_at(targets, path)`, `witan_core.repo_key.remote_uri(path)` and `checkout_branch(path)` route and identify a checkout by its path alone, ignoring `CLAUDE_PROJECT_DIR`, `WITAN_REPO` and the cwd.
- `witan_core.target_config.named_target(targets, name)` and `witan_core.repo_key.git_remote_url(path)`, moved from the servers so the unknown-target error and the origin-first remote lookup have one implementation.

## [0.58.0] - 2026-11-19

### Added

- `witan_core.omnigraph.stamp_schema_applied(schema_file, store)` records a schema as applied to a local store, the stamp `schema_apply_if_changed` compares against. `schema_apply` writes its stamp through it. It is for a caller that knows the store is current without running the apply, e.g. witan-code when `schema plan` reports no steps, so both paths write the same stamp. Like `schema_apply`, it never raises on a directory it cannot write.

## [0.57.0] - 2026-11-16

### Added

- `witan_core.graph_ids` holds the cluster code-graph id: `code_graph_id(repo)`, `CODE_GRAPH_PREFIX`, `BRIDGE_GRAPH_ID` and `GRAPH_ID_RE`. It moved from `witan_code.config.graph_id`, whose algorithm ol-infrastructure kept a byte-for-byte copy of to declare the same graphs in `cluster.yaml`. The module is stdlib-only, so that stack can import it instead, and `tests/test_graph_ids.py` pins its output. `witan_core.omnigraph` now validates graph ids against the same `GRAPH_ID_RE`.

- `OmnigraphClient.profile`, a frozen `SubstrateProfile` declaring the store's backend (`local`, `s3`, `az`, `server`, or `mcp` for witan-code's MCP-tier client) and one predicate per capability that used to be read off `is_remote`: `shared`, `maintenance` (`client` or `server`), `asserts_actor`, `http_transport` and `admission_gated`. `http_contract` carries the HTTP contract the transport negotiated on `HEAD /healthz`, and reading it never probes.
- `OmnigraphClient.require(capability)`, which raises `CapabilityUnsupported` (a `RuntimeError` refusal with `backend` and `capability` fields) and first logs a `witan.capability.gap` record keyed `<backend>:<capability>`.

### Changed

- `optimize()` and `cleanup()` on a deployed-server store raise `CapabilityUnsupported` before running the CLI, instead of failing on omnigraph's own refusal of `--server`.
- The client's actor assertion, HTTP transport choice, write admission gate, call budget and unavailable-server wait now read the profile instead of `is_remote`. Behaviour is unchanged. `is_remote` stays for witan and witan-code callers until they move to the specific predicate.

### Fixed

- A comment in `omnigraph_install.py` said witan defaults `WITAN_EMBED_ENABLED`
  off. Nothing reads that variable, so it now says witan has no embeddings and
  no schema declares a `Vector` column. Comment only; no behavior change.

## [0.56.0] - 2026-11-13

### Changed

- `RemoteMCPProxy` no longer fills in the detected `repo` on a call that passes `all_repos`, in `_map_args` and in the journal's client context. witan-council now spells "every repo" `all_repos=True` and refuses a `repo` beside it. An explicit `repo=""` is still sent as given, and a current server refuses it.

## [0.55.0] - 2026-11-12

### Added

- `witan_core.timeutil.parse_timestamp` parses an ISO-8601 timestamp into an
  aware datetime, reading a naive one (what omnigraph returns for a
  `DateTime`) as UTC and keeping an offset that is present. It raises on a
  value that won't parse, so each caller decides what that means. witan
  had eight copies of this parse; they now all call this one.

## [0.54.0] - 2026-11-12

### Added

- `RemoteMCPProxy._replay_result(entry, plan, result)`, called with a replayed
  write's result before the replay reports it applied. A binding whose tool
  refuses by returning an answer rather than raising returns a substitute
  entry, which is sent in the write's place and reported `substituted`. A
  retryable write whose substitute cannot be sent stays queued. The default
  returns `None`, so replay behaves as before.

## [0.53.0] - 2026-11-12

### Added

- The `mcp.tool_call` log line carries `client_name` and `client_version`, the calling client's self-reported MCP `clientInfo`. A post-release check can now tell an un-upgraded client from a fix that didn't work. Both strings are capped at 128 characters. A client that never set its own reports the SDK default, `mcp 0.1.0`.
- The remote proxy (the witan and witan-code CLIs' remote mode) names itself `witan-remote-proxy <witan-core version>` instead of `mcp 0.1.0`, so its calls aren't mistaken for an un-upgraded witan-code's.

## [0.52.0] - 2026-11-12

### Changed

- `acquire_store_flock` returns the locked file descriptor (`int`) instead of an open file object. Callers that only pass it back to `release_store_flock` are unaffected.
- On Windows the token-cache write retries `os.replace` for up to two seconds, because Windows refuses to replace a file another process has open for reading.

- `witan setup` installs omnigraph 0.15.0 (tag `v0.15.0`). Its
  `omnigraph version --json` reports storage format 16, serving 14 to 16,
  and HTTP contract 0.14, the same as 0.14.0, so no graph is rebuilt and the
  contract negotiation is unchanged. 0.15 sign-ins write a login cache that
  older binaries refuse, so log out with 0.15 before going back to 0.14.

- A store that stays unreachable at a Kubernetes Service name
  (`*.svc`, `*.svc.cluster.local`) from outside a pod says that the name
  resolves only inside its cluster and points at registering and selecting
  a `witan target add --remote-url --oidc-issuer` target, instead of reading
  like an outage.

### Fixed

- `witan_core.omnigraph`, `witan_core.remote.oidc` and `witan_core.remote.journal` import on Windows. Their file locks go through a new `witan_core._filelock` helper (`fcntl.flock` on POSIX, unchanged; `msvcrt.locking` on Windows), and the operator-config temp dir check no longer calls `os.getuid` there. Both CLIs previously failed at import on Windows.
- A `file:///C:/...` store URI resolves to `C:\...` on Windows instead of a path under the current drive's root.

- A full-text index that needs rebuilding is classified as
  `FULL_TEXT_REBUILD_REQUIRED` from 0.15's message too. 0.15 names the remedy
  `omnigraph index rebuild --kind full-text` (upstream #1150), which neither
  the CLI nor the HTTP prose markers matched, so on the CLI path the refusal
  was classified as a generic fatal error.

## [0.51.1] - 2026-11-10

### Changed

- `chunking.chunk_records` packs nodes and edges into one sequence of
  batches (every node still before any edge) instead of batching the two
  groups apart. The batch holding the last nodes now takes the first edges,
  so a load that fits the budget is one batch, and one commit, instead of
  two.

## [0.51.0] - 2026-11-05

### Added

- `omnigraph_install.reported_build()` reads a binary's version, commit, HTTP
  contract and storage formats from `omnigraph version --json`, returning an
  `OmnigraphBuild`. A pre-0.14 binary has no `--json`, so it raises
  `RuntimeError` naming the stale install rather than being read.

- `OmnigraphClient(..., actor=...)` asserts the actor its token belongs to on
  every remote request: `Omnigraph-If-Actor` over the pooled transport
  (query, mutate, load, export, commit list) and `--as` on a write over the
  0.14 CLI. A 0.14 server refuses a token that resolves to anyone else with
  `412 actor_mismatch` before doing anything; a 0.13 server ignores the
  header. Without `actor`, requests are unchanged.
- `ACTOR_MISMATCH` classifies that refusal. It is terminal and never a lost
  race: a compare-and-swap caller gets a `RuntimeError` naming the actor,
  not `OmnigraphConflict`, and group commit fails every member of the group
  instead of reading the 412 as the fenced member's failed precondition.

### Changed

- `bin/check_omnigraph_format.py` reads the storage format and HTTP contract
  from `omnigraph version --json` instead of regex-parsing the text output.

- An omnigraph 0.14 error is classified from its `code` and
  `disposition` (`classify_disposition`) instead of its status and message
  markers, on the pooled transport and for a served JSON error from the CLI.
  The markers stay for a body without a disposition (a 0.13 server or a
  relay), and for the two conditions no code names: a graph that failed to
  open and a drifted dataset. `Outcome` carries the parsed `Disposition`, and
  `error_disposition` replaces `disposition_effects`.
- Group commit replays a failed group one write at a time when a 0.14
  server's disposition says `effects: none`, or `unknown` under
  `bad_request` or `payload_too_large`. 0.14 reports `unknown` for a refusal
  inside a write such as a missing edge endpoint, which upstream's mutation
  path raises before its only publication; a write it could not settle
  answers `500 outcome_unknown` and is never replayed.

### Removed

- `reported_internal_schema()` and `reported_internal_schema_range()`. Use
  `reported_build().writes` and `reported_build().serves`.

### Fixed

- `StoreUnavailable` no longer says witan "could not connect" when the server
  answered. A remote call that exhausts the unavailable budget on a refusal the
  server sent (an HTTP 503 over the pooled transport, an omnigraph 0.14 CLI exit
  75, or a 0.13 CLI reporting a graph that is still loading) now says the
  server answered but kept refusing the call as unavailable, so an operator
  checks the server's state instead of the network. A connect failure keeps the
  "could not connect" wording.

- The omnigraph installer (`witan setup`, `witan-code setup`) no longer
  replaces a binary newer than its pin. A newer binary may already have
  stamped local stores with a storage format the pin refuses (0.14 writes 16,
  which 0.13 won't open), so it is left in place with a message saying why. A
  strict install (`install_omnigraph()`'s default, which CI uses) raises
  `OmnigraphInstallFailed` instead. Delete the binary and re-run to install
  the pin anyway. Releases before this one still downgrade.

## [0.50.0] - 2026-10-29

### Changed

- Pins omnigraph 0.14.0 (`v0.14.0`, digests from the release), which writes
  storage format 16 and reads 14 to 16. `_OMNIGRAPH_INTERNAL_SCHEMA` moves
  14 to 16 and `HTTP_API_CONTRACT` to `0.14`. The first write a 0.14 binary
  makes to a format-14 graph stamps it 16, which a 0.13 binary then refuses,
  so there is no way back once a 0.14 server has written.
- The pooled transport negotiates the HTTP contract per server instead of
  pinning it, so witan and the data tier deploy in either order. It probes
  `HEAD /healthz` on first use and speaks the stamp when it is in
  `SUPPORTED_HTTP_API_CONTRACTS` (`0.14`, `0.13`), and on a
  `400 api_contract_mismatch` stamped with a supported contract it switches
  and resends once, writes included, since the server refuses before
  applying anything. It logs a warning when the server is not on the pinned
  contract. `contract_violation` takes the contract the request carried.
  `RESPONSE_CONTRACT_REQUIRED` is gone: every supported server stamps its
  responses, so an unstamped one is always a violation.
- A CLI failure's JSON error object on stdout is classified even when stderr
  is not empty. 0.14 prints the resolved target on stderr for every call, so
  a read's failure (a recovery barrier, a conflict, an unreachable server)
  was otherwise classified from that line alone and reported as fatal.
- The 0.14 CLI's exits are read: 2 (partial or unknown effects) is never
  retried and a write raises `WriteIndeterminate`, 64 (a refused command
  line) is fatal, and 75 from a 503 gets the unavailable-server budget
  instead of the admission cap's. Adds the `OUTCOME_UNKNOWN` outcome kind.
- A write whose HTTP error body carries a 0.14 disposition with `effects`
  `partial` or `unknown` is classified `OUTCOME_UNKNOWN` and raises
  `WriteIndeterminate` instead of being retried. 0.14 answers a load whose
  fork published before its rows were refused with a 409 that says
  `partial`, which the 409 rule would otherwise have replayed.

### Added

- `_OMNIGRAPH_MIN_INTERNAL_SCHEMA` (14) declares the oldest format the pinned
  binary opens in place, and `reported_internal_schema_range()` reads it from
  `omnigraph version`'s "serves vN to vM". Both images label it
  `edu.mit.ol.omnigraph.min-internal-schema`, so ol-infrastructure's preview
  can accept a 0.14 image against a root that still holds format 14.

### Removed

- `StoreQuarantined`, `RUNBOOK_URL`, `sidecar_operation_id`, and the
  `STORE_QUARANTINED` classification with its `QUARANTINE_MARKERS` /
  `is_store_quarantined`. They matched the 0.11 "OCC recovery sidecar … manifest
  delta differs" error, but omnigraph 0.12 removed recovery sidecars and
  0.13 and later cannot open a format 8 or 9 store that carries one, so no binary
  witan drives can produce that message. `recovery required for operation`
  keeps its `RECOVERY_REQUIRED` classification. The store-quarantine runbook
  stays, for converting an old local store with `witan migrate storage`.

## [0.49.0] - 2026-10-28

### Added

- `OmnigraphClient.commit_list(branch)`: the commits reachable from a
  branch's head. A deployed server is asked with
  `GET /graphs/<id>/commits?branch=…` (`PooledTransport.commits`), a local
  store with `omnigraph commit list`. Output that is not a commit array
  raises.

### Changed

- A client that injects `--branch` into `query` and `mutate` (witan-code's
  branch views) now uses the pooled HTTP transport against a deployed server
  and sends the branch as the request body's `branch`, which the 0.13.0 and
  0.14.0 servers both read. Previously those calls shelled out, which the
  0.14 CLI refuses for a plain-http server. An injected arg with no body
  field still keeps the client on the CLI. A missing branch is a 404
  `not_found` and fails on the first attempt.
- Group-commit lanes are keyed on the injected args too, so writes to two
  branches are never committed together.

### Fixed

- Manifest/Lance HEAD drift (`NEEDS_REPAIR`) is now terminal on the first
  attempt, with omnigraph's own message attached and a pointer to
  `omnigraph repair --json` for the diagnosis. The client used to shell out to
  `omnigraph repair --confirm --force` and retry, but neither 0.13 nor 0.14
  accepts those flags (their `repair` only diagnoses), so the call failed
  argument parsing, was discarded, and the retry met the same drift until the
  attempt budget ran out.

### Removed

- `OmnigraphClient._repair`, and the `env` keyword of `_with_retry_policy`
  and `_retry_loop`, which only `_repair` used.

## [0.48.0] - 2026-10-28

### Added

- CLI addressing follows the installed omnigraph binary. `cli_speaks_targets`
  runs `omnigraph version --json` once per binary file: 0.14 reports
  `protocols.target: 2` and gets `--target`, while 0.13, which exits 2 on
  `--json`, keeps `--store`/`--server`/`--graph`. Any other protocol raises.
  `store_cli_args` now takes `binary=` (required) and `token=`. On 0.14 a
  local store is `--target <absolute path>`, and a server is a `witan` server
  target in an operator config that witan generates and passes with
  `--operator-config`. That config names `WITAN_OMNIGRAPH_TOKEN` as the
  target's token source, so the file holds no secret and each subprocess
  carries its own actor's token. Local calls pass a generated config too,
  because 0.14 refuses a whole command when `~/.omnigraph/config.yaml` holds
  an entry it cannot parse (e.g. a 0.13-format `profiles:` block).
- `store_address(uri, graph_id)`, the binary-independent identity of a store,
  for callers that compare two spellings of one store.
- `init_cli_args(binary)`: the generated empty operator config for
  `omnigraph init` on 0.14, which keeps its positional URI but still reads
  `~/.omnigraph/config.yaml`.
- `write_quiet_args(binary)`: `--quiet` on writes for a pre-0.14 CLI only,
  since 0.14 removed the flag and exits 64 on it.

### Changed

- `store_subprocess_env` sets a remote store's token as both
  `OMNIGRAPH_BEARER_TOKEN` (read by a pre-0.14 CLI) and
  `WITAN_OMNIGRAPH_TOKEN` (read by 0.14 through the generated config), and
  strips both for a local or `s3://` store. The ambient
  `OMNIGRAPH_BEARER_TOKEN` is still the fallback for a remote store with no
  configured token, over the CLI and the HTTP transport alike.
- `schema_apply` addresses its store with `store_cli_args`, because 0.14
  dropped `schema apply`'s positional URI.
- On a 0.14 binary, `store_cli_args` raises `RuntimeError` for what that CLI
  cannot reach: a direct `s3://` or `az://` store, and a plain `http://`
  server other than an anonymous loopback one (0.14 sends a token only over
  HTTPS). Reads and writes that go over the pooled HTTP transport are not
  affected.

## [0.47.0] - 2026-10-28

### Changed

- `OmnigraphClient.load_batch` and `export_to` now reach a deployed
  omnigraph-server over the pooled HTTP transport instead of the `omnigraph`
  CLI. A load posts its NDJSON to `POST /graphs/<id>/load/ndjson` and an export
  streams `POST /graphs/<id>/export` straight to the output file, under the same
  retry policy and write gate as before. These are the routes the 0.13 CLI
  itself calls for a remote store, and both exist unchanged in 0.14. The 0.14
  CLI refuses a plain-http server target, which is what the deployed data tier
  is, so the subprocess path would have stopped working at that pin bump.
  Local and `s3://` stores keep the CLI, as does a remote store with
  `WITAN_OMNIGRAPH_HTTP=0`.
- A branched client's `load` (witan-code's `--branch <view> --from main`) goes
  over HTTP as the route's `branch` and `from` query parameters. A subclass
  that injects any other flag into `load` is refused with an error rather than
  having the flag dropped.
- A remote load's return value is now the server's `GraphBatchLoadOutput` JSON
  rather than the CLI's printed summary.

## [0.46.0] - 2026-10-26

### Security

- The device-authorization login now uses PKCE (RFC 7636, `S256`). Each device
  code request, including the plain `openid` fallback, sends a `code_challenge`,
  and every token poll sends the matching `code_verifier`. A fresh device code
  gets a fresh verifier. Keycloak accepts these on a client that does not
  require PKCE, so this ships before the `witan-cli` client is switched to
  require `S256`.

## [0.45.0] - 2026-10-23

### Performance

- Concurrent remote writes from one actor to one graph now share a commit
  (`witan_core.group_commit`). A write on an idle graph commits at once and
  alone, as before. Writes that arrive while a commit is in flight wait for it,
  and the oldest of them then commits everything queued as one composed
  mutation (at most 64 statements and about 256 KiB of params). On omnigraph
  0.13 commits to one branch serialize, so this is what lets a graph take more
  than about one write a second. Against a local omnigraph-server 0.13.0, 240
  single-row writes from 16 threads went from 240 commits at 27 writes/s to 30
  commits at 244 writes/s. A single thread is unchanged. Against QA's deployed
  witan (`task_comment` from one actor), 8 serial writes took 8 commits at 1.1
  writes/s, 48 writes from 16 threads took 8 commits at 8.4 writes/s, and 96
  from 32 threads took 9 commits at 13.8 writes/s.

  Each caller still gets its own outcome. A group holds one actor (omnigraph
  authorizes a request once and records one actor on its commit), never mixes
  deletes with inserts or updates, and carries at most one fenced
  (`if_commit`) write. That write goes first and the commit is fenced on its
  head. A refused fence fails only that caller, with the error it would have
  had alone, and the writes queued with it go into the next commit. A queued
  fenced write whose head a commit by this actor's lane has already replaced
  is refused without a round trip. A group the server rejects with 400 or 413
  before any effect, or that is missing a parameter, is replayed one write at
  a time, each on its own caller's thread. A 400 carrying a DataFusion error
  (`query: ...`) is excluded, because omnigraph marks that one
  completion-uncertain, and every member gets `WriteIndeterminate`.

  Only the oldest queued write passes through the write gate, so a write
  queued behind a commit gets the gate's checks instead. It is refused unsent
  with `WriteQueueFull` when its `WITAN_REMOTE_CALL_BUDGET_SECONDS` runs out,
  when it has queued longer than `WITAN_REMOTE_WRITE_QUEUE_SECONDS`, or when
  the graph's measured commit time no longer fits in what its call has left.
  Any other failure, including one whose outcome is unknown, reaches every
  member, so every member of that group re-reads before retrying.

  Only remote writes over the HTTP transport are grouped. Set
  `WITAN_GROUP_COMMIT=0` to turn grouping off.

## [0.44.1] - 2026-10-20

### Fixed

- The CLI transport no longer passes a query's or mutation's params, or a
  composed batch's source, on the command line, so neither is limited by
  ARG_MAX. Linux caps a single argv element at 128 KiB, and a write past it
  (a task with a 200 KiB description, or a batch of 128 `merge_task`
  statements) failed with `Argument list too long` before omnigraph ran.
  `read`, `change` and `change_many` now write them to files in a private
  temporary directory (under `TMPDIR`, removed when the call returns) and pass
  `--params-file` and `--query <path>`. The HTTP transport is unchanged.
  Every local call therefore needs a little space in `TMPDIR`. When the
  payload cannot be written there, the call raises `RuntimeError` naming the
  directory, the same error a CLI that could not run raises.

## [0.44.0] - 2026-10-20

### Added

- `RemoteMCPProxy` can queue a write it could not send in a per-deployment
  journal (`witan_core.remote.journal`, under `$XDG_DATA_HOME/witan/journal/`)
  and returns a `{"buffered": true, ...}` result instead of raising. The
  journal replays oldest first at the start of the next call whose connection
  opens, under an `fcntl` lock so two processes never send the same entry.
  A write that is unsafe to apply twice replays at most once: it leaves the
  journal before it is sent. Which tools queue is a binding's choice
  (`_buffers`); the base proxy queues nothing, and `buffer_writes=False`
  turns queueing off for one proxy. `replay_journal()` replays on demand.
  The journal file is created `0600`.
- `RemoteNotSent`, a `RemoteUnreachable` raised only when the connection never
  opened, so the call provably did not reach the deployment.

## [0.43.1] - 2026-10-19

### Changed

- `report_install` now prints the paths in `InstallResult.removed`, so
  `witan setup` and `witan-code setup` show the duplicate Pi skill copies they
  remove ("would remove" under `--dry-run`).

## [0.43.0] - 2026-10-16

### Added

- `report_install` prints an install result's `notices`, one `⚠ action` line each (`ACTION:` without a rich console). For Codex that is the line saying a newly written hook won't run until it is trusted with `/hooks` in the Codex TUI, which `witan setup` and `witan code setup` never showed before.
- `codex` is an `AgentName`, labelled "Codex CLI", so both servers' `setup --agent codex` installs into Codex alone.

### Changed

- The `cli` extra requires `agent-config-kit>=0.13`, the first release with `InstallResult.notices` and the `codex` platform. `report_install` reads `prerequisites` directly instead of through `getattr`, since every release the floor admits has it.

## [0.42.0] - 2026-10-16

### Added

- `OmnigraphClient.change_many` takes `if_commit`, fencing the whole batch the way it fences `change`: the commit applies only while that branch head is current, over HTTP (`/mutate/if-graph-commit`) and the CLI (`--if-commit`), and a refusal means no step was applied. It cannot be combined with `chunk_size`, since chunks are separate commits.

## [0.41.0] - 2026-10-15

### Added

- The pooled HTTP transport sends `Omnigraph-Http-Api: 0.13` on every request.
  omnigraph-server 0.13 answers `400 api_contract_mismatch` without it; 0.11
  ignores it.
- The transport checks the same header on responses before decoding the body.
  A response stamped with another contract is terminal. Once the pinned
  storage format reaches 14, a response with no stamp is too (a successful
  one, or any refusal of a write), because without the server's stamp a
  429/503/409 no longer proves nothing was applied. A read that failed
  unstamped keeps its ordinary classification, since repeating a read is safe.

### Changed

- `OmnigraphClient.cleanup`'s documentation describes `keep` as omnigraph
  0.12+ does: the newest N graph commits of every live branch, where 0.11
  counted versions per table. The arguments passed to the CLI are unchanged.

- The pinned omnigraph binary moves from 0.11.0 to 0.13.0, and the declared
  storage format from 9 to 14. 0.13 reads only format 14, so a local store
  written by 0.11 has to go through `witan migrate storage` after
  `witan setup` installs the new binary, and every deployed graph is rebuilt
  in the cutover.
- With the format at 14, `omnigraph_http.RESPONSE_CONTRACT_REQUIRED` is on.
  A successful response, or any refusal of a write, that carries no
  `Omnigraph-Http-Api: 0.13` stamp is a contract violation. Against a 0.11
  server a client on this release cannot decode reads, and its writes are
  applied and reported as indeterminate, so the server moves first.

### Fixed

- `now_iso()` emits millisecond precision. omnigraph 0.12 and later refuse a
  `DateTime` with non-zero fractional digits past the third, which every
  timestamp witan wrote carried. 0.11 already truncated them on write, so
  stored values do not change.

- `reported_internal_schema()` reads omnigraph 0.13's version line,
  `internal-schema 14 (serves v14 to v14)`. It took the last token as the
  number and raised `ValueError` on it.
- A failed CLI call's error is read from stdout when stderr is empty. On
  omnigraph 0.13 a server-backed read made with `--format json` prints its
  failure as JSON on stdout, so those failures were classified as fatal and
  raised with no message.
- The 0.13 CLI's "server discovery connection failed … this data request was
  not sent" is recognised as an unreachable server and waited out, as
  `tcp connect error` was.
- A `503 graph_unavailable` for a blocked graph ("an operator must apply an
  explicit correction or restart") fails at once. Over HTTP it was retried
  for the whole restart budget, and a blocked graph stays blocked until the
  next restart. The loading and transitioning 503s are still waited for, now
  over the CLI as well.
- CLI exit code 75, and a read that fails with the `too_many_requests` code,
  are classified as the admission cap.

## [0.40.1] - 2026-09-28

### Changed

- Allow cyclopts 5 in the `cli` extra (`cyclopts>=4,<6`). The lower bound
  stays at 4 so the servers can depend on this release and on 0.40.0 alike.

## [0.40.0] - 2026-09-25

### Added

- `witan_core.cli.report_install` prints an `InstallResult`'s
  `prerequisites` (agent-config-kit's platform-prerequisite preflight, e.g.
  Pi's pi-mcp-adapter check) as a warning or a note under the platform's
  paths. It reads the field with `getattr`, so results from an older
  agent-config-kit without it still print as before.

## [0.39.0] - 2026-09-22

### Added

- **`Refusal.log_safe_message`: a refusal must opt in before its message is
  logged.** Off by default. The assumption it replaces was that a refusal's
  message is safe because it is written for the caller, and that does not hold:
  `witan_code.ingest.IngestRefused` is raised from `mutate_many` as
  `f"Every step needs a non-empty {field!r}; got {value!r}."` over the caller's
  own step. Set it `True` only where the message is built from identifiers (a
  graph, a slug, an actor id, a count) or is masked by that type's own
  contract, as `scan.enforce.WriteBlocked` documents.

  Five of the nine opted in. The four that did not are `IngestRefused`, whose
  message is the caller's own step value, and `WriteIndeterminate`,
  `AdmissionCapExceeded` and `StoreQuarantined`, whose raise sites all append
  `\n{err.strip()}` -- and `err` is whatever the transport produced, a non-JSON
  HTTP body passed through verbatim or the CLI subprocess's whole stderr.
  `StoreQuarantined` keeps the sidecar operation id an operator needs on its
  `operation_id` attribute, so that survives as a structured value even though
  the prose does not reach the log.

- **`StoreQuarantined`: a typed refusal for a graph held shut by an unresolved
  OCC recovery sidecar.** The message `OCC recovery sidecar '<id>' … but its
  manifest delta differs` was classified as a generic failure, so every read and
  write retried the full budget and surfaced as opaque prose. It now refuses on
  the first attempt — for reads as well as writes, since the sidecar does not
  clear on its own — carries the sidecar's operation id, and points at
  `docs/guides/store-quarantine-runbook.md`. Deliberately not `needs_repair`:
  `omnigraph repair` cannot open a graph in this state either.

### Changed

- **A failed `mcp.tool_call` line now says why it failed**, carrying
  `error_type`, `refused`, and `error` where the message is safe to log.
  fastmcp logs a `FastMCPError` as `Error calling tool '<name>'` with
  `exc_info=False` and never renders `str(exc)`, so a refusal reached the log
  with no text at all: Production spent two days showing `code_store_views`
  erroring on 27% of calls with the reason (`ClusterGraphMissing`, a repo that
  has no cluster graph) readable only in the Tempo span's status message.
  `error_type` alone answers that and is always present.

  `refused` is log-only and the metric is untouched --
  `witan_tool_calls_total` still counts a refusal under `outcome="error"`,
  because the error-ratio alert's headline case, a quarantined graph answering
  every request with "not served", is itself a refusal.

  A VALIDATION failure never carries its message, on either arm: the line gets
  `error_withheld: true` plus `error_count` and `error_types`, allowlisted
  against pydantic's own `ErrorType` literals. Three separate routes put
  somebody's data in that message, each confirmed by running it. `msg` is not
  covered by `include_input=False`, and for the BUILTIN codes `value_error` and
  `assertion_error` pydantic renders the raised exception's own text, so a
  validator doing `raise ValueError(f"rejected {value}")` yields
  `"Value error, rejected <the value>"` -- allowlisting the code does not help,
  because those codes are on the allowlist. A `PydanticCustomError` controls
  both its `type` and its `msg`. And `loc` names the offending key for
  `extra_forbidden` or a dict-key failure.

  This covers a model failing inside a tool BODY as well as bad arguments. An
  earlier revision kept the body message on the reasoning that such a failure
  is always one of our own models; that was wrong.
  `witan_code.config._Target` is a `BaseModel` built straight from TOML by
  `_parse_targets` with no `except ValidationError` in that module, and
  `cfg_module.load()` runs on tool paths.

  A PLAIN exception keeps its message, because fastmcp's `except Exception` arm
  has already written the same text to the log in full, with a traceback,
  through `logger.exception`. That reasoning does not extend to a
  `FastMCPError` which is not a `Refusal` -- it takes the `exc_info=False` arm
  like a refusal does -- but the only one reaching here today is fastmcp's own
  `NotFoundError("Unknown tool: ...")`, whose payload is already the `tool`
  field.

  A failure that breaks the describer itself logs `error_undescribable: true`,
  which is a different thing from a message deliberately withheld.

- **Writes to an `s3://` store are serialised within the process.** `s3://` was
  grouped with `http(s)://` as unlockable, which is true of flock and false of a
  mutex, so two concurrent tool calls in one `witan serve` could race the same
  manifest version and quarantine the graph (agent-kit#364). `store_write_lock`
  now covers all three tiers: flock for a local path, a per-URI in-process
  `RLock` for `s3://`, nothing for a served store. Writers in *separate*
  processes against one `s3://` root are still uncoordinated — that topology
  wants a served single-writer target. Consequence worth knowing: `store_merge`
  into an `s3://` target now holds that lock across export → reconcile → load,
  so it blocks the process's other writes to that graph for the duration, as it
  has always done for a local target.

- **Optimistic-concurrency retries back off with full jitter.** The fixed
  `0.05 * attempt` schedule had no jitter and spent about 1.4s across all
  eight attempts, which is shorter than one served mutate, so a steady stream
  of writers could win every round against a slower one. Retries now sleep a
  random time up to `0.1 * 2**(attempt-1)`, capped at 1s, and stop rather
  than start a retry past the call's deadline when one is set.

- **A write that exhausts its conflict retries raises `WriteContention`.** It
  is a `RuntimeError` and a `Refusal`, so existing `except RuntimeError`
  callers are unaffected, fastmcp logs it at WARNING instead of reporting a
  Sentry ERROR, and the caller is told nothing was written and the write can
  be retried. A read that exhausts them still raises a plain `RuntimeError`.

## [0.38.0] - 2026-09-21

### Added

- **`RemoteMCPProxy.ensure_tool_schema()` / `prime_tool_schema()`**, for a
  caller about to issue several tool calls concurrently. `_invoke_once`
  resolves the tool surface lazily, which is right for sequential use but
  means every worker in a fan-out lists it: measured at four `tools/list`
  sequences for a four-call wave on a cold proxy, where the sequential shape
  issued one. Priming first trades one connection for N-1 fewer listings.
  Idempotent and connection-free when the cache is warm. Deliberately not a
  lock inside `_invoke_once`, which would deadlock the shared-event-loop
  caller (`witan.remote.serve`).

- **`OmnigraphClient.statement(verb, source, *cli_args)`: run one inline GQ
  statement.** omnigraph 0.11 serves branch work as GQ over the canonical
  routes (upstream RFC 0055): `branch list` on `query`, `branch
  create`/`delete`/`merge` on `mutate`. A caller no longer needs a second
  subprocess shape for it. A statement sends no params key at all (0.11 refuses
  a branch statement that carries one, even an empty one), injects no
  `_extra_args`, and may therefore use the pooled HTTP transport even on a
  client that is otherwise pinned to the CLI by its extra args.

  The route does not widen authority: a statement is authorized as its branch
  action, so `branch delete` on `/mutate` checks `branch_delete`, not the
  `change` that route otherwise implies. Verified against a 0.11.0 server
  running witan's own code-graph Cedar bundle.

  `source` is restricted to branch statements, which is a security boundary
  rather than a convenience. The secret/PII write `guard` is
  `(query_name, params) -> params` and cannot scan raw GQ, so an arbitrary
  inline mutation on a guarded client would persist its literals unscanned.
  A branch statement's only operand is a branch name, which makes the question
  moot instead of merely unlikely. Use `change`/`change_many` with a named
  query for anything carrying data.

### Changed

- **`PooledTransport.query`/`mutate` take `params: dict | None`.** `None` omits
  the key from the request body; every existing caller keeps sending its dict,
  empty or not.

- **`configure_sentry` no longer turns a dropped OTLP batch into a Sentry
  issue.** The exporters log "Failed to export ... batch due to timeout, max
  retries or shutdown." at ERROR when the collector is unreachable, which is
  not something witan can act on. The line still goes to stderr. A
  non-retryable export failure (e.g. a 401 from wrong OTLP headers) is still
  reported.

## [0.37.0] - 2026-09-17

### Added

- **`OmnigraphClient` can export an AWS CLI profile for `s3://` stores.**
  `s3_profile` resolves through `aws configure export-credentials` before each
  omnigraph subprocess, supporting static, SSO, assumed-role, and
  `credential_process` profiles without persisting credentials. `s3_region`
  supplies both standard AWS region variables. Non-S3 stores ignore both.

## [0.36.0] - 2026-09-15

### Added

- **`export_rows.normalize_export`: prepares an exported row set for a keyed
  format-9 load.** Node rows move `data.id` to a top-level `id`; edge rows lose
  their id, which 0.11 refuses on a keyed edge and derives from the key; and
  duplicate edges collapse per `(edge, from, to)` to one whole row, ranked by
  confidence (asserted over inferred), then `created_at`, then position. It
  works on the whole set because a duplicate pair anywhere in one load fails
  that load. `parse_export_ts` (moved from witan) reads 0.8 strings, 0.9/0.10
  epoch milliseconds and 0.11 naive strings.

### Changed

- **omnigraph is pinned to v0.11.0, which reads storage format 9.**
  `_OMNIGRAPH_INTERNAL_SCHEMA` moves 6 -> 9, and 0.11 opens only formats 8 and
  9, so a format-6 graph has to be rebuilt before this client can open it.
  Images built from this release cannot serve a format-6 data tier. The
  migration is in `docs/internals/design/omnigraph-0-11-upgrade-spec.md`.

### Fixed

- **Read rows carry every projected field again.** omnigraph 0.11 drops
  null-valued fields from query rows. `OmnigraphClient.read` restores them as
  `None` from the response's `columns`, so `row["assignee"]` on an unassigned
  task no longer raises `KeyError`.

## [0.35.0] - 2026-09-15

### Added

- **`refusal.Refusal`: a designed refusal logs at WARNING and never becomes a
  Sentry issue.** fastmcp logs an ordinary exception out of a tool with
  `logger.exception`, and `configure_sentry`'s `LoggingIntegration`
  (`event_level=ERROR`) sent every admission-control refusal, scanner block and
  unprovisioned-identity lookup to Sentry as an error with a stack trace.
  `Refusal` is a fastmcp `ToolError` whose `log_level` is WARNING, so fastmcp
  logs it without a traceback at that level and the client still receives the
  exception's own message. It is mixed into each refusal type rather than
  converted at the tool boundary, because the CLI calls tool functions directly
  and catches these by their builtin types.

### Changed

- `omnigraph.WriteQueueFull` and `omnigraph.WriteIndeterminate` are refusals.
  Both are still `RuntimeError`s.
- The two admission-cap failures in the retry loop raise the new
  `omnigraph.AdmissionCapExceeded`, a `RuntimeError` refusal, instead of a bare
  `RuntimeError`. The messages are unchanged.
- `ActorTokenResolver.resolve` raises the new `identity.ActorTokenMissing`, a
  `LookupError` refusal, instead of a bare `LookupError`.

## [0.34.0] - 2026-09-04

### Added

- **`elicit.ConsoleContext` / `elicit.with_console_ctx` — the terminal as an
  elicitation surface.** A CLI dispatches tools in-process, bypassing MCP, so
  FastMCP injects no `Context` and every `confirm`/`text` took its `ctx is None`
  branch: the prompts were unreachable by construction for a local CLI user, and
  the tool source read as though they worked. `with_console_ctx` is the seam a
  CLI's tool-unwrapper calls to hand a tool a terminal-backed context. The
  remote path already reached those prompts through
  `remote.proxy.console_elicitation_handler`, which is now built on the same
  shared `console_prompt` so the two dispatch paths cannot drift.

### Fixed

- **"Nobody to ask" is no longer answered as "no".** A decline is a real answer
  and lands as `False`; "there is no terminal" is a different outcome that has
  to reach the call site as `default_when_unsupported` — the behavior it had
  before elicitation existed. `RemoteServerProxy` advertised the elicitation
  capability unconditionally and then declined every ask when stdin was not a
  tty, collapsing the two, so a cron run or hook against a deployment silently
  *aborted* the writes at every call site whose default is `True`. The new
  `elicit.has_terminal` decides it before an ask is set up: no terminal means no
  capability advertised and no context handed to a tool. A human who refuses at
  a live prompt (blank, Ctrl-D, Ctrl-C) still declines — Ctrl-C at "Proceed?"
  must never mean yes, whatever the non-interactive default is.

## [0.33.1] - 2026-09-03

### Fixed

- **The read path now validates declared-vs-supplied query parameters, matching
  the check the mutate path (`compose_batch`) already runs.** `_read_rows` (behind
  both `read` and `read_with_commit`) previously sent whatever params a caller
  passed with no check that every parameter the query declares was supplied. On
  an omnigraph engine predating upstream #569, an unbound query variable did not
  error — it silently widened the read to every row instead of applying the
  intended filter. The check now raises `KeyError` naming the missing
  parameter(s) before the call reaches the CLI or server, on every omnigraph
  version. Same convention as the write path: an optional parameter must still
  be supplied explicitly as `None`, just not omitted. `compose_batch`'s own
  check is refactored onto the same `_declared_params` helper rather than
  duplicating the set-comprehension.

## [0.33.0] - 2026-09-01

### Changed

- **Floor raised to `fastmcp>=4,<5`; the `fastmcp>=3.4.2,<5` straddle is
  dropped.** FastMCP 4.0 went GA, so the version-sniffing shims that kept this
  package working on both the 3.4.x and 4.x line are gone: `_tool_input_schema`
  and `_next_cursor` (`remote/proxy.py`) now read the SDK v2 field names
  directly instead of falling back to the camelCase alias; `elicit.py` imports
  `mcp_types` unconditionally instead of behind a try/except; `caching.py`'s
  `hint_kwargs` always returns the `cache_ttl`/`cache_scope` hint instead of
  probing `FastMCP.__init__`'s signature first. No public API changed — this is
  a dependency-floor and internal-cleanup release, breaking only for a caller
  still resolving fastmcp 3.4.x, which pre-1.0 semver treats as a MINOR bump.
  Closes `tk-move-the-fastmcp-floor-to-4-when-4-0-goes-ga-454f78`.

### Fixed

- **`configure_logging`'s handler no longer captures `sys.stderr` at call
  time.** It built `logging.StreamHandler(sys.stderr)` once per process, so
  anything that rebound `sys.stderr` afterwards — pytest's `capsys`,
  `contextlib.redirect_stderr`, a CLI swapping the stream — left every
  subsequent log line going to a stream nobody reads. The module already
  documents this hazard for its *unconfigured* fallback and solves it there
  with `_LateBoundStderr`; the configured path had the same bug and kept it,
  because nothing configured logging early enough for it to surface. Adding
  `configure_observability()` to witan-code's CLI launcher surfaced it: the
  first test through the launcher pinned the handler to its own `capsys`, and a
  later test asserting on stderr saw an empty string. Both paths late-bind now.

## [0.32.2] - 2026-08-25

### Changed

- **Every branch of `RemoteMCPProxy._reclassifying` now chains from the
  exception it located, not from the one it caught.** Each classifier walks
  `_chain` precisely because anyio re-raises through an `ExceptionGroup` and
  the fault is a member of the group rather than the group itself — so
  `raise … from exc` handed a caller reading `__cause__` the container and made
  them redo the walk that had just been done for them. Five of the six raise
  sites did that; only `RemoteToolFailed` (fixed in #209, because its docstring
  published a `__cause__` contract the chaining made false) did not.

  `RemotePayloadTooLarge`, `RemoteWriteIndeterminate`, `RemoteCredentialRejected`
  and both `RemoteUnreachable` raises now put the located exception on
  `__cause__` and the group on `__context__`. **This is an observable change**,
  not the free consistency edit it was filed as: two existing tests asserted the
  group on `__cause__` and had to be updated. Anything walking these exceptions
  by hand should read `__context__` for the group.

  The rule is now stated once in the `_reclassifying` docstring rather than as a
  comment on the one branch that followed it — the branch count had already
  grown from three to six while each new classifier copied whichever neighbour
  was read first. Each branch has a test pinning `__cause__` / `__context__`.

## [0.32.1] - 2026-08-24

### Changed

- **Refreshed the pinned omnigraph `edge` digests** to the 2026-08-24T12:50Z
  build (upstream `972f1666c5`), from the 2026-08-21T00:11Z one
  (`62a9c3fe6b`). `edge` is force-updated on every push to upstream main, so a
  digest here goes stale on upstream's schedule rather than ours; this one had,
  and the checksum check was refusing the download. That is the check working,
  but it fails every fresh `witan setup` and every CI run until refreshed. All
  three tiers move together (installer, `docker/omnigraph-server.Dockerfile`,
  `docker/witan.Dockerfile`).

  Still 0.10.0, still internal-schema 6 — read off the new binary, so this is
  not a rebuild-every-graph event. Three upstream commits are in scope and only
  one carries Rust (#522, change-feed candidate scans); the change feed is not
  a surface witan uses. The one part of it that does touch witan's write path
  is an extra `omnigraph.no_by_source_delete=v1` transaction property stamped
  on every keyed write, which upstream documents as read-advisory and only its
  own pruning path reads. No error-prose or vocabulary rename, checked against
  the artifact as well as against the diff.

## [0.32.0] - 2026-08-21

### Fixed

- **The omnigraph installer's refusals now reach the exit code.** Every failure
  path printed its reason and returned, so a workflow step running
  `install_omnigraph(dry_run=False)` exited 0 with the refusal buried in its
  log. It then resurfaced ten tests later as `RuntimeError: omnigraph binary
  not found. Install via: witan-code setup` — which reads as a broken test
  environment rather than as the digest check doing exactly its job, and cost
  real time to trace on 2026-08-20. A moved `edge` tag is the common cause and
  the one worth naming.

  `install_omnigraph` raises `OmnigraphInstallFailed` on a checksum mismatch,
  a missing pinned digest, a failed download, and an archive with no binary in
  it. The exception carries the same facts as the printed message without the
  Rich markup, since it is what a CI traceback shows.

  **The strict behaviour is the default**, because the callers that most need
  the failure are the seven workflow steps invoking this through `python -c`,
  and they cannot pass an argument without being edited. `witan setup` and
  `witan code setup` pass `strict=False`: they ask for several unrelated things
  in one run, and a refused binary must not cost the user config.toml and their
  agent bundles.

  Two non-installs stay non-errors: an unsupported platform (witan works fine
  with an omnigraph put on PATH by other means) and a binary already at the
  pinned version (the converged state re-running is meant to reach).

## [0.31.0] - 2026-08-21

### Fixed

- **A timed-out request now names the budget it exceeded.** `socket.timeout`
  stringifies to bare `"timed out"`, which was the entire operator-facing text
  of the CI indexer's four-hourly failure — and it is equally consistent with a
  TCP connect, a server-side cutoff, and this client's own deadline. Only the
  last was true. `PooledTransport` failures now report the elapsed time and, for
  a timeout, the budget that fired, named as
  `omnigraph_http.DEFAULT_TIMEOUT_SECONDS`. It reports the transport's own
  value, not the module default, and it names `DEFAULT_TIMEOUT_SECONDS` only
  when that constant is what supplied the budget: sending a reader to a setting
  that is not the one that expired would be worse than saying nothing.

  Non-timeout failures carry the elapsed too. A server-side deadline arrives as
  a connection reset, not as a timeout, and the elapsed time is what separates
  it from a socket that died immediately.

### Changed

- **A `change_many` chunk failure names its position.** Chunks commit
  independently, so which one failed is most of the resulting state: every chunk
  before it landed and every one after did not. The error now carries the chunk
  index, the total, the statements in it, the configured `chunk_size` and the
  elapsed time, with the original failure on `__cause__`. Unchunked batches are
  unwrapped as before — no position to report, and wrapping would only bury the
  named query the single-step path exists to keep in the message.

  It stops short of claiming the FAILING chunk's fate, because that is genuinely
  unknown: a mid-flight timeout can land after the server committed, which is
  why `omnigraph_http._send` refuses to retry a non-idempotent write there. So
  the count is a lower bound, and the message says so rather than reading as a
  resume point.

## [0.30.0] - 2026-08-21

### Added

- **`RemoteMCPProxy` can fill in the caller's git branch.** New
  `_resolve_branch()` hook, injected by `_map_args` into any tool the binding
  opts in via `_branch_means_checkout(name)` — the same shape as `_resolve_repo`
  and for the same reason: a deployed server has no checkout, so anything it
  reads from the filesystem comes back empty.

  **`_branch_means_checkout` defaults to `False`, the opposite of
  `_repo_means_detect`.** `repo` means one thing across the tool surface, so
  injecting by default is right and the exceptions are few. `branch` does not:
  on the code-graph tools it names a *view inside the store*
  (`code_indexed_branches`, `code_search_symbol(branch=...)`), whose `None`
  means "the default view" and has nothing to do with what the caller has
  checked out. Injecting there would silently re-point a read at the user's
  current branch. Opting checkout-tracking tools **in** makes the cost of
  forgetting a tool that does not track its branch, rather than a read that
  quietly answers about the wrong one.

## [0.29.0] - 2026-08-21

### Fixed

- **`RemoteMCPProxy` no longer injects a detected `repo` into tools that only
  meant to leave the field alone.** `_map_args` resolves an omitted `repo`
  client-side, because a deployed server has no checkout to detect one from.
  That is right for a tool that scopes a read or stamps a new row, and wrong
  for one that updates an existing row, where every parameter is "applied only
  if non-null" — there an omitted `repo` means "do not touch this field", and
  injecting turned the omission into an explicit rewrite.

  A new `_repo_means_detect(name)` hook decides which meaning is in play,
  alongside the existing `_is_admin_tool` / `_writes` policy hooks. It defaults
  to detect, so every scoping and creating tool behaves exactly as before and a
  binding names only its exceptions. Passing `repo` explicitly still sends it
  either way: this suppresses detection, not the parameter.

  See witan-council 0.22.0 for the defect this fixes
  ([#268](https://github.com/mitodl/agent-kit/issues/268)) and which of its
  tools are classified as update fields.

## [0.28.0] - 2026-08-21

### Changed

- **Refreshed the pinned omnigraph `edge` asset digests** to the
  2026-08-21T00:11Z build (through upstream `62a9c3fe6b`). The tag had moved
  again the day after 0.27.0's refresh, so `install_omnigraph` refused the
  download — correctly — and `witan-code` CI failed with no binary at all
  (agent-kit#272). All three tiers move together, verified by hashing each
  tarball locally and cross-checking the release's published `.sha256` in the
  same sitting. Version still reports 0.10.0 and internal-schema still 6, so
  no store rebuild.

  The six commits in between are all storage-layer typed-failure work
  (`OmniError::Lance(String)` became `OmniError::Storage(StorageFailure)`,
  behind RFC-0038). Checked for the two things that would matter here — the
  `_RETRYABLE`/`_NEEDS_REPAIR`/`_PRECONDITION_FAILED` substrings and the
  `"storage: "` prose prefix `_classify_cli_error` keys on — and neither
  renamed; upstream's own new tests assert the same `storage: <message>`
  rendering the old `Lance` variant produced.

## [0.27.0] - 2026-08-20

### Changed

- **Refreshed the pinned omnigraph `edge` asset digests** to the
  2026-08-20T17:18Z build (through upstream `bee47cd465`). The tag had been
  force-pushed past the previous pin, so `install_omnigraph` refused the
  download — correctly, that pin is the supply-chain control — and every
  witan-code CI job since had no binary at all. All three tiers (this
  installer and both Dockerfiles) move together, verified by hashing each
  tarball locally and cross-checking the release's published `.sha256` in the
  same sitting. Version still reports 0.10.0 and internal-schema still 6, so
  no store rebuild.

  Note for whoever refreshes this next: `edge` moved three times in 75 minutes
  while this was being written. Prefer a real `v<version>` tag as soon as
  0.10.x has one — there is no `v0.10.0` release yet, which is the only reason
  this is still on a moving tag.

- **`_classify_cli_error` follows omnigraph's error-text rename.** Upstream's
  vocabulary sweep (`69d292ce80`, #534) reworded the messages this classifies
  on: `expected manifest table version N` → `expected published dataset
  version N`, and `ahead of manifest version N` → `ahead of published dataset
  version N`. Both old spellings are kept alongside the new ones — the markers
  are matched against whatever binary is *installed*, and the rename shipped
  without a version bump, so both are in the wild simultaneously.

  The new retryable marker deliberately keeps its `expected ` prefix: the bare
  phrase also appears in `historical published dataset version N was
  reclaimed`, which is terminal, and matching it would retry a permanent
  failure until the attempt budget ran out.

## [0.26.0] - 2026-08-19

### Added

- **`RemoteMCPProxy.dispatch(name, **kwargs)`** — the async entry point for
  one tool call. `__getattr__` already wrapped the same dispatch in
  `asyncio.run` for the synchronous CLI, which a caller already inside an
  event loop cannot use, because `asyncio.run` refuses to nest. The local MCP
  server that re-serves a deployment's surface
  (`witan.remote.serve`, witan-council) is exactly that caller. Keyword-only:
  `_map_args` refuses positional arguments outright, so accepting them here
  would only move the same refusal somewhere less obvious.

- **`RemoteMCPProxy.remote_tools()`** — the deployment's advertised tools as
  listed MCP tool objects, for a caller that must REPUBLISH the surface rather
  than call into it and therefore needs each tool's schema and description,
  not just the parameter names `_refresh_param_names` caches. Returns what the
  deployment actually advertises rather than anything derived from local code:
  the deployed release is the authority on its own surface, and a locally
  generated schema drifts from it at every version skew.

  Both reuse the existing connection handling, so an unreachable endpoint, an
  expired session and a rejected credential are classified by the same code
  (and reported in the same sentences) as an ordinary call.

  `remote_tools()` also force-refreshes once on a rejected credential, exactly
  as `_invoke` does for a read. The token provider is allowed to answer from
  cache, so a credential the deployment has already rejected while this client
  still believes it good is the normal way to arrive here — and listing tools
  writes nothing, so the asymmetry that forbids retrying a *write* does not
  apply. Without it the caller least able to recover was hit hardest:
  `witan serve` lists at STARTUP, so one stale cache entry aborted the whole
  server and told the user to log in when a refresh would have worked.

## [0.25.0] - 2026-08-18

### Added

- **`OmnigraphClient.change()` now returns the `graph_commit_id` its own
  write produced** (`str | None`), read straight out of the HTTP
  transport's `ChangeOutput.commit.graph_commit_id` — no extra read needed
  to learn it. HTTP only; the CLI path still returns `None` (see the
  `change()` docstring for why `--json` can't safely close that gap: on a
  lost `--if-commit` race it moves the precondition-failure message off
  stderr entirely, which `_classify_cli_error` depends on).

  Fixes a real mutual-exclusion violation in witan-council's `task_claim`,
  proven via paired `witan.task_claim.verify` / `witan.task_update.conditional`
  traces: a post-write verification read could return a snapshot up to 2s
  older than the write it was meant to confirm, letting two racers both
  observe themselves as the winning claimant — the read wasn't lying about
  what it served, it was genuinely stale. `task_claim` uses this new return
  value as a floor: its verification read stays unconstrained (so it can
  still see a legitimate later write from someone else) but now retries,
  comparing its own reported commit against the claiming write's, until it
  has caught up — closing the staleness gap without losing the ability to
  detect a clobber. (An earlier version of this fix pinned the verification
  read to an exact snapshot instead; review caught that a pinned read is
  structurally blind to any later write, so that approach — and the
  `read_with_commit`/`query` `at_commit`/`snapshot` plumbing it needed — was
  dropped in favor of the retry.)

## [0.24.0] - 2026-08-18

### Added

- **`observability.configure_sentry()` and the `sentry` extra.** Gated on
  `SENTRY_DSN`, idempotent, and never-fatal — same contract as
  `configure_tracing`/`configure_metrics`. Hooks `sentry_sdk`'s stdlib
  `LoggingIntegration` onto the chain `configure_logging()` already
  terminates in, so `log.error`/`log.exception` reach Sentry with grouped,
  traceback-carrying issues and no separate `capture_exception()` call
  needed at the site.

  Kept as its own extra rather than folded into `observability`, since not
  every deployment wants a second SaaS error-tracking dependency pulled in
  by default. Capped `sentry-sdk<3` — the workspace's blanket
  `prerelease = "allow"` (needed for `fastmcp-slim`) would otherwise resolve
  Sentry's 3.0 alpha, which bundles its own `opentelemetry-sdk`.

### Fixed

- **`configure_logging()` no longer silently drops `exc_info` off the stdlib
  `LogRecord` for structlog-native calls.** The JSON pipeline rendered a
  correct `exception` field in the log line while *also* handing the
  underlying `logging.LogRecord` an empty `exc_info` — because structlog's
  own `ProcessorFormatter.wrap_for_formatter` packages the whole event dict
  as a single positional arg and never forwards `exc_info`/`stack_info` to
  the record at all. Anything that inspects the raw record for it — like
  `LoggingIntegration` above — saw an ERROR record with no exception and
  reported a bare message, discarding the traceback. Fixed by normalizing
  (not rendering) `exc_info` earlier in the pipeline and forwarding it
  explicitly in a new `_wrap_for_formatter_preserving_exc_info`; log output
  is unchanged, since the exception is still rendered exactly once, now at
  format time for every source instead of early for structlog-native ones.

## [0.23.0] - 2026-08-17

### Added

- **Conditional writes (compare-and-swap), via omnigraph #470.**
  `read_with_commit()` returns rows plus the `graph_commit_id` they were read
  at; `change(..., if_commit=...)` states it, selecting
  `POST /graphs/<id>/mutate/if-graph-commit` with the
  `Omnigraph-If-Graph-Commit` header (or `omnigraph mutate --if-commit` on the
  CLI path). The write applies only while that branch head is still current.

  Route and header move together deliberately: #470 is fail-closed on both
  halves — the ordinary route *rejects* the header rather than ignoring it, and
  an old server 404s the conditional route before executing — so there is no way
  to ask for a precondition and silently not get one.

  ★ **The precondition is coarser than it looks.** It is the whole branch head,
  not the row, so any concurrent write to the graph invalidates the token and a
  rival claim is indistinguishable from an unrelated `memory_store`. What it
  buys is not a low conflict rate but a *truthful* one: a refusal is now the
  store stating the write did not apply, rather than the caller inferring it.

### Changed

- **`recovery_required` on a write is now terminal and typed
  (`WriteIndeterminate`), not retried.** BREAKING relative to 0.22.0's
  behaviour, and a deliberate reversal.

  One wire signal covers two conditions with nothing to separate them: an
  effect-free bystander barrier (six concurrent appends to distinct keys leave
  five losers holding it, and a write immediately after succeeds) and a request
  whose table effects may already have landed (#470, a foreign writer winning
  after local arbitration — "not a false 412").

  0.22.0 retried it on a short budget. That was wrong, and the short budget was
  the tell: it narrows the window in which a duplicate is created after recovery
  rolls the original operation forward rather than closing it. A write now stops
  and the caller re-reads. A **read** still retries — repeating a query cannot
  duplicate anything, and the barrier does clear itself.

  It is still not a `surface_conflict` outcome: the barrier fires for writers
  contending with nobody, so answering `lost_race` there would be confidently
  wrong.

- **A 412 precondition failure is terminal.** The inverse of 0.22.0's 409 rule,
  which made conflicts retryable. 409 means the head moved — re-send. 412 means
  the condition you stated is false — do not re-send; re-read and decide.
  Retrying a 412 re-applies a claim over whoever won the race, and upstream
  never replays it either. A `surface_conflict` caller still receives
  `OmnigraphConflict` so a lost claim stays catchable.

## [0.22.0] - 2026-08-17

### Fixed

- **An HTTP 409 is now retryable, so a compare-and-swap caller can lose a race
  cleanly instead of dying on it.** `classify_status` recognised a write
  conflict only by its *prose*, and the markers it matched (`stale view`,
  `manifest table version`, `refresh and retry`) were tuned against wordings
  omnigraph no longer uses for a racing writer. It now rejects one with a
  sentence none of them match:

      write authority 'graph_head:main' changed during preparation
      (expected 01M08E24Y…, current 01M08E27K…) — reprepare from the current
      branch state (HTTP 409, conflict)

  So the most literal "retry me" signal in the write path fell through to
  `FATAL`, and that made the CAS branch unreachable: `_retry_loop` raises
  `OmnigraphConflict` only for `RETRYABLE`, which is exactly what witan's
  `task_claim` catches to re-read and answer `{"claimed": false, "reason":
  "lost_race"}`.

  Measured against the QA deployment on 2026-08-17 with 8 racers on one task:
  1 claimed, 1 refused, **6 opaque errors**, where every run back to 2026-08-07
  had produced 7 structured refusals. Mutual exclusion was never affected —
  exactly one racer wins, every time — but the losers were told in a way they
  could not act on, and `task_claim` is the coordination primitive for parallel
  agents.

  Keyed on the **status** rather than adding a fourth prose marker: the server
  has reworded this precondition twice, and each reword silently turned a
  losable race back into a hard failure. Message markers stay *ahead* of the
  status rule so a 409 that also names a repair condition still repairs. The
  CLI path prints the message and discards the response, so it has no status to
  read and keeps prose markers (`write authority`, `reprepare from the current
  branch`).

  Safe for writes alongside the existing 429/503 rules for the same reason
  those are: the server rejects at *prepare*, before the commit, so the
  response proves nothing was written.

  ★ The defect survived a green suite because **both sides of it were already
  tested and the seam was not**. `classify_status` had a `(409, "stale view;
  refresh and retry") -> RETRYABLE` case, which passes on the *message* and
  therefore established nothing about the status; witan's `task_claim` tests
  raise `OmnigraphConflict` *directly*, proving only what happens once the
  exception exists. New tests drive a real 409 response through the HTTP
  transport — the one the deployed service uses — out to `OmnigraphConflict`,
  and are confirmed to fail without the fix.

  The same misclassification also made an ordinary (non-CAS) writer that merely
  lost a race fail outright where a retry would have committed. That half is
  defensive rather than observed: in the QA run all 18 conflicts came from the
  8 `task_claim` racers and none from 16 concurrent `memory_store` writers.

## [0.21.0] - 2026-08-16

### Changed

- **`witan login` now asks for `offline_access`, so a session outlives the work
  it was started for.** The device grant requested `openid` alone, which ties
  the refresh token to the interactive SSO session — about five minutes on this
  deployment. A login therefore went stale mid-task, and no retry helped
  because a fresh login died at the same point.

  Made concrete by the concurrency probe on 2026-08-16, which needs ~8 minutes
  across two phases: it pinned a token for phase A, then got `invalid_grant`
  pinning phase B, four minutes after a successful login. That blocked the
  phase-exit measurement for the witan deployment outright.

  Keycloak advertises such a token as `refresh_expires_in: 0`, which
  `_store_token` already reads as "never expires" rather than "already
  expired", so nothing downstream needed changing.

  ★ **The trade, stated plainly:** the cached refresh token stops expiring on
  its own, so a stolen cache file is usable until the grant is revoked at the
  IdP rather than until the session lapses. Accepted because the cache is
  created by `os.open` with `0o600` — never briefly group- or world-readable —
  and because the alternative was raising the realm's SSO timeouts, which would
  lengthen every session for every client rather than just this credential.
  Revocation now belongs to the IdP; there is no longer a short clock doing it
  implicitly.

  ★ **It degrades rather than failing.** A realm that does not grant the scope
  answers `invalid_scope`, and raising there would turn a convenience into a
  total outage of the login path. That specific refusal retries with plain
  `openid`; any other failure still propagates, and is deliberately *not*
  retried, so a 500 is diagnosed rather than hidden behind a second identical
  attempt.

## [0.20.0] - 2026-08-14

### Fixed

- **Tool-call spans now really do join the caller's trace.** 0.19.0 claimed this
  and did not deliver it; see the correction under that release below.

  ToolHive carries W3C context on **both** carriers depending on the path, and
  FastMCP reads only one. On the Legacy (session-based) backend path it injects
  MCP `_meta` (`vmcp/session/internal/backend/mcp_session.go`, with an upstream
  integration test asserting `traceparent` reaches `params._meta`), which
  FastMCP picks up unaided. On the Modern/stateless path and through the
  transparent proxy it injects **HTTP headers**, which nothing in this process
  reads.

  So the gap is specific to the header-carrying paths — not a missing upstream
  feature, and not true of ToolHive in general. Measured, not inferred: on
  0.19.0 a QA tool call produced a ToolHive trace and a separate `qa-witan`
  root, so on our deployment's path FastMCP got no parent.

  Safe when both carriers are present: FastMCP passes its `_meta` context
  explicitly, and an explicit context beats the ambient one this attaches, so a
  Legacy path is unchanged.

  Fixed with an ASGI middleware
  (`witan_core.observability.asgi.TraceContextASGIMiddleware`) that adopts the
  request's `traceparent` and creates **no span of its own**. FastMCP uses
  ambient context when `_meta` is empty, so attaching is sufficient and its
  `tools/call` span becomes the joined root. Wired in `witan serve` through
  FastMCP's `http_app(middleware=...)` hook.

  `opentelemetry-instrumentation-starlette` was the obvious alternative and was
  measured: it also joins, but emits a SERVER span plus four `http
  receive`/`http send` children per request (~3.5x span volume), and its
  `exclude_spans` option is not honoured through the global instrumentor. The
  attach-only middleware gets the same join at one span per call with no added
  dependency.

### Removed

- `ObservabilityMiddleware`'s `_meta` parent extraction, added in 0.19.0. It
  duplicated what FastMCP already does one layer up, and on our path against the
  same empty `_meta`. Its span still nests correctly — now because the ASGI
  layer has adopted the context before FastMCP builds anything.

## [0.19.0] - 2026-08-14

> **Correction (0.20.0):** the fix below did not work. Extracting `_meta` in
> the middleware duplicated FastMCP's own extraction and changed nothing —
> verified against QA on witan-core 0.19.0, where witan spans were still
> separate roots (`serviceStats {qa-witan: 3}`, ToolHive absent). Its claim that
> ToolHive propagates through `_meta` "NOT AN HTTP HEADER" is an absolute that
> does not hold either way: ToolHive uses `_meta` on its Legacy backend path and
> HTTP headers on the Modern/proxy paths.

### Fixed

- **Tool-call spans now join the caller's trace instead of starting their own.**
  ToolHive propagates W3C trace context through the MCP `_meta` object rather
  than an HTTP header (`InjectMetaTraceContext`,
  `pkg/telemetry/propagation.go`), and nothing in this process reads headers —
  there is no ASGI instrumentation. `ObservabilityMiddleware` started every span
  against ambient context, so every one of them was a parentless root.

  That broke two things at once. witan's spans never appeared in ToolHive's
  trace, leaving the proxy → witan boundary unmeasurable per request — the exact
  capability the ToolHive telemetry rollout (ol-infrastructure#5414) was
  justified by. And `OTEL_TRACES_SAMPLER=parentbased_traceidratio` quietly
  degraded to its *root* sampler, re-rolling the ratio locally instead of
  inheriting the decision already made upstream.

  Measured in QA on 2026-08-14 before the fix: six authenticated `memory_search`
  calls produced a 12-span trace spanning `qa-witan-vmcp` and
  `qa-witan-mcp-proxy` with witan in none of it, zero traces under `qa-witan`
  over a full hour, and yet `witan_tool_calls_total` and six `mcp.tool_call` log
  lines from that same middleware — metrics exporting while traces were sampled
  away for want of a parent.

  Local CLI and stdio use are unaffected: no `_meta` means no parent, which is
  the correct root-span behaviour there.

## [0.18.0] - 2026-08-13

Makes write admission answer the question that decides the outcome: *will this
write finish before the caller stops waiting?*

### Changed

- **Write admission is now predictive.** The gate previously bounded concurrency
  (4 in flight) and how long a write would wait for a slot (10s), and neither
  predicts how long the work takes once admitted. Watched live at 24 concurrent
  writers, with the gate active and holding the deadline it needed: 56 handlers,
  durations climbing 3s to 73s, 26 of them past the caller's 30s budget, and
  ZERO refusals — a slot always freed inside the wait cap, so it admitted write
  after write into a system that could not serve them. It let through exactly
  the writes that strand, and a stranded write is the indeterminate one:
  committed while its caller is told it failed
  ([#232](https://github.com/mitodl/agent-kit/pull/232)).

  The gate now measures how long an *admitted* write actually takes against each
  graph and refuses when that no longer fits the call's remaining budget. Queue
  time needs no separate accounting — the deadline is absolute, so every second
  waited shrinks what the estimate is checked against.

  Three properties are load-bearing and should survive any rewrite: the estimate
  measures EXECUTION and not the wait (folding queue time back in double-counts
  it, and one burst leaves the gate convinced every write costs a minute); an
  idle graph is never refused (otherwise a graph slower than the budget declines
  every write forever and never gathers a faster sample); and a cold gate admits
  (a process must not refuse the writes it needs in order to learn what a write
  costs).

  This does **not** raise the ceiling. The same writes succeed and throughput is
  unchanged. What changes is that the ones which cannot are refused before
  anything is sent — an ordinary retryable error instead of a write whose
  outcome nobody can determine.

- A doomed write is refused on arrival rather than after the queue timeout, and
  the wait is bounded by the last moment admission could still be viable —
  `Condition.wait` does not wake when the budget runs out, so an unbounded wait
  sleeps past its own deadline and is then refused for having waited.

## [0.17.0] - 2026-08-13

Makes a saturated deployment answerable. Measured against the CI deployment:
concurrent writes 502 at exactly 30s, and counting the rows afterwards showed
two runs disagreeing. The first — bursts of 4, then 8, then 16 writers — had
committed every one of its 28 writes despite 502ing on most of them; the
second, a standalone 16-writer burst, committed only 14 of 16. So the deadline
cuts the *response*, the backend usually finishes the write anyway, and
nothing in the reply distinguishes the two —
while the client reported all of it as "could not be reached", which is wrong
twice over and invites the retry that duplicates the row
([#225](https://github.com/mitodl/agent-kit/pull/225)).

### Added

- `WriteQueueFull` and a process-wide, **per-graph** in-flight bound on remote
  writes, applied around the whole call in `OmnigraphClient._http_execute`.
  Measured: 4 concurrent single-row writes take 15.5s wall, 6 take 31.2s, 8
  take 51.1s — against a 30s deadline — so past ~4 in flight the queue provably
  cannot drain in time. Per graph because the serialisation is: writes to two
  different graphs each finish in their solo time. Reads are ungated; they hold
  flat at ~5 req/s from 8 to 36 concurrent readers.
  The refusal says the one thing a 502 never can: nothing was written.
- `REMOTE_WRITE_MAX_INFLIGHT_ENV_VAR` (`WITAN_REMOTE_WRITE_MAX_INFLIGHT`,
  default 4) and `REMOTE_WRITE_QUEUE_WAIT_ENV_VAR`
  (`WITAN_REMOTE_WRITE_QUEUE_SECONDS`, default 10), read **at call time** so
  `kubectl set env` moves them on a live pod. An unusable value logs and falls
  back rather than raising — a typo in a Deployment env var must not turn every
  write into a crash. `0` is legal and refuses every remote write, which is a
  real incident answer.
- `REMOTE_CALL_BUDGET_ENV_VAR` — how long the caller's own deadline allows.
  Unset means unbounded, which is right for a CLI; a deployment that knows it
  is cut at 30s sets it and gets the fail-fast below.
- `remote.proxy.RemoteWriteIndeterminate` and `gateway_failure()`. A 502/504 on
  a **write** now reports its outcome as unknown and says to re-read before
  retrying, instead of claiming the service was unreachable. A read cut the same
  way stays `RemoteUnreachable` — nothing was dispatched — but stops asserting
  the service was down when it demonstrably answered. 503 is deliberately not in
  that set: no upstream was tried, so "did not happen" is still exact.
- `omnigraph_http.parse_retry_after()` and `Outcome.retry_after`.

### Changed

- The admission-cap backoff prefers the server's own `Retry-After` over its
  blind schedule, where the HTTP transport can see one (the CLI's error path
  discards response headers, so the subprocess path is unchanged). A hint longer
  than the call's remaining budget fails immediately, quoting the number, rather
  than sleeping through a deadline it cannot meet — a sleep that outlives the
  connection turns a late write into an unknowable one.
- Gateway status is classified **before** transport-exception type. An APISIX
  502 arrives as an `httpx2.HTTPStatusError`, which *is* an `httpx2.HTTPError`,
  so asking about the transport first buried every one of them under "could not
  be reached". Same ordering trap the 413 handling already carried a note about.

## [0.16.0] - 2026-08-10

Prepares for omnigraph 0.9.0, which changes the on-disk storage format and —
undocumented — the export wire format. Nothing here bumps the omnigraph pin;
this is the client-side work that has to land first
([#217](https://github.com/mitodl/agent-kit/pull/217)).

### Changed

- **BREAKING:** `omnigraph_install.preserved_binary()` is now
  `preserved_binaries()`, returning `list[Path]` newest-first instead of
  `Path | None`. There is no single "previous binary": witan-code keeps one
  `<slug>.omni` per repository, each migrated only when that repo is next
  opened, so a machine holds stores at several formats at once and the caller
  has to try candidates in turn. Callers should probe — open the store with
  each until one works — rather than trust the first.
- The installer no longer prunes older set-aside binaries. It kept only the
  newest, on the reasoning that a store has one writer; true per store and
  irrelevant, because there are many. Crossing two format versions while a repo
  lay untouched deleted the only binary able to export it.
- `chunking.chunk_records()` takes `max_rows` (default `LOAD_MAX_ROWS`, 8,000)
  and bounds batches by rows per table as well as by bytes. omnigraph 0.9.0
  caps a keyed write at 8,192 rows per table — enforced by the engine, on local
  stores too, not just over HTTP. 20,000 small rows is ~4.5 MiB, inside every
  byte budget here, and was refused outright.

### Added

- `omnigraph_install.preserved_binaries()` (above) and
  `default_install_path()`.
- `omnigraph_install.reported_internal_schema()` — the on-disk format version a
  binary reads, from `omnigraph version`. Raises rather than returning a
  sentinel: every caller is comparing against a declared value, and a
  comparison against "unknown" that quietly passes is the failure this exists
  to prevent.
- `_OMNIGRAPH_INTERNAL_SCHEMA`, declaring the storage format the pinned release
  is expected to read. Renovate cannot write it, so a format-breaking bump
  leaves it disagreeing with the binary — which is what
  `bin/check_omnigraph_format.py` turns into a failing check.
- `chunking.LOAD_MAX_ROWS`.

### Fixed

- An upgrade destroyed the only binary that could rescue a store it had just
  orphaned. `install_omnigraph` replaced `~/.local/bin/omnigraph` in place and
  kept no copy, so after a format bump `witan migrate storage` — whose first
  step is to export with the *old* binary — asked for something the same tool
  had deleted. Every previous version is now set aside as
  `omnigraph-<version>`.

## [0.15.0] - 2026-08-07

### Fixed

- `DeviceAuth._write_cache` no longer writes through a fixed `tokens.json.tmp`
  it unlinks first. Every agent process on a machine shares one token cache, so
  that fixed name meant concurrent writers deleted each other's in-flight temp:
  a synchronised burst of 24 refreshes lost 58–83% of its writes to
  `FileExistsError` (`O_EXCL` lost the race) or `FileNotFoundError`
  (`os.replace` after someone else's unlink), and every lost write was a token
  refresh that never landed. The temp name is now unique per writer
  (`<cache>.<pid>.<uuid>.tmp`) and there is no pre-unlink, so `O_EXCL` still
  guarantees we created — and therefore own the `0600` mode of — the file we
  write. `os.replace` was already atomic, so no cache was ever corrupt; the
  writes simply failed. The unlink the unique name replaces also did one useful
  thing — it reclaimed a temp left by a hard-killed writer — so `_store_token`
  now sweeps `<cache>.*.tmp` files older than a minute while it holds the lock,
  rather than accumulating `0600` fragments in the config directory forever.
- `DeviceAuth._store_token` and `DeviceAuth.logout` now take an exclusive
  `flock` on `<cache>.lock` around their read-modify-write of the whole cache
  file. Two processes refreshing *different* deployments concurrently each
  wrote back a snapshot taken before the other's, so one deployment's entry was
  silently dropped and that target reported "Not logged in".
- `DeviceAuth.get_valid_token` single-flights the refresh across processes: it
  takes the same lock and **re-reads the cache after acquiring it**, because the
  holder before it has very likely just stored a fresh token. A fleet of agents
  started together re-converges on the ~5-minute access-token expiry forever, so
  without this every one of them refreshed at the same instant *and spent the
  same refresh token*, which a rotating IdP reads as replay — this is what put
  401s in front of the fleet during the live concurrency probe against
  `witan.ci.ol.mit.edu`. N simultaneous refreshes now collapse into one refresh
  and N-1 cache hits.

  Unlike the graph store — where the advisory flock is skipped for remote
  stores because it cannot span hosts — the token cache is a genuinely local
  file, so flock coordinates every process that shares it. The lock is
  re-entrant per `(thread, lock path)` for the same reason
  `acquire_store_flock` is: `get_valid_token` → `_refresh` → `_store_token`
  nests, and `flock` conflicts between two file descriptors even within one
  process.

## [0.14.0] - 2026-08-07

### Added

- `RemoteToolFailed` in `witan_core.remote.proxy`: the deployment ran the tool
  and the tool refused — a Cedar denial, a missing slug, a schema mismatch, a
  bad argument. A `RuntimeError` subclass, which is the entire point: in-process
  a refusing tool raises `RuntimeError` and every CLI command's
  `except RuntimeError` renders one red line, but over MCP the identical refusal
  came back as `fastmcp.exceptions.ToolError`, which is **not** a `RuntimeError`
  (`ToolError -> FastMCPError -> Exception`). It sailed past every one of those
  handlers, so any server-side refusal on a deployed target printed ~40 lines of
  cyclopts -> asyncio -> fastmcp internals with the real message on the last one.
  Observed during the first live cutover on
  `WITAN_TARGET=ci witan migrate merge <store> --dry-run`.
- `tool_failure()` in `witan_core.remote.proxy`: the `ToolError` inside an
  exception, or `None`. Walks the chain (anyio re-raises through an
  `ExceptionGroup`, so the `ToolError` is not always outermost) for the same
  reason `_transport_failure` does.

### Changed

- `RemoteMCPProxy._reclassifying` now converts a server-side refusal into
  `RemoteToolFailed` instead of letting the raw `ToolError` propagate. This does
  not walk back its "a tool that raises server-side must keep its own error"
  rule: that rule is about not relabelling a refusal as `RemoteUnreachable` —
  about *where* the fault was, not which class carries it. The refusal keeps its
  own distinct type, the server's own words, and the original `ToolError` as its
  `__cause__`.
- The refusal branch is asked **last**, after size and transport. ToolHive's
  vMCP relays an upstream 413 as a `ToolError` too, so asking it first would
  file every relayed 413 under "the tool refused" and lose the one reading that
  tells the caller to send less rather than to fix their call. Pinned by
  `test_a_relayed_413_is_still_a_size_refusal_though_it_arrives_as_a_tool_error`.

## [0.13.0] - 2026-08-07

### Added

- `acquire_store_flock()` / `release_store_flock()` in `witan_core.omnigraph`: a
  re-entrant, thread-keyed wrapper around the advisory `<store>.lock` flock.
  `flock` is held by the open file description rather than the process, so a
  caller that takes the lock across a merge and then takes it again for a load
  inside that merge would otherwise self-deadlock; re-entrancy is now tracked
  per `(thread, lock path)` so nested acquisition within one thread is a no-op
  while two threads still exclude each other.
- `StoreUnavailable` in `witan_core.omnigraph`: raised when a store could not be
  reached for the whole `_UNAVAILABLE_MAX_WAIT` retry budget. A `RuntimeError`
  subclass, so existing callers keep catching it unchanged; it exists so a
  caller that can say something useful about an unreachable store (transient,
  safe to retry) does not have to string-match the generic failure message.
  `OmnigraphClient.export_to` and the `merge_store` source/target/load paths
  now raise it instead of letting a bare subprocess connect-refusal (e.g. a
  data-tier pod restart) escape outside the retry policy.

## [0.12.0] - 2026-08-07

### Added

- `RemotePayloadTooLarge` and `payload_too_large()` in `witan_core.remote.proxy`:
  a request body the deployment refuses for its size (HTTP 413) is now its own
  classification, with a message naming the call, the endpoint, and the fact
  that retrying cannot help because the payload itself is what was rejected.
  The message is deliberately **operation-neutral** — it fires for every tool
  call, so it claims nothing about batching or partial writes. Callers that are
  genuinely mid-batch add that context themselves, where the numbers are real.
- `describe_budget()` in `witan_core.chunking`: renders a byte budget as "2 MiB"
  for the constants and an exact byte count for anything else, so a `load` given
  a non-default `max_bytes` cannot be told about a limit that is not the one
  that refused it.
- `payload_too_large()` is public because witan-code's store session holds its
  own connection and classifies for itself; one definition keeps the two
  transports agreeing on what "refused for its size" means.

### Fixed

- A 413 from a **direct** connection is an `httpx2.HTTPStatusError`, which is an
  `httpx2.HTTPError` — so the existing transport guard reported a deployment
  that was up and answering as one that "could not be reached", sending the
  reader to check DNS for a payload they needed to shrink. Size is now asked
  before transport, and `test_a_direct_413_is_too_large_and_NOT_unreachable`
  pins the ordering.
- A 413 **relayed** by ToolHive's vMCP arrives as a `ToolError` — the HTTP
  exchange with us succeeded, so only the words carry the 413 — and escaped as
  the raw `fastmcp.exceptions.ToolError` traceback that the first live
  `witan migrate merge` against CI died with.
- Matching is by phrase, not by a bare `413`: a tool error relays the server's
  own text, which can quote the caller's data.

## [0.11.0] - 2026-08-07

### Added

- **`MCP_LOAD_MAX_BYTES` — a second byte budget, for the MCP hop.** The
  existing `LOAD_MAX_BYTES` (8 MiB) was bisected against *omnigraph's* buffered
  request body. Records that travel through an MCP session never reach omnigraph
  directly: they ride as a JSON tool parameter, and the MCP Python SDK rejects
  request bodies over 4 MiB (`DEFAULT_MAX_REQUEST_BODY_SIZE`) in ASGI middleware
  ahead of parsing, answering `413 Request body too large`. FastMCP exposes no
  way to raise it, so the client must stay under it.

  One name for two different ceilings is what hid this — a real
  `witan migrate merge` against the deployed service failed on its first call.
  2 MiB rather than 4: the packer counts JSONL framing while the wire carries a
  JSON-RPC envelope (~1.03x measured), so a budget set at the cap overflows it,
  and the cap belongs to a deployment this client cannot interrogate.

## [0.10.0] - 2026-08-07

> Also covers 0.8.0 and 0.9.0, which were published from the workspace without
> their own entries — their content is the "Changed"/"Added" items below that
> predate this release's own. Version bumps had been running ahead of this
> file; this entry closes the gap rather than reconstructing boundaries that
> were never recorded.

### Added

- **`witan_core.chunking` and `OmnigraphClient.load_batch`, moved up from
  witan-code.** Both now serve two callers: a code index and a memory merge hit
  the same buffered-body ceiling on the way to the server, so the split rule —
  and the every-node-before-any-edge ordering it has to preserve — lives in one
  place instead of being reimplemented per package. witan-code imports them
  from here now; `witan.remote.proxy` uses them to batch `migrate merge`
  against a deployment.

- **`resolve_config_path()`**, split out of `load_toml()`. Readers already
  resolved `WITAN_CONFIG` internally; now writers (`witan target add`) can
  target the very file the readers read rather than re-deriving the rule and
  drifting from it.

  An empty or whitespace-only `WITAN_CONFIG` now counts as **unset**. Taken
  literally it resolves to `Path("")` — the current directory — so a reader
  reported "failed to read config file ." and a writer would have tried to
  rewrite a directory. Nobody means that by it; it is what an unexpanded
  `WITAN_CONFIG=$SOME_UNSET_VAR` looks like.

### Fixed

- **`load_batch` wrote its temp file in the platform locale encoding.** witan
  rows are prose and routinely non-ASCII, so this could fail or corrupt on the
  way to the store. Now explicitly UTF-8.

### Changed

- **`ActorTokenResolver`'s unprovisioned-actor error no longer names a
  `witan-users` Keycloak group** — there isn't one, and the message was
  sending operators off to check a group membership that does not exist. The
  deployed pipeline provisions every enabled, non-service-account user of the
  Keycloak realm (ol-infrastructure `applications/omnigraph/token_sync.py`), so
  the message now points at the three things actually worth checking: whether
  the account is disabled, whether it is in the realm at all, and whether it is
  a service account (which the realm does contain, and which the pipeline
  deliberately skips). `witan-users` remains the
  name of the *Cedar* group in `policy/`, which is what it always was — see
  the 2026-08-05 addendum to witan ADR-0004.

### Added

- **Connect-failure retry for a restarting omnigraph-server** — a remote call
  that cannot establish a connection now backs off and retries against a
  150s wall-clock deadline, jittered, instead of failing the MCP tool call
  outright.
  Restarts of the deployed data tier are routine, not exceptional: it hashes
  its bearer-token map once at boot, so provisioning a new user bounces
  the Deployment (ol-infrastructure wires that through the Vault Secrets
  Operator's `rolloutRestartTargets`), and that Deployment is `replicas=1` +
  `strategy=Recreate` — a hard gap with no endpoint, not a rolling one.

  Only connection-*establishment* failures (`tcp connect error`, `dns error`)
  are retried. Those provably never reached the server, so re-running is as
  safe for a `mutate` as for a `query`. Mid-flight failures — connection
  reset, timeout, 5xx — are deliberately excluded: the write may already have
  committed, and silently re-applying it is worse than surfacing the error.
  The budget is independent of both `_MAX_ATTEMPTS` and `surface_conflict`;
  there is no conflict to surface when the request never left the process.

  The budget is a wall-clock deadline rather than an attempt count. It shipped
  as an attempt count first, and that framing is what made it wrong: 12
  attempts of capped backoff sums to ~42s, and its test asserted that sum was
  `>= 40` — a threshold with no provenance, which passed while being shorter
  than the thing it was supposed to outlast. Validating against the CI
  deployment measured two real restarts at **52s and 61s**, so the client was
  giving up mid-restart. The deadline is now 150s and the test asserts against
  the measured outage, driven through `_execute`, rather than against the
  schedule's own arithmetic.

  For anyone tuning this: of that ~60s, 30s is the full
  `terminationGracePeriodSeconds` — the server does not exit on `SIGTERM` and
  is `SIGKILL`ed at the deadline, every time, exactly — and the rest is the
  binary opening its S3-backed graphs (the port is still unbound ~19s in)
  before the readiness probe can pass.

## [0.7.0] - 2026-08-01

### Added

- **`schema_apply` / `schema_apply_if_changed` / `schema_stamp_path` in
  `witan_core.omnigraph`** — the mtime-stamped schema re-apply, lifted out of
  witan-code so witan-council can use the same one. Both servers face the same
  problem (an existing local store must pick up additive schema changes without
  paying a subprocess on every hot-path call) and both need the same failure
  behavior: no `check=True`, stamp only on success, so a failed apply degrades
  and is retried rather than taking down a server that runs its ensure at
  import time. `witan_code.store`'s private `_schema_apply*` helpers are gone;
  they had no callers outside that module.

- **`witan_core.identity`** — `derive_actor_id()`, the ADR-0004 Keycloak
  `sub` → `act-<id>` mapping, moved up from witan-council. witan maps the
  claim server-side off a validated JWT to route a request to the caller's
  omnigraph client; witan-code maps the same claim client-side off its cached
  OIDC token to name the code-graph branch views it owns. A view named by one
  derivation and authorized against another is a bug with no symptom until
  two users collide on it, so there is one function. witan-council's
  `witan.identity` re-exports it.
- **`witan_core.identity.ActorTokenResolver`** — the actor id → provisioned
  omnigraph bearer token half of the same mapping, moved up from
  witan-council for the same reason as the id derivation: witan-code now
  resolves it too. Under ADR-0005 path c the deployed MCP tier performs a
  remote indexer's code-graph writes as the *caller*, so both servers look up
  tokens in the same file, in the same process, when `witan serve` mounts
  witan-code's tools into witan's own server. It stays server-side either way
  — a CLI never reads the provisioned token map. `witan.identity` re-exports
  it unchanged.
- **`DeviceAuth.cached_claims()`** — the claims of the cached access token,
  offline and expiry-blind. Callers that need to *call* a deployment use
  `get_valid_token()`; a caller that only needs to know who the user is
  (witan-code, naming its branch views) must not pay a network round trip, or
  block, to learn it — and `sub` does not change when a token expires.

## [0.6.0] - 2026-07-31

### Added

- **`witan_core.remote.config`** — `RemoteConfig` plus `resolve_remote_config()`,
  the "which deployment, and how do I authenticate to it" half of ADR-0005 path
  a. It had stayed behind in witan-council even though it carried nothing
  witan-council-specific, so witan-code could not reach a deployment at all
  without copying it. Both servers now keep only their own target *selection*
  and delegate the env > target > config.toml resolution here, so the two CLIs
  read the same `WITAN_REMOTE_URL` / `WITAN_OIDC_*` keys off the same
  `[targets.<name>]` block — one deployment, one configuration.
- **`remote.oidc.cache_path()` / `device_auth()` / `DEFAULT_CACHE_PATH`** — the
  shared `~/.config/witan/tokens.json` location (and its `WITAN_TOKEN_CACHE`
  override), previously a private copy in witan-council. Entries are keyed by
  `(issuer, client_id)` and both CLIs default to the `witan-cli` client id, so
  one `witan login` authenticates both.

### Changed

- `RemoteConfig` is a frozen dataclass rather than a pydantic model. Every field
  arrives as a string from the environment or TOML, so there was nothing to
  coerce, and `witan_core.remote` keeps its dependency surface honest
  (`httpx2` + `fastmcp`, no pydantic). Construction and attribute access are
  unchanged; `.model_dump()` and friends are gone.

## [0.5.0] - 2026-07-30

### Added

- **MRTR elicitation.** `elicit.confirm` / `elicit.text` now pick their wire
  mechanism per request: multi-round-trip (MCP 2026-07-28, SEP-2322) on a
  connection whose client advertises elicitation, `ctx.elicit` on the handshake
  eras, and the caller's default when neither is possible. This fixes
  elicitation being silently dead on 2026-07-28 — that era removed the
  server→client back-channel, so `ctx.elicit` raises there and the previous
  blanket `except Exception` turned every prompt into its default. A server must
  register the new `MRTRElicitationMiddleware` for the MRTR path to work.
- **`witan_core.caching`** — the shared `ttlMs`/`cacheScope` hint a server
  declares on its list results (SEP-2549). 300s at `private` scope; see the
  module docstring for why `public` is the wrong default when a server holds
  per-actor data.
- **`RemoteMCPProxy` answers elicitation prompts.** New `_elicitation_handler()`
  hook, defaulting to `console_elicitation_handler`, which prompts on the
  terminal. Previously a prompt raised by a deployment could never be answered
  over the CLI.

### Changed

- **The proxy honors the server's `ttlMs`** for its cached tool list, instead of
  holding it for the whole process lifetime.

### Notes

- Still `fastmcp>=3.4.2,<5`. The 4.x-only features above degrade on 3.4.x rather
  than requiring it: MRTR is selected per connection, and the cache hint is
  omitted when the installed FastMCP has no `cache_ttl` argument. Requiring
  FastMCP 4 outright is deferred until 4.0 leaves pre-release, because
  `uv tool install` will not resolve a transitively-pulled pre-release.

## [0.4.0] - 2026-07-21

### Changed

- **`repo_key.normalise` now case-folds GitHub/GitLab repo keys** (issue
  #142): the host is always lowercased (DNS hostnames are inherently
  case-insensitive), and the org/repo path is additionally lowercased for
  `github.com`/`gitlab.com`, whose org/repo names are themselves
  case-insensitive. A generic/self-hosted git host's path is left as-is,
  since its paths aren't guaranteed case-insensitive. Previously
  `https://github.com/Org/repo` and `https://github.com/org/repo`
  canonicalized to two different keys, silently fragmenting every
  `repo`-keyed record (tasks, memories, workflow projects, symbol ids)
  across whichever case happened to be detected in a given session. This is
  a **breaking change to the golden-contract output** for any repo whose
  GitHub/GitLab org or name contains uppercase characters — existing data
  written under the old, differently-cased key needs a one-time migration;
  see witan-council 0.6.0's `witan migrate repo-keys` (witan-code's
  per-repo/bridge stores are unaffected — they were already
  case-insensitive via `graph_id`, or are documented re-derivable caches
  fixed by `witan-code reindex`).

## [0.3.0] - 2026-07-20

### Added

- `target_config` module — the shared `[targets.<name>]` routing logic
  (`match_target`, `parse_target_tables`, `to_list`, `local_project_path`),
  extracted from witan's `config.py`. Adds a `match_paths` tier (local
  checkout path prefix) alongside the existing `match_orgs`/`match_repos`/
  `match_hosts`, checked first since it's the most specific — it pins a
  filesystem location regardless of remote, and runs even when no
  `repo_uri` is available. `match_target` is structurally typed (a
  `Protocol` over the four `match_*` lists), so each server keeps its own
  typed target model (different override fields) and both route through the
  same precedence rules. witan-code now uses this too (see its CHANGELOG).
- `config_file.load_toml` — shared config.toml loading (`WITAN_CONFIG` env
  var, missing-file/parse-error handling). Both servers read the *same*
  file by convention, so one `[targets.<name>]` block can carry overrides
  for both at once.

## [0.2.0] - 2026-07-16

### Added

- Remote-access layer (`witan_core.remote`, the `remote` extra) — the
  transport-agnostic ADR-0005 path-a client stack, so a second deployed server
  can reuse it: `DeviceAuth` (`witan_core.remote.oidc`) drives the OIDC
  device-authorization grant (RFC 8628) + a 0600 token cache, parameterized by
  cache path and login hint; `RemoteMCPProxy` (`witan_core.remote.proxy`) mirrors
  a FastMCP server's tool surface over `streamable-http` (positional→name arg
  mapping, `{"result": …}` envelope unwrap), with subclass hooks for the
  admin-tool refusal set, client-side repo resolution, and error wording.
  witan-council now binds its policy (cache location, `witan login` hint,
  `_ADMIN_ONLY`, `repo.detect`) via thin shims instead of owning the mechanism.
- CLI scaffolding (`witan_core.cli`, the `cli` extra): `AgentName`/`AGENT_NAMES`
  (the supported coding-agent constants), `make_app` (the `--version`-wired
  cyclopts app factory), `resolve_author` (`--author` → `git config user.name` →
  `$USER` → `"unknown"`), and `report_install` (the agent-config install-result
  printer — styled with a rich `console`, plain `print` without one). Both
  servers' `setup` commands now share these instead of carrying divergent copies.
- `agent-config-kit` is now a dependency of the `cli` extra (supplies
  `resolve_version` and the `InstallResult` type) — a valid leaf→leaf edge, since
  both servers already depend on it.

## [0.1.0] - 2026-07-15

Initial release of the shared `witan-core` package (import `witan_core`),
mirroring `agent-config-kit`. Both witan MCP servers now depend on it via a
`[tool.uv.sources]` editable path plus a `witan-core>=0.1,<1` PyPI range. This
establishes the package and the deliberate reversal of the "no cross-package
import" convention. See `docs/design/witan-core-extraction-spec.md`.

### Added

- `popen_detached` (`witan_core._detach`) — cross-platform detached subprocess spawning.
- `install_omnigraph` (`witan_core.omnigraph_install`) — the pinned omnigraph
  binary installer and single source of `_OMNIGRAPH_VERSION` (`rich` imported lazily).
- `confirm`/`text` (`witan_core.elicit`) — MCP elicitation primitives (the `mcp` extra).
- `normalise`/`find_git_config` (`witan_core.repo_key`) — the cross-layer
  repo-key canonicalizer, with a golden contract test.
- `now_iso` (`witan_core.timeutil`).
- Throttled-optimize mechanics (`witan_core.maintenance`) — interval parsing,
  atomic last-run stamp, and due-check.
- `OmnigraphClient` base (`witan_core.omnigraph`) — the omnigraph-CLI subprocess
  wrapper (write lock, retry/repair, per-actor admission-cap backoff,
  `OmnigraphConflict`); each server subclasses it for its own tail.

Extracted from the duplicated surface of `witan` (witan-council) and
`witan-code`; the now-duplicated copies were deleted from both servers.
