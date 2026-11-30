"""End-to-end tests for the dependency-aware task tracker."""

import pytest

from .conftest import requires_omnigraph

# The conflict-injection tests below fake `client.change`, which only a claim
# with no CodeBranch steps reaches as a single statement.
pytestmark = pytest.mark.usefixtures("outside_a_checkout")


@requires_omnigraph
def test_create_defaults(server):
    res = server.task_create(title="do a thing", description="x")
    assert res["slug"].startswith("tk-")
    assert res["status"] == "open"
    assert res["similar"] == []
    node = server.task_get(res["slug"])
    assert node["type"] == "task"
    assert node["priority"] == "p2"
    assert "ui_url" not in res
    assert "ui_url" not in node


@requires_omnigraph
def test_tasks_and_projects_carry_their_ui_link(server, monkeypatch):
    from witan import ui_routes

    monkeypatch.setattr(ui_routes, "_public_ui", lambda: "https://w.example/ui/")

    task = server.task_create(title="do a thing", description="x")
    project = server.workflow_project_create(title="a project", description="d")

    task_link = ui_routes.task_url(task["slug"])
    project_link = ui_routes.project_url(project["slug"])
    assert task_link and project_link
    assert task["ui_url"] == server.task_get(task["slug"])["ui_url"] == task_link
    assert (
        project["ui_url"]
        == server.workflow_project_get(project["slug"])["ui_url"]
        == project_link
    )


# ── Task search (tk-phase-0-bm25-task-search-project-search) ────────────────


@requires_omnigraph
def test_task_search_bm25_ranked(server):
    server.task_create(title="uv usage", description="always use uv for python venvs")
    server.task_create(title="no raw sql", description="avoid raw sql in django views")

    hits = server.task_search("uv virtual environments")
    assert hits and hits[0]["title"] == "uv usage"


_NO_ASSIGNEE = {"assignee": None, "sessions_from": None, "sessions_to": None}


@requires_omnigraph
def test_nullable_filters_match_every_combination(server):
    """Each optional-filter task read returns exactly the rows its filters select.

    Same check as the memory one in test_memory.py: one query per read with
    `$repo is null or …` / `$status is null or …` guards replaced a query per
    combination, and the expected rows come from the unfiltered read.
    """
    from witan import server as srv

    for repo in ("https://github.com/test/one", "https://github.com/test/two", None):
        scope = {"repo": repo} if repo else {"all_repos": True}
        for n in range(2):
            t = server.task_create(
                title=f"zorblat title {n}", description="zorblat body", **scope
            )
            if n:
                server.task_close(t["slug"], resolution="done")
    every = srv.client.read("read.gq", "list_tasks_uncapped", {"status": None})
    stored = {r["repo"] for r in every}
    assert None in stored
    assert len(stored) == 3

    for status in (None, "open", "closed"):
        for repo in stored:
            expected = {
                r["slug"]
                for r in every
                if (repo is None or r["repo"] == repo)
                and (status is None or r["status"] == status)
            }
            params = {"query": "zorblat", "repo": repo, "status": status}
            for name in ("search_tasks", "search_tasks_title"):
                rows = srv.client.read("read.gq", name, params)
                assert {r["slug"] for r in rows} == expected, (name, params)
            for name in (
                "search_tasks_all_uncapped",
                "search_tasks_all_uncapped_title",
            ):
                rows = srv.client.read("read.gq", name, params | _NO_ASSIGNEE)
                assert {r["slug"] for r in rows} == expected, (name, params)
            if repo is not None:
                rows = srv.client.read(
                    "read.gq", "list_tasks_by_repo", {"repo": repo, "status": status}
                )
                assert {r["slug"] for r in rows} == expected, (repo, status)
        by_status = {
            r["slug"] for r in every if status is None or r["status"] == status
        }
        for name in ("list_tasks", "list_tasks_uncapped"):
            rows = srv.client.read("read.gq", name, {"status": status})
            assert {r["slug"] for r in rows} == by_status, (name, status)
        unscoped = {
            r["slug"]
            for r in every
            if r["repo"] is None and (status is None or r["status"] == status)
        }
        assert unscoped
        params = {"query": "zorblat", "status": status}
        for name in ("search_tasks_unscoped", "search_tasks_unscoped_title"):
            rows = srv.client.read("read.gq", name, params)
            assert {r["slug"] for r in rows} == unscoped, (name, status)
        for name in (
            "search_tasks_unscoped_uncapped",
            "search_tasks_unscoped_uncapped_title",
        ):
            rows = srv.client.read("read.gq", name, params | _NO_ASSIGNEE)
            assert {r["slug"] for r in rows} == unscoped, (name, status)


@requires_omnigraph
def test_task_search_finds_title_only_terms(server):
    t = server.task_create(
        title="zebrafish quokka narwhal",
        description="totally unrelated prose about compaction and fragments",
    )

    hits = server.task_search("zebrafish quokka narwhal")
    assert [h["slug"] for h in hits] == [t["slug"]]


@requires_omnigraph
def test_task_search_dedups_both_field_matches(server):
    t = server.task_create(
        title="quokka narwhal", description="more about the quokka narwhal"
    )

    hits = server.task_search("quokka narwhal")
    assert [h["slug"] for h in hits].count(t["slug"]) == 1


@requires_omnigraph
def test_task_search_includes_closed_tasks_by_default(server):
    """Unlike the project search default, a closed task is still a useful
    dedup signal (the work may already be done) — no status filter by default."""
    t = server.task_create(title="quokka narwhal fix", description="quokka narwhal")
    server.task_close(t["slug"], resolution="done")

    hits = server.task_search("quokka narwhal")
    assert t["slug"] in [h["slug"] for h in hits]

    open_only = server.task_search("quokka narwhal", status="open")
    assert t["slug"] not in [h["slug"] for h in open_only]


@requires_omnigraph
def test_task_search_scopes_by_repo(server):
    server.task_create(
        title="quokka narwhal in repo a",
        description="quokka narwhal",
        repo="https://github.com/test/a",
    )
    other = server.task_create(
        title="quokka narwhal in repo b",
        description="quokka narwhal",
        repo="https://github.com/test/b",
    )

    hits = server.task_search("quokka narwhal", repo="https://github.com/test/b")
    assert [h["slug"] for h in hits] == [other["slug"]]


@requires_omnigraph
def test_task_search_includes_unscoped_tasks_alongside_repo_scope(server):
    """A repo-scoped search must not drop unscoped (repo=None) matches — same
    convention task_list already follows (server.py:5518)."""
    scoped = server.task_create(
        title="quokka narwhal in repo a",
        description="quokka narwhal",
        repo="https://github.com/test/a",
    )
    unscoped = server.task_create(
        title="quokka narwhal unscoped", description="x", all_repos=True
    )

    hits = {
        h["slug"]
        for h in server.task_search("quokka narwhal", repo="https://github.com/test/a")
    }
    assert scoped["slug"] in hits
    assert unscoped["slug"] in hits


@requires_omnigraph
def test_include_unfiled_false_keeps_a_repo_read_to_its_own_tasks(server):
    repo = "https://github.com/test/a"
    scoped = server.task_create(title="in a", description="x", repo=repo)
    unfiled = server.task_create(title="unfiled", description="x", all_repos=True)
    server.task_create(title="in b", description="x", repo="https://github.com/test/b")

    for tool in (server.task_ready, server.task_list):
        assert {t["slug"] for t in tool(repo=repo)} == {scoped["slug"], unfiled["slug"]}
        assert [t["slug"] for t in tool(repo=repo, include_unfiled=False)] == [
            scoped["slug"]
        ]


@requires_omnigraph
def test_task_search_unscoped_matches_outlast_other_repos_ranking(server):
    """The unscoped half of a repo-scoped search reads unscoped tasks alone, so
    more higher-ranked matches in other repos than the 20-row cap cannot push
    an unscoped match out of the results."""
    for i in range(21):
        server.task_create(
            title=f"quokka narwhal {i}",
            description="quokka narwhal quokka",
            repo="https://github.com/test/crowd",
        )
    scoped = server.task_create(
        title="quokka in repo a", description="quokka", repo="https://github.com/test/a"
    )
    buried = server.task_create(
        title="unrelated title",
        description="a long description that mentions a quokka only once, "
        "somewhere among a great many other words about compaction",
        all_repos=True,
    )

    hits = [
        h["slug"]
        for h in server.task_search("quokka", repo="https://github.com/test/a")
    ]
    assert hits == [scoped["slug"], buried["slug"]]


@requires_omnigraph
def test_task_search_project_slug_spans_repos(server):
    """A project scope replaces the repo scope: a project's hit in another repo
    is returned, and a matching task outside the project is not."""
    proj = server.workflow_project_create(title="P", description="d", phase="spec")
    elsewhere = server.task_create(
        title="quokka narwhal in repo b",
        description="quokka narwhal",
        repo="https://github.com/test/b",
        project_slug=proj["slug"],
    )
    server.task_create(
        title="quokka narwhal in repo a",
        description="quokka narwhal",
        repo="https://github.com/test/a",
    )

    hits = server.task_search(
        "quokka narwhal", repo="https://github.com/test/a", project_slug=proj["slug"]
    )
    assert [h["slug"] for h in hits] == [elsewhere["slug"]]


@requires_omnigraph
def test_task_search_assignee_at_me(server):
    mine = server.task_create(
        title="quokka narwhal mine", description="x", all_repos=True
    )
    theirs = server.task_create(
        title="quokka narwhal theirs", description="x", all_repos=True
    )
    server.task_create(title="quokka narwhal nobody", description="x", all_repos=True)
    server.task_claim(mine["slug"])
    server.task_claim(theirs["slug"], assignee="someone-else")

    hits = server.task_search("quokka narwhal", all_repos=True, assignee="@me")
    assert [h["slug"] for h in hits] == [mine["slug"]]


@requires_omnigraph
def test_task_search_filters_reach_past_the_unfiltered_cap(server):
    """The capped query returns the top 20 of the UNFILTERED search, so a
    filter applied to those rows drops a match that ranks 21st or lower."""
    proj = server.workflow_project_create(title="P", description="d", phase="spec")
    for i in range(22):
        server.task_create(
            title=f"quokka narwhal {i}",
            description="quokka narwhal quokka",
            all_repos=True,
        )
    buried = server.task_create(
        title="unrelated title",
        description="a long description that mentions a quokka only once, "
        "somewhere among a great many other words about compaction",
        all_repos=True,
        project_slug=proj["slug"],
    )
    server.task_claim(buried["slug"], assignee="agentA")

    unfiltered = [h["slug"] for h in server.task_search("quokka", all_repos=True)]
    assert len(unfiltered) == 20
    assert buried["slug"] not in unfiltered

    by_project = server.task_search("quokka", project_slug=proj["slug"])
    assert [h["slug"] for h in by_project] == [buried["slug"]]
    by_assignee = server.task_search("quokka", all_repos=True, assignee="agentA")
    assert [h["slug"] for h in by_assignee] == [buried["slug"]]

    everything = [
        h["slug"] for h in server.task_search("quokka", all_repos=True, limit=50)
    ]
    assert len(everything) == 23
    assert buried["slug"] in everything


_UNCAPPED_SEARCH_PAIRS = (
    "search_tasks_all_uncapped",
    "search_tasks_all_uncapped_title",
    "search_tasks_by_project",
    "search_tasks_by_project_title",
    "search_tasks_unscoped_uncapped",
    "search_tasks_unscoped_uncapped_title",
)


@pytest.fixture
def uncapped_search_cap(server, tmp_path, monkeypatch):
    """Lower the uncapped search pairs' `limit 10000` to 3 for this test.

    Reaching the real cap would take 10,001 tasks; a copy of the query files
    with only those queries' limits rewritten exercises the same boundary.
    """
    import re
    import shutil

    from witan import server as srv

    cap = 3
    queries = tmp_path / "queries"
    shutil.copytree(srv.client.queries_dir, queries)
    read_gq = queries / "read.gq"
    source = read_gq.read_text()
    for name in _UNCAPPED_SEARCH_PAIRS:
        source, n = re.subn(
            rf"(query {name}\(.*?\n    limit )10000",
            rf"\g<1>{cap}",
            source,
            count=1,
            flags=re.DOTALL,
        )
        assert n == 1, name
    read_gq.write_text(source)
    monkeypatch.setattr(srv.client, "queries_dir", queries)
    return cap


@requires_omnigraph
def test_task_search_filters_apply_before_the_uncapped_cap(server, uncapped_search_cap):
    """A limit above 20 reads the uncapped pair, whose cap must come after the
    status, repo and project filters: more higher-ranked matches outside the
    requested scope than the cap would otherwise leave no room for the
    lower-ranked ones inside it."""
    proj = server.workflow_project_create(title="P", description="d", phase="spec")
    crowd_repo = "https://github.com/test/crowd"
    for i in range(uncapped_search_cap):
        closed = server.task_create(
            title=f"quokka narwhal {i}",
            description="quokka narwhal quokka",
            repo=crowd_repo,
            project_slug=proj["slug"],
        )
        server.task_close(closed["slug"], resolution="done")
    buried = server.task_create(
        title="unrelated title",
        description="a long description that mentions a quokka only once, "
        "somewhere among a great many other words about compaction",
        repo="https://github.com/test/wanted",
        project_slug=proj["slug"],
    )

    by_status = server.task_search("quokka", all_repos=True, status="open", limit=21)
    assert [h["slug"] for h in by_status] == [buried["slug"]]
    by_repo = server.task_search(
        "quokka", repo="https://github.com/test/wanted", limit=21
    )
    assert [h["slug"] for h in by_repo] == [buried["slug"]]
    by_project = server.task_search(
        "quokka", project_slug=proj["slug"], status="open", limit=21
    )
    assert [h["slug"] for h in by_project] == [buried["slug"]]


