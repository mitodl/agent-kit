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
    url = "github.com/mitodl/HQ/issues/7"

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


def _race_two_links(server, monkeypatch):
    srv = server._module
    real = srv._records_linked_to
    # Both writers check before either writes, so only the fence can stop the
    # second.
    both_checked = threading.Barrier(2, timeout=60)
    seen = threading.local()

    def check(ref_slug):
        found = real(ref_slug)
        if not getattr(seen, "waited", False):
            seen.waited = True
            both_checked.wait()
        return found

    monkeypatch.setattr(srv, "_records_linked_to", check)
    linked, refused = [], []

    def create(title):
        try:
            linked.append(_task(server, title, tracker_url=ISSUE))
        except srv.AlreadyLinked as exc:
            refused.append(exc)

    threads = [threading.Thread(target=create, args=(t,)) for t in ("one", "two")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert (len(linked), len(refused)) == (1, 1)
    assert real(ISSUE_SLUG) == linked
    assert [t["slug"] for t in server.task_list()] == linked


def test_concurrent_links_to_one_item(server, monkeypatch):
    _race_two_links(server, monkeypatch)


@requires_omnigraph_server
def test_concurrent_links_to_one_item_on_a_server(served, monkeypatch):
    # Served writes are group committed, which has its own fencing.
    _race_two_links(served[0], monkeypatch)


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


# ── all or nothing ────────────────────────────────────────────────


def _fail_the_commit(monkeypatch, srv):
    """Make the engine reject each commit after accepting its earlier steps."""
    real = srv.client.change_many

    def broken(steps, **kwargs):
        bad = ("mutations.gq", "link_parent_of", {"from": "tk-no", "to": "tk-such"})
        real([*steps, bad], **kwargs)

    monkeypatch.setattr(srv.client, "change_many", broken)


@pytest.mark.parametrize("how", ["create", "update"])
def test_a_link_that_stops_partway_leaves_neither(server, monkeypatch, tmp_path, how):
    srv = server._module
    existing = _task(server)
    with monkeypatch.context() as broken:
        _fail_the_commit(broken, srv)
        with pytest.raises(LookupError):
            if how == "create":
                _task(server, "new", tracker_url=ISSUE)
            else:
                server.task_update(existing, tracker_url=ISSUE)

    assert _rows(srv.client, "ExternalRef", tmp_path) == {}
    assert [t["slug"] for t in server.task_list()] == [existing]
    assert server.task_get(existing)["tracker_ref"] is None


# ── upgrading a store ─────────────────────────────────────────────


def test_upgrading_a_store_with_data(server, monkeypatch, tmp_path):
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
