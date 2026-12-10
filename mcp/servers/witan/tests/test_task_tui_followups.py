"""Follow-ups to the first review: dependency safety, drafts and reload."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("textual")

from textual.widgets import Input, TextArea

from witan.tui import drafts
from witan.tui.app import TaskEditor
from witan.tui.service import TaskForm, TaskService

from .test_task_tui_service import TASK, FakeSrv


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def run(coro):
    return asyncio.run(coro)


class Local(TaskService):
    def store_id(self):
        return "local"

    def default_repo(self):
        return "https://github.com/x/y"


# -- service -----------------------------------------------------------------


def test_a_mistyped_blocker_is_refused_before_anything_is_written():
    srv = FakeSrv(task=TASK, by_slug={"tk-typo": None})
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task({**TASK, "title": "t2", "blocked_by": ["tk-typo"]})
    result = TaskService(srv).update("tk-a", base, form, base_updated_at="T1")
    assert result.kind == "invalid" and "tk-typo" in result.message
    assert not srv.named("task_update") and not srv.named("task_link")


def test_a_task_cannot_be_its_own_parent_or_blocker():
    base = TaskForm.from_task(TASK)
    for field, value in (("parent_slug", "tk-a"), ("blocked_by", ["tk-a"])):
        srv = FakeSrv(task=TASK)
        form = TaskForm.from_task({**TASK, field: value})
        result = TaskService(srv).update("tk-a", base, form, base_updated_at="T1")
        assert result.kind == "invalid" and "its own" in result.message
        assert not srv.named("task_update") and not srv.named("task_link")


def test_a_failed_new_link_keeps_the_existing_dependencies():
    class AddFails(FakeSrv):
        def _tool(self, name):
            call = super()._tool(name)
            if name != "task_link":
                return call

            def link(**kwargs):
                self.calls.append((name, kwargs))
                if not kwargs.get("remove"):
                    raise RuntimeError("cannot add")
                return {"removed": True}

            return link

    srv = AddFails(task=TASK)
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task({**TASK, "blocked_by": ["tk-b2"], "parent_slug": ""})
    result = TaskService(srv).update("tk-a", base, form, base_updated_at="T1")
    assert result.kind == "saved"
    removed = [kw for kw in srv.named("task_link") if kw.get("remove")]
    # The old parent is replaced regardless (task_update already wrote any new
    # parent); only the blocker removals wait on the failed addition.
    assert all(kw["kind"] == "parent" for kw in removed)
    assert any("cannot add" in w for w in result.warnings)
    assert any("Kept the existing blockers" in w for w in result.warnings)


def test_a_failed_blocker_add_still_replaces_the_old_parent():
    class AddFails(FakeSrv):
        def _tool(self, name):
            call = super()._tool(name)
            if name != "task_link":
                return call

            def link(**kwargs):
                self.calls.append((name, kwargs))
                if not kwargs.get("remove"):
                    raise RuntimeError("cannot add")
                return {"removed": True}

            return link

    srv = AddFails(task=TASK, by_slug={"tk-new": {**TASK, "slug": "tk-new"}})
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task(
        {**TASK, "parent_slug": "tk-new", "blocked_by": ["tk-b2"]}
    )
    TaskService(srv).update("tk-a", base, form, base_updated_at="T1")
    removed = [kw for kw in srv.named("task_link") if kw.get("remove")]
    assert [(kw["from_slug"], kw["kind"]) for kw in removed] == [("tk-p", "parent")]


def test_unreadable_state_dir_does_not_block_closing_after_a_save(
    tmp_path, monkeypatch
):
    blocker = tmp_path / "plain-file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("XDG_STATE_HOME", str(blocker))

    async def go():
        app = TaskEditor(Local(FakeSrv(task=TASK)), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#title", Input).value = "renamed"
            await pilot.press("ctrl+s")
            await pilot.pause(0.5)
            return app.return_value

    result = run(go())
    assert result is not None and result.kind == "saved"


def test_discard_stays_open_when_the_draft_cannot_be_removed(monkeypatch):
    def refuse(key):
        raise PermissionError("read-only")

    monkeypatch.setattr(drafts, "discard", refuse)

    async def go():
        app = TaskEditor(Local(FakeSrv(task=TASK)), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#title", Input).value = "unsaved"
            await pilot.press("escape")
            await pilot.pause()
            await pilot.click("#discard")
            await pilot.pause()
            return app.is_running, app.query_one("#title", Input).value

    assert run(go()) == (True, "unsaved")


def test_keep_draft_stays_open_when_the_draft_cannot_be_written(tmp_path, monkeypatch):
    blocker = tmp_path / "plain-file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("XDG_STATE_HOME", str(blocker))

    async def go():
        app = TaskEditor(Local(FakeSrv(task=TASK)), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#title", Input).value = "unsaved"
            await pilot.press("escape")
            await pilot.pause()
            await pilot.click("#keep-draft")
            await pilot.pause()
            return app.is_running

    assert run(go())


def test_the_parent_removed_is_the_one_stored_now_not_the_one_opened_with():
    # Someone re-parented the task from tk-p to tk-q after this editor opened.
    stored = {**TASK, "parent_slug": "tk-q", "updated_at": "T2"}
    base = TaskForm.from_task(TASK)

    for new_parent in ("tk-r", ""):
        srv = FakeSrv(task=stored)
        form = TaskForm.from_task({**TASK, "parent_slug": new_parent})
        result = TaskService(srv).update(
            "tk-a", base, form, base_updated_at="T1", overwrite=True
        )
        assert result.kind == "saved"
        removed = [kw for kw in srv.named("task_link") if kw.get("remove")]
        # Both the parent stored now and the one the editor opened with go.
        assert sorted(kw["from_slug"] for kw in removed) == ["tk-p", "tk-q"]


def test_a_close_warning_reaches_the_result():
    srv = FakeSrv(
        task=TASK,
        task_update={"slug": "tk-a", "status": "closed", "warning": "2 not reopened"},
    )
    base = TaskForm.from_task(TASK)
    form = TaskForm.from_task({**TASK, "status": "closed"})
    result = TaskService(srv).update("tk-a", base, form, base_updated_at="T1")
    assert result.kind == "saved" and result.warnings == ("2 not reopened",)


def test_the_queued_wording_is_shared_with_the_cli(capsys):
    from witan.cli.tasks import _queued as cli_queued
    from witan.tui.service import queued_message

    answer = {"buffered": True, "journal_id": 3, "pending": 1, "note": "later"}
    assert queued_message(answer) == "Queued as journal entry 3 (1 pending). later"
    assert queued_message({"slug": "tk-a"}) is None
    assert cli_queued(answer) is True
    assert cli_queued({"slug": "tk-a"}) is False
    assert "journal entry 3 (1 pending). later" in capsys.readouterr().out


# -- editor ------------------------------------------------------------------


def test_reload_keeps_only_what_the_user_edited():
    # The user edits the title only; a teammate changed the description since.
    latest = {**TASK, "updated_at": "T2", "description": "teammate text"}
    srv = FakeSrv(task=latest)

    async def go():
        app = TaskEditor(Local(srv), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            app.base = TaskForm.from_task(TASK)  # as loaded before their edit
            app.base_updated_at = "T1"
            app.query_one("#description", TextArea).text = TASK["description"]
            app.query_one("#title", Input).value = "my title"
            await pilot.press("ctrl+s")
            await pilot.pause()
            await pilot.click("#reload")
            await pilot.pause()
            return (
                app.query_one("#title", Input).value,
                app.query_one("#description", TextArea).text,
            )

    assert run(go()) == ("my title", "teammate text")


def test_a_reverted_edit_leaves_no_draft_behind():
    key = drafts.task_key("local", "tk-a")

    async def go():
        app = TaskEditor(Local(FakeSrv(task=TASK)), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            title = app.query_one("#title", Input)
            title.value = "temporary"
            await pilot.pause(1.2)
            assert drafts.load(key) is not None
            title.value = TASK["title"]  # back to what was loaded
            await pilot.pause(1.2)
            return drafts.load(key)

    assert run(go()) is None


def test_escape_on_a_clean_form_drops_a_leftover_draft():
    key = drafts.task_key("local", "tk-a")
    # A draft that merges to exactly the loaded task, so the form opens clean.
    drafts.save(key, TaskForm.from_task(TASK), TaskForm.from_task(TASK))

    async def go():
        app = TaskEditor(Local(FakeSrv(task=TASK)), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            assert not app.dirty
            await pilot.press("escape")
            await pilot.pause()

    run(go())
    assert drafts.load(key) is None


def test_untouched_tags_survive_exactly_even_with_commas_and_spaces():
    tagged = {**TASK, "tags": ["needs review", "a,b"]}
    srv = FakeSrv(task=tagged)

    async def go():
        app = TaskEditor(Local(srv), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            assert not app.dirty
            app.query_one("#title", Input).value = "renamed"
            await pilot.press("ctrl+s")
            await pilot.pause(0.5)

    run(go())
    assert srv.named("task_update") == [{"slug": "tk-a", "title": "renamed"}]


def test_drafts_do_not_cross_stores():
    class Prod(Local):
        def store_id(self):
            return "https://witan.example/mcp"

    drafts.save(
        drafts.new_key("local", "https://github.com/x/y"),
        TaskForm(title="written against local", repo="https://github.com/x/y"),
        TaskForm(repo="https://github.com/x/y"),
    )

    async def go():
        app = TaskEditor(Prod(FakeSrv()), None)
        async with app.run_test(size=(120, 40)):
            return app.query_one("#title", Input).value

    assert run(go()) == ""


def test_escape_is_ignored_while_an_overwrite_save_is_in_flight():
    """Overwrite saves on a worker with keys live; Esc must not offer Discard."""
    import threading

    release = threading.Event()

    class Slow(FakeSrv):
        def __init__(self, **kw):
            super().__init__(**kw)
            plain = self.task_update

            def blocked(**kwargs):
                release.wait(5)
                return plain(**kwargs)

            self.task_update = blocked

    srv = Slow(task={**TASK, "updated_at": "T2"})

    async def go():
        app = TaskEditor(Local(srv), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            app.base_updated_at = "T1"  # stale: the task moved on to T2
            app.query_one("#description", TextArea).text = "my long description"
            await pilot.press("ctrl+s")
            await pilot.pause()
            await pilot.click("#overwrite")
            await pilot.pause()
            assert app._saving
            await pilot.press("escape")
            await pilot.pause()
            during = type(app.screen).__name__
            release.set()
            await pilot.pause()
            return during

    assert run(go()) != "Choice"
