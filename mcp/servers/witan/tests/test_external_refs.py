"""ExternalRef, ``tracker_url``/``change_urls`` and ``migrate external-refs`` (ADR 0014)."""

from __future__ import annotations

import json
import subprocess
import threading
from pathlib import Path

import pytest
from testsupport.omnigraph_server import requires_omnigraph_server

from witan import config as cfg_mod
from witan import graph as graph_mod
from witan import refs

from .conftest import requires_omnigraph

pytestmark = requires_omnigraph

OLD_SCHEMA = Path(__file__).parent / "fixtures" / "schema_before_external_refs.pg"

ISSUE = "https://github.com/MITOdl/hq/issues/7"
ISSUE_SLUG = "github:mitodl/hq#7"
PR = "https://github.com/mitodl/agent-kit/pull/12"
PR_SLUG = "github:mitodl/agent-kit#12"
DOC = "https://docs.example.org/design?rev=2"


@pytest.fixture
def engineering(server, monkeypatch):
    """A configured tracker syncing ``mitodl/hq``."""
    tracker = cfg_mod.TrackerConfig(
        name="engineering", provider="github", repos=["mitodl/hq"]
    )
    monkeypatch.setattr(server._module, "tracker_cfg", [tracker])
    return tracker


def _rows(client, node_type: str, tmp_path) -> dict[str, dict]:
    out = tmp_path / "export.jsonl"
    client.export_to(out, label="test export")
    rows = [json.loads(line) for line in out.read_text().splitlines() if line]
    return {r["data"]["slug"]: r["data"] for r in rows if r.get("type") == node_type}


def _load(store: str, tmp_path, rows: list[dict]) -> None:
    data = tmp_path / "seed.jsonl"
    data.write_text("".join(json.dumps(r) + "\n" for r in rows))
    subprocess.run(
        [
            "omnigraph",
            "load",
            "--data",
            str(data),
            "--mode",
            "merge",
            "--target",
            store,
        ],
        check=True,
        capture_output=True,
        text=True,
    )


def _task(server, title="work", **kwargs) -> str:
    return server.task_create(title=title, description="d", **kwargs)["slug"]


def _project(server, title="objective", **kwargs) -> str:
    return server.workflow_project_create(title=title, description="d", **kwargs)[
        "slug"
    ]


# ── linking ───────────────────────────────────────────────────────


def test_linking_records_the_item(server, engineering, tmp_path):
    slug = _task(server, tracker_url=f"{ISSUE}#issuecomment-1", change_urls=[PR])

    task = server.task_get(slug)
    assert task["tracker_ref"] == ISSUE_SLUG
    assert task["change_refs"] == [PR_SLUG]
    assert task["tracker_url"] == ISSUE
    assert task["change_urls"] == [PR]

    nodes = _rows(server._module.client, "ExternalRef", tmp_path)
    issue = nodes[ISSUE_SLUG]
    assert (issue["provider"], issue["item"]) == ("github", "MITOdl/hq#7")
    assert (issue["tracker"], issue["synced"]) == ("engineering", True)
    assert issue["trigger_at"] == issue["close_handled_at"] == issue["inbound_cursor"]
    assert issue["trigger_at"] is not None
    assert (nodes[PR_SLUG]["synced"], nodes[PR_SLUG].get("tracker")) == (False, None)


@pytest.mark.parametrize(
    ("url", "slug"),
    [
        (DOC, f"web:{DOC}"),
        ("https://github.com/o/r/issues/1", "github:o/r#1"),
    ],
)
def test_an_item_no_tracker_holds_is_not_synced(
    server, engineering, tmp_path, url, slug
):
    project = _project(server, tracker_url=url)

    assert server.workflow_project_get(project)["tracker_url"] == url
    node = _rows(server._module.client, "ExternalRef", tmp_path)[slug]
    assert (node["synced"], node.get("tracker")) == (False, None)


