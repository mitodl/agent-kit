"""RemoteServerProxy dispatches CLI calls over MCP (ADR 0005, path a).

Points the proxy at an in-memory FastMCP server (the real witan tools over a
throwaway omnigraph store) so argument mapping, result-shape parity, and
client-side repo resolution are exercised end to end without a network.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastmcp import Client

from witan import readiness
from witan.config import RemoteConfig
from witan.remote.proxy import (
    _REPO_TOOLS,
    RemoteServerProxy,
    RemoteToolFailed,
    RemoteToolUnavailable,
    RemoteUnreachable,
)
from witan_core.remote.proxy import proxy_client_info

from .conftest import requires_omnigraph

REPO = "https://github.com/test/repo"


@pytest.fixture
def proxy(server, monkeypatch):
    # `server` fixture wires witan.server.client to a fresh store.
    import witan.server as srv

    cfg = RemoteConfig(url="http://unused/mcp", oidc_issuer="https://sso/realms/ol")
    tokens: list[str] = []

    def _token() -> str:
        tokens.append("tok")
        return "tok"

    p = RemoteServerProxy(cfg, _token)
    monkeypatch.setattr(
        p,
        "_new_client",
        lambda _token: Client(srv.mcp, client_info=proxy_client_info()),
    )
    p._token_calls = tokens  # type: ignore[attr-defined]
    return p


def test_list_return_is_unwrapped_to_raw_list(proxy):
    # FastMCP wraps list returns as {"result": [...]}; .data unwraps it, so the
    # proxy hands back the same raw list an in-process call would.
    out = proxy.task_ready(all_repos=True)
    assert isinstance(out, list)


def test_token_provider_is_called_per_invocation(proxy):
    proxy.task_ready(all_repos=True)
    proxy.task_ready(all_repos=True)
    assert proxy._token_calls == ["tok", "tok"]


def test_keyword_args_reach_the_server(proxy):
    created = proxy.task_create(title="probe", description="d", repo=REPO)
    slug = created["slug"]
    fetched = proxy.task_get(slug=slug)
    assert fetched["slug"] == slug
    assert fetched["title"] == "probe"


def test_positional_arg_is_refused(proxy):
    # MCP is keyword-only on the wire. The proxy used to map positionals onto
    # the input schema's property order; that silently misbound arguments (see
    # witan_core.remote.proxy's module docstring), so it now refuses.
    with pytest.raises(RemoteToolUnavailable, match="by keyword"):
        proxy.task_get("tk-anything")


def test_schema_property_order_is_not_a_contract(proxy):
    """Why the old positional mapping survived its own tests for so long.

    This in-memory server publishes ``memory_store``'s properties in SIGNATURE
    order (``kind`` first), so positional binding looked correct here. The
    deployed tier publishes the same tool ALPHABETICALLY (``category`` first) —
    measured 2026-08-06 against witan.ci.ol.mit.edu, where 29 of 41 tools bound
    their first positional to the wrong parameter.

    Both are legal: JSON Schema ``properties`` is an unordered map, so no order
    is promised and two conforming servers may disagree. That is precisely why
    the proxy must not read order at all — and why no local test could have
    caught the bug by asserting an order. The real guard is
    ``test_positional_arg_is_refused``; this test exists to stop anyone
    "restoring" positional support after observing that it works in-process.
    """
    proxy.task_ready(all_repos=True)  # force a tools/list so _param_names is populated
    props = proxy._param_names["memory_store"]
    assert "kind" in props and "category" in props
    # Do NOT assert an order here — asserting either one would bless a
    # deployment-specific accident as a contract.
    with pytest.raises(RemoteToolUnavailable, match="by keyword"):
        proxy.memory_store("lesson", "t", "c")


def test_repo_none_is_resolved_client_side(proxy, monkeypatch):
    # The deployed server has no checkout: repo=None must become the client's
    # detected repo before the call is sent.
    monkeypatch.setattr(
        "witan.remote.proxy.repo_module.detect", lambda override=None: REPO
    )
    proxy.task_create(title="scoped", description="d", repo=REPO)
    # No repo arg at all → proxy injects the detected repo.
    ready = proxy.task_ready()
    assert any(t["repo"] == REPO for t in ready)


# Minimal arguments for each tool that takes `all_repos`. Keyed by tool so
# `test_every_all_repos_tool_is_covered` fails on a new one until it is added.
_ALL_REPOS_CALLS = {
    "memory_contradictions": {},
    "memory_list": {},
    "memory_search": {"query": "anything"},
    "memory_stale_refs": {},
    "memory_store": {"kind": "pattern", "title": "everywhere", "content": "c"},
    "recall": {"query": "anything"},
    "task_create": {"title": "everywhere", "description": "d"},
    "task_list": {},
    "task_ready": {},
    "task_search": {"query": "anything"},
    "workflow_project_list": {},
    "workflow_session_start": {"session_id": "s-1", "phase": "discovery"},
    "workflow_trace_list": {},
}

# Rows these write, and return, are filed under no repo with `all_repos`.
# (`workflow_session_start` writes one too, but its handle carries no `repo`.)
_ALL_REPOS_STAMPS = {"memory_store", "task_create"}


def _declaring(param: str) -> set[str]:
    """Tools declaring ``param``, as listed to the CLI's proxy, which includes
    ``witan.cli_only``'s tools: the proxy still scopes and dispatches those."""
    import witan.server as srv
    from witan_core.remote.proxy import _tool_input_schema

    async def _names() -> set[str]:
        async with Client(srv.mcp, client_info=proxy_client_info()) as client:
            return {
                t.name
                for t in await client.list_tools()
                if param in (_tool_input_schema(t).get("properties") or {})
            }

    return asyncio.run(_names())


def test_every_all_repos_tool_is_covered(server):
    from witan.remote.proxy import _REPO_IS_SCOPE_OR_STAMP

    declared = _declaring("all_repos")
    assert declared == set(_ALL_REPOS_CALLS)
    # The scope tools that do not take it. `task_claim` and `task_for_branch`
    # use `repo` only to key a branch, which has no every-repo form.
    assert _REPO_IS_SCOPE_OR_STAMP - declared == {"task_claim", "task_for_branch"}


def _call_args(proxy, tool: str) -> dict:
    args = dict(_ALL_REPOS_CALLS[tool])
    if tool == "workflow_session_start":
        args["project_slug"] = proxy.workflow_project_create(
            title="everywhere", description="d"
        )["slug"]
    return args


@requires_omnigraph
@pytest.mark.parametrize("tool", sorted(_ALL_REPOS_CALLS))
def test_all_repos_reaches_the_server_without_an_injected_repo(
    proxy, monkeypatch, tool
):
    # Over the proxy, an omitted `repo` is filled in client-side. With
    # `all_repos` it must not be: the server refuses the two together, and the
    # caller asked for no repo.
    monkeypatch.setattr(
        "witan.remote.proxy.repo_module.detect",
        lambda override=None: override or REPO,
    )
    sent = {}
    orig = proxy._map_args

    def spy(name, args, kwargs):
        sent[name] = orig(name, args, kwargs)
        return sent[name]

    monkeypatch.setattr(proxy, "_map_args", spy)

    result = getattr(proxy, tool)(all_repos=True, **_call_args(proxy, tool))

    assert sent[tool]["all_repos"] is True
    assert "repo" not in sent[tool]
    if tool in _ALL_REPOS_STAMPS:
        assert result["repo"] is None


