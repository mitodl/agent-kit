"""ExternalRef, ``tracker_url``/``change_urls`` and ``migrate external-refs`` (ADR 0014)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import threading
from pathlib import Path

import pytest
from testsupport.omnigraph_server import requires_omnigraph_server

from witan import config as cfg_mod
from witan import graph as graph_mod
from witan import refs, screen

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


def test_adding_a_change_does_not_overwrite_a_node_linked_meanwhile(
    server, monkeypatch, tmp_path
):
    """Why a ``change_urls``-only write is fenced: inserting a node that exists
    replaces its row, so "there is none yet" has to still be true at commit."""
    srv = server._module
    tracker = cfg_mod.TrackerConfig(
        name="engineering", provider="github", repos=["mitodl/agent-kit"]
    )
    monkeypatch.setattr(srv, "tracker_cfg", [tracker])
    tracked = _task(server, "tracked")
    real = srv._ref_steps
    raced = []

    def steps(*args, **kwargs):
        made = real(*args, **kwargs)
        if not raced:
            raced.append(True)
            server.task_update(tracked, tracker_url=PR)
        return made

    monkeypatch.setattr(srv, "_ref_steps", steps)

    _task(server, "delivers", change_urls=[PR])

    node = _rows(srv.client, "ExternalRef", tmp_path)[PR_SLUG]
    assert (node["synced"], node.get("tracker")) == (True, "engineering")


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


# ── web links are shared ──────────────────────────────────────────


def test_records_share_a_web_link(server, engineering, tmp_path):
    first = _task(server, "one", tracker_url=DOC)
    second = _task(server, "two", tracker_url=DOC)
    third = _task(server, "three")
    server.task_update(third, tracker_url=DOC)
    project = _project(server, tracker_url=DOC)

    records = [server.task_get(t) for t in (first, second, third)]
    records.append(server.workflow_project_get(project))
    assert {r["tracker_ref"] for r in records} == {f"web:{DOC}"}
    [node] = _rows(server._module.client, "ExternalRef", tmp_path).values()
    assert node["synced"] is False
    # Nothing syncs a web link, so no link time means anything on it.
    for field in ("tracker", "trigger_at", "close_handled_at", "inbound_cursor"):
        assert node.get(field) is None


def test_migration_links_every_record_to_a_shared_web_link(server, tmp_path):
    srv = server._module
    tasks = [_task(server, name, external_uri=DOC) for name in ("one", "two")]
    project = _project(server, github_issue=DOC)

    result = srv.migrate_external_refs()

    assert result["duplicates"] == result["noted"] == result["chosen"] == []
    assert {e["record"] for e in result["linked"]} == {*tasks, project}
    assert [server.task_get(t)["tracker_ref"] for t in tasks] == [f"web:{DOC}"] * 2
    assert len(_rows(srv.client, "ExternalRef", tmp_path)) == 1
    with pytest.raises(ValueError, match="shared"):
        srv.migrate_external_refs(keep={DOC: project})


# ── which record the migration gives a shared issue ───────────────


def _claimants(server, spec: str) -> dict[str, str]:
    """``{name: slug}`` for records naming ``ISSUE``, one per word of ``spec``.

    ``task`` and ``project`` are live, ``closed`` is a closed task and
    ``ended`` an abandoned project. A digit tells two of a kind apart.
    """
    made = {}
    for name in spec.split():
        kind = name.rstrip("12")
        if kind in ("task", "closed"):
            made[name] = _task(server, name, external_uri=ISSUE)
            if kind == "closed":
                server.task_close(made[name], resolution="done")
        else:
            made[name] = _project(server, name, github_issue=ISSUE)
            if kind == "ended":
                server.workflow_project_update(made[name], status="abandoned")
    return made


def _get(server, slug: str) -> dict:
    get = server.task_get if slug.startswith("tk-") else server.workflow_project_get
    return get(slug)


@pytest.mark.parametrize(
    ("spec", "winner", "reason"),
    [
        ("project task1 task2", "project", "the only project"),
        ("ended task", "ended", "the only project"),
        ("task closed1 closed2", "task", "the only live record"),
        ("project ended", "project", "the only live record"),
        ("closed1 closed2 task1", "task1", "the only live record"),
    ],
)
def test_migration_settles_a_shared_issue(server, spec, winner, reason):
    srv = server._module
    made = _claimants(server, spec)

    result = srv.migrate_external_refs()

    assert result["duplicates"] == []
    [choice] = result["chosen"]
    assert (choice["url"], choice["record"]) == (ISSUE, made[winner])
    assert choice["reason"] == reason
    losers = [slug for name, slug in made.items() if name != winner]
    assert sorted(choice["noted"]) == sorted(losers)
    assert _get(server, made[winner])["tracker_ref"] == ISSUE_SLUG
    for slug in losers:
        loser = _get(server, slug)
        assert loser["tracker_ref"] is None
        assert loser["description"] == f"d\n\nRelated tracker item: {ISSUE}"
    again = srv.migrate_external_refs()
    assert again["linked"] == again["noted"] == again["duplicates"] == []


@pytest.mark.parametrize(
    "spec",
    [
        "project1 project2",
        "project1 project2 task",
        "task1 task2",
        "closed1 closed2",
        "ended1 ended2 closed",
    ],
)
def test_migration_lists_what_no_rule_settles(server, spec):
    srv = server._module
    made = _claimants(server, spec)

    result = srv.migrate_external_refs()

    assert result["chosen"] == result["linked"] == result["noted"] == []
    [duplicate] = result["duplicates"]
    assert sorted(duplicate["records"]) == sorted(made.values())


def test_keep_overrides_the_automatic_choice(server):
    srv = server._module
    made = _claimants(server, "project task1 task2")

    result = srv.migrate_external_refs(keep={ISSUE: made["task2"]})

    [choice] = result["chosen"]
    assert (choice["record"], choice["reason"]) == (made["task2"], "--keep")
    assert server.task_get(made["task2"])["tracker_ref"] == ISSUE_SLUG
    assert server.workflow_project_get(made["project"])["tracker_ref"] is None


def test_a_dry_run_shows_the_choices_and_writes_nothing(
    server, monkeypatch, capsys, tmp_path
):
    from witan.cli import migrate as cli_migrate

    srv = server._module
    monkeypatch.setattr(cli_migrate, "_srv", lambda: srv)
    made = _claimants(server, "project task")
    before = _rows(srv.client, "Task", tmp_path)

    cli_migrate.external_refs(dry_run=True)

    out = capsys.readouterr().out
    assert "Dry run" in out
    assert f"{made['project']} (the only project)" in " ".join(out.split())
    assert made["task"] in out
    assert _rows(srv.client, "Task", tmp_path) == before
    assert _rows(srv.client, "ExternalRef", tmp_path) == {}


# ── unlinking ─────────────────────────────────────────────────────


def _kind(server, kind: str):
    """``(make, update, get, old field)`` for tasks or projects."""
    return {
        "task": (_task, server.task_update, server.task_get, "external_uri"),
        "project": (
            _project,
            server.workflow_project_update,
            server.workflow_project_get,
            "github_issue",
        ),
    }[kind]


@pytest.mark.parametrize("kind", ["task", "project"])
def test_an_empty_tracker_url_clears_the_link(server, engineering, tmp_path, kind):
    make, update, get, old_field = _kind(server, kind)
    client = server._module.client
    record = make(server, **{old_field: ISSUE, "tracker_url": ISSUE})
    _load(
        client.graph_uri,
        tmp_path,
        [
            {
                "type": "ExternalRef",
                "data": {
                    **_rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG],
                    "comment_id": "c-1",
                },
            }
        ],
    )
    linked = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]

    update(record, tracker_url="")

    cleared = get(record)
    assert cleared["tracker_ref"] is None
    assert "tracker_url" not in cleared
    # Or the next `migrate external-refs` would link it again.
    assert cleared[old_field] is None
    server._module.migrate_external_refs()
    assert get(record)["tracker_ref"] is None
    node = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    assert node == {**linked, "synced": False, "updated_at": node["updated_at"]}

    update(make(server, "next"), tracker_url=ISSUE)
    node = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    assert (node["synced"], node["tracker"], node["comment_id"]) == (
        True,
        "engineering",
        "c-1",
    )


@pytest.mark.parametrize("kind", ["task", "project"])
def test_re_pointing_unsyncs_the_old_item(server, engineering, tmp_path, kind):
    make, update, get, old_field = _kind(server, kind)
    other = "https://github.com/mitodl/hq/issues/8"
    record = make(server, **{old_field: DOC, "tracker_url": ISSUE})

    update(record, tracker_url=other)

    nodes = _rows(server._module.client, "ExternalRef", tmp_path)
    assert nodes[ISSUE_SLUG]["synced"] is False
    assert nodes["github:mitodl/hq#8"]["synced"] is True
    # The old field named something else, so it is not this link's to remove.
    update(record, tracker_url="")
    assert get(record)[old_field] == DOC


def test_clearing_a_shared_web_link_leaves_the_others(server, tmp_path):
    first = _task(server, "one", tracker_url=DOC)
    second = _task(server, "two", tracker_url=DOC)
    client = server._module.client
    before = _rows(client, "ExternalRef", tmp_path)

    server.task_update(first, tracker_url="")

    assert server.task_get(first)["tracker_ref"] is None
    assert server.task_get(second)["tracker_url"] == DOC
    assert _rows(client, "ExternalRef", tmp_path) == before


@pytest.mark.parametrize("kind", ["task", "project"])
def test_an_unlink_that_stops_partway_changes_nothing(
    server, engineering, monkeypatch, tmp_path, kind
):
    make, update, get, old_field = _kind(server, kind)
    client = server._module.client
    record = make(server, **{old_field: ISSUE, "tracker_url": ISSUE})
    with monkeypatch.context() as broken:
        rejected = _fail_the_ref_commit(broken, server._module)
        with pytest.raises(LookupError):
            update(record, tracker_url="")

    [queries] = rejected
    assert queries & {"update_task", "set_workflow_project_tracker_ref"}
    assert get(record)["tracker_ref"] == ISSUE_SLUG
    assert get(record)[old_field] == ISSUE
    assert _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]["synced"] is True


# ── lists carry the fields ────────────────────────────────────────


def test_the_list_reads_carry_the_reference_fields(server):
    slug = _task(server, tracker_url=ISSUE, change_urls=[PR])
    plain = _task(server, "plain")
    project = _project(server, tracker_url=DOC)
    asyncio.run(server._module.task_claim(slug))

    for rows in (server.task_list(), server.task_ready()):
        by_slug = {r["slug"]: r for r in rows}
        assert "tracker_url" not in by_slug[plain]
    [linked] = [r for r in server.task_list() if r["slug"] == slug]
    assert (linked["tracker_url"], linked["change_urls"]) == (ISSUE, [PR])
    [listed] = server.workflow_project_list(all_repos=True)
    assert (listed["slug"], listed["tracker_url"]) == (project, DOC)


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
        if queries & {
            "insert_external_ref",
            "migrate_external_ref",
            "unlink_external_ref",
        }:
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
    other = _task(server, "also", external_uri=ISSUE)
    task = _task(server, external_uri=f"{ISSUE}#issuecomment-2")
    alone = _task(server, "alone", external_uri=DOC)

    with pytest.raises(SystemExit) as exit_info:
        cli_migrate.external_refs()

    assert exit_info.value.code == 1
    out = capsys.readouterr().out
    assert task in out and other in out
    assert server.task_get(task)["tracker_ref"] is None
    assert server.task_get(other)["tracker_ref"] is None
    assert server.task_get(task)["description"] == "d"
    assert server.task_get(alone)["tracker_ref"] == f"web:{DOC}"

    cli_migrate.external_refs(keep=[f"{ISSUE}={task}"])

    assert server.task_get(task)["tracker_ref"] == ISSUE_SLUG
    loser = server.task_get(other)
    assert loser["tracker_ref"] is None
    assert loser["description"] == f"d\n\nRelated tracker item: {ISSUE}"

    # A rerun, with or without the choice, changes nothing.
    cli_migrate.external_refs()
    cli_migrate.external_refs(keep=[f"{ISSUE}={task}"])
    assert server.task_get(other)["description"] == loser["description"]


def test_migration_does_not_take_an_item_from_its_holder(server):
    srv = server._module
    holder = _task(server, "holder", tracker_url=ISSUE)
    late = _task(server, "late", external_uri=ISSUE)

    with pytest.raises(ValueError, match="already linked"):
        srv.migrate_external_refs(keep={ISSUE: late})

    result = srv.migrate_external_refs()

    assert result["duplicates"] == []
    [choice] = result["chosen"]
    assert (choice["record"], choice["reason"]) == (holder, "already linked")
    assert choice["noted"] == [late]
    assert server.task_get(late)["tracker_ref"] is None
    assert server.task_get(late)["description"].endswith(ISSUE)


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


@pytest.mark.parametrize("verdict", ["flagged", "clean"])
def test_a_migration_note_leaves_only_a_flag_standing(server, tmp_path, verdict):
    client = server._module.client
    _task(server, "holder", tracker_url=ISSUE)
    record = _task(server, external_uri=ISSUE)
    row = _rows(client, "Task", tmp_path)[record]
    screened = {
        "screen_verdict": verdict,
        "screen_version": "v",
        "screen_digest": screen.text_digest("Task", row),
    }
    _load(client.graph_uri, tmp_path, [{"type": "Task", "data": {**row, **screened}}])

    server._module.migrate_external_refs()

    task = server.task_get(record)
    assert task["description"].endswith(ISSUE)
    # The note is text no classifier has read, so a clean verdict lapses.
    expected = "flagged" if verdict == "flagged" else "unscreened"
    assert task["screening"]["verdict"] == expected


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


# ── merging stores ────────────────────────────────────────────────

LATER = "2030-01-01T00:00:00"


@pytest.fixture(params=["in_process", "tool"])
def merge(server, request, tmp_path):
    """``merge(rows)`` through ``merge_store`` or the ``store_merge`` tool."""

    def run(rows: list[dict], **kwargs) -> dict:
        if request.param == "tool":
            return server.store_merge(rows=rows, **kwargs)
        source = tmp_path / "incoming.jsonl"
        source.write_text("".join(json.dumps(r) + "\n" for r in rows))
        return server._module.merge_store(str(source), **kwargs)

    return run


def _row(server, tmp_path, node_type: str, of: str, /, **changes) -> dict:
    """The store's row for ``of`` as a source store would export it, edited."""
    data = _rows(server._module.client, node_type, tmp_path)[of]
    return {"type": node_type, "data": {**data, "updated_at": LATER, **changes}}