@pytest.mark.parametrize("second", ["task", "project", "update", "project_update"])
def test_a_second_record_for_an_item_is_refused(server, second):
    first = _project(server, tracker_url=ISSUE)
    other_task = _task(server, "other task")
    other_project = _project(server, "other project")
    before = len(server.task_list())
    # The same item, spelled another way.
    url = "HTTPS://GitHub.com./mitodl/HQ/issues/07"

    attempts = {
        "task": lambda: _task(server, tracker_url=url),
        "project": lambda: _project(server, "third", tracker_url=url),
        "update": lambda: server.task_update(other_task, tracker_url=url),
        "project_update": lambda: server.workflow_project_update(
            other_project, title="renamed", tracker_url=url
        ),
    }
    with pytest.raises(server._module.AlreadyLinked, match=first):
        attempts[second]()

    assert len(server.task_list()) == before
    assert server.task_get(other_task)["tracker_ref"] is None
    project = server.workflow_project_get(other_project)
    assert (project["tracker_ref"], project["title"]) == (None, "other project")


def _race(monkeypatch, srv, link):
    """Run ``link("one")`` and ``link("two")`` so both check before either writes."""
    real = srv._ref_steps
    # Both writers have made their checks, inside their fenced attempts, before
    # either commits, so only the fence can stop the second.
    both_checked = threading.Barrier(2, timeout=60)
    seen = threading.local()

    def steps(*args, **kwargs):
        made = real(*args, **kwargs)
        if not getattr(seen, "waited", False):
            seen.waited = True
            both_checked.wait()
        return made

    monkeypatch.setattr(srv, "_ref_steps", steps)
    linked, refused = [], []

    def attempt(name):
        try:
            linked.append(link(name))
        except srv.AlreadyLinked as exc:
            refused.append(exc)

    threads = [threading.Thread(target=attempt, args=(t,)) for t in ("one", "two")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    monkeypatch.setattr(srv, "_ref_steps", real)

    assert (len(linked), len(refused)) == (1, 1)
    assert srv._records_linked_to(ISSUE_SLUG) == linked


def _race_creates(server, monkeypatch):
    _race(
        monkeypatch,
        server._module,
        lambda title: _task(server, title, tracker_url=ISSUE),
    )
    assert len(server.task_list()) == 1


def test_concurrent_links_to_one_item(server, monkeypatch):
    _race_creates(server, monkeypatch)


@requires_omnigraph_server
def test_concurrent_links_to_one_item_on_a_server(served, monkeypatch):
    # Served writes are group committed, which has its own fencing.
    _race_creates(served[0], monkeypatch)


@pytest.mark.parametrize("kind", ["task", "project"])
def test_concurrent_updates_to_one_item(server, monkeypatch, kind):
    make, update = {
        "task": (_task, server.task_update),
        "project": (_project, server.workflow_project_update),
    }[kind]
    slugs = {name: make(server, name) for name in ("one", "two")}

    def link(name):
        update(slugs[name], tracker_url=ISSUE)
        return slugs[name]

    _race(monkeypatch, server._module, link)


def test_linking_an_existing_node_keeps_its_sync_state(server, engineering, tmp_path):
    store = server._module.client.graph_uri
    _load(
        store,
        tmp_path,
        [
            {
                "type": "ExternalRef",
                "data": {
                    "slug": ISSUE_SLUG,
                    "provider": "github",
                    "item": "mitodl/hq#7",
                    "url": ISSUE,
                    "synced": False,
                    "comment_id": "c-1",
                    "board_state": "released",
                    "created_at": "2026-01-01T00:00:00",
                    "updated_at": "2026-01-01T00:00:00",
                },
            }
        ],
    )

    slug = _task(server)
    server.task_update(slug, tracker_url=ISSUE)

    node = _rows(server._module.client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    assert (node["comment_id"], node["board_state"]) == ("c-1", "released")
    assert node["item"] == "mitodl/hq#7"
    assert (node.get("tracker"), node["synced"]) == ("engineering", True)
    assert node["inbound_cursor"] is not None

    # Naming it again, or naming it as a pull request, links nothing anew.
    server.task_update(slug, tracker_url=ISSUE, change_urls=[PR])
    _task(server, "reviews it", change_urls=[PR])
    again = _rows(server._module.client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    assert again == node


def test_change_urls_replaces_the_list(server):
    slug = _task(server, change_urls=[PR])
    other = "https://github.com/mitodl/agent-kit/pull/13"

    updated = server.task_update(slug, change_urls=[PR, other])
    assert updated["change_urls"] == [PR, other]
    assert server.task_update(slug, title="still linked")["change_urls"] == [PR, other]
    assert server.task_update(slug, change_urls=[])["change_refs"] is None

    with pytest.raises(ValueError, match="is an issue"):
        server.task_update(slug, change_urls=[ISSUE])


def test_a_url_holding_a_secret_is_refused(server, monkeypatch):
    from witan.scan import WriteBlocked, write_guard_from_config

    srv = server._module
    monkeypatch.setattr(
        srv.client,
        "guard",
        write_guard_from_config(cfg_mod.ScanConfig(secret_action="block")),
    )
    secret = "AKIAIOSFODNN7EXAMPLE"  # pragma: allowlist secret gitleaks:allow

    with pytest.raises(WriteBlocked):
        _task(server, tracker_url=f"https://example.org/?key={secret}")
    assert server.task_list() == []


# ── one spelling per item ─────────────────────────────────────────


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/o/r/issues/5",
        "HTTPS://GitHub.com/o/r/issues/5",
        "http://www.github.com/o/r/issues/5/",
        "github.com/o/r/issues/5",
        "https://github.com:443/o/r/issues/5",
        "http://github.com:80/o/r/issues/5",
        "https://github.com./o/r/issues/5",
        "https://someone@github.com/o/r/issues/5",
        "https://github.com/%6F/r/issues/%35",
        "https://github.com/o/r/issues/05",
        "https://github.com/o/r/issues/5?notification_referrer_id=x#issuecomment-1",
    ],
)
def test_spellings_of_one_github_item(url):
    ref = refs.parse_ref(url)

    assert (ref.slug, ref.url) == ("github:o/r#5", "https://github.com/o/r/issues/5")


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/o/r/issues/\u0665",  # ARABIC-INDIC DIGIT FIVE
        "https://github.com/o/\u212a/issues/5",  # KELVIN SIGN, lowercases to k
        "https://github.com:8443/o/r/issues/5",
        "https://github.com/o%2Fr/issues/5",
        "https://github.com/o/r/issues/5/../6",
        "https://github.com/o/r/issues/5/%2e%2E/6",
        "https://github.com/o/../issues/5",
        "https://github.com/o/r/ISSUES/5",
        r"https://example.org\@github.com/o/r/issues/5",
        "https://github.com@example.org/o/r/issues/5",
    ],
)
def test_a_doubtful_spelling_is_not_a_github_item(url):
    assert refs.parse_ref(url).provider == "web"