def _empty_repo_args(proxy, tool: str) -> dict:
    if tool in _ALL_REPOS_CALLS:
        return _call_args(proxy, tool)
    if tool == "task_for_branch":
        return {"branch": "main"}
    if tool == "memory_update":
        return {
            "slug": proxy.memory_store(kind="pattern", title="t", content="c")["slug"]
        }
    # task_claim, task_update
    return {"slug": proxy.task_create(title="t", description="d")["slug"]}


@requires_omnigraph
@pytest.mark.parametrize("tool", sorted(_REPO_TOOLS))
def test_an_empty_repo_is_refused_naming_all_repos(proxy, tool):
    # An un-upgraded client still sends an empty repo for "every repo". It is
    # refused on every tool taking `repo`, rather than read as every repo, as
    # no repo given, or (on an update) written as the stored value.
    args = _empty_repo_args(proxy, tool)
    with pytest.raises(RemoteToolFailed, match="all_repos=true"):
        getattr(proxy, tool)(repo="", **args)


@requires_omnigraph
def test_repo_and_all_repos_together_are_refused(proxy):
    with pytest.raises(RemoteToolFailed, match="not both"):
        proxy.task_list(repo=REPO, all_repos=True)


def test_session_handle_is_threaded_from_the_client(
    proxy, server, tmp_path, monkeypatch
):
    """A memory stored over the proxy carries SessionProduced provenance.

    The deployed server cannot resolve the session itself — no protocol session
    state, no shared filesystem — so the proxy sends the handle the client parked.
    """
    import witan.server as srv

    monkeypatch.setattr(srv, "_active_session_slug", lambda: None)
    monkeypatch.setattr(
        "witan.remote.proxy.repo_module.detect", lambda override=None: REPO
    )
    monkeypatch.setattr("witan.session_state.session_state_dir", lambda: tmp_path)
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-remote-1")

    proj = proxy.workflow_project_create(title="remote", description="d")
    handle = proxy.workflow_session_start(
        project_slug=proj["slug"], session_id="sess-remote-1", phase="implementation"
    )
    # A deployed server never writes the handle file; the CLI does.
    from witan import session_state

    session_state.write_handle("sess-remote-1", dict(handle))

    mem = proxy.memory_store(
        kind="lesson", title="remote", content="c", severity="info"
    )

    assert mem["session_linked"] is True
    grouped = proxy.workflow_project_memories(
        project_slug=proj["slug"], group_by_session=True
    )
    assert mem["slug"] in {
        m["slug"] for m in grouped["by_session"][handle["session_slug"]]
    }


def test_no_parked_handle_means_no_provenance(proxy, tmp_path, monkeypatch):
    monkeypatch.setattr("witan.session_state.session_state_dir", lambda: tmp_path)
    monkeypatch.setenv("CLAUDE_SESSION_ID", "sess-absent")

    assert proxy._resolve_session_slug() is None
    mem = proxy.memory_store(kind="pattern", title="unlinked", content="c", repo=REPO)
    assert mem["session_linked"] is False


def test_admin_only_functions_are_refused_without_network(proxy):
    for name in ("migrate_topics", "apply_schema"):
        with pytest.raises(RemoteToolUnavailable, match="in-cluster"):
            getattr(proxy, name)()


def test_merge_store_is_no_longer_admin_only(proxy):
    """`merge_store` has a per-actor form now, so it must NOT be refused.

    It was admin-only for as long as the only way to merge was shelling out to
    omnigraph against the data tier, which has no per-user identity. ADR-0007
    D5 gives it one — the proxy exports locally and ships rows through
    ``store_merge`` — so the refusal would now block the *supported* path.
    """
    from witan.remote.proxy import _ADMIN_ONLY

    assert "merge_store" not in _ADMIN_ONLY
    assert not proxy._is_admin_tool("merge_store")


def test_remote_merge_refuses_an_explicit_target(proxy, tmp_path):
    """Over a deployment the target is the deployment's own graph.

    A client never names a store address (ADR-0005 c) — the server resolves it
    from its own config. Silently ignoring `--target` would let someone believe
    they had merged into the store they named.
    """
    source = tmp_path / "handover.jsonl"
    source.write_text("")

    with pytest.raises(RemoteToolUnavailable, match="not accepted"):
        proxy.merge_store(str(source), target="/some/other/store.omni")


@requires_omnigraph
def test_remote_merge_lands_rows_through_the_mcp_tier(proxy, server, tmp_path):
    """The whole ADR-0007 D5 path, end to end: local store -> MCP -> deployed graph.

    Nothing here shells out to omnigraph against the *target*: the proxy exports
    only the source, and `store_merge` reconciles against the graph it already
    holds a client on. That is what makes the write authorized as the caller
    rather than as a service account.
    """
    from witan import config as cfg_mod
    from witan import graph as graph_mod
    from witan import server as srv

    from .test_migrate import _init_store, _insert_memory

    source = graph_mod.OmnigraphClient(
        _init_store(tmp_path / "mine.omni"), cfg_mod.load().queries_dir
    )
    _insert_memory(
        source,
        slug="mem-through-the-tier-a1b2c3",
        content="shipped over MCP",
        updated_at="2026-01-01T00:00:00Z",
    )

    result = proxy.merge_store(source.graph_uri)

    assert (result["added"], result["updated"], result["kept_target"]) == (1, 0, 0)
    assert result["rows_loaded"] == 1
    rows = srv.client.read(
        "read.gq", "get_memory", {"slug": "mem-through-the-tier-a1b2c3"}
    )
    assert rows and rows[0]["content"] == "shipped over MCP"

    # Idempotent across the batched path: the row now loses reconciliation to
    # its own already-applied copy, so a re-run writes nothing.
    again = proxy.merge_store(source.graph_uri)
    assert (again["added"], again["updated"], again["kept_target"]) == (0, 0, 1)
    assert again["rows_loaded"] == 0


@requires_omnigraph
def test_remote_merge_dry_run_writes_nothing(proxy, server, tmp_path):
    """`--dry-run` has to work over this transport too — it is the review step
    the cutover runbook makes mandatory before a non-reversible merge."""
    from witan import config as cfg_mod
    from witan import graph as graph_mod
    from witan import server as srv

    from .test_migrate import _init_store, _insert_memory

    source = graph_mod.OmnigraphClient(
        _init_store(tmp_path / "mine.omni"), cfg_mod.load().queries_dir
    )
    _insert_memory(
        source,
        slug="mem-dry-run-only-d4e5f6",
        content="should not land",
        updated_at="2026-01-01T00:00:00Z",
    )

    result = proxy.merge_store(source.graph_uri, dry_run=True)

    assert result["dry_run"] is True
    assert result["added"] == 1
    assert result["rows_loaded"] == 0
    assert [d["slug"] for d in result["decisions"]] == ["mem-dry-run-only-d4e5f6"]
    assert not srv.client.read(
        "read.gq", "get_memory", {"slug": "mem-dry-run-only-d4e5f6"}
    )


