"""The task editor's adapter: what it sends, and how it reads the answers."""

from __future__ import annotations

from types import SimpleNamespace

from witan.tui import drafts
from witan.tui.service import TaskForm, TaskService, split_list, split_slugs


class FakeSrv:
    """Records every tool call; answers come from ``answers`` by tool name."""

    def __init__(self, task=None, by_slug=None, **answers):
        self.calls: list[tuple[str, dict]] = []
        self.task = task
        self.by_slug = by_slug or {}
        self.answers = answers
        for name in ("task_get", "task_create", "task_update", "task_link"):
            setattr(self, name, self._tool(name))

    def _tool(self, name):
        def call(**kwargs):
            self.calls.append((name, kwargs))
            if name == "task_get":
                return self.by_slug.get(kwargs.get("slug"), self.task)
            default = {"task_create": {"slug": "tk-new", "status": "open"}}.get(
                name, {"slug": kwargs.get("slug"), "status": "open"}
            )
            return self.answers.get(name, default)

        return call

    def named(self, name):
        return [kw for n, kw in self.calls if n == name]


TASK = {
    "slug": "tk-a",
    "title": "Old title",
    "description": "old body",
    "type": "task",
    "priority": "p2",
    "status": "open",
    "repo": "https://github.com/x/y",
    "tags": ["a"],
    "parent_slug": "tk-p",
    "blocked_by": ["tk-b1"],
    "updated_at": "T1",
}


def test_split_list_keeps_spaces_inside_a_tag():
    assert split_list("needs review, b ,,c") == ["needs review", "b", "c"]


def test_split_slugs_takes_commas_and_whitespace():
    assert split_slugs("tk-a, tk-b  tk-c,,") == ["tk-a", "tk-b", "tk-c"]


def test_a_tag_with_a_space_survives_the_form_round_trip():
    form = TaskForm.from_task({**TASK, "tags": ["needs review"]})
    assert split_list(", ".join(form.tags)) == ["needs review"]


def test_form_round_trips_a_task_and_json():
    form = TaskForm.from_task(TASK)
    assert form.parent == "tk-p" and form.blocked_by == ("tk-b1",)
    assert TaskForm.from_json(form.to_json()) == form


def test_form_validation():
    assert TaskForm().problems() == ["A title is required."]
    bad = TaskForm(title="t", type="nope", parent="p-1", blocked_by=("tk-ok", "x"))
    text = " ".join(bad.problems())
    assert "type must be one of" in text and "p-1" in text and "x" in text


def test_create_sends_the_form_and_reports_similar():
    srv = FakeSrv(
        task_create={"slug": "tk-n", "status": "open", "similar": [{"slug": "tk-s"}]}
    )
    form = TaskForm(
        title=" T ", description="body", tags=("a", "b"), blocked_by=("tk-1",)
    )
    result = TaskService(srv).create(form)
    assert result.ok and result.slug == "tk-n" and result.similar[0]["slug"] == "tk-s"
    (sent,) = srv.named("task_create")
    assert sent["title"] == "T" and sent["tags"] == ["a", "b"]
    assert sent["repo"] is None and sent["parent"] is None
    assert sent["blocked_by"] == ["tk-1"]


def test_create_invalid_form_never_calls_the_server():
    srv = FakeSrv()
    result = TaskService(srv).create(TaskForm())
    assert result.kind == "invalid" and not srv.calls


def test_create_surfaces_a_queued_write():
    srv = FakeSrv(
        task_create={"buffered": True, "journal_id": 7, "pending": 2, "note": "n"}
    )
    result = TaskService(srv).create(TaskForm(title="t"))
    assert result.kind == "queued" and result.ok and "journal entry 7" in result.message


def test_update_sends_only_changed_fields():
    srv = FakeSrv(task=TASK)
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task({**TASK, "title": "New title", "priority": "p0"})
    result = TaskService(srv).update("tk-a", base, form, base_updated_at="T1")
    assert result.kind == "saved"
    (sent,) = srv.named("task_update")
    assert sent == {"slug": "tk-a", "title": "New title", "priority": "p0"}
    assert not srv.named("task_link")