def test_a_web_url_ignores_only_scheme_and_host_case_and_the_default_port():
    ref = refs.parse_ref("HTTPS://Docs.Example.ORG:443/Design?Rev=2#S")

    assert ref.url == "https://docs.example.org/Design?Rev=2#S"
    assert ref.slug == f"web:{ref.url}"


@pytest.mark.parametrize(
    "value",
    [
        "",
        "see the design doc",
        "github.com/o/r/issues/5",
        "jira:ABC-12",
        "ftp://example.org/x",
        "https://",
        "https://example.org/a https://example.org/b",
        "https://example.org/a\nmore",
        "https://example.org/a\rmore",
        "https://example.org/a\u2028more",
        "https://github.com/o/r/issues/5#x\u200by",
    ],
)
@pytest.mark.parametrize("field", ["tracker_url", "change_urls"])
def test_a_tool_refuses_what_is_not_one_url(server, field, value):
    given = [value] if field == "change_urls" else value

    with pytest.raises(ValueError, match="URL"):
        _task(server, **{field: given})

    assert server.task_list() == []


@pytest.mark.parametrize(
    "value",
    [
        "see the design doc",
        "JIRA-12\nand the follow-up",
        "https://example.org/a\nmore",
        "https://example.org/a\rmore",
        "https://example.org/a\u2028more",
        "https://github.com/o/r/issues/5#x\r\ny",
    ],
)
def test_free_text_is_noted_once(server, value):
    srv = server._module
    task = _task(server, external_uri=value)
    project = _project(server, github_issue=value)

    result = srv.migrate_external_refs()

    assert {n["record"] for n in result["noted"]} == {task, project}
    expected = f"d\n\nRelated tracker item: {value}"
    assert server.task_get(task)["description"] == expected
    assert server.task_get(task)["tracker_ref"] is None
    assert srv.migrate_external_refs()["noted"] == []
    assert server.task_get(task)["description"] == expected
    assert server.workflow_project_get(project)["description"] == expected