def test_remote_merge_from_a_remote_export_says_to_download_it(proxy):
    """Same rule as the in-process path, which this client half had not mirrored.

    A remote `.jsonl` fell through to the local-file branch and came back as
    "no such export file" — pointing at the path when the problem is that witan
    fetches no remote exports.
    """
    for uri in (
        "s3://ol-data-witan-ci/alice.jsonl",
        "https://example.invalid/alice.jsonl",
    ):
        with pytest.raises(RemoteToolUnavailable, match="does not fetch remote ones"):
            proxy.merge_store(uri)


def test_admin_only_functions_are_not_registered_as_tools(server):
    """The server-side half of the admin refusal, and the load-bearing one.

    ``RemoteServerProxy._is_admin_tool`` runs in the *client*, so it is advisory
    — a stock MCP client with a valid JWT ignores it entirely. What actually
    keeps ``apply_schema``/``migrate_*`` unreachable is that they are
    deliberately plain module functions, never ``@mcp.tool``. Assert that
    invariant here so a future decorator can't silently expose an admin op with
    no per-user identity to the whole deployment.

    ``store_merge`` is the deliberate counter-example: it *is* a tool, because
    it resolves the caller's actor per request and writes as them. It is listed
    only to the CLI's proxy (``witan.cli_only``), so this lists as the proxy.
    """
    import witan.server as srv
    from witan.remote.proxy import _ADMIN_ONLY

    async def _list() -> set[str]:
        async with Client(srv.mcp, client_info=proxy_client_info()) as client:
            return {t.name for t in await client.list_tools()}

    exposed = asyncio.run(_list())

    assert exposed, "expected the in-memory server to expose some tools"
    assert not (_ADMIN_ONLY & exposed)
    assert "store_merge" in exposed


@requires_omnigraph
def test_cli_only_tools_dispatch_through_the_proxy(proxy, server):
    """The CLI's only route to a deployed graph is this proxy, which resolves
    parameter names from ``tools/list``. The server hides these tools from every
    other client (``witan.cli_only``); the CLI must still reach each one."""
    proj = server.workflow_project_create(title="over the wire", description="d")
    done = server.workflow_project_complete(proj["slug"], outcome="shipped")
    trace_slug = done["trace_slug"]

    assert trace_slug in {t["slug"] for t in proxy.workflow_trace_list(all_repos=True)}
    assert proxy.workflow_trace_get(slug=proj["slug"])["slug"] == trace_slug
    assert proxy.workflow_trace_mine(trace_slug=trace_slug)["trace"]["slug"] == (
        trace_slug
    )
    annotated = proxy.workflow_trace_annotate(
        trace_slug=trace_slug, lessons_slug=["les-wire"]
    )
    assert annotated["lessons_slug"] == ["les-wire"]
    assert "claimed" in proxy.claim_authorship(was="nobody-at-all")
    assert proxy.store_merge(rows=[], dry_run=True) is not None


def test_memory_repair_tools_are_not_admin_only(server):
    """``memory_update``/``memory_delete`` are per-user, author-scoped ops, not
    identity-less admin ones — they must stay usable over the remote CLI like
    the rest of the memory surface."""
    import witan.server as srv
    from witan.remote.proxy import _ADMIN_ONLY

    async def _list() -> set[str]:
        async with Client(srv.mcp) as client:
            return {t.name for t in await client.list_tools()}

    exposed = asyncio.run(_list())

    assert {"memory_update", "memory_delete"} <= exposed
    assert not (_ADMIN_ONLY & {"memory_update", "memory_delete"})


def test_unknown_tool_is_refused(proxy):
    with pytest.raises(RemoteToolUnavailable):
        proxy.definitely_not_a_tool(all_repos=True)


# ── an unreachable deployment ─────────────────────────────────────────────
# The generic classification is pinned in witan-core; what witan owns is the
# wording — which endpoint, why there is no local fallback, and which of the two
# settings that could have routed the caller here to unset.


def _dead(**cfg_kwargs) -> str:
    cfg = RemoteConfig(
        url="https://witan.example.org/mcp",
        oidc_issuer="https://sso/realms/ol",
        **cfg_kwargs,
    )
    proxy = RemoteServerProxy(cfg, lambda: "tok")
    return proxy._unreachable_error(RuntimeError("All connection attempts failed"))


def test_unreachable_message_names_the_endpoint_and_the_cause():
    message = _dead()
    assert "https://witan.example.org/mcp" in message
    assert "All connection attempts failed" in message


def test_unreachable_message_states_that_there_is_no_fallback():
    # The behaviour is deliberate (docs/deployed-witan-onboarding.md) and the
    # reason has to travel with the error: a user who assumes the command
    # quietly went local finds out at merge time, which is far too late.
    message = _dead()
    assert "does not fall back" in message
    assert "split your memory" in message


@pytest.mark.parametrize(
    "source",
    [
        "`WITAN_REMOTE_URL`",
        "`remote_url` on target [qa]",
        "`remote_url` in config.toml",
    ],
)
def test_unreachable_message_names_the_setting_that_supplied_the_url(source):
    assert source in _dead(url_source=source)


def test_unreachable_message_does_not_infer_the_setting_from_the_target():
    # The trap: a matched target does NOT mean the target supplied the URL.
    # `WITAN_REMOTE_URL` overrides a matched target's `remote_url` while
    # leaving `target_name` set (test_config.py's
    # `test_load_remote_config_env_overrides_target`), so inferring from
    # `target_name` would tell this user to unset a key that is present but
    # overridden — and they would still be routed at the dead endpoint after
    # doing it. `url_source` is the resolver's own record of which won.
    message = _dead(target_name="qa", url_source="`WITAN_REMOTE_URL`")
    assert "`WITAN_REMOTE_URL`" in message
    assert "target [qa]" not in message


def test_main_prints_an_unreachable_remote_instead_of_a_traceback(monkeypatch, capsys):
    # The entrypoint guard: `main()` caught only the auth and unknown-tool
    # refusals, so this one escaped as a raw Python traceback.
    from types import SimpleNamespace

    from witan import cli as cli_module

    def _down():
        raise RemoteUnreachable("witan is down at X")

    monkeypatch.setattr(cli_module, "app", SimpleNamespace(meta=_down))
    with pytest.raises(SystemExit) as exit_code:
        cli_module.main()
    assert exit_code.value.code == 1
    captured = capsys.readouterr()
    assert "witan is down at X" in captured.err
    assert captured.out == ""


def test_main_does_not_let_rich_swallow_a_bracketed_target_name(monkeypatch, capsys):
    """A target block is written `[qa]`, which rich parses as a style tag.

    Printing through `f"[red]{exc}[/red]"` therefore ate the one part of the
    sentence that says which setting to unset — "unset `remote_url` on target
    [qa]" reached the user as "…on target". Caught only by running the real
    command, since asserting on `str(exc)` never goes through the console.
    """
    from types import SimpleNamespace

    from witan import cli as cli_module

    def _down():
        raise RemoteUnreachable("unset `remote_url` on target [qa] to work locally")

    monkeypatch.setattr(cli_module, "app", SimpleNamespace(meta=_down))
    with pytest.raises(SystemExit):
        cli_module.main()
    # Rendered output wraps, so match the fragment that markup would remove.
    assert "[qa]" in capsys.readouterr().err