@requires_omnigraph
def test_task_search_unscoped_and_assignee_apply_before_the_uncapped_cap(
    server, uncapped_search_cap
):
    """With a limit above 20, the unscoped half and the assignee filter also
    run ahead of the uncapped pair's cap: higher-ranked matches in other repos,
    or held by someone else, cannot fill it first."""
    proj = server.workflow_project_create(title="P", description="d", phase="spec")
    for i in range(uncapped_search_cap):
        crowd = server.task_create(
            title=f"quokka narwhal {i}",
            description="quokka narwhal quokka",
            repo="https://github.com/test/crowd",
            project_slug=proj["slug"],
        )
        server.task_claim(crowd["slug"], assignee="someone-else")
    unscoped = server.task_create(
        title="unrelated title",
        description="a long description that mentions a quokka only once, "
        "somewhere among a great many other words about compaction",
        all_repos=True,
    )
    held = server.task_create(
        title="another unrelated title",
        description="a long description that mentions a quokka only once, "
        "somewhere among a great many other words about compaction",
        repo="https://github.com/test/crowd",
        project_slug=proj["slug"],
    )
    server.task_claim(held["slug"], assignee="agentA#5e313f6d")

    by_repo = server.task_search("quokka", repo="https://github.com/test/a", limit=21)
    assert [h["slug"] for h in by_repo] == [unscoped["slug"]]
    by_assignee = server.task_search(
        "quokka", all_repos=True, assignee="agentA", limit=21
    )
    assert [h["slug"] for h in by_assignee] == [held["slug"]]
    by_project = server.task_search(
        "quokka", project_slug=proj["slug"], assignee="agentA", limit=21
    )
    assert [h["slug"] for h in by_project] == [held["slug"]]


@requires_omnigraph
def test_task_search_assignee_lookalikes_cannot_fill_the_uncapped_cap(
    server, uncapped_search_cap
):
    """The uncapped pairs select the assignee's own holders (the identity
    itself, or it plus a `#<session>` qualifier) ahead of the cap, so
    higher-ranked tasks held by identities that merely contain it cannot fill
    the cap before `_holder_matches` narrows the rows."""
    proj = server.workflow_project_create(title="P", description="d", phase="spec")
    lookalikes = ("xagentA", "agentAx", "agentA x")
    for i in range(uncapped_search_cap):
        for scope in (
            {"repo": "https://github.com/test/crowd", "project_slug": proj["slug"]},
            {"all_repos": True},
        ):
            crowd = server.task_create(
                title=f"quokka narwhal {i}",
                description="quokka narwhal quokka",
                **scope,
            )
            server.task_claim(crowd["slug"], assignee=lookalikes[i % len(lookalikes)])
    buried = (
        "a long description that mentions a quokka only once, "
        "somewhere among a great many other words about compaction"
    )
    scoped = server.task_create(
        title="unrelated title",
        description=buried,
        repo="https://github.com/test/crowd",
        project_slug=proj["slug"],
    )
    server.task_claim(scoped["slug"], assignee="agentA#5e313f6d")
    unscoped = server.task_create(
        title="another unrelated title", description=buried, all_repos=True
    )
    server.task_claim(unscoped["slug"], assignee="agentA")

    def hits(**kwargs):
        return {
            h["slug"]
            for h in server.task_search("quokka", assignee="agentA", limit=21, **kwargs)
        }

    assert hits(all_repos=True) == {scoped["slug"], unscoped["slug"]}
    assert hits(project_slug=proj["slug"]) == {scoped["slug"]}
    assert hits(repo="https://github.com/test/a") == {unscoped["slug"]}


@requires_omnigraph
def test_task_search_limit_trims_and_is_bounded(server):
    for i in range(3):
        server.task_create(title=f"quokka {i}", description="quokka", all_repos=True)

    assert len(server.task_search("quokka", all_repos=True, limit=2)) == 2
    for bad in (0, 10001):
        with pytest.raises(ValueError, match="limit must be between"):
            server.task_search("quokka", all_repos=True, limit=bad)


@requires_omnigraph
def test_task_create_returns_similar_tasks(server):
    existing = server.task_create(
        title="fix the flaky retry test", description="the retry test flakes on CI"
    )

    created = server.task_create(
        title="fix the flaky retry test again",
        description="the retry test still flakes on CI",
    )
    assert existing["slug"] in [s["slug"] for s in created["similar"]]
    assert len(created["similar"]) <= 3


@requires_omnigraph
def test_task_create_similar_spans_repo_spellings(server):
    """A duplicate filed under another spelling of the repo is still surfaced.

    The shorthand ``mitodl/x`` is stored verbatim while auto-detection writes
    the HTTPS form, so an exact repo match never compares the two.
    """
    existing = server.task_create(
        title="quokka pricing table is five times high",
        description="x",
        repo="test/quokka",
    )

    created = server.task_create(
        title="quokka pricing table five times high again",
        description="x",
        repo="https://github.com/test/quokka",
    )
    hit = next(s for s in created["similar"] if s["slug"] == existing["slug"])
    assert hit["repo"] == "test/quokka"


@requires_omnigraph
def test_task_create_similar_matches_on_description(server):
    """Titles that share no words still match when the descriptions do."""
    existing = server.task_create(
        title="wombat cutover plan",
        description="retire the narwhal ingestion cluster after the quokka migration",
    )

    created = server.task_create(
        title="decommission old infrastructure",
        description="retire the narwhal ingestion cluster once the quokka migration lands",
    )
    assert existing["slug"] in [s["slug"] for s in created["similar"]]


@requires_omnigraph
def test_blocking_and_ready(server):
    proj = server.workflow_project_create(title="P", description="d", phase="spec")
    a = server.task_create(
        title="blocker A", description="first", priority="p0", project_slug=proj["slug"]
    )
    b = server.task_create(
        title="dependent B",
        description="needs A",
        priority="p1",
        project_slug=proj["slug"],
        blocked_by=[a["slug"]],
        external_uri="https://github.com/test/repo/issues/1",
    )
    assert a["status"] == "open"
    assert b["status"] == "blocked"

    ready = {t["slug"] for t in server.task_ready(project_slug=proj["slug"])}
    assert a["slug"] in ready
    assert b["slug"] not in ready

    # closing the blocker auto-unblocks B and makes it ready
    closed = server.task_close(a["slug"], resolution="done")
    assert closed["status"] == "closed"
    assert closed["closed_at"]
    assert server.task_get(b["slug"])["status"] == "open"

    ready2 = {t["slug"] for t in server.task_ready(project_slug=proj["slug"])}
    assert b["slug"] in ready2

    # external_uri persisted
    assert (
        server.task_get(b["slug"])["external_uri"]
        == "https://github.com/test/repo/issues/1"
    )


@requires_omnigraph
def test_ready_priority_order(server):
    proj = server.workflow_project_create(title="P", description="d")
    server.task_create(
        title="low", description="x", priority="p3", project_slug=proj["slug"]
    )
    server.task_create(
        title="high", description="x", priority="p0", project_slug=proj["slug"]
    )
    ready = server.task_ready(project_slug=proj["slug"])
    assert [t["priority"] for t in ready] == sorted(t["priority"] for t in ready)
    assert ready[0]["priority"] == "p0"


@requires_omnigraph
def test_hierarchy_epic_children(server):
    proj = server.workflow_project_create(title="P", description="d")
    epic = server.task_create(
        title="big epic", description="parent", type="epic", project_slug=proj["slug"]
    )
    child = server.task_create(
        title="sub issue",
        description="child",
        parent=epic["slug"],
        project_slug=proj["slug"],
    )
    assert server.task_get(epic["slug"])["type"] == "epic"
    assert server.task_get(child["slug"])["parent_slug"] == epic["slug"]
    kids = {t["slug"] for t in server.task_list(parent=epic["slug"])}
    assert child["slug"] in kids


@requires_omnigraph
def test_link_blocks_after_the_fact(server):
    a = server.task_create(title="A", description="x")
    b = server.task_create(title="B", description="y")
    server.task_link(a["slug"], b["slug"], kind="blocks")
    nb = server.task_get(b["slug"])
    assert a["slug"] in (nb["blocked_by"] or [])
    assert nb["status"] == "blocked"


@requires_omnigraph
def test_update_claim_and_list_status(server):
    t = server.task_create(title="claimable", description="x")
    server.task_update(t["slug"], status="in_progress", assignee="alice")
    node = server.task_get(t["slug"])
    assert node["status"] == "in_progress"
    assert node["assignee"] == "alice"
    in_progress = {x["slug"] for x in server.task_list(status="in_progress")}
    assert t["slug"] in in_progress


@requires_omnigraph
def test_create_with_already_closed_blocker_is_open(server):
    # If every blocker is already closed, a new task is ready now, not blocked.
    a = server.task_create(title="done blocker", description="x")
    server.task_close(a["slug"])
    b = server.task_create(
        title="depends on done", description="x", blocked_by=[a["slug"]]
    )
    assert b["status"] == "open"
    assert b["slug"] in {t["slug"] for t in server.task_ready()}


@requires_omnigraph
def test_ready_resolves_a_cross_repo_blocker_without_re_reading_it(server, monkeypatch):
    """A blocker in another repo is already in the all-Task scan — use it.

    ``task_ready``'s repo-scoped branch reads every Task and then narrows to
    the candidates. Resolving blocker statuses against the NARROW set left
    every cross-repo blocker unknown, so each one was fetched again one
    ``get_task`` at a time: ~3.0s of a 4.2s call against the deployed service
    and most of what blew the context hook's 15s timeout (agent-kit#349).
    """
    from witan import server as srv

    other = "https://github.com/test/other"
    blocker = server.task_create(title="blocker elsewhere", description="x", repo=other)
    dependent = server.task_create(
        title="dependent here", description="x", blocked_by=[blocker["slug"]]
    )

    reads: list[str] = []
    real_read = srv.client.read

    def counting_read(queries, name, params):
        reads.append(name)
        return real_read(queries, name, params)

    monkeypatch.setattr(srv.client, "read", counting_read)
    ready = {t["slug"] for t in server.task_ready(repo="https://github.com/test/repo")}

    # The open blocker lives in another repo, so it is not a candidate — but it
    # still holds its dependent back.
    assert blocker["slug"] not in ready
    assert dependent["slug"] not in ready
    assert "get_task" not in reads

    # And the answer is not merely "everything is excluded": closing the
    # blocker releases the dependent, still off the same two scans.
    server.task_close(blocker["slug"])
    reads.clear()  # after the close, whose own reads are not what is counted
    ready = {t["slug"] for t in server.task_ready(repo="https://github.com/test/repo")}
    assert dependent["slug"] in ready
    assert "get_task" not in reads


def test_closing_blockers_unblocks_a_dependent_in_another_repo(server):
    """A dependent stays blocked while any blocker is open, and opens when the
    last one closes, whichever repo that blocker is in."""
    here = "https://github.com/test/repo"
    elsewhere = "https://github.com/test/other"
    local = server.task_create(title="local blocker", description="x", repo=here)
    remote = server.task_create(title="remote blocker", description="x", repo=elsewhere)
    dependent = server.task_create(
        title="dependent",
        description="x",
        repo=here,
        blocked_by=[local["slug"], remote["slug"]],
    )
    assert server.task_get(dependent["slug"])["status"] == "blocked"

    server.task_close(local["slug"])
    assert server.task_get(dependent["slug"])["status"] == "blocked"

    server.task_close(remote["slug"])
    assert server.task_get(dependent["slug"])["status"] == "open"


@requires_omnigraph
def test_blocker_statuses_are_read_in_bounded_chunks(server, monkeypatch):
    """The slug list is one inline argv element on the local transport, which
    Linux refuses at 128 KiB, so `_task_statuses` never sends it whole."""
    elsewhere = "https://github.com/test/other"
    blockers = [
        server.task_create(title=f"remote {i}", description="x", repo=elsewhere)["slug"]
        for i in range(5)
    ]
    server.task_close(blockers[0])
    monkeypatch.setattr(server._module, "_SLUG_LIST_READ_BATCH_SIZE", 2)
    sent: list[list[str]] = []
    real_read = server.client.read

    def spy(file, query, params):
        if query == "task_statuses":
            sent.append(params["slugs"])
        return real_read(file, query, params)

    monkeypatch.setattr(server.client, "read", spy)

    statuses = server._task_statuses([*blockers, blockers[1], "tk-no-such-task"])

    assert [len(chunk) for chunk in sent] == [2, 2, 2]
    assert statuses == {blockers[0]: "closed", **dict.fromkeys(blockers[1:], "open")}


@requires_omnigraph
def test_release_to_closed_unblocks_dependents(server):
    a = server.task_create(title="blocker", description="x")
    b = server.task_create(title="dependent", description="x", blocked_by=[a["slug"]])
    server.task_release(a["slug"], status="closed")
    assert server.task_get(b["slug"])["status"] == "open"


@requires_omnigraph
def test_update_to_closed_unblocks_dependents(server):
    a = server.task_create(title="blocker", description="x")
    b = server.task_create(title="dependent", description="x", blocked_by=[a["slug"]])
    assert b["status"] == "blocked"
    # Closing via task_update (not task_close) must still auto-unblock dependents.
    server.task_update(a["slug"], status="closed")
    assert server.task_get(b["slug"])["status"] == "open"
    assert b["slug"] in {t["slug"] for t in server.task_ready()}


# ── Unlinking (task_link(remove=True)) ─────────────────────────────