def _decision(result: dict, slug: str) -> dict:
    [found] = [d for d in result["decisions"] if d.get("slug") == slug]
    return found


@pytest.mark.parametrize("kind", ["task", "project"])
def test_a_merge_does_not_give_an_item_a_second_record(
    server, engineering, merge, tmp_path, kind
):
    make, _, get, _ = _kind(server, kind)
    node_type = "Task" if kind == "task" else "WorkflowProject"
    holder = _task(server, "holder", tracker_url=ISSUE)
    other = make(server, "other")
    new = f"{'tk' if kind == 'task' else 'wp'}-from-elsewhere"
    incoming = [
        _row(server, tmp_path, node_type, other, slug=new, tracker_ref=ISSUE_SLUG)
    ]

    assert _decision(merge(incoming, dry_run=True), new)["unlinked"] == ISSUE
    result = merge(incoming)

    assert _decision(result, new)["unlinked"] == ISSUE
    assert server._module._records_linked_to(ISSUE_SLUG) == [holder]
    assert get(new)["description"] == f"d\n\nRelated tracker item: {ISSUE}"
    merge(incoming)
    assert get(new)["description"] == f"d\n\nRelated tracker item: {ISSUE}"


@pytest.mark.parametrize("kind", ["task", "project"])
def test_a_merge_does_not_move_a_link(server, merge, tmp_path, kind):
    make, _, get, _ = _kind(server, kind)
    node_type = "Task" if kind == "task" else "WorkflowProject"
    record = make(server, tracker_url=ISSUE)
    other = "https://github.com/mitodl/hq/issues/8"
    incoming = _row(
        server, tmp_path, node_type, record, tracker_ref="github:mitodl/hq#8"
    )

    result = merge([incoming])

    assert get(record)["tracker_ref"] == ISSUE_SLUG
    assert _decision(result, record)["unlinked"] == other
    assert get(record)["description"] == f"d\n\nRelated tracker item: {other}"