def test_srv_surfaces_misconfigured_remote_as_clean_exit(monkeypatch):
    # WITAN_REMOTE_URL without WITAN_OIDC_ISSUER makes load_remote_config raise
    # ValueError; _srv() must turn that into a clean SystemExit, not a traceback.
    from witan.cli import _common

    monkeypatch.setenv("WITAN_REMOTE_URL", "https://witan.example.org/mcp")
    monkeypatch.delenv("WITAN_OIDC_ISSUER", raising=False)
    monkeypatch.setattr(_common, "_server", None)
    with pytest.raises(SystemExit):
        _common._srv()


@requires_omnigraph
def test_remote_merge_chunks_against_the_mcp_budget_not_omnigraph_s(
    proxy, server, tmp_path, monkeypatch
):
    """Regression: these rows ride as a JSON tool parameter, not into omnigraph.

    `merge_store` shipped chunking on `LOAD_MAX_BYTES` (8 MiB, omnigraph's
    buffered-body budget) while the binding ceiling on this path is the MCP
    SDK's 4 MiB request cap — so a real personal store went out as one
    oversized request and the deployment answered `413 Request body too large`.
    Pinning the budget the call site passes, rather than the resulting batch
    count, keeps this from regressing to "whatever the default is".
    """
    from witan import config as cfg_mod
    from witan import graph as graph_mod
    from witan.remote import proxy as proxy_mod
    from witan_core.chunking import MCP_LOAD_MAX_BYTES

    from .test_migrate import _init_store, _insert_memory

    source = graph_mod.OmnigraphClient(
        _init_store(tmp_path / "budget.omni"), cfg_mod.load().queries_dir
    )
    _insert_memory(
        source,
        slug="mem-budget-check-9f8e7d",
        content="sized against the MCP cap",
        updated_at="2026-01-01T00:00:00Z",
    )

    seen: list[int] = []
    real = proxy_mod.chunk_records

    def _spy(records, max_bytes=None, *args, **kwargs):
        seen.append(max_bytes)
        return real(records, max_bytes) if max_bytes is not None else real(records)

    monkeypatch.setattr(proxy_mod, "chunk_records", _spy)
    proxy.merge_store(source.graph_uri)

    assert seen == [MCP_LOAD_MAX_BYTES]


# ── merge-specific context on a 413 ───────────────────────────────────────
# The base message in witan_core is operation-neutral by design: it fires for
# every tool call, so it cannot claim a batch budget or a half-applied write.
# Only the merge loop knows those, and only for a real merge — a --dry-run
# applies nothing at all.


def test_a_dry_run_is_never_described_as_a_partial_write():
    """★ The one that would do real harm. A --dry-run writes NOTHING, so
    telling its user the merge "stopped part-way" invites them to go hunting
    for half-migrated rows that do not exist."""
    from witan.remote.proxy import _merge_batch_refusal

    message = _merge_batch_refusal(
        RuntimeError("body too large"), batch=3, budget=2 * 1024 * 1024, dry_run=True
    )
    assert "Nothing was written" in message
    assert "--dry-run" in message
    assert "part-way" not in message
    assert "were applied" not in message


def test_a_refusal_on_the_first_batch_says_nothing_was_applied():
    from witan.remote.proxy import _merge_batch_refusal

    message = _merge_batch_refusal(
        RuntimeError("body too large"), batch=0, budget=2 * 1024 * 1024, dry_run=False
    )
    assert "batch 1 of the merge" in message
    assert "Nothing was applied" in message
    assert "part-way" not in message


def test_a_refusal_mid_merge_reports_how_many_batches_landed():
    from witan.remote.proxy import _merge_batch_refusal

    message = _merge_batch_refusal(
        RuntimeError("body too large"), batch=3, budget=2 * 1024 * 1024, dry_run=False
    )
    assert "batch 4 of the merge" in message
    assert "The 3 batch(es) before this one were applied" in message
    assert "did not roll back" in message
    assert "budget of 2 MiB" in message
    # Re-running is the right next move and the message should say so, since
    # the merge is idempotent — rows already present are kept.
    assert "idempotent" in message


def test_merge_store_wraps_a_batch_refusal_with_that_context(proxy, monkeypatch):
    """The wiring, not just the wording: a 413 from `store_merge` must come out
    of `merge_store` carrying the batch context."""
    from witan.remote import proxy as proxy_mod
    from witan_core.remote.proxy import RemotePayloadTooLarge

    monkeypatch.setattr(
        proxy_mod, "_source_export", lambda _s, _s3=None: _fake_export(["a", "b"])
    )
    monkeypatch.setattr(
        proxy_mod, "_read_export", lambda _p: [{"type": "T", "id": "1"}]
    )

    def _refuse(**_kwargs):
        raise RemotePayloadTooLarge("the deployed service refused it")

    monkeypatch.setattr(proxy, "store_merge", _refuse)

    with pytest.raises(RemotePayloadTooLarge) as caught:
        proxy.merge_store("/tmp/whatever.omni")
    message = str(caught.value)
    assert "the deployed service refused it" in message  # base message kept
    assert "batch 1 of the merge" in message  # context added
    assert "Nothing was applied" in message


@contextmanager
def _fake_export(_rows):
    yield Path("/tmp/does-not-matter.jsonl")


def test_the_source_export_subprocess_gets_the_source_s_s3_profile(monkeypatch):
    """An `s3://` source is exported HERE, by an omnigraph subprocess, and
    omnigraph resolves no named AWS profile of its own — so the credentials the
    caller resolved for that store have to reach this env or the export fails
    where the shim used to supply them.

    A pre-0.14 CLI only: the stock 0.14 CLI opens no `s3://` store at all, and
    `store_cli_args` refuses one before anything runs (witan-core's
    test_omnigraph covers that). The dialect is pinned so the result does not
    depend on which binary is installed."""
    import subprocess

    from witan.config import S3Credentials
    from witan.graph import OmnigraphClient
    from witan.remote import proxy as proxy_mod
    from witan_core import omnigraph as og

    monkeypatch.setattr(
        OmnigraphClient, "_find_binary", staticmethod(lambda: "omnigraph")
    )
    monkeypatch.setattr(og, "cli_speaks_targets", lambda binary: False)

    captured = {}

    # One fake for both calls: `proxy.subprocess` and `omnigraph.subprocess`
    # are the same stdlib module object, so patching them separately would
    # just have the second patch win.
    def fake_run(cmd, **kwargs):
        if cmd[0] == "aws":
            return subprocess.CompletedProcess(
                cmd,
                0,
                stdout='{"Version":1,"AccessKeyId":"ak","SecretAccessKey":"sk"}',
                stderr="",
            )
        captured["cmd"] = cmd
        captured["env"] = kwargs["env"]
        return subprocess.CompletedProcess(cmd, 0, stderr="")

    monkeypatch.setattr(og.subprocess, "run", fake_run)

    with proxy_mod._source_export(
        "s3://personal-witan/graph.omni", S3Credentials("personal", "us-east-1")
    ):
        pass

    assert captured["cmd"][:2] == ["omnigraph", "export"]

    assert captured["env"]["AWS_PROFILE"] == "personal"
    assert captured["env"]["AWS_ACCESS_KEY_ID"] == "ak"
    assert captured["env"]["AWS_REGION"] == "us-east-1"