@requires_omnigraph
def test_unlink_blocks_clears_field_and_reopens(server):
    a = server.task_create(title="blocker", description="x")
    b = server.task_create(title="blocked", description="y")
    server.task_link(a["slug"], b["slug"], kind="blocks")
    assert server.task_get(b["slug"])["status"] == "blocked"

    res = server.task_link(a["slug"], b["slug"], kind="blocks", remove=True)
    assert res["removed"] is True
    nb = server.task_get(b["slug"])
    assert not (nb["blocked_by"] or [])
    # Nothing open is holding it any more, so it is ready work again.
    assert nb["status"] == "open"
    assert b["slug"] in {t["slug"] for t in server.task_ready()}


@requires_omnigraph
def test_unlink_one_of_several_blockers_keeps_the_rest(server):
    """Several blockers on the target, one removed."""
    a = server.task_create(title="blocker A", description="x")
    b = server.task_create(title="blocker B", description="x")
    c = server.task_create(title="blocker C", description="x")
    t = server.task_create(title="target", description="y")
    for blocker in (a, b, c):
        server.task_link(blocker["slug"], t["slug"], kind="blocks")

    server.task_link(b["slug"], t["slug"], kind="blocks", remove=True)

    node = server.task_get(t["slug"])
    assert set(node["blocked_by"] or []) == {a["slug"], c["slug"]}
    # Still genuinely blocked — two open blockers remain.
    assert node["status"] == "blocked"
    assert t["slug"] not in {x["slug"] for x in server.task_ready()}


@requires_omnigraph
def test_unlink_leaves_other_tasks_edges_alone(server):
    """Deleting by the shared endpoint must not disturb an unrelated task that
    happens to share a blocker."""
    blocker = server.task_create(title="shared blocker", description="x")
    keep = server.task_create(title="keeps its blocker", description="y")
    drop = server.task_create(title="loses its blocker", description="z")
    server.task_link(blocker["slug"], keep["slug"], kind="blocks")
    server.task_link(blocker["slug"], drop["slug"], kind="blocks")

    server.task_link(blocker["slug"], drop["slug"], kind="blocks", remove=True)

    assert blocker["slug"] in (server.task_get(keep["slug"])["blocked_by"] or [])
    assert not (server.task_get(drop["slug"])["blocked_by"] or [])


@requires_omnigraph
def test_unlink_with_both_endpoints_crowded(server):
    """The delete names both endpoints, so it leaves every other edge on each.

    Shape: `b` blocks two tasks, and the target is blocked by three. A delete
    keyed on either endpoint alone would take out a sibling edge.
    """
    a = server.task_create(title="blocker A", description="x")
    b = server.task_create(title="blocker B", description="x")
    c = server.task_create(title="blocker C", description="x")
    target = server.task_create(title="target", description="y")
    other = server.task_create(title="also blocked by B", description="y")

    for blocker in (a, b, c):
        server.task_link(blocker["slug"], target["slug"], kind="blocks")
    server.task_link(b["slug"], other["slug"], kind="blocks")

    server.task_link(b["slug"], target["slug"], kind="blocks", remove=True)

    # The intended edge is gone.
    assert set(server.task_get(target["slug"])["blocked_by"] or []) == {
        a["slug"],
        c["slug"],
    }
    # And the sibling edge from `b` is untouched.
    assert b["slug"] in (server.task_get(other["slug"])["blocked_by"] or [])
    assert server.task_get(other["slug"])["status"] == "blocked"
    # Re-running finds nothing; the sibling edge is still there to remove.
    assert (
        server.task_link(b["slug"], target["slug"], kind="blocks", remove=True)[
            "removed"
        ]
        is False
    )
    assert (
        server.task_link(b["slug"], other["slug"], kind="blocks", remove=True)[
            "removed"
        ]
        is True
    )


@requires_omnigraph
def test_unlink_is_idempotent_and_reports_absence(server):
    a = server.task_create(title="A", description="x")
    b = server.task_create(title="B", description="y")
    # Never linked at all.
    assert (
        server.task_link(a["slug"], b["slug"], kind="blocks", remove=True)["removed"]
        is False
    )

    server.task_link(a["slug"], b["slug"], kind="blocks")
    assert (
        server.task_link(a["slug"], b["slug"], kind="blocks", remove=True)["removed"]
        is True
    )
    # Second removal is a no-op, not an error.
    assert (
        server.task_link(a["slug"], b["slug"], kind="blocks", remove=True)["removed"]
        is False
    )


@requires_omnigraph
def test_unlink_wrong_direction_leaves_the_correct_edge(server):
    """The case this was built for: a link recorded backwards, removed without
    disturbing the correct one pointing the other way."""
    a = server.task_create(title="real blocker", description="x")
    b = server.task_create(title="blocked", description="y")
    server.task_link(a["slug"], b["slug"], kind="blocks")  # correct
    server.task_link(b["slug"], a["slug"], kind="blocks")  # backwards

    server.task_link(b["slug"], a["slug"], kind="blocks", remove=True)

    assert not (server.task_get(a["slug"])["blocked_by"] or [])
    assert a["slug"] in (server.task_get(b["slug"])["blocked_by"] or [])


@requires_omnigraph
def test_unlink_parent_clears_parent_slug(server):
    epic = server.task_create(title="epic", description="x", type="epic")
    child = server.task_create(title="child", description="y", parent=epic["slug"])
    assert server.task_get(child["slug"])["parent_slug"] == epic["slug"]

    server.task_link(epic["slug"], child["slug"], kind="parent", remove=True)

    assert server.task_get(child["slug"])["parent_slug"] is None
    assert child["slug"] not in {
        t["slug"] for t in server.task_list(parent=epic["slug"])
    }


@requires_omnigraph
def test_unlink_addresses_removes_the_memory_link(server):
    t = server.task_create(title="fixes it", description="x")
    m = server.memory_store(kind="lesson", title="a lesson", content="c")
    server.task_link(t["slug"], m["slug"], kind="addresses")

    def seeded_by_task() -> set[str]:
        # `recall(task=…)` seeds from the memories a task Addresses, so it is
        # the observable surface for this edge.
        return {x["slug"] for x in server.recall(task=t["slug"])["memories"]}

    assert m["slug"] in seeded_by_task()

    res = server.task_link(t["slug"], m["slug"], kind="addresses", remove=True)
    assert res["removed"] is True
    assert m["slug"] not in seeded_by_task()


@requires_omnigraph
def test_project_unblock_deletes_the_edge_not_just_the_field(server):
    a = server.workflow_project_create(title="PA", description="d")
    b = server.workflow_project_create(title="PB", description="d")
    server.workflow_project_update(slug=b["slug"], add_blocked_by=[a["slug"]])
    assert a["slug"] in (server.workflow_project_get(b["slug"])["blocked_by"] or [])

    server.workflow_project_update(slug=b["slug"], remove_blocked_by=[a["slug"]])

    assert not (server.workflow_project_get(b["slug"])["blocked_by"] or [])
    # The edge is gone too, so re-blocking then unblocking stays consistent
    # rather than accumulating duplicates.
    server.workflow_project_update(slug=b["slug"], add_blocked_by=[a["slug"]])
    server.workflow_project_update(slug=b["slug"], remove_blocked_by=[a["slug"]])
    assert not (server.workflow_project_get(b["slug"])["blocked_by"] or [])


@requires_omnigraph
def test_link_closed_blocker_does_not_block(server):
    a = server.task_create(title="closed", description="x")
    server.task_close(a["slug"])
    b = server.task_create(title="open task", description="x")
    server.task_link(a["slug"], b["slug"], kind="blocks")
    # Linking an already-closed blocker must not flip the task to blocked.
    assert server.task_get(b["slug"])["status"] == "open"


# ── Advisory claims (Option A) ─────────────────────────────────────


@requires_omnigraph
def test_claim_removes_from_ready_and_refuses_double(server):
    t = server.task_create(title="claimable", description="x")
    assert t["slug"] in {r["slug"] for r in server.task_ready()}

    c = server.task_claim(t["slug"], assignee="agentA")
    assert c["claimed"] is True
    assert server.task_get(t["slug"])["status"] == "in_progress"
    # a claimed task drops out of ready work
    assert t["slug"] not in {r["slug"] for r in server.task_ready()}

    # a different agent can't take a live claim
    c2 = server.task_claim(t["slug"], assignee="agentB")
    assert c2["claimed"] is False
    assert c2["held_by"] == "agentA"

    # the holder can renew its own claim (idempotent)
    assert server.task_claim(t["slug"], assignee="agentA")["claimed"] is True

    # force steals it
    c3 = server.task_claim(t["slug"], assignee="agentB", force=True)
    assert c3["claimed"] is True and c3["stole"] is True


@requires_omnigraph
def test_release_returns_task_to_ready(server):
    t = server.task_create(title="rel", description="x")
    server.task_claim(t["slug"], assignee="agentA")
    rel = server.task_release(t["slug"], assignee="agentA")
    assert rel["released"] is True

    node = server.task_get(t["slug"])
    assert node["status"] == "open"
    assert node["assignee"] is None
    assert node["claimed_at"] is None
    assert t["slug"] in {r["slug"] for r in server.task_ready()}


@requires_omnigraph
def test_release_refuses_other_holder(server):
    t = server.task_create(title="rel2", description="x")
    server.task_claim(t["slug"], assignee="agentA")
    rel = server.task_release(t["slug"], assignee="agentB")
    assert rel["released"] is False
    assert rel["held_by"] == "agentA"


@requires_omnigraph
def test_claim_refuses_blocked(server):
    a = server.task_create(title="A", description="x")
    b = server.task_create(title="B", description="x", blocked_by=[a["slug"]])
    assert server.task_claim(b["slug"])["reason"] == "blocked"


@requires_omnigraph
def test_claim_refuses_closed(server):
    t = server.task_create(title="C", description="x")
    server.task_close(t["slug"])
    assert server.task_claim(t["slug"])["reason"] == "closed"


@requires_omnigraph
def test_expired_lease_is_reclaimable(server, monkeypatch):
    from witan import readiness

    # Make any claim's lease count as elapsed immediately. The lease constant is
    # shared by task_ready and the context hook, so it lives in `readiness`.
    monkeypatch.setattr(readiness, "claim_lease_seconds", lambda: -1)

    t = server.task_create(title="leasey", description="x")
    server.task_claim(t["slug"], assignee="agentA")

    # an abandoned (lease-expired) in_progress task resurfaces as ready …
    assert t["slug"] in {r["slug"] for r in server.task_ready()}
    # … and another agent can reclaim it without force. This is recovery of an
    # abandoned task, not stealing a live claim, so `stole` stays False.
    c = server.task_claim(t["slug"], assignee="agentB")
    assert c["claimed"] is True
    assert c["stole"] is False
    assert server.task_get(t["slug"])["assignee"] == "agentB"


@requires_omnigraph
def test_task_update_to_in_progress_stamps_claimed_at(server):
    # Regression: task_update(status="in_progress") — the /witan-task skill's,
    # the CLI's, and every "mark this started" path's route — used to leave
    # claimed_at null forever, which made the task read as instantly and
    # permanently free (see test_readiness.py for the unit-level case).
    t = server.task_create(title="marked started", description="x")
    server.task_update(t["slug"], status="in_progress")
    node = server.task_get(t["slug"])
    assert node["status"] == "in_progress"
    assert node["claimed_at"] is not None


@requires_omnigraph
def test_task_update_to_in_progress_defaults_a_missing_assignee(server):
    # tk-task-update-can-still-manufacture-an-unnameable--9ba86a: this used to
    # stamp claimed_at without ever setting assignee, reaching exactly the
    # state task_claim correctly refuses and correctly cannot name a holder
    # for — a live lease with nobody on record.
    from witan import server as srv

    t = server.task_create(title="marked started, no assignee given", description="x")
    server.task_update(t["slug"], status="in_progress")
    node = server.task_get(t["slug"])
    assert node["assignee"] == srv._current_author()


@requires_omnigraph
def test_task_update_to_in_progress_does_not_clobber_an_existing_assignee(server):
    # Only fills a GAP. A colleague marking someone else's task in_progress to
    # log status must not silently reassign it to themselves.
    t = server.task_create(title="already held", description="x")
    server.task_claim(t["slug"], assignee="original-holder")

    server.task_update(t["slug"], status="in_progress")

    assert server.task_get(t["slug"])["assignee"] == "original-holder"


@requires_omnigraph
def test_task_update_to_in_progress_respects_an_explicit_assignee(server):
    t = server.task_create(title="explicit assignee", description="x")
    server.task_update(t["slug"], status="in_progress", assignee="explicit-holder")
    assert server.task_get(t["slug"])["assignee"] == "explicit-holder"


@requires_omnigraph
def test_task_update_to_in_progress_treats_a_blank_assignee_as_missing(server):
    # The gap the first fix left, caught by Copilot as a suppressed review
    # comment on #283 — which files no thread, so it did not show up in the
    # unresolved count and was nearly missed.
    #
    # `_claim_holder` reads a blank assignee as missing (`if assignee:`) while
    # the write path tested `is not None`, so an explicit "" was written
    # straight through AND skipped the default: claimed_at stamped, no
    # nameable holder. Exactly the state this task exists to make
    # unrepresentable, reachable through the parameter meant to prevent it.
    from witan import server as srv

    t = server.task_create(title="blank assignee, marked started", description="x")
    server.task_update(t["slug"], status="in_progress", assignee="")
    node = server.task_get(t["slug"])
    assert node["assignee"] == srv._current_author()
    assert node["claimed_at"]