def test_a_merge_of_two_incoming_records_links_one(server, merge, tmp_path):
    template = _task(server, "template")
    incoming = [
        _row(server, tmp_path, "Task", template, slug=slug, tracker_ref=ISSUE_SLUG)
        for slug in ("tk-first", "tk-second")
    ]

    result = merge(incoming)

    assert server._module._records_linked_to(ISSUE_SLUG) == ["tk-first"]
    # Neither store held a node for it, so the URL comes from the slug.
    assert _decision(result, "tk-second")["unlinked"] == ISSUE.lower()


def test_a_merge_shares_a_web_link(server, merge, tmp_path):
    holder = _task(server, "holder", tracker_url=DOC)
    incoming = _row(server, tmp_path, "Task", holder, slug="tk-too")

    result = merge([incoming])

    assert server.task_get("tk-too")["tracker_url"] == DOC
    assert "unlinked" not in _decision(result, "tk-too")


def test_a_merge_keeps_links_the_source_never_had(server, merge, tmp_path):
    record = _task(server, tracker_url=ISSUE, change_urls=[PR])
    incoming = _row(server, tmp_path, "Task", record, title="renamed elsewhere")
    del incoming["data"]["tracker_ref"], incoming["data"]["change_refs"]

    merge([incoming])

    task = server.task_get(record)
    assert (task["title"], task["tracker_ref"], task["change_refs"]) == (
        "renamed elsewhere",
        ISSUE_SLUG,
        [PR_SLUG],
    )