def test_a_served_source_is_exported_through_the_client_not_the_cli(monkeypatch):
    """The 0.14 CLI refuses a plain-http server target, so a deployed source
    must go through `export_to`, which sends a remote store over HTTP. A
    refusal there still surfaces as the merge's own error type."""
    from witan.graph import OmnigraphClient
    from witan.remote import proxy as proxy_mod
    from witan_core.remote.proxy import RemoteToolUnavailable

    monkeypatch.setattr(
        OmnigraphClient, "_find_binary", staticmethod(lambda: "omnigraph")
    )
    exported = []

    def fake_export_to(self, path, *, label="export"):
        exported.append((self.server_url, self.graph_id, label))
        Path(path).write_text('{"type":"Memory","data":{"slug":"m-1"}}\n')

    monkeypatch.setattr(OmnigraphClient, "export_to", fake_export_to)

    with proxy_mod._source_export("http://host:8080/graphs/council") as export:
        assert export.read_text().startswith('{"type":"Memory"')
    assert exported == [("http://host:8080", "council", "export (source)")]

    def refused(self, path, *, label="export"):
        raise RuntimeError("omnigraph export (source) failed: policy denied")

    monkeypatch.setattr(OmnigraphClient, "export_to", refused)
    with (
        pytest.raises(RemoteToolUnavailable, match="policy denied"),
        proxy_mod._source_export("http://host:8080/graphs/council"),
    ):
        pass


# ── which of witan's tools write ──────────────────────────────────────────
# Consulted when a gateway cuts a call off after dispatching it: a write's
# outcome is then INDETERMINATE and must be reported as such, while a read's is
# simply absent. Getting this list wrong in one direction costs an over-careful
# sentence; in the other it tells somebody their write did not happen when it
# may well have.


def test_read_only_tools_all_exist_on_the_server(server):
    """A stale entry here silently reclassifies a write as a read.

    The list names READS so that anything unlisted defaults to "assume it
    wrote" — which covers a tool added later. What that default cannot catch is
    an entry that is renamed or removed, so pin it against the real surface
    (the one the proxy is listed, which includes ``witan.cli_only``'s tools).
    """
    import witan.server as srv
    from witan.remote.proxy import _READ_ONLY

    async def _list() -> set[str]:
        async with Client(srv.mcp, client_info=proxy_client_info()) as client:
            return {t.name for t in await client.list_tools()}

    exposed = asyncio.run(_list())
    assert _READ_ONLY <= exposed, f"no longer registered: {_READ_ONLY - exposed}"


# ── `repo=None`: detect, or leave alone? (#268) ────────────────────────────


@requires_omnigraph
def test_memory_update_does_not_rescope_repo_to_the_caller(proxy, monkeypatch):
    """#268: editing a memory's confidence from another checkout moved it.

    Reproduces only over the proxy. Under local stdio nothing injects a repo,
    and the memory being edited usually belongs to the repo you are sitting in
    anyway — which is why the local-stdio test above this one passed throughout.
    """
    # `repo_module` is one module object shared by proxy and server, so a patch
    # that ignored `override` would hijack the server's own resolution too and
    # fail this test for the wrong reason.
    monkeypatch.setattr(
        "witan.remote.proxy.repo_module.detect",
        lambda override=None: override or REPO,
    )
    other = "https://github.com/mitodl/mit-learn"
    m = proxy.memory_store(
        kind="pattern", title="filed elsewhere", content="x", repo=other
    )
    assert m["repo"] == other

    updated = proxy.memory_update(slug=m["slug"], confidence=0.9)

    assert updated["repo"] == other
    assert updated["confidence"] == pytest.approx(0.9)


@requires_omnigraph
def test_task_update_does_not_rescope_repo_to_the_caller(proxy, monkeypatch):
    # Same shape as the memory case: `task_update` also documents "only
    # non-null arguments are applied" and also merges repo server-side.
    monkeypatch.setattr(
        "witan.remote.proxy.repo_module.detect",
        lambda override=None: override or REPO,
    )
    other = "https://github.com/mitodl/mit-learn"
    t = proxy.task_create(title="filed elsewhere", description="d", repo=other)
    assert t["repo"] == other

    updated = proxy.task_update(slug=t["slug"], priority="p1")

    assert updated["repo"] == other
    assert updated["priority"] == "p1"


@requires_omnigraph
def test_repo_can_still_be_corrected_explicitly_on_an_update(proxy, monkeypatch):
    # Opting `memory_update` out of *detection* must not make `repo` unwritable
    # — correcting a misfiled memory is the reason the parameter exists (#145).
    monkeypatch.setattr(
        "witan.remote.proxy.repo_module.detect",
        lambda override=None: override or REPO,
    )
    m = proxy.memory_store(kind="pattern", title="misfiled", content="x")
    updated = proxy.memory_update(
        slug=m["slug"], repo="https://github.com/MITODL/Other"
    )

    assert updated["repo"] == "https://github.com/mitodl/other"


def test_every_repo_tool_is_classified(server):
    """A new tool taking `repo` must not inherit a meaning by accident.

    Neither set is consulted for membership at runtime — unlisted means
    "detect", the pre-#268 behaviour — so this test is the whole guard. It
    fails on any tool declaring `repo` that nobody has classified, which is the
    moment to decide whether an omitted `repo` scopes the call or leaves a
    stored field alone.
    """
    from witan.remote.proxy import _REPO_TOOLS

    declared = _declaring("repo")

    assert declared, "expected some tool to declare a `repo` parameter"
    assert declared == _REPO_TOOLS, (
        f"unclassified: {declared - _REPO_TOOLS} — decide whether `repo=None` "
        f"means detect or leave-alone, then add each to _REPO_IS_SCOPE_OR_STAMP "
        f"or _REPO_IS_UPDATE_FIELD. No longer registered: {_REPO_TOOLS - declared}"
    )


@pytest.mark.parametrize(
    ("tool", "writes"),
    [
        ("memory_store", True),
        ("task_claim", True),
        ("store_merge", True),
        # ★ The one that reads like a read. It mines *sessions*, and what it
        # produces is Memory rows.
        ("workflow_trace_mine", True),
        ("recall", False),
        ("memory_for_prompt", False),
        ("task_ready", False),
        ("workflow_project_status", False),
        # Nobody has classified this one, so it is assumed to write.
        ("some_tool_added_next_year", True),
    ],
)
def test_write_classification(proxy, tool, writes):
    assert proxy._writes(tool) is writes


# ── merge-specific context on an indeterminate write ──────────────────────


def test_an_indeterminate_batch_says_to_re_run_rather_than_to_re_read():
    """★ The base advice is wrong HERE, and only here can that be known.

    `witan_core`'s message says "re-read before retrying", which is right for a
    lone `memory_store` with a generated slug. A merge reconciles
    newest-record-wins, so re-running it is the remedy — telling a user to go
    audit their graph by hand instead is a worse answer to a better-understood
    situation.
    """
    from witan.remote.proxy import _merge_batch_indeterminate

    message = _merge_batch_indeterminate(
        RuntimeError("outcome is INDETERMINATE"), batch=3, dry_run=False
    )
    assert "batch 4 of the merge" in message
    assert "The 3 batch(es) before it were applied" in message
    assert "may or may not have been" in message
    assert "idempotent" in message
    assert "witan migrate merge" in message