@requires_omnigraph
def test_task_update_to_in_progress_treats_a_whitespace_assignee_as_missing(server):
    # Whitespace names nobody either, and a holder is both shown to humans and
    # matched by _holder_matches, so " " must not survive as an identity.
    from witan import server as srv

    t = server.task_create(title="whitespace assignee", description="x")
    server.task_update(t["slug"], status="in_progress", assignee="   ")
    assert server.task_get(t["slug"])["assignee"] == srv._current_author()


@requires_omnigraph
def test_task_update_blank_assignee_does_not_clear_an_existing_holder(server):
    # Blank means "not provided", not "unassign". A task that already has a
    # holder keeps it — the same gap-filling-only rule the non-blank path
    # follows, and the reason this normalises to None rather than erroring.
    t = server.task_create(title="held, blank passed", description="x")
    server.task_claim(t["slug"], assignee="original-holder")

    server.task_update(t["slug"], status="in_progress", assignee="")

    assert server.task_get(t["slug"])["assignee"] == "original-holder"


@requires_omnigraph
@requires_omnigraph
def test_task_claim_reports_qualified_when_session_id_given(server, monkeypatch):
    """A claim that names a session says so, so callers can check."""
    from witan import server as srv

    monkeypatch.setattr(srv, "_is_local_stdio", lambda: False)
    t = server.task_create(title="qualified claim", description="x")
    result = server.task_claim(t["slug"], session_id="sess-abcdefgh")

    assert result["claimed"] is True
    assert result["qualified"] is True
    assert "warning" not in result


@requires_omnigraph
def test_task_claim_deployed_without_session_id_warns(server, monkeypatch):
    """The uncovered path: an agent calling a deployed witan directly.

    It cannot be refused — the server has no way to supply the id — so the
    contract is that it is visible rather than silent.
    """
    from witan import server as srv

    monkeypatch.setattr(srv, "_is_local_stdio", lambda: False)
    t = server.task_create(title="unqualified claim", description="x")
    result = server.task_claim(t["slug"])

    assert result["claimed"] is True
    assert result["qualified"] is False
    assert "session_id" in result["warning"]


@requires_omnigraph
def test_task_claim_explicit_assignee_is_not_warned_about(server, monkeypatch):
    """An explicit assignee is a deliberate choice (a worker name, a CI job).

    Warning about it would fire on every such caller forever, and there is
    nothing for them to fix.
    """
    from witan import server as srv

    monkeypatch.setattr(srv, "_is_local_stdio", lambda: False)
    t = server.task_create(title="worker claim", description="x")
    result = server.task_claim(t["slug"], assignee="ci-runner-7")

    assert result["claimed"] is True
    assert result["qualified"] is False
    assert "warning" not in result


@requires_omnigraph
def test_task_claim_deployed_with_empty_assignee_warns(server, monkeypatch):
    # `_claim_holder` reads `assignee=""` as missing (`if assignee:`), so the
    # warning predicate must use the same test — checking `assignee is None`
    # let an empty string through as if it were a deliberate explicit
    # assignee, silently skipping the warning for the exact unsafe case
    # (defaulted, unqualified holder) it exists to flag.
    from witan import server as srv

    monkeypatch.setattr(srv, "_is_local_stdio", lambda: False)
    t = server.task_create(title="empty-assignee claim", description="x")
    result = server.task_claim(t["slug"], assignee="")

    assert result["claimed"] is True
    assert result["qualified"] is False
    assert "session_id" in result["warning"]


@requires_omnigraph
def test_task_claim_session_id_outside_charset_still_qualifies(server, monkeypatch):
    # `_SESSION_SUFFIX_RE` only recognizes `[0-9A-Za-z_-]`. A session_id with
    # any other character (e.g. a `.` in a dotted run id) must still qualify
    # the holder — the id is digested rather than passed through verbatim, so
    # it cannot silently produce an unrecognizable suffix.
    from witan import server as srv

    monkeypatch.setattr(srv, "_is_local_stdio", lambda: False)
    t = server.task_create(title="dotted session id", description="x")
    result = server.task_claim(t["slug"], session_id="run.1234")

    assert result["claimed"] is True
    assert result["qualified"] is True
    assert "warning" not in result


def test_task_update_defaulted_assignee_is_qualified_by_session_id(server):
    # Same qualification task_claim applies — see
    # test_caller_supplied_session_id_beats_the_server_environment — so a
    # deployed caller marking its own work in_progress via task_update,
    # without a session in the server's own environment to fall back to,
    # still gets a holder two of its own parallel sessions cannot collide on.
    from witan import server as srv

    t = server.task_create(title="deployed caller", description="x")
    server.task_update(
        t["slug"],
        status="in_progress",
        session_id="cccccccc-9999-0000-1111-222222222222",
    )
    node = server.task_get(t["slug"])
    assert node["assignee"] == (
        f"{srv._current_author()}"
        f"#{srv._session_suffix('cccccccc-9999-0000-1111-222222222222')}"
    )


@requires_omnigraph
def test_update_task_default_if_missing_does_not_override_a_real_assignee(server):
    """`_update_task`'s `default_if_missing` checks the row's CURRENT value —
    read by this same call, not decided earlier by the caller (see its
    docstring: a caller that precomputed the value off its own separate read
    could hand back a stale default that clobbers a real assignment made in
    between). A task already claimed for real must keep that assignee even
    when a `default_if_missing["assignee"]` factory is supplied.
    """
    from witan import server as srv

    t = server.task_create(title="already claimed", description="x")
    server.task_claim(t["slug"], assignee="real-claimant")

    srv._update_task(
        t["slug"],
        {"status": "in_progress"},
        default_if_missing={"assignee": lambda: "stale-default"},
    )

    assert server.task_get(t["slug"])["assignee"] == "real-claimant"


@requires_omnigraph
def test_update_task_default_if_missing_fills_a_genuine_gap(server):
    from witan import server as srv

    t = server.task_create(title="never claimed", description="x")

    srv._update_task(
        t["slug"],
        {"status": "in_progress"},
        default_if_missing={"assignee": lambda: "filled-in"},
    )

    assert server.task_get(t["slug"])["assignee"] == "filled-in"


@requires_omnigraph
def test_update_task_default_if_missing_never_overrides_an_explicit_change(server):
    from witan import server as srv

    t = server.task_create(title="explicit wins", description="x")

    srv._update_task(
        t["slug"],
        {"status": "in_progress", "assignee": "explicit"},
        default_if_missing={"assignee": lambda: "should-not-be-used"},
    )

    assert server.task_get(t["slug"])["assignee"] == "explicit"


@requires_omnigraph
def test_unleased_recent_in_progress_is_not_ready_or_claimable(server):
    """A task moved to in_progress with no assignee on record (e.g. a legacy row
    written before task_update stamped claimed_at) must still read as held while
    recently touched — not as free just because nobody can be named as holder."""
    from witan import server as srv

    t = server.task_create(title="ghost claim", description="x")
    srv._update_task(t["slug"], {"status": "in_progress", "claimed_at": None})
    node = server.task_get(t["slug"])
    assert node["assignee"] is None
    assert node["claimed_at"] is None

    assert t["slug"] not in {r["slug"] for r in server.task_ready()}

    c = server.task_claim(t["slug"], assignee="agentB")
    assert c["claimed"] is False
    # held_by must be a stable placeholder, not None — a null held_by is
    # ambiguous to API consumers (not held vs. held by an unknown holder).
    assert c["held_by"] == srv._UNKNOWN_HOLDER


@requires_omnigraph
def test_parallel_sessions_of_one_person_do_not_share_a_claim(server, monkeypatch):
    """The silent double-claim: two agent sessions run by the same human used to
    both be told ``claimed: True`` for one task.

    ``assignee`` defaulted to the bare identity, so ``current_holder != holder``
    was False for the second session, the contention branch never ran, and the
    write went through as a *renewal* of the first session's lease. Neither side
    saw a signal. The holder is now qualified with $CLAUDE_SESSION_ID, so the
    second session hits the ordinary held-by-someone-else path.
    """
    from witan import server as srv

    t = server.task_create(title="two sessions", description="x")

    monkeypatch.setenv("CLAUDE_SESSION_ID", "aaaaaaaa-1111-2222-3333-444444444444")
    first = server.task_claim(t["slug"])
    assert first["claimed"] is True
    assert first["assignee"] == (
        f"{srv._current_author()}"
        f"#{srv._session_suffix('aaaaaaaa-1111-2222-3333-444444444444')}"
    )

    monkeypatch.setenv("CLAUDE_SESSION_ID", "bbbbbbbb-5555-6666-7777-888888888888")
    second = server.task_claim(t["slug"])
    assert second["claimed"] is False
    assert second["reason"] == "held"
    assert second["held_by"] == first["assignee"]

    # …and the first session's claim is intact, not renewed under the second.
    assert server.task_get(t["slug"])["assignee"] == first["assignee"]

    # The same session re-claiming is still an idempotent renewal.
    monkeypatch.setenv("CLAUDE_SESSION_ID", "aaaaaaaa-1111-2222-3333-444444444444")
    assert server.task_claim(t["slug"])["claimed"] is True


@requires_omnigraph
def test_a_session_renews_a_bare_claim_its_person_made(server, monkeypatch):
    """``witan task run`` claims before launch, with no session id to give.

    The launched agent then renews with its own session id, as the witan-task
    skill says to, and was refused with ``held`` by its own claim. A bare
    holder is the same person's, so the renewal goes through, takes the
    qualified holder, and is neither a steal nor a first claim.
    """
    from witan import server as srv

    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    t = server.task_create(title="launched by task run", description="x")
    bare = server.task_claim(t["slug"])
    assert bare["assignee"] == srv._current_author()

    renewed = server.task_claim(t["slug"], session_id="launched-session")

    assert renewed["claimed"] is True
    assert renewed["stole"] is False
    assert "memories" not in renewed
    assert renewed["assignee"] == srv._claim_holder(session_id="launched-session")
    assert server.task_get(t["slug"])["assignee"] == renewed["assignee"]

    # Once qualified, another session of the same person is refused again.
    other = server.task_claim(t["slug"], session_id="another-session")
    assert other["claimed"] is False
    assert other["held_by"] == renewed["assignee"]


@pytest.mark.parametrize(
    ("current", "holder", "identity", "own"),
    [
        ("alice", "alice#aaaaaaaa", "alice", True),  # task run's bare claim
        ("alice#aaaaaaaa", "alice#aaaaaaaa", "alice", True),  # plain renewal
        ("alice#aaaaaaaa", "alice#bbbbbbbb", "alice", False),  # another session
        ("alice#aaaaaaaa", "alice", "alice", False),  # bare caller, qualified claim
        ("bob", "alice#aaaaaaaa", "alice", False),  # another person
        (None, "alice#aaaaaaaa", "alice", False),  # holder unknown
        # An identity that itself ends in `#...` must not read as a session:
        # `alice#ops` is not `alice`, and its own bare claim is still its own.
        ("alice", "alice#ops", "alice#ops", False),
        ("alice#ops", "alice#ops#aaaaaaaa", "alice#ops", True),
        # An explicit assignee passes no identity and stays an exact match.
        ("ci-runner", "ci-runner#7", None, False),
        ("ci-runner", "ci-runner", None, True),
    ],
)
def test_own_claim_holder_shapes(current, holder, identity, own):
    from witan import server as srv

    assert srv._own_claim(current, holder, identity) is own


@requires_omnigraph
def test_a_bare_claim_by_another_person_is_still_held(server, monkeypatch):
    """Only the person's own bare claim gives way, not anyone's."""
    t = server.task_create(title="someone else's bare claim", description="x")
    server.task_claim(t["slug"], assignee="someone-else")

    result = server.task_claim(t["slug"], session_id="my-session")

    assert result["claimed"] is False
    assert result["held_by"] == "someone-else"


@requires_omnigraph
def test_caller_supplied_session_id_beats_the_server_environment(server, monkeypatch):
    """The deployed case: the server's own environment has no session id.

    A pod's env is `WITAN_*`/`KUBERNETES_*` and nothing else — it is not a
    child of the agent, so it never sees $CLAUDE_SESSION_ID. Reading the
    variable server-side therefore qualified nothing for any remote caller, and
    two of one person's concurrent sessions collided exactly as before. The id
    has to arrive as an argument; the environment is only the local-stdio
    fallback.
    """
    from witan import server as srv

    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)  # a deployed pod
    t = server.task_create(title="deployed claim", description="x")

    first = server.task_claim(t["slug"], session_id="11111111-aaaa")
    assert first["claimed"] is True
    assert first["assignee"] == (
        f"{srv._current_author()}#{srv._session_suffix('11111111-aaaa')}"
    )

    second = server.task_claim(t["slug"], session_id="22222222-bbbb")
    assert second["claimed"] is False
    assert second["held_by"] == first["assignee"]

    # An explicit assignee still outranks both sources.
    assert (
        server.task_claim(
            t["slug"], assignee="ci-worker", session_id="333", force=True
        )["assignee"]
        == "ci-worker"
    )