def test_a_merge_keeps_the_targets_sync_state(server, engineering, merge, tmp_path):
    client = server._module.client
    _task(server, tracker_url=ISSUE)
    synced = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    _load(
        client.graph_uri,
        tmp_path,
        [
            {
                "type": "ExternalRef",
                "data": {**synced, "comment_id": "c-1", "board_state": "released"},
            }
        ],
    )
    before = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    # A store's own copy of the node: newer, and knowing nothing of the sync.
    bare = {
        key: synced[key] for key in ("slug", "provider", "item", "url", "created_at")
    }

    result = merge(
        [
            {
                "type": "ExternalRef",
                "data": {**bare, "synced": False, "updated_at": LATER},
            }
        ]
    )

    assert _decision(result, ISSUE_SLUG)["decision"] == "kept-target"
    assert _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG] == before


@pytest.mark.parametrize("held", [True, False], ids=["existing", "added"])
def test_a_merge_note_leaves_a_flagged_task_flagged(server, merge, tmp_path, held):
    client = server._module.client
    _task(server, "holder", tracker_url=ISSUE)
    record = _task(server, "flagged")
    row = _rows(client, "Task", tmp_path)[record]
    flagged = {
        "screen_verdict": "flagged",
        "screen_reason": "r",
        "screen_version": "v",
        "screen_digest": screen.text_digest("Task", row),
    }
    _load(client.graph_uri, tmp_path, [{"type": "Task", "data": {**row, **flagged}}])
    slug = record if held else "tk-flagged-elsewhere"
    incoming = _row(server, tmp_path, "Task", record, slug=slug, tracker_ref=ISSUE_SLUG)

    merge([incoming])

    task = server.task_get(slug)
    assert task["description"].endswith(ISSUE)
    assert task["screening"]["verdict"] == "flagged"


def test_the_merge_command_reports_links_it_did_not_make(capsys):
    from witan.cli import migrate as cli_migrate

    row = {"type": "Task", "unlinked": ISSUE}

    cli_migrate._report_unlinked(
        {
            "decisions": [
                {**row, "slug": "tk-a", "decision": "added"},
                {**row, "slug": "tk-lost", "decision": "kept-target"},
            ]
        }
    )

    out = capsys.readouterr().out
    assert "1 incoming link(s) not made" in out
    assert "tk-a" in out and "tk-lost" not in out


def test_a_link_made_during_a_merge_keeps_the_targets_task(server):
    kept_by = server._module._task_kept_by
    row = {"updated_at": "2026-01-01T00:00:00"}
    linked = {**row, "tracker_ref": ISSUE_SLUG}

    assert kept_by("Task", {"updated_at": LATER}, row, linked) == "link_changed"


# ── links made while a merge runs ─────────────────────────────────