# ── all or nothing ────────────────────────────────────────────────


def _fail_the_ref_commit(monkeypatch, srv):
    """Make the engine reject the commit that inserts an ``ExternalRef``, after
    accepting its other steps.

    Every other commit goes through, so a record written by a commit of its own,
    before or after, is left behind for the test to find.
    """
    real = srv.client.change_many
    rejected: list[set[str]] = []

    def broken(steps, **kwargs):
        queries = {query for _, query, _ in steps}
        if queries & {"insert_external_ref", "migrate_external_ref"}:
            rejected.append(queries)
            bad = ("mutations.gq", "link_parent_of", {"from": "tk-no", "to": "tk-such"})
            steps = [*steps, bad]
        real(steps, **kwargs)

    monkeypatch.setattr(srv.client, "change_many", broken)
    return rejected


@pytest.mark.parametrize("how", ["create", "update"])
def test_a_link_that_stops_partway_leaves_neither(server, monkeypatch, tmp_path, how):
    srv = server._module
    existing = _task(server)
    with monkeypatch.context() as broken:
        rejected = _fail_the_ref_commit(broken, srv)
        with pytest.raises(LookupError):
            if how == "create":
                _task(server, "new", tracker_url=ISSUE)
            else:
                server.task_update(existing, tracker_url=ISSUE)

    # The record's own write was in the rejected commit.
    [queries] = rejected
    assert queries & {"insert_task", "update_task"}
    assert _rows(srv.client, "ExternalRef", tmp_path) == {}
    assert [t["slug"] for t in server.task_list()] == [existing]
    assert server.task_get(existing)["tracker_ref"] is None


# ── migration ─────────────────────────────────────────────────────


def test_migration_carries_each_kind_of_url(server, engineering, tmp_path):
    srv = server._module
    pr_task = _task(server, "pr", external_uri=PR)
    issue_task = _task(server, "issue", external_uri=ISSUE)
    doc_task = _task(server, "doc", external_uri=DOC)
    plain = _task(server, "plain")
    project = _project(server, github_issue="https://github.com/mitodl/hq/issues/8")
    updated_at = server.task_get(issue_task)["updated_at"]

    result = srv.migrate_external_refs()

    assert result["records_scanned"] == 4
    assert result["duplicates"] == [] and result["noted"] == []
    assert server.task_get(pr_task)["change_refs"] == [PR_SLUG]
    assert server.task_get(pr_task)["tracker_ref"] is None
    assert server.task_get(issue_task)["tracker_ref"] == ISSUE_SLUG
    assert server.task_get(issue_task)["external_uri"] == ISSUE
    assert server.task_get(issue_task)["updated_at"] == updated_at
    assert server.task_get(doc_task)["tracker_ref"] == f"web:{DOC}"
    assert server.task_get(plain)["tracker_ref"] is None
    assert server.workflow_project_get(project)["tracker_ref"] == "github:mitodl/hq#8"
    nodes = _rows(srv.client, "ExternalRef", tmp_path)
    assert len(nodes) == 4
    # A configured repo is still not synced: backfill is a later, separate step.
    assert {(n["synced"], n.get("tracker")) for n in nodes.values()} == {(False, None)}

    before = _rows(srv.client, "Task", tmp_path)
    again = srv.migrate_external_refs()
    assert again["linked"] == again["changes"] == again["noted"] == []
    assert _rows(srv.client, "Task", tmp_path) == before
    assert _rows(srv.client, "ExternalRef", tmp_path) == nodes