@requires_omnigraph
def test_session_ids_sharing_a_prefix_get_different_holders(server, monkeypatch):
    """Claude Code's session-URL form all starts with the literal ``session_``.

    The qualifier used to be the first 8 characters of the id, which is the
    whole of that prefix and none of what follows — so every caller passing an
    id of that shape claimed as ``<identity>#session_``, the
    ``current_holder != holder`` test went False, and the second session
    silently renewed the first's lease while being told ``claimed: True``. The
    qualifier is a digest of the entire id now, so the shared prefix carries no
    weight.
    """
    from witan import server as srv

    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    t = server.task_create(title="prefixed session ids", description="x")

    first = server.task_claim(t["slug"], session_id="session_01NFADvkst516nGYnrkHMHuD")
    second = server.task_claim(t["slug"], session_id="session_01PQRSTuvw987zYXwvuTSRQ")

    assert first["claimed"] is True
    assert srv._is_qualified(first["assignee"])
    assert second["claimed"] is False
    assert second["reason"] == "held"
    assert second["held_by"] == first["assignee"]

    # Both qualify, and to different sessions — not to the shared prefix.
    holders = {
        srv._claim_holder(session_id=sid)
        for sid in (
            "session_01NFADvkst516nGYnrkHMHuD",
            "session_01PQRSTuvw987zYXwvuTSRQ",
        )
    }
    assert len(holders) == 2
    assert all(srv._is_qualified(h) for h in holders)

    # The person is still readable off either one.
    assert {srv._holder_identity(h) for h in holders} == {srv._current_author()}


def test_holder_qualifier_survives_rich_rendering(monkeypatch):
    """The qualifier is printed straight into a rich console by the task CLI.

    The first cut used ``"<identity> [<session>]"``, and rich read ``[aaaaaaaa]``
    as a style tag and dropped it — so both sessions rendered as the bare
    identity again, exactly the indistinguishability the qualifier removes, at
    the one place a human actually reads it. No markup-significant characters.
    """
    import io

    from rich.console import Console

    from witan import server as srv

    monkeypatch.setenv("CLAUDE_SESSION_ID", "aaaaaaaa-1111-2222-3333-444444444444")
    holder = srv._claim_holder()
    qualifier = srv._session_suffix("aaaaaaaa-1111-2222-3333-444444444444")
    assert qualifier  # an empty one would make both assertions below vacuous
    assert qualifier in holder

    buf = io.StringIO()
    Console(file=buf, width=200, no_color=True).print(holder)
    assert qualifier in buf.getvalue()


@requires_omnigraph
def test_holder_without_session_id_is_the_bare_identity(server, monkeypatch):
    """No $CLAUDE_SESSION_ID means one session, so the holder stays exactly what
    older stores already hold — no qualifier, nothing to migrate."""
    from witan import server as srv

    monkeypatch.delenv("CLAUDE_SESSION_ID", raising=False)
    t = server.task_create(title="no session", description="x")
    assert server.task_claim(t["slug"])["assignee"] == srv._current_author()


@requires_omnigraph
def test_assignee_filters_match_a_person_across_their_sessions(server, monkeypatch):
    """The filter's own precision decides its scope.

    An unqualified filter means the person and must span their sessions; a
    qualified one names a single session and must NOT widen back to the person.
    Two sessions each hold a task here — with only one, an over-wide qualified
    filter still returns the right row and the test passes for the wrong
    reason, which is exactly how the first version of this shipped.
    """
    from witan import server as srv

    me = srv._current_author()

    monkeypatch.setenv("CLAUDE_SESSION_ID", "cccccccc-9999-0000-1111-222222222222")
    mine_c = server.task_create(title="held by session c", description="x")
    claimed_c = server.task_claim(mine_c["slug"])

    monkeypatch.setenv("CLAUDE_SESSION_ID", "eeee0000-9999-0000-1111-222222222222")
    mine_e = server.task_create(title="held by session e", description="x")
    claimed_e = server.task_claim(mine_e["slug"])

    assert claimed_c["assignee"] != claimed_e["assignee"]

    # Unqualified: the person, across both sessions.
    by_person = {r["slug"] for r in server.task_list(assignee=me)}
    assert {mine_c["slug"], mine_e["slug"]} <= by_person

    # Qualified: that one session, and not the person's other one.
    by_session_c = {r["slug"] for r in server.task_list(assignee=claimed_c["assignee"])}
    assert mine_c["slug"] in by_session_c
    assert mine_e["slug"] not in by_session_c

    # Someone else's filter must not pick either up.
    others = {r["slug"] for r in server.task_list(assignee="agentZ")}
    assert not ({mine_c["slug"], mine_e["slug"]} & others)


@requires_omnigraph
def test_release_accepts_another_session_of_the_same_person(server, monkeypatch):
    """Releasing a claim your other session took is not a steal — same person,
    different session — so it must not require force."""
    monkeypatch.setenv("CLAUDE_SESSION_ID", "dddddddd-0000-0000-0000-000000000000")
    t = server.task_create(title="handover", description="x")
    server.task_claim(t["slug"])

    monkeypatch.setenv("CLAUDE_SESSION_ID", "eeeeeeee-0000-0000-0000-000000000000")
    assert server.task_release(t["slug"])["released"] is True
    assert server.task_get(t["slug"])["assignee"] is None

    # A different person still needs force, and is told so.
    server.task_claim(t["slug"], assignee="agentA")
    refused = server.task_release(t["slug"], assignee="agentB")
    assert refused["released"] is False
    assert "--force" in refused["remedy"]


@requires_omnigraph
def test_close_refuses_a_live_claim_by_someone_else(server):
    """A worker whose task was taken over must not close the new holder's work,
    or unblock its dependents, when it finishes late."""
    t = server.task_create(title="taken over", description="x")
    dep = server.task_create(title="after", description="x", blocked_by=[t["slug"]])
    server.task_claim(t["slug"], assignee="agentA")
    before = server.task_get(t["slug"])

    refused = server.task_close(t["slug"], resolution="late")
    assert refused["closed"] is False
    assert refused["reason"] == "held"
    assert refused["held_by"] == "agentA"
    assert f"witan task close {t['slug']} --force" in refused["remedy"]
    assert server.task_get(t["slug"]) == before
    assert server.task_get(dep["slug"])["status"] == "blocked"

    closed = server.task_close(t["slug"], resolution="forced", force=True)
    assert closed["status"] == "closed"
    assert closed["resolution"] == "forced"
    assert server.task_get(dep["slug"])["status"] == "open"


@requires_omnigraph
def test_task_update_close_is_refused_the_same_way(server):
    """`task_update(status="closed")` reaches the same transition, so it gets the
    same check rather than being a one-call way around it."""
    t = server.task_create(title="taken over", description="x")
    server.task_claim(t["slug"], assignee="agentA")
    before = server.task_get(t["slug"])

    refused = server.task_update(t["slug"], status="closed", priority="p0")
    assert refused["closed"] is False
    assert refused["held_by"] == "agentA"
    assert (
        f"witan task update {t['slug']} --status closed --force" in (refused["remedy"])
    )
    assert server.task_get(t["slug"]) == before

    # Other edits to someone else's claimed task are not this check's business.
    assert server.task_update(t["slug"], priority="p0")["priority"] == "p0"

    closed = server.task_update(t["slug"], status="closed", force=True)
    assert closed["status"] == "closed"


@requires_omnigraph
def test_close_accepts_a_claim_of_the_same_person(server, monkeypatch):
    """The reconcile step closes tasks its own earlier sessions held. Any session
    of the closer's identity, its bare claim, or a claim made under an explicit
    name the closer passes, closes without force."""
    from witan import server as srv

    monkeypatch.setenv("CLAUDE_SESSION_ID", "dddddddd-0000-0000-0000-000000000000")
    other_session = server.task_create(title="other session", description="x")
    server.task_claim(other_session["slug"])
    bare = server.task_create(title="bare", description="x")
    server.task_claim(bare["slug"], assignee=srv.cfg.author)
    named = server.task_create(title="named", description="x")
    server.task_claim(named["slug"], assignee="agentA")

    monkeypatch.setenv("CLAUDE_SESSION_ID", "eeeeeeee-0000-0000-0000-000000000000")
    assert server.task_close(other_session["slug"])["status"] == "closed"
    assert server.task_close(bare["slug"])["status"] == "closed"
    assert server.task_close(named["slug"], assignee="agentA")["status"] == "closed"


@requires_omnigraph
def test_close_accepts_an_expired_lease(server, monkeypatch):
    from witan import readiness

    monkeypatch.setattr(readiness, "claim_lease_seconds", lambda: -1)
    t = server.task_create(title="abandoned", description="x")
    server.task_claim(t["slug"], assignee="agentA")

    assert server.task_close(t["slug"])["status"] == "closed"


@requires_omnigraph
def test_refused_claim_names_a_way_out(server):
    """A refusal that only names the holder is a dead end — especially when
    there is no holder to name. Every refusal carries the recovery command."""
    from witan import server as srv

    t = server.task_create(title="stuck", description="x")
    srv._update_task(t["slug"], {"status": "in_progress", "claimed_at": None})

    refused = server.task_claim(t["slug"], assignee="agentB")
    assert refused["claimed"] is False
    assert refused["held_by"] == srv._UNKNOWN_HOLDER
    remedy = refused["remedy"]
    assert f"witan task claim {t['slug']} --force" in remedy
    assert f"witan task release {t['slug']} --force" in remedy

    # And the way out actually works.
    assert (
        server.task_claim(t["slug"], assignee="agentB", force=True)["claimed"] is True
    )


@requires_omnigraph
def test_refused_claim_remedy_reports_when_the_lease_lapses(server):
    """The third way out is simply waiting, so the refusal says until when."""
    t = server.task_create(title="leased", description="x")
    server.task_claim(t["slug"], assignee="agentA")

    refused = server.task_claim(t["slug"], assignee="agentB")
    assert "held by agentA" in refused["remedy"]
    assert "lease lapses at" in refused["remedy"]


@requires_omnigraph
def test_a_claim_reports_the_default_lease(server):
    t = server.task_create(title="leased", description="x")
    assert server.task_claim(t["slug"], assignee="agentA")["lease_seconds"] == 3600


@requires_omnigraph
def test_a_claim_reports_and_enforces_the_configured_lease(server, monkeypatch):
    """A runner renews on a schedule derived from the lease the claim reports,
    so the claim must report the same length readiness enforces."""
    from datetime import UTC, datetime, timedelta

    from witan import readiness
    from witan import server as srv
    from witan_core.timeutil import parse_timestamp

    monkeypatch.setattr(readiness, "claim_lease_seconds", lambda: 7200)

    t = server.task_create(title="two hours", description="x")
    claim = server.task_claim(t["slug"], assignee="agentA")
    assert claim["lease_seconds"] == 7200

    # Ninety minutes in, the claim has lapsed under the old one-hour lease but
    # not under this one: still held, not ready, refused to another holder.
    started = datetime.now(UTC) - timedelta(minutes=90)
    srv._update_task(
        t["slug"], {"claimed_at": started.isoformat(timespec="milliseconds")}
    )
    assert t["slug"] not in {r["slug"] for r in server.task_ready()}
    refused = server.task_claim(t["slug"], assignee="agentB")
    assert refused["claimed"] is False
    # Rebuilt from the stored stamp, which the store may re-serialize.
    stored = parse_timestamp(server.task_get(t["slug"])["claimed_at"])
    lapses_at = (stored + timedelta(seconds=7200)).isoformat()
    assert f"lease lapses at {lapses_at}" in refused["remedy"]


@requires_omnigraph
def test_unleased_stale_in_progress_is_still_reclaimable(server, monkeypatch):
    """The abandonment recovery path must not regress: an in_progress task with
    no claimed_at whose updated_at is older than the lease window is genuinely
    abandoned and must resurface as ready/claimable."""
    from witan import readiness
    from witan import server as srv

    monkeypatch.setattr(readiness, "claim_lease_seconds", lambda: -1)

    t = server.task_create(title="abandoned ghost", description="x")
    srv._update_task(t["slug"], {"status": "in_progress", "claimed_at": None})

    assert t["slug"] in {r["slug"] for r in server.task_ready()}
    c = server.task_claim(t["slug"], assignee="agentB")
    assert c["claimed"] is True


# ── Fenced task writes: claims and every other read-merge-write ─────────
#
# Every `_update_task` write states the commit its own read was served at, so
# most of these inject a rival write between that read and the write and let
# the real store (the CLI's `--if-commit`) refuse the stale one. Fakes inject
# once and then delegate, so the rival's own writes go through them unchanged.


def _no_pause(_attempt):
    """Stand-in for ``_task_write_pause``: the backoff is about attempt count,
    not real time."""


def _rival_claim(srv, slug: str, holder: str = "agentB") -> None:
    srv._update_task(
        slug,
        {"status": "in_progress", "assignee": holder, "claimed_at": srv.now_iso()},
    )


def _after_first_read(srv, monkeypatch, rival) -> dict:
    """Run ``rival`` right after the next fenced read, so the write that read
    is fenced on a head the rival has already moved. ``state["conflicts"]``
    counts the refusals `_update_task` re-read on (one pause per refusal), on
    either write path: a single `change` or a composed `change_many` batch."""
    real_read = srv.client.read_with_commit
    state = {"injected": False, "conflicts": 0}

    def read_then_rival(*args, **kwargs):
        result = real_read(*args, **kwargs)
        if not state["injected"]:
            state["injected"] = True
            rival()
        return result

    def count_refusal(_attempt):
        state["conflicts"] += 1

    monkeypatch.setattr(srv.client, "read_with_commit", read_then_rival)
    monkeypatch.setattr(srv, "_task_write_pause", count_refusal)
    return state