def test_update_with_no_changes_writes_nothing():
    srv = FakeSrv(task=TASK)
    base = TaskForm.from_task(TASK)
    assert TaskService(srv).update("tk-a", base, base, base_updated_at="T1").ok
    assert not srv.named("task_update")


def test_blank_assignee_and_repo_are_never_sent():
    service = TaskService(FakeSrv())
    base = TaskForm.from_task({**TASK, "assignee": "me"})
    cleared = TaskForm.from_task({**TASK, "assignee": "", "repo": ""})
    assert service.diff(base, cleared) == {}


def test_update_refuses_when_the_task_moved_since_load():
    srv = FakeSrv(task={**TASK, "updated_at": "T2"})
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task({**TASK, "title": "mine"})
    service = TaskService(srv)
    stale = service.update("tk-a", base, form, base_updated_at="T1")
    assert stale.kind == "stale" and not srv.named("task_update")
    forced = service.update("tk-a", base, form, base_updated_at="T1", overwrite=True)
    assert forced.kind == "saved" and srv.named("task_update")


def test_update_of_a_missing_task():
    result = TaskService(FakeSrv(task=None)).update(
        "tk-zz", TaskForm(title="t"), TaskForm(title="u")
    )
    assert result.kind == "missing"


def test_update_reports_a_refusal_and_stops():
    srv = FakeSrv(
        task=TASK,
        task_update={"closed": False, "held_by": "alice", "remedy": "use --force"},
    )
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task({**TASK, "status": "closed"})
    result = TaskService(srv).update("tk-a", base, form, base_updated_at="T1")
    assert result.kind == "refused" and "alice" in result.message
    assert not srv.named("task_link")


def test_reparenting_and_blockers_go_through_task_link():
    srv = FakeSrv(task=TASK)
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task(
        {**TASK, "parent_slug": "tk-q", "blocked_by": ["tk-b2", "tk-b3"]}
    )
    assert TaskService(srv).update("tk-a", base, form, base_updated_at="T1").ok
    assert srv.named("task_update")[0]["parent"] == "tk-q"
    links = srv.named("task_link")
    assert {
        "from_slug": "tk-p",
        "to_slug": "tk-a",
        "kind": "parent",
        "remove": True,
    } in links
    assert {
        "from_slug": "tk-b1",
        "to_slug": "tk-a",
        "kind": "blocks",
        "remove": True,
    } in links
    added = {
        kw["from_slug"] for kw in links if kw["kind"] == "blocks" and "remove" not in kw
    }
    assert added == {"tk-b2", "tk-b3"}


def test_clearing_the_parent_only_removes_the_edge():
    srv = FakeSrv(task=TASK)
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task({**TASK, "parent_slug": ""})
    assert TaskService(srv).update("tk-a", base, form, base_updated_at="T1").ok
    assert not srv.named("task_update")
    assert srv.named("task_link")[0]["remove"] is True


def test_drafts_round_trip_in_the_state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    base = TaskForm(title="")
    form = TaskForm(title="draft", description="long text", tags=("x",))
    drafts.save("tk-a", form, base)
    assert (tmp_path / "witan" / "drafts" / "tk-a.json").exists()
    assert drafts.load("tk-a").form == form
    assert drafts.load("tk-a") == drafts.Draft(form, base)
    drafts.discard("tk-a")
    assert drafts.load("tk-a") is None
    drafts.discard("tk-a")  # absent is not an error


def test_new_task_drafts_are_keyed_by_store_and_repo():
    key = drafts.new_key("local", "https://github.com/a/b")
    assert key == drafts.new_key("local", "https://github.com/a/b")
    assert key != drafts.new_key("local", "https://github.com/c/d")
    assert key != drafts.new_key("https://witan.example/mcp", "https://github.com/a/b")


def test_edit_drafts_are_keyed_by_store():
    assert drafts.task_key("local", "tk-a") != drafts.task_key("prod", "tk-a")
    assert drafts.task_key("local", "tk-a") == drafts.task_key("local", "tk-a")


def test_merging_a_draft_keeps_what_others_changed_since():
    """The draft's untouched fields must not revert the task's newer values."""
    old = TaskForm.from_task(TASK)
    mine = TaskForm.from_task({**TASK, "description": "my new text"})
    now = TaskForm.from_task({**TASK, "priority": "p0", "status": "closed"})
    merged = drafts.merge(drafts.Draft(mine, old), now)
    assert merged.description == "my new text"
    assert (merged.priority, merged.status) == ("p0", "closed")