def test_an_indeterminate_dry_run_batch_cannot_have_changed_anything():
    from witan.remote.proxy import _merge_batch_indeterminate

    message = _merge_batch_indeterminate(
        RuntimeError("outcome is INDETERMINATE"), batch=3, dry_run=True
    )
    assert "writes nothing" in message
    assert "cannot have changed the graph" in message


def test_merge_store_wraps_an_indeterminate_batch_with_that_context(proxy, monkeypatch):
    from witan.remote import proxy as proxy_mod
    from witan_core.remote.proxy import RemoteWriteIndeterminate

    monkeypatch.setattr(
        proxy_mod, "_source_export", lambda _s, _s3=None: _fake_export(["a", "b"])
    )
    monkeypatch.setattr(
        proxy_mod, "_read_export", lambda _p: [{"type": "T", "id": "1"}]
    )

    def _cut_off(**_kwargs):
        raise RemoteWriteIndeterminate("the reply never came back")

    monkeypatch.setattr(proxy, "store_merge", _cut_off)

    with pytest.raises(RemoteWriteIndeterminate) as caught:
        proxy.merge_store("/tmp/whatever.omni")
    message = str(caught.value)
    assert "the reply never came back" in message  # base message kept
    assert "batch 1 of the merge" in message  # context added
    assert "idempotent" in message


def test_claim_session_id_is_threaded_from_the_client(proxy, monkeypatch):
    """The holder qualifier must survive the hop to a deployed server.

    Regression for a fix that only worked locally: `_claim_holder` read
    $CLAUDE_SESSION_ID from the *server* process, which is the agent's own
    child under local stdio but a pod with no such variable when deployed. So
    every remote caller fell back to the bare `preferred_username` and two of
    one person's concurrent sessions collided again — in the one topology where
    concurrent users are the entire point. The client sends its id instead.
    """
    monkeypatch.setenv("CLAUDE_SESSION_ID", "ffffffff-1234-5678-9abc-def012345678")
    captured = {}
    orig = proxy._map_args

    def spy(name, args, kwargs):
        result = orig(name, args, kwargs)
        captured[name] = result
        return result

    monkeypatch.setattr(proxy, "_map_args", spy)

    t = proxy.task_create(title="remote claim", description="d", repo=REPO)
    claimed = proxy.task_claim(slug=t["slug"])

    assert captured["task_claim"]["session_id"] == (
        "ffffffff-1234-5678-9abc-def012345678"
    )
    assert claimed["claimed"] is True
    assert claimed["assignee"].endswith(
        "#" + readiness.session_suffix("ffffffff-1234-5678-9abc-def012345678")
    )


def test_claim_without_a_client_session_id_sends_none(proxy, monkeypatch):
    """No id to send means the argument is omitted, not sent as an explicit
    null — the server then falls back to its own environment (correct under
    local stdio) or to the bare identity."""
    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    captured = {}
    orig = proxy._map_args

    def spy(name, args, kwargs):
        result = orig(name, args, kwargs)
        captured[name] = result
        return result

    monkeypatch.setattr(proxy, "_map_args", spy)

    t = proxy.task_create(title="no sid", description="d", repo=REPO)
    proxy.task_claim(slug=t["slug"])


# ── CLI read commands that bypass the tool layer (agent-kit#270) ────────────
# `witan project show`, `witan trace show` and `witan session list` used to
# call `s.client.read(...)` directly instead of going through a tool.
# `RemoteServerProxy` has no `client` — `__getattr__` handed back a plain
# dispatch closure, and `.read(...)` on that raised `AttributeError`. They now
# go through `workflow_project_get`/`workflow_trace_get`/
# `workflow_session_list`, which dispatch correctly against either target.


@pytest.fixture
def _cli_against_proxy(proxy, monkeypatch):
    """Point the CLI's `_srv()` at `proxy` and capture everything it prints."""
    from witan.cli import _common

    monkeypatch.setattr(_common, "_server", proxy)
    printed: list[str] = []
    monkeypatch.setattr(
        _common.console,
        "print",
        lambda *a, **kw: printed.append(str(a[0]) if a else ""),
    )
    return printed


def test_project_show_works_against_a_remote_target(proxy, _cli_against_proxy):
    from witan.cli.projects import _project_show

    printed = _cli_against_proxy
    blocker = proxy.workflow_project_create(title="blocker", description="d")
    blocked = proxy.workflow_project_create(title="blocked", description="d")
    proxy.workflow_project_update(
        slug=blocked["slug"], add_blocked_by=[blocker["slug"]]
    )

    sid = "11111111-1111-1111-1111-111111111111"
    sess = proxy.workflow_session_start(
        project_slug=blocked["slug"], session_id=sid, phase="discovery"
    )
    proxy.workflow_session_end(
        session_slug=sess["session_slug"], summary="did some work"
    )

    _project_show(blocked["slug"])

    combined = "\n".join(printed)
    assert blocker["slug"] in combined
    assert sess["session_slug"] in combined


def test_trace_show_works_against_a_remote_target(proxy, _cli_against_proxy):
    from witan.cli.traces import _trace_show

    printed = _cli_against_proxy
    proj = proxy.workflow_project_create(title="ship it", description="d")
    sid = "22222222-2222-2222-2222-222222222222"
    sess = proxy.workflow_session_start(
        project_slug=proj["slug"], session_id=sid, phase="implementation"
    )
    proxy.workflow_session_end(
        session_slug=sess["session_slug"], summary="did the work"
    )
    proxy.workflow_project_complete(
        slug=proj["slug"],
        outcome="Delivered the feature end to end, verified in prod.",
    )

    _trace_show(proj["slug"])

    combined = "\n".join(printed)
    assert sess["session_slug"] in combined
    assert "Delivered the feature end to end" in combined


def test_session_list_works_against_a_remote_target(proxy, _cli_against_proxy):
    from witan.cli.session import session_list

    printed = _cli_against_proxy
    proj = proxy.workflow_project_create(title="track sessions", description="d")
    sid = "33333333-3333-3333-3333-333333333333"
    sess = proxy.workflow_session_start(
        project_slug=proj["slug"], session_id=sid, phase="discovery"
    )
    proxy.workflow_session_end(session_slug=sess["session_slug"], summary="checkpoint")

    session_list(proj["slug"])

    assert any(sess["session_slug"] in line for line in printed)


# ── Client-side branch injection ──────────────────────────────────────────────