def test_migration_lists_duplicates_until_kept(server, monkeypatch, capsys):
    from witan.cli import migrate as cli_migrate

    srv = server._module
    monkeypatch.setattr(cli_migrate, "_srv", lambda: srv)
    project = _project(server, github_issue=ISSUE)
    task = _task(server, external_uri=f"{ISSUE}#issuecomment-2")
    alone = _task(server, "alone", external_uri=DOC)

    with pytest.raises(SystemExit) as exit_info:
        cli_migrate.external_refs()

    assert exit_info.value.code == 1
    out = capsys.readouterr().out
    assert task in out and project in out
    assert server.task_get(task)["tracker_ref"] is None
    assert server.workflow_project_get(project)["tracker_ref"] is None
    assert server.task_get(task)["description"] == "d"
    assert server.task_get(alone)["tracker_ref"] == f"web:{DOC}"

    cli_migrate.external_refs(keep=[f"{ISSUE}={task}"])

    assert server.task_get(task)["tracker_ref"] == ISSUE_SLUG
    loser = server.workflow_project_get(project)
    assert loser["tracker_ref"] is None
    assert loser["description"] == f"d\n\nRelated tracker item: {ISSUE}"

    # A rerun, with or without the choice, changes nothing.
    cli_migrate.external_refs()
    cli_migrate.external_refs(keep=[f"{ISSUE}={task}"])
    assert server.workflow_project_get(project)["description"] == loser["description"]


def test_migration_does_not_take_an_item_from_its_holder(server):
    srv = server._module
    holder = _task(server, "holder", tracker_url=ISSUE)
    late = _task(server, "late", external_uri=ISSUE)

    [duplicate] = srv.migrate_external_refs()["duplicates"]
    assert (duplicate["records"], duplicate["linked"]) == ([holder, late], [holder])

    with pytest.raises(ValueError, match="already linked"):
        srv.migrate_external_refs(keep={ISSUE: late})

    srv.migrate_external_refs(keep={ISSUE: holder})
    assert server.task_get(late)["description"].endswith(ISSUE)
    assert srv.migrate_external_refs()["duplicates"] == []


def test_a_bad_keep_writes_nothing(server):
    srv = server._module
    task = _task(server, external_uri=ISSUE)

    with pytest.raises(ValueError, match="--keep"):
        srv.migrate_external_refs(keep={ISSUE: "tk-nobody"})

    assert server.task_get(task)["tracker_ref"] is None


def test_migration_notes_what_no_field_can_hold(server):
    srv = server._module
    moved = _task(server, "moved", external_uri=ISSUE, tracker_url=DOC)
    project = _project(server, github_issue=PR)

    result = srv.migrate_external_refs()

    assert {n["record"] for n in result["noted"]} == {moved, project}
    assert server.task_get(moved)["tracker_ref"] == f"web:{DOC}"
    assert server.workflow_project_get(project)["description"].endswith(PR)
    assert srv.migrate_external_refs()["noted"] == []