def _before_writing(monkeypatch, srv, act):
    """Run ``act`` once, after the merge has exported the target and before it
    writes anything, by load or by fenced mutation."""
    done = []

    def first(real):
        def wrapped(*args, **kwargs):
            if not done:
                done.append(True)
                act()
            return real(*args, **kwargs)

        return wrapped

    monkeypatch.setattr(
        srv.OmnigraphClient, "load_batch", first(srv.OmnigraphClient.load_batch)
    )
    monkeypatch.setattr(srv, "_write_task_batch", first(srv._write_task_batch))


@pytest.mark.parametrize("kind", ["task", "project"])
def test_a_link_made_during_a_merge_is_reported_when_it_doubles(
    server, merge, monkeypatch, tmp_path, kind
):
    make, _, _, _ = _kind(server, kind)
    node_type = "Task" if kind == "task" else "WorkflowProject"
    local = make(server, "local")
    new = f"{'tk' if kind == 'task' else 'wp'}-from-elsewhere"
    incoming = [
        _row(server, tmp_path, node_type, local, slug=new, tracker_ref=ISSUE_SLUG)
    ]
    holder = _task(server, "holder")
    _before_writing(
        monkeypatch,
        server._module,
        lambda: server.task_update(holder, tracker_url=ISSUE),
    )

    result = merge(incoming)

    [doubled] = result["doubled"]
    assert (doubled["url"], sorted(doubled["records"])) == (
        ISSUE,
        sorted([holder, new]),
    )
    # Rerunning finds nothing to write and still says so.
    assert merge(incoming)["doubled"] == [doubled]


def test_a_project_linked_during_a_merge_keeps_the_targets_row(
    server, merge, monkeypatch, tmp_path
):
    project = _project(server)
    incoming = _row(server, tmp_path, "WorkflowProject", project, title="elsewhere")
    _before_writing(
        monkeypatch,
        server._module,
        lambda: server.workflow_project_update(project, tracker_url=ISSUE),
    )

    result = merge([incoming])

    kept = server.workflow_project_get(project)
    assert (kept["tracker_ref"], kept["title"]) == (ISSUE_SLUG, "objective")
    assert _decision(result, project)["fenced"] == "link_changed"


def test_projects_alone_never_get_a_batch_refused(server, monkeypatch, tmp_path):
    """A client from before they counted splits its batches by Task rows."""
    srv = server._module
    monkeypatch.setattr(srv.merge_bounds, "TASKS_PER_COMMIT", 1)
    task = _task(server)
    project = _project(server)
    rows = [
        _row(server, tmp_path, "Task", task, title="t2"),
        _row(server, tmp_path, "WorkflowProject", project, title="p2"),
    ]

    server.store_merge(rows)

    assert server.task_get(task)["title"] == "t2"
    assert server.workflow_project_get(project)["title"] == "p2"


def test_a_merge_writes_every_field_of_a_project_it_holds(server, merge, tmp_path):
    project = _project(server)
    changed = {
        "title": "t2",
        "description": "d2",
        "repos": ["https://github.com/o/r"],
        "status": "completed",
        "phase": "delivery",
        "tags": ["a"],
        "github_issue": DOC,
        "github_pr": PR,
        "blocked_by": ["wp-other"],
        "preauthorized": ["p"],
        "reserved_decisions": ["r"],
        "preauthorized_set_by": "u",
        "reserved_decisions_set_by": "v",
        "fanout_enabled": True,
        "fanout_concurrency": 3,
        "fanout_harnesses": ["pi"],
        "fanout_labels": ["gpu"],
        "fanout_set_by": "w",
        "completed_at": "2029-01-01T00:00:00",
        "author": "other",
    }

    merge([_row(server, tmp_path, "WorkflowProject", project, **changed)])

    row = _rows(server._module.client, "WorkflowProject", tmp_path)[project]
    for field, value in changed.items():
        if field == "completed_at":
            assert row[field] is not None
        else:
            assert row[field] == value, field


def test_the_merge_command_fails_on_a_doubled_issue(monkeypatch, tmp_path, capsys):
    from witan.cli import migrate as cli_migrate

    result = {
        "target": "t",
        "decisions": [],
        "added": 0,
        "updated": 0,
        "kept_target": 0,
        "rows_loaded": 0,
        "doubled": [{"url": ISSUE, "records": ["tk-a", "tk-b"]}],
    }

    class _Stub:
        def merge_store(self, *args, **kwargs):
            return result

    monkeypatch.setattr(cli_migrate, "_merge_source", lambda s, f: "src")
    monkeypatch.setattr(
        cli_migrate, "_merge_destination", lambda t, target: (_Stub(), "t")
    )
    monkeypatch.setattr(cli_migrate, "_merge_source_author", lambda f: None)
    monkeypatch.setattr(cli_migrate, "_merge_source_s3", lambda f: None)
    monkeypatch.setattr(cli_migrate, "_merge_destination_s3", lambda t: None)

    with pytest.raises(SystemExit) as exit_info:
        cli_migrate._merge("src", None, dry_run=False)

    assert exit_info.value.code == 1
    out = capsys.readouterr().out
    assert "tk-a" in out and "tk-b" in out