@requires_omnigraph
def test_claim_conflict_reports_lost_race_without_clobber(server, monkeypatch):
    """agentA's claim write conflicts because agentB's claim landed first. The
    retry's own read finds agentB, so agentA reports ``lost_race`` and leaves
    agentB's claim intact rather than re-applying its own."""
    from witan import graph as graph_mod
    from witan import server as srv

    t = server.task_create(title="contended", description="x")
    real_change = srv.client.change
    calls = {"n": 0}

    def rival_then_conflict(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            _rival_claim(srv, t["slug"])
            raise graph_mod.OmnigraphConflict("stale view")
        return real_change(*args, **kwargs)

    monkeypatch.setattr(srv.client, "change", rival_then_conflict)
    monkeypatch.setattr(srv, "_task_write_pause", _no_pause)

    res = server.task_claim(t["slug"], assignee="agentA")
    assert res["claimed"] is False
    assert res["reason"] == "lost_race"
    assert res["held_by"] == "agentB"
    # Our refused write, then the rival's. No retry of ours.
    assert calls["n"] == 2
    assert server.task_get(t["slug"])["assignee"] == "agentB"


@requires_omnigraph
def test_claim_decides_on_the_row_it_fences_on(server, monkeypatch):
    """A rival claims after `task_claim`'s first read but before the read its
    write is fenced on. That fenced read is where claimability is decided, so
    agentA reports ``lost_race`` and writes nothing. Deciding on the first read
    instead wrote agentA's claim over agentB's with a precondition that held,
    and both callers were told they had the task."""
    from witan import server as srv

    t = server.task_create(title="claimed-in-between", description="x")
    real_read = srv.client.read_with_commit
    real_change = srv.client.change
    state = {"injected": False, "writes": 0}

    def rival_then_read(*args, **kwargs):
        if not state["injected"]:
            state["injected"] = True
            _rival_claim(srv, t["slug"])
        return real_read(*args, **kwargs)

    def counting_change(*args, **kwargs):
        state["writes"] += 1
        return real_change(*args, **kwargs)

    monkeypatch.setattr(srv.client, "read_with_commit", rival_then_read)
    monkeypatch.setattr(srv.client, "change", counting_change)

    res = server.task_claim(t["slug"], assignee="agentA")

    assert res["claimed"] is False
    assert res["reason"] == "lost_race"
    assert res["held_by"] == "agentB"
    assert state["writes"] == 1, "only the rival's claim may be written"
    assert server.task_get(t["slug"])["assignee"] == "agentB"


@requires_omnigraph
def test_claim_fenced_on_a_moved_head_is_refused_by_the_store(server, monkeypatch):
    """A rival commits between the fenced read and agentA's write. Nothing is
    stubbed on the write path: the real store refuses the stale precondition,
    and the retry's own read finds agentB holding the task."""
    from witan import server as srv

    t = server.task_create(title="fenced-on-a-moved-head", description="x")
    state = _after_first_read(srv, monkeypatch, lambda: _rival_claim(srv, t["slug"]))

    res = server.task_claim(t["slug"], assignee="agentA")

    assert state["conflicts"] == 1, "the store did not refuse the stale precondition"
    assert res["claimed"] is False
    assert res["reason"] == "lost_race"
    assert res["held_by"] == "agentB"
    assert server.task_get(t["slug"])["assignee"] == "agentB"


@requires_omnigraph
def test_a_stale_task_update_does_not_revert_a_granted_claim(server, monkeypatch):
    """The sequence review reproduced against the unfenced write: X's
    `task_update` reads the open row, A's claim is granted, X's full-row write
    lands with the pre-claim status/assignee/claimed_at, and B is then granted
    the same task. X's write is fenced on its read now, so the store refuses
    it, the retry merges X's edit over the claimed row, and B is refused."""
    from witan import server as srv

    t = server.task_create(title="edited-while-claimed", description="x")
    granted = {}

    def a_claims():
        granted["a"] = server.task_claim(t["slug"], assignee="agentA")

    state = _after_first_read(srv, monkeypatch, a_claims)

    updated = server.task_update(t["slug"], description="edited")

    assert granted["a"]["claimed"] is True
    assert state["conflicts"] == 1, "X's stale write was not refused"
    assert updated["description"] == "edited"
    assert updated["status"] == "in_progress"
    assert updated["assignee"] == "agentA"
    assert updated["claimed_at"] is not None

    b = server.task_claim(t["slug"], assignee="agentB")
    assert b["claimed"] is False
    assert b["held_by"] == "agentA"


@requires_omnigraph
def test_a_stale_parent_link_is_fenced_with_its_edge(server, monkeypatch):
    """`task_update(parent=…)` writes the row and the ParentOf edge in one
    commit. That batch is fenced too: a claim landing after its read refuses
    the whole commit, and the retry writes both over the claimed row."""
    from witan import server as srv

    epic = server.task_create(title="epic", description="x", type="epic")
    t = server.task_create(title="child-while-claimed", description="x")
    state = _after_first_read(srv, monkeypatch, lambda: _rival_claim(srv, t["slug"]))

    updated = server.task_update(t["slug"], parent=epic["slug"])

    assert state["conflicts"] == 1
    assert updated["parent_slug"] == epic["slug"]
    assert updated["assignee"] == "agentB"
    assert updated["status"] == "in_progress"
    children = srv.client.read("read.gq", "parent_of_to_slugs", {"from": epic["slug"]})
    assert [r["slug"] for r in children] == [t["slug"]]


@requires_omnigraph
def test_release_is_checked_on_the_row_it_is_fenced_on(server, monkeypatch):
    """agentA releases, but agentB took the task over after agentA's read. The
    stale release is refused by the store and the retry's read says agentB
    holds it, so agentA is refused rather than releasing agentB's claim."""
    from witan import server as srv

    t = server.task_create(title="released-after-a-steal", description="x")
    assert server.task_claim(t["slug"], assignee="agentA")["claimed"] is True
    state = _after_first_read(
        srv,
        monkeypatch,
        lambda: server.task_claim(t["slug"], assignee="agentB", force=True),
    )

    res = server.task_release(t["slug"], assignee="agentA")

    assert state["conflicts"] == 1
    assert res["released"] is False
    assert res["held_by"] == "agentB"
    assert server.task_get(t["slug"])["assignee"] == "agentB"


@requires_omnigraph
def test_claim_consecutive_conflicts_stay_surfaced_no_clobber(server, monkeypatch):
    """Two conflicts in a row must both be re-read, never fall back to a blind
    retry, which could clobber a rival that commits during the second
    attempt."""
    from witan import graph as graph_mod
    from witan import server as srv

    t = server.task_create(title="twice-contended", description="x")
    real_change = srv.client.change
    raised = {"n": 0}

    def flaky_change(*args, **kwargs):
        if raised["n"] == 0:
            raised["n"] = 1
            raise graph_mod.OmnigraphConflict("stale view")
        if raised["n"] == 1:
            # On the second attempt a rival wins before our write conflicts.
            raised["n"] = 2
            _rival_claim(srv, t["slug"])
            raise graph_mod.OmnigraphConflict("stale view")
        return real_change(*args, **kwargs)

    monkeypatch.setattr(srv.client, "change", flaky_change)
    monkeypatch.setattr(srv, "_task_write_pause", _no_pause)

    res = server.task_claim(t["slug"], assignee="agentA")
    assert res["claimed"] is False
    assert res["reason"] == "lost_race"
    assert res["held_by"] == "agentB"
    assert server.task_get(t["slug"])["assignee"] == "agentB"


@requires_omnigraph
@pytest.mark.parametrize("status", ["closed", "blocked"])
def test_claim_conflict_does_not_resurrect_a_finished_task(server, monkeypatch, status):
    """A close (or block) committed during the retry window must not be
    reverted to in_progress by the next attempt. `_update_task`'s merge sets
    `status` from `claim` regardless of the row, so the retry's `require`
    is what refuses before anything is written. Review finding on the PR for
    tk-task-claim-exhausts-its-3-attempt-no-backoff-cas-674414."""
    from witan import graph as graph_mod
    from witan import server as srv

    t = server.task_create(title=f"{status}-mid-claim", description="x")
    real_change = srv.client.change
    calls = {"n": 0}

    def finish_then_conflict(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            srv._update_task(t["slug"], {"status": status})
            raise graph_mod.OmnigraphConflict("stale view")
        return real_change(*args, **kwargs)

    monkeypatch.setattr(srv.client, "change", finish_then_conflict)
    monkeypatch.setattr(srv, "_task_write_pause", _no_pause)

    res = server.task_claim(t["slug"], assignee="agentA")

    assert res == {"slug": t["slug"], "claimed": False, "reason": status}
    # Our refused write, then the rival's. The retry wrote nothing.
    assert calls["n"] == 2
    assert server.task_get(t["slug"])["status"] == status


@requires_omnigraph
def test_claim_exhausted_conflicts_report_contention_not_raise(server, monkeypatch):
    """Every attempt is refused by unrelated writes elsewhere on the graph and
    no rival ever holds the task. task_claim reports a structured
    ``{"claimed": false, "reason": "contention"}`` rather than leaking the raw
    conflict. See tk-task-claim-exhausts-its-3-attempt-no-backoff-cas-674414."""
    from witan import graph as graph_mod
    from witan import server as srv

    t = server.task_create(title="perpetually-contended", description="x")
    calls = {"n": 0}

    def always_conflict(*args, **kwargs):
        calls["n"] += 1
        raise graph_mod.OmnigraphConflict(
            "write authority 'table_head:node:Task' changed during preparation"
        )

    monkeypatch.setattr(srv.client, "change", always_conflict)
    monkeypatch.setattr(srv, "_task_write_pause", _no_pause)

    res = server.task_claim(t["slug"], assignee="agentA")

    assert res["claimed"] is False
    assert res["reason"] == "contention"
    assert calls["n"] == srv._TASK_WRITE_MAX_ATTEMPTS
    # left exactly as it started, not half-claimed
    assert server.task_get(t["slug"])["status"] == "open"


@requires_omnigraph
def test_claim_exhausted_by_a_rival_reports_who_holds_it(server, monkeypatch):
    """When the write that refused the last attempt was a rival's claim, the
    read after exhaustion says so: ``lost_race`` naming the holder, not
    ``contention``."""
    from witan import graph as graph_mod
    from witan import server as srv

    t = server.task_create(title="lost-on-the-last-attempt", description="x")
    real_change = srv.client.change
    state = {"ours": 0, "rival": False}

    def conflict_unless_rival(*args, **kwargs):
        if state["rival"]:
            return real_change(*args, **kwargs)
        state["ours"] += 1
        if state["ours"] == srv._TASK_WRITE_MAX_ATTEMPTS:
            state["rival"] = True
            _rival_claim(srv, t["slug"])
            state["rival"] = False
        raise graph_mod.OmnigraphConflict("stale view")

    monkeypatch.setattr(srv.client, "change", conflict_unless_rival)
    monkeypatch.setattr(srv, "_task_write_pause", _no_pause)

    res = server.task_claim(t["slug"], assignee="agentA")

    assert res["claimed"] is False
    assert res["reason"] == "lost_race"
    assert res["held_by"] == "agentB"


@requires_omnigraph
def test_a_non_claim_write_that_exhausts_its_attempts_raises(server, monkeypatch):
    """Other task writes have no structured refusal to give, so exhaustion is
    a `WriteContention` (a refusal, nothing written) rather than a raw
    conflict."""
    from witan import graph as graph_mod
    from witan import server as srv
    from witan_core.omnigraph import WriteContention

    t = server.task_create(title="edit-under-load", description="x")

    def always_conflict(*args, **kwargs):
        raise graph_mod.OmnigraphConflict("stale view")

    monkeypatch.setattr(srv.client, "change", always_conflict)
    monkeypatch.setattr(srv, "_task_write_pause", _no_pause)

    with pytest.raises(WriteContention, match="Nothing was written"):
        server.task_update(t["slug"], description="edited")


@requires_omnigraph
def test_claim_retries_back_off_between_attempts(server, monkeypatch):
    """A retry after an unrelated conflict must wait, not immediately re-fire —
    back-to-back attempts have no chance against multi-second write
    contention. See tk-task-claim-exhausts-its-3-attempt-no-backoff-cas-674414."""
    from witan import graph as graph_mod
    from witan import server as srv

    t = server.task_create(title="briefly-contended", description="x")
    real_change = srv.client.change
    calls = {"n": 0}
    pauses = []

    def flaky_once(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise graph_mod.OmnigraphConflict("stale view")
        return real_change(*args, **kwargs)

    monkeypatch.setattr(srv.client, "change", flaky_once)
    monkeypatch.setattr(srv, "_task_write_pause", pauses.append)

    res = server.task_claim(t["slug"], assignee="agentA")

    assert res["claimed"] is True
    assert pauses == [1]


def test_task_write_backoff_is_jittered_and_capped():
    from witan import server as srv

    base = srv._TASK_WRITE_BACKOFF_BASE
    # attempt 1's backoff: base delay plus up to 10% jitter
    assert base <= srv._task_write_backoff(1) <= base * 1.1
    assert srv._task_write_backoff(50) == srv._TASK_WRITE_BACKOFF_CAP


@requires_omnigraph
def test_claim_states_the_precondition_from_its_own_read(server, monkeypatch):
    """★ THE INVARIANT THAT MAKES THE CAS MEAN ANYTHING.

    The token must be the one `_update_task` read the merged row at — not one
    from any earlier read — because `merged` is built from THAT snapshot. A
    token from a different read fences the wrong interval, which is worse than
    no precondition at all: it looks rigorous and guarantees nothing.
    """
    from witan import server as srv

    t = server.task_create(title="conditional", description="x")
    seen = {}
    real_read = srv.client.read_with_commit
    real_change = srv.client.change

    def spy_read(*args, **kwargs):
        rows, commit = real_read(*args, **kwargs)
        seen.setdefault("read_commit", commit)
        return rows, commit

    def spy_change(*args, if_commit=None, **kwargs):
        seen.setdefault("if_commit", if_commit)
        return real_change(*args, if_commit=if_commit, **kwargs)

    monkeypatch.setattr(srv.client, "read_with_commit", spy_read)
    monkeypatch.setattr(srv.client, "change", spy_change)

    server.task_claim(t["slug"], assignee="agentA")

    assert seen["if_commit"] is not None, "the claim write stated no precondition"
    assert seen["if_commit"] == seen["read_commit"]


@requires_omnigraph
def test_task_write_refuses_a_read_with_no_commit(server, monkeypatch):
    """Both transports report the read's commit on omnigraph 0.13. A read that
    does not leaves no precondition to state, and sending the write without
    one would make it unconditional, so it raises and writes nothing."""
    from witan import server as srv

    t = server.task_create(title="no-commit-read", description="x")
    real_read = srv.client.read_with_commit

    def read_without_commit(*args, **kwargs):
        rows, _ = real_read(*args, **kwargs)
        return rows, None

    def no_write(*args, **kwargs):
        raise AssertionError("an unconditional write was attempted")

    monkeypatch.setattr(srv.client, "read_with_commit", read_without_commit)
    monkeypatch.setattr(srv.client, "change", no_write)

    with pytest.raises(RuntimeError, match="graph_commit_id"):
        server.task_claim(t["slug"], assignee="agentA")
    with pytest.raises(RuntimeError, match="graph_commit_id"):
        server.task_update(t["slug"], description="edited")

    [row], _ = real_read("read.gq", "get_task", {"slug": t["slug"]})
    assert row["status"] == "open"
    assert row["description"] == "x"


def _refuse_task_rows(srv, monkeypatch, *slugs: str) -> None:
    """Make every `update_task` write of ``slugs`` conflict, as if unrelated
    writes refused each attempt. Other writes go through."""
    from witan import graph as graph_mod

    real_change = srv.client.change

    def refuse(query_file, name, params, *args, **kwargs):
        if name == "update_task" and params.get("slug") in slugs:
            raise graph_mod.OmnigraphConflict("write authority changed")
        return real_change(query_file, name, params, *args, **kwargs)

    monkeypatch.setattr(srv.client, "change", refuse)
    monkeypatch.setattr(srv, "_task_write_pause", _no_pause)


@requires_omnigraph
def test_close_keeps_sweeping_and_warns_when_a_dependent_runs_out(server, monkeypatch):
    """The close has committed before the sweep runs, so one dependent's
    exhausted reopen must not reach the caller as "nothing was written", and
    must not stop the other dependents being reopened."""
    from witan import server as srv

    blocker = server.task_create(title="blocker", description="x")
    stuck = server.task_create(title="stuck", description="x")
    freed = server.task_create(title="freed", description="x")
    server.task_link(blocker["slug"], stuck["slug"], kind="blocks")
    server.task_link(blocker["slug"], freed["slug"], kind="blocks")
    _refuse_task_rows(srv, monkeypatch, stuck["slug"])

    closed = server.task_close(blocker["slug"], resolution="done")

    assert closed["status"] == "closed"
    assert stuck["slug"] in closed["warning"]
    assert freed["slug"] not in closed["warning"]
    assert server.task_get(freed["slug"])["status"] == "open"
    assert server.task_get(stuck["slug"])["status"] == "blocked"
    # Still ready: every blocker is closed.
    assert stuck["slug"] in {t["slug"] for t in server.task_ready()}


@requires_omnigraph
def test_a_retried_close_keeps_its_closed_at(server):
    """A caller that saw an error after its close landed retries it. The retry
    must not move the close time."""
    t = server.task_create(title="closed-twice", description="x")
    first = server.task_close(t["slug"], resolution="done")

    again = server.task_close(t["slug"], resolution="done")

    assert again["closed_at"] == first["closed_at"]
    assert again["resolution"] == "done"


@requires_omnigraph
def test_unlink_parent_clears_a_parent_slug_left_by_an_exhausted_sync(
    server, monkeypatch
):
    """The edge delete commits before the `parent_slug` clear. When the clear
    runs out of attempts the edge is already gone, so a retry has no edge to
    remove and must still clear the field."""
    from witan import server as srv
    from witan_core.omnigraph import WriteContention

    epic = server.task_create(title="epic", description="x", type="epic")
    child = server.task_create(title="child", description="y", parent=epic["slug"])
    real_change = srv.client.change
    _refuse_task_rows(srv, monkeypatch, child["slug"])

    with pytest.raises(WriteContention):
        server.task_link(epic["slug"], child["slug"], kind="parent", remove=True)
    assert server.task_get(child["slug"])["parent_slug"] == epic["slug"]

    monkeypatch.setattr(srv.client, "change", real_change)
    retried = server.task_link(epic["slug"], child["slug"], kind="parent", remove=True)

    assert retried["removed"] is False
    assert server.task_get(child["slug"])["parent_slug"] is None


@requires_omnigraph
def test_claim_of_a_stale_blocked_task_reports_contention_on_its_reopen(
    server, monkeypatch
):
    """Claiming a task whose blockers are all closed reopens it first. When
    that reopen runs out of attempts the answer is ``contention`` (retry), not
    an error and not ``blocked``. Once the load is gone the claim goes through."""
    from witan import server as srv

    blocker = server.task_create(title="blocker", description="x")
    stale = server.task_create(title="stale-blocked", description="x")
    server.task_link(blocker["slug"], stale["slug"], kind="blocks")
    real_change = srv.client.change
    _refuse_task_rows(srv, monkeypatch, stale["slug"])
    server.task_close(blocker["slug"])
    assert server.task_get(stale["slug"])["status"] == "blocked"

    refused = server.task_claim(stale["slug"], assignee="agentA")

    assert refused["claimed"] is False
    assert refused["reason"] == "contention"

    monkeypatch.setattr(srv.client, "change", real_change)
    granted = server.task_claim(stale["slug"], assignee="agentA")
    assert granted["claimed"] is True


# ── Task comments ──────────────────────────────────────────────────


@requires_omnigraph
def test_comment_is_attributed_and_read_back_by_task_get(server):
    from witan import server as srv

    t = server.task_create(title="held work", description="the original premise")
    before = server.task_get(t["slug"])

    res = server.task_comment(slug=t["slug"], body="  your premise is wrong  ")
    assert res["commented"] is True
    assert res["slug"].startswith("tc-")
    assert res["author"] == srv.cfg.author

    after = server.task_get(t["slug"])
    assert [(c["author"], c["body"]) for c in after["comments"]] == [
        (srv.cfg.author, "your premise is wrong")
    ]
    # The task itself is untouched — including `updated_at`, which doubles as
    # the advisory-lease start for an in_progress task with no `claimed_at`.
    assert after["description"] == before["description"]
    assert after["updated_at"] == before["updated_at"]


@requires_omnigraph
def test_comments_come_back_oldest_first(server):
    t = server.task_create(title="threaded", description="x")
    for n in ("first", "second", "third"):
        server.task_comment(slug=t["slug"], body=n)
    assert [c["body"] for c in server.task_get(t["slug"])["comments"]] == [
        "first",
        "second",
        "third",
    ]


@requires_omnigraph
def test_comment_refuses_empty_text_and_unknown_task(server):
    t = server.task_create(title="real", description="x")

    blank = server.task_comment(slug=t["slug"], body="   \n  ")
    assert blank["commented"] is False
    assert "empty" in blank["reason"]

    missing = server.task_comment(slug="tk-nope-000000", body="hello")
    assert missing["commented"] is False
    assert "tk-nope-000000" in missing["reason"]

    assert server.task_get(t["slug"])["comments"] == []


@requires_omnigraph
def test_comments_are_scoped_to_their_own_task(server):
    a = server.task_create(title="task a", description="x")
    b = server.task_create(title="task b", description="x")
    server.task_comment(slug=a["slug"], body="about a")

    assert len(server.task_get(a["slug"])["comments"]) == 1
    assert server.task_get(b["slug"])["comments"] == []


#: A slug written before slugs came from the guard's text: it kept the email
#: address the guard redacted out of the body.
_LEAKY_SLUG = "tc-commit-re-authored-to-someone-example-com-e80375"


def _leaky_comment(task_slug: str, slug: str = _LEAKY_SLUG) -> dict:
    from witan import server as srv

    params = {
        "slug": slug,
        "task_slug": task_slug,
        "body": "commit re-authored to «redacted:email»",
        "author": "someone",
        "created_at": "2026-10-28T12:00:00Z",
        "screen_verdict": "clean",
        "screen_reason": None,
        "screen_version": "v1",
        "screen_digest": "abc",
    }
    srv.client.change("mutations.gq", "insert_task_comment", params)
    [stored] = srv.client.read("read.gq", "get_task_comment", {"slug": slug})
    return stored


@requires_omnigraph
def test_rekey_moves_a_comment_to_a_slug_from_its_stored_text(server):
    from witan import server as srv

    t = server.task_create(title="rekeyed", description="x")
    old = _leaky_comment(t["slug"])

    dry = server.task_comment_rekey(slug=_LEAKY_SLUG)
    assert dry["applied"] is False
    assert [c["slug"] for c in server.task_get(t["slug"])["comments"]] == [_LEAKY_SLUG]

    res = server.task_comment_rekey(slug=_LEAKY_SLUG, apply=True)
    assert res["applied"] is True
    assert res["new_slug"] == dry["new_slug"]
    assert res["new_slug"].startswith("tc-commit-re-authored-to-redacted-email-")
    assert "example" not in res["new_slug"]
    assert srv.client.read("read.gq", "get_task_comment", {"slug": _LEAKY_SLUG}) == []
    [moved] = srv.client.read("read.gq", "get_task_comment", {"slug": res["new_slug"]})
    assert {k: v for k, v in moved.items() if k != "slug"} == {
        k: v for k, v in old.items() if k != "slug"
    }
    [comment] = server.task_get(t["slug"])["comments"]
    assert comment["slug"] == res["new_slug"]
    assert comment["body"] == old["body"]


@requires_omnigraph
def test_rekey_finishes_a_move_that_died_before_its_delete(server, monkeypatch):
    from witan import server as srv

    t = server.task_create(title="half moved", description="x")
    _leaky_comment(t["slug"])
    real = srv.client.change

    def dies_on_delete(query_file, name, params, **kwargs):
        if name == "delete_task_comment":
            raise RuntimeError("connection lost")
        return real(query_file, name, params, **kwargs)

    monkeypatch.setattr(srv.client, "change", dies_on_delete)
    with pytest.raises(RuntimeError, match="connection lost"):
        server.task_comment_rekey(slug=_LEAKY_SLUG, apply=True)
    monkeypatch.setattr(srv.client, "change", real)
    # Both rows share created_at, so their order is not defined.
    slugs = {c["slug"] for c in server.task_get(t["slug"])["comments"]}
    [copy] = slugs - {_LEAKY_SLUG}
    assert _LEAKY_SLUG in slugs

    res = server.task_comment_rekey(slug=_LEAKY_SLUG, apply=True)
    assert res["new_slug"] == copy
    assert [c["slug"] for c in server.task_get(t["slug"])["comments"]] == [copy]


@requires_omnigraph
def test_rekey_leaves_a_comment_already_keyed_from_its_text(server):
    t = server.task_create(title="clean", description="x")
    made = server.task_comment(slug=t["slug"], body="plain text")

    res = server.task_comment_rekey(slug=made["slug"], apply=True)
    assert res["applied"] is False
    assert "already built" in res["reason"]
    assert [c["slug"] for c in server.task_get(t["slug"])["comments"]] == [made["slug"]]


@requires_omnigraph
def test_rekey_moves_a_slug_that_only_starts_like_its_text(server):
    t = server.task_create(title="prefixed", description="x")
    leaky = "tc-commit-re-authored-to-redacted-email-example-com-e80375"
    _leaky_comment(t["slug"], slug=leaky)

    res = server.task_comment_rekey(slug=leaky, apply=True)
    assert res["applied"] is True
    assert "example" not in res["new_slug"]
    assert [c["slug"] for c in server.task_get(t["slug"])["comments"]] == [
        res["new_slug"]
    ]


@requires_omnigraph
def test_rekey_writes_the_stored_body_not_the_slug_preview(server, monkeypatch):
    """The preview also replaces spans the guard would block, so writing it
    would let a write the guard refuses through."""
    from witan import server as srv

    t = server.task_create(title="blocked span", description="x")
    old = _leaky_comment(t["slug"])
    monkeypatch.setattr(srv, "_slug_text", lambda *_: "commit «redacted:secret»")

    res = server.task_comment_rekey(slug=_LEAKY_SLUG, apply=True)
    assert res["new_slug"].startswith("tc-commit-redacted-secret-")
    [comment] = server.task_get(t["slug"])["comments"]
    assert comment["body"] == old["body"]


@requires_omnigraph
def test_rekey_of_an_unknown_comment_writes_nothing(server):
    res = server.task_comment_rekey(slug="tc-nope-000000", apply=True)
    assert res["applied"] is False
    assert "no task comment" in res["error"]


@requires_omnigraph
def test_rekey_refuses_a_body_the_guard_could_not_scan(server, monkeypatch):
    from witan import server as srv

    t = server.task_create(title="unscannable", description="x")
    old = _leaky_comment(t["slug"])
    monkeypatch.setattr(srv, "_slug_text", lambda *_: srv.scan.enforce.UNSCANNED)

    res = server.task_comment_rekey(slug=_LEAKY_SLUG, apply=True)
    assert res["applied"] is False
    assert "could not scan" in res["error"]
    [comment] = server.task_get(t["slug"])["comments"]
    assert (comment["slug"], comment["body"]) == (_LEAKY_SLUG, old["body"])


@requires_omnigraph
def test_task_list_at_me_resolves_the_calling_identity(server):
    mine = server.task_create(title="mine", description="x")
    theirs = server.task_create(title="theirs", description="x")
    server.task_claim(mine["slug"])
    server.task_claim(theirs["slug"], assignee="someone-else")

    slugs = {t["slug"] for t in server.task_list(assignee="@me", status="in_progress")}
    assert slugs == {mine["slug"]}


@requires_omnigraph
def test_task_get_survives_a_store_without_the_comment_type(server, monkeypatch):
    """A deployed store provisioned before TaskComment answers `unknown node
    type`; that must cost the comments field, not the whole task read."""
    from witan import server as srv

    t = server.task_create(title="pre-migration", description="x")
    real_read = srv.client.read

    def read(query_file, query_name, params):
        if query_name == "list_task_comments":
            raise RuntimeError("unknown node type `TaskComment`")
        return real_read(query_file, query_name, params)

    monkeypatch.setattr(srv.client, "read", read)
    node = server.task_get(t["slug"])
    assert node["title"] == "pre-migration"
    assert node["comments"] == []


@requires_omnigraph
def test_comment_refuses_rather_than_reporting_a_write_that_did_not_happen(
    server, monkeypatch
):
    """A store with no TaskComment type makes the READ degrade to `[]`, which is
    indistinguishable from an uncommented task. The WRITE must not degrade the
    same way — reporting success for text that was never stored loses it."""
    from witan import server as srv

    t = server.task_create(title="pre-migration", description="x")

    def change(*args, **kwargs):
        raise RuntimeError("type error: T10: unknown node/edge type `TaskComment`")

    monkeypatch.setattr(srv.client, "change", change)
    res = server.task_comment(slug=t["slug"], body="this must not be lost silently")
    assert res["commented"] is False
    assert "witan migrate schema" in res["reason"]

    # Against a deployment the same refusal must not name a command the remote
    # CLI refuses (apply_schema is admin-only there).
    monkeypatch.setattr(srv, "_is_local_stdio", lambda: False)
    res = server.task_comment(slug=t["slug"], body="still not lost")
    assert res["commented"] is False
    assert "run `witan migrate schema`" not in res["reason"]
    assert "omnigraph-server image" in res["reason"]


@requires_omnigraph
def test_a_real_read_failure_is_not_mistaken_for_a_missing_comment_type(
    server, monkeypatch
):
    from witan import server as srv

    t = server.task_create(title="x", description="x")
    real_read = srv.client.read

    def read(query_file, query_name, params):
        if query_name == "list_task_comments":
            raise RuntimeError("connection refused")
        return real_read(query_file, query_name, params)

    monkeypatch.setattr(srv.client, "read", read)
    with pytest.raises(RuntimeError, match="connection refused"):
        server.task_get(t["slug"])


# ── first_claimed_at and the closed_at invariant (spec §3.6) ────────────────
#
# The retrospective timeline draws a `created_at -> closed_at` bar with a
# `first_claimed_at -> closed_at` segment inside it. Neither endpoint was
# trustworthy before this: `claimed_at` moves on every hourly lease renewal and
# is nulled by a release, and `closed_at` was merged as an ordinary field, so a
# release-to-closed produced no close time and a reopen kept a stale one.


@requires_omnigraph
def test_first_claim_stamps_first_claimed_at(server):
    t = server.task_create(title="fca", description="x")
    assert server.task_get(t["slug"])["first_claimed_at"] is None

    server.task_claim(t["slug"], assignee="agentA")

    node = server.task_get(t["slug"])
    assert node["first_claimed_at"] is not None
    assert node["first_claimed_at"] == node["claimed_at"]


@requires_omnigraph
def test_a_renewal_moves_the_lease_but_not_the_first_claim(server):
    """★ THE WHOLE REASON THIS FIELD EXISTS.

    `task_claim` rewrites `claimed_at` on every call, and the lease is an hour,
    so any task worked longer than that has already lost its first claim time.
    A renewal by the same holder is the common case, not an edge one.
    """
    t = server.task_create(title="renew", description="x")
    server.task_claim(t["slug"], assignee="agentA")
    first = server.task_get(t["slug"])

    server.task_claim(t["slug"], assignee="agentA")
    after = server.task_get(t["slug"])

    assert after["first_claimed_at"] == first["first_claimed_at"]
    assert after["claimed_at"] >= first["claimed_at"]


@requires_omnigraph
def test_a_release_clears_the_lease_but_not_the_first_claim(server):
    t = server.task_create(title="rel-fca", description="x")
    server.task_claim(t["slug"], assignee="agentA")
    claimed = server.task_get(t["slug"])["first_claimed_at"]

    server.task_release(t["slug"], assignee="agentA")

    node = server.task_get(t["slug"])
    assert node["claimed_at"] is None
    assert node["first_claimed_at"] == claimed


@requires_omnigraph
def test_a_reclaim_after_release_keeps_the_original_first_claim(server):
    """Work picked back up is still work that started when it started."""
    t = server.task_create(title="reclaim", description="x")
    server.task_claim(t["slug"], assignee="agentA")
    original = server.task_get(t["slug"])["first_claimed_at"]
    server.task_release(t["slug"], assignee="agentA")

    server.task_claim(t["slug"], assignee="agentB")

    assert server.task_get(t["slug"])["first_claimed_at"] == original


@requires_omnigraph
def test_first_claimed_at_survives_a_close_and_a_reopen(server):
    t = server.task_create(title="survive", description="x")
    server.task_claim(t["slug"], assignee="agentA")
    original = server.task_get(t["slug"])["first_claimed_at"]

    server.task_close(t["slug"], resolution="done")
    assert server.task_get(t["slug"])["first_claimed_at"] == original

    server.task_update(t["slug"], status="open")
    assert server.task_get(t["slug"])["first_claimed_at"] == original


@requires_omnigraph
def test_task_update_to_in_progress_stamps_first_claimed_at(server):
    """The other surface the spec names, not just `task_claim`."""
    t = server.task_create(title="upd-ip", description="x")

    server.task_update(t["slug"], status="in_progress", assignee="agentA")

    assert server.task_get(t["slug"])["first_claimed_at"] is not None


@requires_omnigraph
def test_release_to_closed_stamps_closed_at(server):
    """`task_release` takes a status, and `closed` is one of them.

    It used to write only status/assignee/claimed_at, so this produced a closed
    task carrying no close time at all — a bar with no end.
    """
    t = server.task_create(title="rel-closed", description="x")
    server.task_claim(t["slug"], assignee="agentA")

    server.task_release(t["slug"], assignee="agentA", status="closed")

    node = server.task_get(t["slug"])
    assert node["status"] == "closed"
    assert node["closed_at"] is not None


@requires_omnigraph
def test_reopening_clears_closed_at(server):
    """An open row carrying a close time is what made `closed_at` unreadable."""
    t = server.task_create(title="reopen", description="x")
    server.task_close(t["slug"], resolution="done")
    assert server.task_get(t["slug"])["closed_at"] is not None

    server.task_update(t["slug"], status="open")

    assert server.task_get(t["slug"])["closed_at"] is None


@requires_omnigraph
def test_an_edit_to_a_closed_task_keeps_its_close_time(server):
    """Deriving from status must not mean re-stamping on every unrelated write."""
    t = server.task_create(title="edit-closed", description="x")
    server.task_close(t["slug"], resolution="done")
    closed_at = server.task_get(t["slug"])["closed_at"]

    server.task_update(t["slug"], title="edited")

    assert server.task_get(t["slug"])["closed_at"] == closed_at


@requires_omnigraph
def test_reclaiming_a_reopened_task_clears_the_stale_close_time(server):
    """The other way back out of `closed`, since `task_claim` refuses one.

    `task_claim` will not take a closed task even with ``force`` (see
    ``test_claim_refuses_closed``), so reopening is a `task_update` first. The
    claim that follows must not leave the old close time on an in_progress row.
    """
    t = server.task_create(title="claim-reopens", description="x")
    server.task_close(t["slug"], resolution="done")
    server.task_update(t["slug"], status="open")

    server.task_claim(t["slug"], assignee="agentA")

    node = server.task_get(t["slug"])
    assert node["status"] == "in_progress"
    assert node["closed_at"] is None


# ── The legacy rows, which the API can no longer produce ────────────────────
#
# Both invariants have to hold for rows written BEFORE they held, because this
# change deliberately does not sweep them. These build such rows through the
# raw mutation, which is the only way past `_update_task` now.

_LEGACY_ROW = {
    "title": "legacy",
    "description": "",
    "repo": "https://github.com/mitodl/agent-kit",
    "type": "task",
    "status": "open",
    "priority": "p2",
    "project_slug": None,
    "parent_slug": None,
    "blocked_by": None,
    "assignee": None,
    "external_uri": None,
    "author": "tmacey@mit.edu",
    "symbol_refs": None,
    "tags": None,
    "created_at": "2026-09-01T00:00:00+00:00",
    "updated_at": "2026-09-01T00:00:00+00:00",
    "claimed_at": None,
}


def _legacy_task(slug, **fields):
    """Insert a Task straight through the mutation, bypassing `_update_task`."""
    from witan import server as srv

    srv.client.change(
        "mutations.gq", "insert_task", {"slug": slug, **_LEGACY_ROW, **fields}
    )


@requires_omnigraph
def test_closing_a_row_carrying_a_stale_close_time_stamps_the_transition(server):
    """An OPEN row can carry a `closed_at`: that is the bug being fixed.

    Closing it must date the close now, not at whatever the stale value says.
    Preserving the current value unconditionally would date the close before
    the work that led to it.
    """
    from witan import server as srv

    _legacy_task("tk-legacy-stale-close")
    srv.client.change(
        "mutations.gq",
        "update_task",
        {
            "slug": "tk-legacy-stale-close",
            "title": "legacy",
            "description": "",
            "type": "task",
            "status": "open",
            "priority": "p2",
            "repo": "https://github.com/mitodl/agent-kit",
            "project_slug": None,
            "parent_slug": None,
            "blocked_by": None,
            "assignee": None,
            "external_uri": None,
            "resolution": None,
            "symbol_refs": None,
            "tags": None,
            "closed_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-09-01T00:00:00+00:00",
            "claimed_at": None,
            "first_claimed_at": None,
        },
    )
    assert server.task_get("tk-legacy-stale-close")["closed_at"] is not None

    server.task_update("tk-legacy-stale-close", status="closed")

    closed_at = server.task_get("tk-legacy-stale-close")["closed_at"]
    assert closed_at is not None
    assert not closed_at.startswith("2026-01-01")


@requires_omnigraph
def test_releasing_to_in_progress_is_not_a_claim(server):
    """`task_release(status="in_progress")` nulls the lease, so it starts nothing."""
    _legacy_task("tk-release-to-ip", status="in_progress", assignee="agentA")

    server.task_release("tk-release-to-ip", assignee="agentA", status="in_progress")

    node = server.task_get("tk-release-to-ip")
    assert node["claimed_at"] is None
    assert node["first_claimed_at"] is None


@requires_omnigraph
def test_an_edit_does_not_backfill_first_claimed_at_from_an_old_lease(server):
    """The substitution this field exists to avoid.

    A row migrated from before the field has a `claimed_at` and no
    `first_claimed_at`. An unrelated edit merely copies that lease forward; it
    is not a claim, and treating it as one would invent a work start out of a
    value that means something else.
    """
    _legacy_task(
        "tk-migrated-in-progress",
        status="in_progress",
        assignee="agentA",
        claimed_at="2026-09-01T00:00:00+00:00",
    )

    server.task_update("tk-migrated-in-progress", title="edited")

    node = server.task_get("tk-migrated-in-progress")
    assert node["claimed_at"] == "2026-09-01T00:00:00"
    assert node["first_claimed_at"] is None


@requires_omnigraph
def test_claiming_a_migrated_row_sets_first_claimed_at_from_the_new_lease(server):
    """The same row, actually claimed: the new lease is the first claim on record."""
    _legacy_task(
        "tk-migrated-then-claimed",
        status="in_progress",
        assignee="agentA",
        claimed_at="2026-09-01T00:00:00+00:00",
    )

    server.task_claim("tk-migrated-then-claimed", assignee="agentA")

    node = server.task_get("tk-migrated-then-claimed")
    assert node["first_claimed_at"] == node["claimed_at"]
    assert not node["first_claimed_at"].startswith("2026-09-01")


@requires_omnigraph
def test_project_and_parent_listings_skip_repo_detection(server, monkeypatch):
    """The project/parent branches never read the detected repo, so they must
    not pay for detecting it, while an empty repo is still refused."""
    from witan import server as srv

    proj = server.workflow_project_create(title="P", description="d", phase="spec")
    epic = server.task_create(title="epic", description="x", type="epic")
    child = server.task_create(
        title="child", description="x", project_slug=proj["slug"], parent=epic["slug"]
    )

    def no_detect(**_):
        raise AssertionError("repo detection ran on a branch that ignores it")

    monkeypatch.setattr(srv.repo_module, "detect", no_detect)

    assert [t["slug"] for t in server.task_list(project_slug=proj["slug"])] == [
        child["slug"]
    ]
    assert [t["slug"] for t in server.task_list(parent=epic["slug"])] == [child["slug"]]
    assert [t["slug"] for t in server.task_ready(project_slug=proj["slug"])] == [
        child["slug"]
    ]
    for tool in (server.task_list, server.task_ready):
        with pytest.raises(ValueError, match="names no repo"):
            tool(repo="", project_slug=proj["slug"])
        with pytest.raises(ValueError, match="not both"):
            tool(repo="https://github.com/test/a", all_repos=True, project_slug="x")