@requires_omnigraph
def test_branch_is_injected_for_the_checkout_tracking_tools(
    proxy, tmp_path, monkeypatch
):
    """The deployed server has no checkout, so `branch` has to travel from the
    client exactly as `repo` does. Asserted end to end (the edge lands) rather
    than on the mapped arguments, because the argument arriving and the edge
    being written are two different claims and only the second one matters.

    ★ THE RESOLVERS ARE PATCHED ON THE PROXY INSTANCE, NOT ON THE MODULE, and
    the working directory has no git repo. Both halves are load-bearing and the
    first draft of this test had neither, so it passed against the unfixed
    source. `witan.remote.proxy.repo_module` and `witan.server`'s are the SAME
    module object, so patching an attribute there also changes what the server
    reads — the client and server stop being distinguishable and the test can no
    longer tell injection from the server-side fallback it exists to replace.
    Patching the instance keeps the substitution client-side; the empty
    directory makes the server's own fallback answer nothing, exactly as a
    container does.
    """
    import witan.server as srv

    empty = tmp_path / "container-with-no-checkout"
    empty.mkdir()
    monkeypatch.chdir(empty)
    monkeypatch.setattr(type(proxy), "_resolve_repo", lambda self: REPO)
    monkeypatch.setattr(type(proxy), "_resolve_branch", lambda self: "feature/injected")

    task = proxy.task_create(title="injected branch", description="x")
    assert proxy.task_claim(slug=task["slug"])["claimed"] is True

    linked = srv.client.read(
        "read.gq",
        "code_branch_tasks",
        {"branch_slug": srv._code_branch_slug(REPO, "feature/injected")},
    )
    assert {t["slug"] for t in linked} == {task["slug"]}


@requires_omnigraph
def test_branch_is_not_injected_for_a_tool_that_did_not_opt_in(proxy, monkeypatch):
    """`branch` means different things on different tools — on the code-graph
    reads it names a view inside the store, not the caller's checkout. Injecting
    by default would silently re-point such a read at whatever the user happened
    to have checked out, so the base class must only fill it for the opted-in
    set. `task_for_branch` is the local witness: it declares `branch` and is not
    in `_BRANCH_IS_CHECKOUT`."""
    from witan.remote.proxy import _BRANCH_IS_CHECKOUT

    assert "task_for_branch" not in _BRANCH_IS_CHECKOUT
    assert not proxy._branch_means_checkout("task_for_branch")
    assert not proxy._branch_means_checkout("code_indexed_branches")
    assert proxy._branch_means_checkout("task_claim")
    assert proxy._branch_means_checkout("workflow_session_start")


def test_every_branch_tool_is_classified(server):
    """A new tool taking `branch` must not inherit a meaning by accident.

    The mirror of `test_every_repo_tool_is_classified`, with the default the
    other way round: unlisted means "do not inject", so forgetting a code-graph
    tool is harmless while forgetting a checkout-tracking one produces a tool
    that silently never records its branch. That is precisely the bug
    tk-task-claim-never-writes-the-codebranch-workson-e-9496c4 was, and it left
    no error behind, so this test is the guard against a second one.
    """
    import witan.server as srv
    from witan.remote.proxy import _BRANCH_IS_CHECKOUT, _BRANCH_IS_EXPLICIT
    from witan_core.remote.proxy import _tool_input_schema

    async def _declaring_branch() -> set[str]:
        async with Client(srv.mcp, client_info=proxy_client_info()) as client:
            return {
                t.name
                for t in await client.list_tools()
                if "branch" in (_tool_input_schema(t).get("properties") or {})
            }

    declared = asyncio.run(_declaring_branch())
    classified = _BRANCH_IS_CHECKOUT | _BRANCH_IS_EXPLICIT

    assert declared, "expected some tool to declare a `branch` parameter"
    assert declared == classified, (
        f"unclassified: {declared - classified} — decide whether `branch=None` "
        f"means 'the branch I am on' (add to _BRANCH_IS_CHECKOUT, and it will be "
        f"filled in client-side) or something the caller states outright (add to "
        f"_BRANCH_IS_EXPLICIT). No longer registered: {classified - declared}"
    )


@requires_omnigraph
def test_remote_merge_reports_divergence_across_the_mcp_tier(proxy, server, tmp_path):
    """Divergence has to survive the transport, not just the in-process path.

    The watermark crosses as a tool parameter and the mark comes back the same
    way, so this also pins that a dict parameter round-trips through the MCP
    binding — a merge that silently dropped it would report nothing and look
    exactly like a clean merge.
    """
    from witan import config as cfg_mod
    from witan import graph as graph_mod
    from witan import server as srv

    from .test_migrate import _init_store, _insert_memory

    slug = "mem-remote-diverged-7c7c7c"
    source = graph_mod.OmnigraphClient(
        _init_store(tmp_path / "diverge.omni"), cfg_mod.load().queries_dir
    )
    _insert_memory(
        source, slug=slug, content="agreed", updated_at="2026-06-01T00:00:00Z"
    )

    first = proxy.merge_store(source.graph_uri)
    assert first["diverged"] == 0
    watermark = first["watermark"]
    assert watermark["source_ts"] and watermark["target_ts"]

    _insert_memory(
        source, slug=slug, content="edited locally", updated_at="2026-06-02T00:00:00Z"
    )
    _insert_memory(
        srv.client,
        slug=slug,
        content="edited in the deployment",
        updated_at="2026-06-03T00:00:00Z",
    )

    told = proxy.merge_store(source.graph_uri, dry_run=True, since=watermark)

    assert told["diverged"] == 1
    assert [d["slug"] for d in told["decisions"] if d.get("diverged")] == [slug]


def test_the_watermark_is_carried_between_batches_and_since_is_not(
    proxy, tmp_path, monkeypatch
):
    """Two marks that look alike and must not be confused.

    `since` is the LAST merge's mark and is the same on every batch of this one.
    `watermark` is THIS merge's running mark and has to be threaded call to
    call — the source is split across batches, so the value the caller finally
    records comes from the last one and must have accumulated the rest.
    """
    from witan.remote import proxy as proxy_mod

    export = tmp_path / "handover.jsonl"
    export.write_text(
        '{"type": "Memory", "data": {"slug": "mem-one", "updated_at": 1}}\n'
        '{"type": "Memory", "data": {"slug": "mem-two", "updated_at": 2}}\n'
    )

    seen: list[tuple] = []

    def _one_row_per_batch(records, max_bytes=None, *args, **kwargs):
        return [[row] for row in records]

    def _fake_store_merge(*, rows, dry_run, claim_from_author, since, watermark):
        seen.append((since, watermark))
        return {
            "decisions": [],
            "added": len(rows),
            "updated": 0,
            "kept_target": 0,
            "diverged": 0,
            "rows_loaded": len(rows),
            "watermark": {"source_ts": len(seen), "target_ts": len(seen)},
        }

    monkeypatch.setattr(proxy_mod, "chunk_records", _one_row_per_batch)
    monkeypatch.setattr(proxy, "store_merge", _fake_store_merge)
    result = proxy.merge_store(
        str(export), since={"source_ts": "mark", "target_ts": "mark"}
    )

    assert len(seen) == 2
    assert [s for s, _ in seen] == [{"source_ts": "mark", "target_ts": "mark"}] * 2
    assert [w for _, w in seen] == [None, {"source_ts": 1, "target_ts": 1}]
    assert result["watermark"] == {"source_ts": 2, "target_ts": 2}