@pytest.mark.parametrize("dry_run", [True, False])
def test_migration_lists_an_issue_two_records_already_hold(server, tmp_path, dry_run):
    srv = server._module
    one = _task(server, "one", tracker_url=ISSUE)
    two = _task(server, "two")
    _double(server, tmp_path, two)
    _task(server, "shares", tracker_url=DOC)
    _task(server, "also shares", tracker_url=DOC)
    late = _task(server, "late", external_uri=ISSUE)

    result = srv.migrate_external_refs(dry_run=dry_run)

    [doubled] = result["doubled"]
    assert (doubled["url"], sorted(doubled["records"])) == (ISSUE, sorted([one, two]))
    # The record still waiting on the item is listed as before.
    [waiting] = result["duplicates"]
    assert sorted(waiting["records"]) == sorted([one, two, late])
    assert server.task_get(late)["tracker_ref"] is None


# ── repairing and re-linking ──────────────────────────────────────


def _double(server, tmp_path, task: str, ref: str = ISSUE_SLUG) -> None:
    """Point a second record at ``ref``, as an unfenced load can."""
    client = server._module.client
    row = _rows(client, "Task", tmp_path)[task]
    _load(
        client.graph_uri,
        tmp_path,
        [{"type": "Task", "data": {**row, "tracker_ref": ref}}],
    )


@pytest.mark.parametrize("how", ["clear", "re-point"])
def test_unlinking_one_of_a_doubled_pair_leaves_the_sync_running(
    server, engineering, tmp_path, how
):
    _task(server, "keeps", tracker_url=ISSUE)
    extra = _task(server, "extra")
    _double(server, tmp_path, extra)
    client = server._module.client
    before = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]

    server.task_update(extra, tracker_url="" if how == "clear" else DOC)

    assert _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG] == before


@pytest.mark.parametrize("extra", [{}, {"title": "renamed"}], ids=["alone", "titled"])
@pytest.mark.parametrize("kind", ["task", "project"])
def test_a_replaced_link_does_not_come_back(server, kind, extra):
    make, update, get, old_field = _kind(server, kind)
    srv = server._module
    record = make(server, **{old_field: ISSUE})
    srv.migrate_external_refs()
    other = "https://github.com/mitodl/hq/issues/9"

    update(record, tracker_url=other, **extra)
    # A reader of the old field sees the item the record is linked to now.
    assert get(record)[old_field] == other
    update(record, tracker_url="")
    srv.migrate_external_refs()

    assert get(record)["tracker_ref"] is None
    assert get(record)[old_field] is None


@pytest.mark.parametrize("kind", ["task", "project"])
def test_re_pointing_leaves_an_old_value_the_caller_sets(server, kind):
    make, update, get, old_field = _kind(server, kind)
    record = make(server, **{old_field: ISSUE, "tracker_url": ISSUE})

    update(record, tracker_url=DOC, **{old_field: PR})

    assert get(record)[old_field] == PR


@pytest.mark.parametrize("kind", ["task", "project"])
def test_a_merge_links_an_unlinked_node_as_a_link_would(
    server, engineering, merge, tmp_path, kind
):
    make, update, _, _ = _kind(server, kind)
    node_type = "Task" if kind == "task" else "WorkflowProject"
    client = server._module.client
    record = make(server, tracker_url=ISSUE)
    update(record, tracker_url="")
    node = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    _load(
        client.graph_uri,
        tmp_path,
        [
            {
                "type": "ExternalRef",
                "data": {
                    **node,
                    "comment_id": "c-1",
                    "inbound_cursor": "2026-01-01T00:00:00",
                },
            }
        ],
    )
    before = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    incoming = _row(server, tmp_path, node_type, record, tracker_ref=ISSUE_SLUG)

    merge([incoming], dry_run=True)
    assert _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG] == before
    merge([incoming])

    after = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    assert (after["synced"], after["tracker"]) == (True, "engineering")
    assert after["comment_id"] == "c-1"
    assert after["inbound_cursor"] != before["inbound_cursor"]
    assert after["trigger_at"] == after["close_handled_at"] == after["inbound_cursor"]