def test_service_default_repo_never_raises():
    service = TaskService(SimpleNamespace())
    assert isinstance(service.default_repo(), str)


def test_task_new_refuses_without_a_terminal(capsys):
    import pytest

    from witan.cli.tasks import task_edit_cmd, task_new_cmd

    for call in (lambda: task_new_cmd(), lambda: task_edit_cmd("tk-a")):
        with pytest.raises(SystemExit) as exc:
            call()
        assert exc.value.code == 1
    assert "needs a terminal" in capsys.readouterr().err.replace("\n", " ")


def test_task_new_prints_the_install_hint_when_textual_is_missing(monkeypatch, capsys):
    import pytest

    from witan.cli import tasks
    from witan.tui import launch

    monkeypatch.setattr("sys.stdin.isatty", lambda: True, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: True, raising=False)

    def missing(_slug):
        raise ImportError(launch.INSTALL_HINT)

    monkeypatch.setattr(launch, "run_editor", missing)
    with pytest.raises(SystemExit) as exc:
        tasks.task_new_cmd()
    assert exc.value.code == 1
    assert "tui" in capsys.readouterr().err


def test_against_a_real_graph_create_then_edit(server):
    """The adapter against the real tools: create, re-parent, block, close."""
    service = TaskService(server)
    parent = service.create(TaskForm(title="Parent epic", type="epic")).slug
    other = service.create(TaskForm(title="Other parent", type="epic")).slug
    blocker = service.create(TaskForm(title="Blocker")).slug
    made = service.create(
        TaskForm(
            title="Compose me",
            description="first draft",
            priority="p1",
            tags=("tui",),
            parent=parent,
        )
    )
    assert made.kind == "saved"

    node = service.load(made.slug)
    base = TaskForm.from_task(node)
    assert (base.parent, base.priority, base.tags) == (parent, "p1", ("tui",))

    edited = TaskForm.from_task(
        {
            **node,
            "title": "Composed",
            "description": "second draft",
            "parent_slug": other,
            "blocked_by": [blocker],
        }
    )
    result = service.update(made.slug, base, edited, base_updated_at=node["updated_at"])
    assert result.kind == "saved", result

    after = service.load(made.slug)
    assert after["title"] == "Composed" and after["description"] == "second draft"
    assert after["parent_slug"] == other
    assert after["status"] == "blocked" and after["blocked_by"] == [blocker]
    assert made.slug not in [c["slug"] for c in service.load(parent)["children"]]
    assert made.slug in [c["slug"] for c in service.load(other)["children"]]

    # The same stale snapshot is now refused rather than silently overwritten.
    stale = service.update(made.slug, base, edited, base_updated_at=node["updated_at"])
    assert stale.kind == "stale"


def test_a_queued_update_still_queues_the_link_changes():
    """An unreachable deployment queues every write; none may be dropped."""
    srv = FakeSrv(
        task=TASK,
        task_update={"buffered": True, "journal_id": 1, "pending": 1, "note": "n"},
        task_link={"buffered": True, "journal_id": 2, "pending": 2, "note": "n"},
    )
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task({**TASK, "title": "t2", "blocked_by": ["tk-b1", "tk-b9"]})
    result = TaskService(srv).update("tk-a", base, form, base_updated_at="T1")
    assert result.kind == "queued" and result.ok and "more queued" in result.message
    assert srv.named("task_link")[0]["from_slug"] == "tk-b9"


def test_a_failing_link_is_a_warning_not_a_failed_save():
    class Flaky(FakeSrv):
        def _tool(self, name):
            call = super()._tool(name)
            if name != "task_link":
                return call

            def boom(**kwargs):
                raise RuntimeError("link store down")

            return boom

    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task({**TASK, "title": "t2", "blocked_by": ["tk-b9"]})
    result = TaskService(Flaky(task=TASK)).update(
        "tk-a", base, form, base_updated_at="T1"
    )
    assert result.kind == "saved"
    assert any("link store down" in w for w in result.warnings)