def test_merge_store_sends_no_more_task_rows_a_call_than_one_fenced_commit(
    proxy, tmp_path, monkeypatch
):
    """The deployment refuses a batch whose collisions need a second fenced
    commit, and it cannot know which rows collide until it reconciles, so the
    client caps every Task row: at most 32 a call and
    ``CLIENT_TASK_BYTES_PER_CALL`` of them. Order is kept, so every node still
    goes before any edge."""
    from witan import merge_bounds

    small = [
        {"type": "Task", "data": {"slug": f"tk-small-{i:03d}", "updated_at": 1}}
        for i in range(70)
    ]
    # Ten of these fill more than one call's byte budget.
    large = [
        {
            "type": "Task",
            "data": {"slug": f"tk-large-{i:03d}", "description": "x" * 8000},
        }
        for i in range(10)
    ]
    memory = {"type": "Memory", "data": {"slug": "mem-one", "updated_at": 1}}
    edge = {
        "edge": "Blocks",
        "from": "tk-small-000",
        "to": "tk-small-001",
        "data": {},
    }
    export = tmp_path / "handover.jsonl"
    export.write_text(
        "".join(json.dumps(r) + "\n" for r in [*small, memory, *large, edge])
    )
    calls: list[list[dict]] = []

    def _fake_store_merge(*, rows, dry_run, claim_from_author, since, watermark):
        calls.append(rows)
        return {"decisions": [], "rows_loaded": len(rows), "watermark": None}

    monkeypatch.setattr(proxy, "store_merge", _fake_store_merge)
    proxy.merge_store(str(export))

    for rows in calls:
        tasks = [r for r in rows if r.get("type") == "Task"]
        assert len(tasks) <= merge_bounds.TASKS_PER_COMMIT
        assert (
            sum(merge_bounds.task_cost(r) for r in tasks)
            <= merge_bounds.CLIENT_TASK_BYTES_PER_CALL
        )
    sent = [r for rows in calls for r in rows]
    assert [r.get("data", {}).get("slug") for r in sent if "type" in r] == [
        r["data"]["slug"] for r in [*small, memory, *large]
    ]
    assert "edge" in sent[-1]
    # The edge rides in the last Task batch rather than a call of its own:
    # `chunk_records` packs nodes and edges into one sequence of batches.
    assert len(calls) == 4


def test_a_deployment_that_reports_no_watermark_yields_none(
    proxy, tmp_path, monkeypatch
):
    """Keeping the last batch's mark would describe a fraction of the merge as
    the whole of it, and the next run would compare against it and see nothing.
    None is the honest answer — the CLI says so and asks for a hand diff."""
    from witan.remote import proxy as proxy_mod

    export = tmp_path / "handover.jsonl"
    export.write_text(
        '{"type": "Memory", "data": {"slug": "mem-one", "updated_at": 1}}\n'
        '{"type": "Memory", "data": {"slug": "mem-two", "updated_at": 2}}\n'
    )

    calls: list[int] = []

    def _one_row_per_batch(records, max_bytes=None, *args, **kwargs):
        return [[row] for row in records]

    def _fake_store_merge(*, rows, dry_run, claim_from_author, since, watermark):
        calls.append(1)
        result = {
            "decisions": [],
            "added": 1,
            "updated": 0,
            "kept_target": 0,
            "diverged": 0,
            "rows_loaded": 1,
        }
        # Only the first batch answers; an older server answers on neither.
        if len(calls) == 1:
            result["watermark"] = {"source_ts": 1, "target_ts": 1}
        return result

    monkeypatch.setattr(proxy_mod, "chunk_records", _one_row_per_batch)
    monkeypatch.setattr(proxy, "store_merge", _fake_store_merge)
    result = proxy.merge_store(str(export))

    assert result["watermark"] is None


def test_a_merge_stopped_between_batches_has_sent_every_reference_first(
    proxy, tmp_path, monkeypatch
):
    from witan.remote import proxy as proxy_mod

    export = tmp_path / "links.jsonl"
    export.write_text(
        '{"type": "Task", "data": {"slug": "tk-a", "tracker_ref": "github:o/r#1"}}\n'
        '{"type": "ExternalRef", "data": {"slug": "github:o/r#1"}}\n'
        '{"type": "WorkflowProject", "data": {"slug": "wp-a"}}\n'
        '{"type": "ExternalRef", "data": {"slug": "github:o/r#2"}}\n'
    )
    sent: list[str] = []

    def _stops_at_the_first_record(*, rows, **_):
        if rows[0]["type"] != "ExternalRef":
            raise RuntimeError("cut off")
        sent.extend(row["data"]["slug"] for row in rows)
        return {"decisions": [], "rows_loaded": len(rows)}

    monkeypatch.setattr(
        proxy_mod, "chunk_records", lambda rows, *_: [[r] for r in rows]
    )
    monkeypatch.setattr(proxy, "store_merge", _stops_at_the_first_record)
    with pytest.raises(RuntimeError, match="cut off"):
        proxy.merge_store(str(export))

    assert sent == ["github:o/r#1", "github:o/r#2"]


def test_duplicate_edges_collapse_before_the_rows_are_batched(
    proxy, tmp_path, monkeypatch
):
    """Placement, not the collapse itself: `normalize_export` has to run on the
    WHOLE source before `chunk_records`.

    The server collapses only within the batch it is given, so a pair split
    across two batches reaches a keyed graph twice — which a keyed load refuses
    (`@unique violation`). Batching one row per call here puts the duplicates in
    separate batches if the collapse is moved after it, so this fails on that
    reordering rather than on the rule the helper's own tests already cover.
    """
    from witan.remote import proxy as proxy_mod

    export = tmp_path / "dupes.jsonl"
    export.write_text(
        '{"type": "Memory", "data": {"slug": "mem-one", "updated_at": 1}}\n'
        '{"edge": "Tagged", "from": "mem-one", "to": "tp-topic-uv",'
        ' "data": {"id": "01A", "confidence": "inferred", "role": "dropped"}}\n'
        '{"edge": "Tagged", "from": "mem-one", "to": "tp-topic-uv",'
        ' "data": {"id": "01B", "confidence": "asserted", "role": "kept"}}\n'
    )

    sent: list[dict] = []

    def _one_row_per_batch(records, max_bytes=None, *args, **kwargs):
        return [[row] for row in records]

    def _fake_store_merge(*, rows, dry_run, claim_from_author, since, watermark):
        sent.extend(rows)
        return {
            "decisions": [],
            "added": len(rows),
            "updated": 0,
            "kept_target": 0,
            "diverged": 0,
            "rows_loaded": len(rows),
            # A real deployment reports this per batch, and it is needed here:
            # one batch answering without it marks the whole merge unaccounted,
            # and `source_rows` comes back None instead of the source's count.
            "source_rows": len(rows),
        }

    monkeypatch.setattr(proxy_mod, "chunk_records", _one_row_per_batch)
    monkeypatch.setattr(proxy, "store_merge", _fake_store_merge)
    result = proxy.merge_store(str(export))

    edges = [row for row in sent if row.get("edge") == "Tagged"]
    assert len(edges) == 1
    # The asserted row wins, so this also pins WHICH duplicate survived.
    assert edges[0]["data"]["role"] == "kept"
    assert "id" not in edges[0]
    assert result["batches"] == 2
    # Accounting is unchanged: the source is still counted before the collapse,
    # and the dropped row is reported rather than silently missing.
    assert result["source_rows"] == 3
    assert result["duplicate_slugs"] == 1