def test_a_merge_does_not_turn_sync_on_for_a_node_it_brings(
    server, engineering, merge, tmp_path
):
    """A source store's migrated links are not backfilled by merging them."""
    client = server._module.client
    record = _task(server, "local", tracker_url=DOC)
    stamp = "2026-01-01T00:00:00"
    node = {
        "slug": ISSUE_SLUG,
        "provider": "github",
        "item": "mitodl/hq#7",
        "url": ISSUE,
        "synced": False,
        "created_at": stamp,
        "updated_at": stamp,
    }
    incoming = _row(
        server,
        tmp_path,
        "Task",
        record,
        slug="tk-brought",
        tracker_ref=ISSUE_SLUG,
    )

    merge([incoming, {"type": "ExternalRef", "data": node}])

    brought = _rows(client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    assert (brought["synced"], brought.get("tracker")) == (False, None)


def test_a_refused_scheme_less_url_says_what_to_add(server):
    with pytest.raises(ValueError, match="https://"):
        _task(server, tracker_url="github.com/o/r/issues/5")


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


# ── what scanning leaves of a URL ─────────────────────────────────

SECRET = "AKIAIOSFODNN7EXAMPLE"  # pragma: allowlist secret gitleaks:allow
WARN_REPO = "https://github.com/mitodl/lax"


def _guard(server, monkeypatch, **config):
    from witan.scan import write_guard_from_config

    guard = write_guard_from_config(cfg_mod.ScanConfig(**config))
    monkeypatch.setattr(server._module.client, "guard", guard)
    return guard


def _stored(server, tmp_path) -> str:
    out = tmp_path / "all.jsonl"
    server._module.client.export_to(out, label="test export")
    return out.read_text()


def test_a_url_a_scanner_failed_on_is_not_linked(server, monkeypatch):
    from witan.scan.models import ScannerError

    guard = _guard(server, monkeypatch, on_scanner_error="warn")

    def fail(*args):
        raise ScannerError("broken", ValueError("no"))

    monkeypatch.setattr(guard._registry, "scan", fail)

    with pytest.raises(ValueError, match="could not be linked"):
        _task(server, tracker_url=ISSUE)
    assert server.task_list() == []


@pytest.mark.parametrize(
    "url",
    [
        f"https://example.org/?key={SECRET}",
        f"https://github.com/o/{SECRET}/issues/5",
        f"https://github.com/o/%41{SECRET[1:]}/issues/5",
    ],
    ids=["web query", "repo name", "encoded repo name"],
)
def test_a_url_redaction_would_change_is_not_linked(server, monkeypatch, tmp_path, url):
    _guard(server, monkeypatch, secret_action="redact")

    with pytest.raises(ValueError, match="could not be linked") as refused:
        _task(server, tracker_url=url)

    assert SECRET not in str(refused.value)
    assert server.task_list() == []
    assert SECRET not in _stored(server, tmp_path)


def test_an_item_redaction_would_change_is_not_linked(server, monkeypatch, tmp_path):
    """The node's ``item`` is scanned apart from its ``url``, and the slug isn't."""
    guard = _guard(server, monkeypatch, secret_action="redact")
    item = refs.parse_ref(ISSUE).item
    real = guard._registry.scan

    def flags_the_bare_item(text, *args, **kwargs):
        # A secret the scanner finds only in the item on its own.
        return real(SECRET if text == item else text, *args, **kwargs)

    monkeypatch.setattr(guard._registry, "scan", flags_the_bare_item)

    with pytest.raises(ValueError, match="could not be linked"):
        _task(server, tracker_url=ISSUE)

    assert server.task_list() == []
    assert item not in _stored(server, tmp_path)


def test_a_malformed_url_is_echoed_as_scanned(server, monkeypatch):
    _guard(server, monkeypatch, secret_action="redact")

    with pytest.raises(ValueError, match="not a single http") as refused:
        _task(server, tracker_url=f"github.com/o/r/issues/1?k={SECRET}")

    assert "github.com/o/r/issues/1" in str(refused.value)
    assert SECRET not in str(refused.value)


def test_redaction_that_leaves_the_item_named_is_linked(server, monkeypatch, tmp_path):
    _guard(server, monkeypatch, secret_action="redact")

    task = _task(server, tracker_url=f"{ISSUE}?key={SECRET}")

    assert server.task_get(task)["tracker_ref"] == ISSUE_SLUG
    assert SECRET not in _stored(server, tmp_path)


@pytest.mark.parametrize("param", ["tracker_url", "change_urls"])
def test_a_repo_overlay_cannot_leave_a_key_the_node_redacts(
    server, monkeypatch, tmp_path, param
):
    """The node is shared, so no one repo's policy decides what it holds."""
    _guard(
        server,
        monkeypatch,
        secret_action="redact",
        overlay={WARN_REPO: {"secret_action": "warn"}},
    )
    url = f"https://example.org/?key={SECRET}"

    with pytest.raises(ValueError, match="could not be linked"):
        _task(
            server,
            repo=WARN_REPO,
            **{param: url if param == "tracker_url" else [url]},
        )

    assert SECRET not in _stored(server, tmp_path)


# ── reference nodes made while a merge runs ───────────────────────


def _source_node(slug: str, url: str) -> dict:
    stamp = "2026-01-01T00:00:00"
    provider, _, item = slug.partition(":")
    return {
        "type": "ExternalRef",
        "data": {
            "slug": slug,
            "provider": provider,
            "item": item,
            "url": url,
            "synced": False,
            "created_at": stamp,
            "updated_at": stamp,
        },
    }


def test_a_node_made_during_a_merge_keeps_its_sync_state(
    server, engineering, merge, monkeypatch, tmp_path
):
    local = _task(server, "local")
    incoming = [
        _source_node(ISSUE_SLUG, ISSUE),
        _row(
            server, tmp_path, "Task", local, slug="tk-brought", tracker_ref=ISSUE_SLUG
        ),
    ]
    holder = _task(server, "holder")
    _before_writing(
        monkeypatch,
        server._module,
        lambda: server.task_update(holder, tracker_url=ISSUE),
    )

    result = merge(incoming)

    node = _rows(server._module.client, "ExternalRef", tmp_path)[ISSUE_SLUG]
    assert (node["synced"], node["tracker"]) == (True, "engineering")
    assert _decision(result, ISSUE_SLUG)["fenced"] == "created_meanwhile"
    [doubled] = result["doubled"]
    assert sorted(doubled["records"]) == sorted([holder, "tk-brought"])


def test_a_merge_stopped_after_its_nodes_finishes_on_a_rerun(
    server, merge, monkeypatch, tmp_path
):
    srv = server._module
    local = _task(server, "local")
    incoming = [
        _source_node(ISSUE_SLUG, ISSUE),
        _source_node(PR_SLUG, PR),
        _row(
            server,
            tmp_path,
            "Task",
            local,
            slug="tk-brought",
            tracker_ref=ISSUE_SLUG,
            change_refs=[PR_SLUG],
        ),
    ]
    real = srv.OmnigraphClient.load_batch

    def stops_at_records(self, records, mode="merge"):
        if any(r.get("type") == "Task" for r in records):
            raise RuntimeError("cut off")
        return real(self, records, mode)

    with monkeypatch.context() as patch:
        patch.setattr(srv.OmnigraphClient, "load_batch", stops_at_records)
        with pytest.raises(RuntimeError, match="cut off"):
            merge(incoming)
    # The nodes go first, so no record is ever left naming a missing one.
    assert set(_rows(srv.client, "ExternalRef", tmp_path)) == {ISSUE_SLUG, PR_SLUG}

    merge(incoming)

    brought = server.task_get("tk-brought")
    assert (brought["tracker_url"], brought["change_urls"]) == (ISSUE, [PR])


@pytest.mark.parametrize("error", ["StoreUnavailable", "WriteIndeterminate"])
def test_a_node_load_with_an_unknown_outcome_is_not_read_as_a_refusal(
    server, merge, monkeypatch, error
):
    """The rows may be this load's own, so none is reported as someone else's."""
    from witan_core import omnigraph

    srv = server._module
    real = srv.OmnigraphClient.load_batch

    def lands_then_fails(self, records, mode="merge"):
        real(self, records, mode)
        raise getattr(omnigraph, error)("no answer")

    monkeypatch.setattr(srv.OmnigraphClient, "load_batch", lands_then_fails)
    with pytest.raises(RuntimeError, match="no answer|temporarily unavailable"):
        merge([_source_node(ISSUE_SLUG, ISSUE)])


@requires_omnigraph_server
def test_a_served_merge_keeps_a_node_made_meanwhile(served, monkeypatch):
    server = served[0]
    srv = server._module
    client = srv.client
    real = srv.OmnigraphClient.load_batch
    holder = _task(server, "holder")
    linked = []

    def link_first(self, records, mode="merge"):
        if not linked:
            linked.append(True)
            server.task_update(holder, tracker_url=ISSUE)
        return real(self, records, mode)

    monkeypatch.setattr(srv.OmnigraphClient, "load_batch", link_first)

    result = server.store_merge(
        rows=[_source_node(ISSUE_SLUG, ISSUE), _source_node(PR_SLUG, PR)]
    )

    assert _decision(result, ISSUE_SLUG)["decision"] == "kept-target"
    assert _decision(result, PR_SLUG)["decision"] == "added"
    nodes = client.read("read.gq", "external_refs", {"slugs": [ISSUE_SLUG, PR_SLUG]})
    assert sorted(n["slug"] for n in nodes) == sorted([ISSUE_SLUG, PR_SLUG])


# ── a new value in an old field ───────────────────────────────────

OTHER = "https://github.com/mitodl/hq/issues/9"


def test_a_blank_pull_request_names_nothing():
    record = {"tracker_url": ISSUE, "github_issue": OTHER, "github_pr": "  "}
    assert refs.item_urls(record, "github_issue") == [ISSUE, OTHER]


def test_the_run_prompts_show_a_differing_old_value():
    from witan.cli import run_helpers

    task = {"slug": "tk-a", "tracker_url": ISSUE, "external_uri": OTHER}
    assert f"Reference: {ISSUE} {OTHER}" in run_helpers._run_prompt(task, claimed=False)
    same = {**task, "external_uri": "https://github.com/mitodl/HQ/issues/7"}
    assert f"Reference: {ISSUE}\n" in run_helpers._run_prompt(same, claimed=False)
    recorded = {**task, "external_uri": PR, "change_urls": [PR]}
    assert f"Reference: {ISSUE}\n" in run_helpers._run_prompt(recorded, claimed=False)

    project = {"slug": "wp-a", "tracker_url": ISSUE, "github_issue": OTHER}
    prompt = run_helpers._project_run_prompt(project, [])
    assert f"Issue:    {ISSUE} {OTHER}" in prompt


def test_the_context_block_shows_a_differing_old_value():
    from witan import context as ctx_module

    text = ctx_module._render_context_block(
        cache_key="old-value",
        repo="https://github.com/test/r",
        branch=None,
        projects=[
            {
                "slug": "wp-a",
                "title": "p",
                "phase": "discovery",
                "tracker_url": ISSUE,
                "github_issue": OTHER,
            }
        ],
        sessions_by_project={},
        ready=[
            {
                "slug": "tk-a",
                "title": "t",
                "priority": "p1",
                "tracker_url": ISSUE,
                "external_uri": DOC,
            }
        ],
        open_branch_tasks=[],
        commented=[],
        stale_repo_case=False,
        debug=False,
        held=[],
        live={},
    )

    assert f"Issue: {ISSUE} {OTHER}" in text
    assert f"· {ISSUE} {DOC}" in text


def test_live_state_covers_a_differing_old_issue():
    from witan import live_pr

    other = "https://github.com/mitodl/hq/issues/9"
    record = {"tracker_url": ISSUE, "external_uri": other}

    urls = live_pr.linked_urls(record, "external_uri")

    assert urls == [other, live_pr.parse(ISSUE)[1]]