def test_a_migration_that_stops_is_finished_by_the_next(server, monkeypatch, tmp_path):
    srv = server._module
    task = _task(server, external_uri=ISSUE)
    with monkeypatch.context() as broken:
        rejected = _fail_the_ref_commit(broken, srv)
        with pytest.raises(RuntimeError, match="not found"):
            srv.migrate_external_refs()
    assert rejected == [{"migrate_task_refs", "migrate_external_ref"}]
    assert server.task_get(task)["tracker_ref"] is None
    assert _rows(srv.client, "ExternalRef", tmp_path) == {}

    srv.migrate_external_refs()
    assert server.task_get(task)["tracker_ref"] == ISSUE_SLUG


# ── upgrading a store ─────────────────────────────────────────────


def test_upgrading_a_store_with_data_then_migrating(server, monkeypatch, tmp_path):
    srv = server._module
    store = str(tmp_path / "old.omni")
    subprocess.run(
        ["omnigraph", "init", "--schema", str(OLD_SCHEMA), store],
        check=True,
        capture_output=True,
        text=True,
    )
    stamp = "2026-01-01T00:00:00"
    common = {"author": "pytest", "created_at": stamp, "updated_at": stamp}
    _load(
        store,
        tmp_path,
        [
            {
                "type": "Task",
                "data": {
                    "slug": "tk-old",
                    "title": "old",
                    "description": "kept",
                    "type": "task",
                    "status": "open",
                    "priority": "p2",
                    "external_uri": PR,
                    **common,
                },
            },
            {
                "type": "WorkflowProject",
                "data": {
                    "slug": "wp-old",
                    "title": "old",
                    "description": "kept",
                    "status": "active",
                    "phase": "spec",
                    "github_issue": ISSUE,
                    **common,
                },
            },
            {
                "type": "TaskComment",
                "data": {
                    "slug": "tc-old",
                    "task_slug": "tk-old",
                    "body": "note",
                    "author": "pytest",
                    "created_at": stamp,
                },
            },
        ],
    )
    monkeypatch.setattr(
        srv,
        "client",
        graph_mod.OmnigraphClient(store, cfg_mod.load().queries_dir),
    )

    srv.apply_schema()

    task = server.task_get("tk-old")
    assert (task["description"], task["external_uri"]) == ("kept", PR)
    assert (task["tracker_ref"], task["change_refs"]) == (None, None)
    assert [c["body"] for c in task["comments"]] == ["note"]

    srv.migrate_external_refs()

    assert server.task_get("tk-old")["change_urls"] == [PR]
    assert server.workflow_project_get("wp-old")["tracker_url"] == ISSUE


# ── pure functions ────────────────────────────────────────────────


def test_tracker_for_takes_the_first_that_lists_the_repo():
    trackers = [
        cfg_mod.TrackerConfig(name="a", provider="github", repos=["o/other"]),
        cfg_mod.TrackerConfig(name="b", provider="github", repos=["O/R"]),
        cfg_mod.TrackerConfig(name="c", provider="github", repos=["o/r"]),
    ]
    assert refs.tracker_for(trackers, refs.parse_ref("github.com/o/r/issues/1")) == "b"
    assert refs.tracker_for(trackers, refs.parse_ref(DOC)) is None


def test_tracker_configs_come_from_config_toml(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    path.write_text(
        '[trackers.eng]\nprovider = "github"\nrepos = ["o/r"]\n'
        '[trackers.eng.board]\nowner = "o"\n'
    )
    monkeypatch.setenv("WITAN_CONFIG", str(path))

    [tracker] = cfg_mod.load_tracker_configs()
    assert (tracker.name, tracker.repos) == ("eng", ["o/r"])

    path.write_text('[trackers.eng]\nprovider = "github"\n')
    with pytest.raises(ValueError, match=r"\[trackers.eng\]"):
        cfg_mod.load_tracker_configs()
