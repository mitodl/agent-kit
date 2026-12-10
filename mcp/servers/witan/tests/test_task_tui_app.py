"""The compose screen, driven with Textual's pilot against a fake service."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("textual")

from textual.widgets import Input, Select, TextArea

from witan.tui import drafts
from witan.tui.app import Choice, TaskEditor
from witan.tui.service import SaveResult, TaskForm, TaskService

from .test_task_tui_service import TASK, FakeSrv

# The key a new task's draft lives under: `Service.default_repo` below.
NEW_KEY = drafts.new_key("local", "https://github.com/x/y")


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))


def run(coro):
    return asyncio.run(coro)


class Service(TaskService):
    def store_id(self):
        return "local"

    def default_repo(self):
        return "https://github.com/x/y"


def test_create_fills_the_form_and_saves_with_ctrl_s():
    srv = FakeSrv()

    async def go():
        app = TaskEditor(Service(srv))
        async with app.run_test(size=(120, 40)) as pilot:
            assert app.query_one("#repo", Input).value == "https://github.com/x/y"
            assert app.query_one("#status", Select).disabled
            app.query_one("#title", Input).value = "Ship the editor"
            app.query_one("#tags", Input).value = "tui, witan"
            app.query_one("#priority", Select).value = "p1"
            app.query_one("#description", TextArea).text = "line one\n\nline three"
            await pilot.press("ctrl+s")
            await pilot.pause()
        return app.return_value

    result = run(go())
    assert result.ok and result.slug == "tk-new"
    (sent,) = srv.named("task_create")
    assert sent["title"] == "Ship the editor"
    assert sent["tags"] == ["tui", "witan"]
    assert sent["priority"] == "p1"
    assert sent["description"] == "line one\n\nline three"
    assert drafts.load(NEW_KEY) is None


def test_invalid_form_keeps_the_screen_open_with_a_banner():
    srv = FakeSrv()

    async def go():
        app = TaskEditor(Service(srv))
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("ctrl+s")
            await pilot.pause()
            banner = str(app.query_one("#banner").render())
            return app.return_value, banner, app.is_running

    value, banner, running = run(go())
    assert value is None and running
    assert "title is required" in banner and not srv.calls


def test_edit_loads_the_task_and_saves_only_the_diff():
    srv = FakeSrv(task=TASK)

    async def go():
        app = TaskEditor(Service(srv), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            assert app.query_one("#title", Input).value == "Old title"
            assert app.query_one("#description", TextArea).text == "old body"
            assert app.query_one("#parent", Input).value == "tk-p"
            assert not app.dirty
            app.query_one("#title", Input).value = "Renamed"
            assert app.dirty
            await pilot.press("ctrl+s")
            await pilot.pause()
        return app.return_value

    assert run(go()).kind == "saved"
    assert srv.named("task_update") == [{"slug": "tk-a", "title": "Renamed"}]


def test_editing_a_missing_task_exits_with_missing():
    async def go():
        app = TaskEditor(Service(FakeSrv(task=None)), "tk-nope")
        async with app.run_test(size=(120, 40)):
            pass
        return app.return_value

    assert run(go()).kind == "missing"


def test_escape_on_a_clean_form_closes_without_asking():
    async def go():
        app = TaskEditor(Service(FakeSrv(task=TASK)), "tk-a")
        pushed = []
        app.push_screen = lambda *a, **k: pushed.append(a)  # type: ignore[method-assign]
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("escape")
            await pilot.pause()
        return app.return_value, pushed

    value, pushed = run(go())
    assert value is None and not pushed


def test_escape_on_a_dirty_form_asks_and_discard_drops_the_draft():
    async def go():
        app = TaskEditor(Service(FakeSrv()), None)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#title", Input).value = "half written"
            await pilot.pause(1.0)  # let the debounced draft write land
            assert drafts.load(NEW_KEY).form.title == "half written"
            await pilot.press("escape")
            await pilot.pause()
            assert isinstance(app.screen, Choice)
            await pilot.click("#discard")
            await pilot.pause()
        return app.return_value

    assert run(go()) is None
    assert drafts.load(NEW_KEY) is None


def test_a_saved_draft_is_restored_on_the_next_open():
    drafts.save(
        NEW_KEY,
        TaskForm(
            title="from before", description="kept", repo="https://github.com/x/y"
        ),
        TaskForm(repo="https://github.com/x/y"),
    )

    async def go():
        app = TaskEditor(Service(FakeSrv()), None)
        async with app.run_test(size=(120, 40)):
            return (
                app.query_one("#title", Input).value,
                app.query_one("#description", TextArea).text,
            )

    assert run(go()) == ("from before", "kept")


def test_a_stale_task_offers_overwrite_and_reload():
    srv = FakeSrv(task={**TASK, "updated_at": "T2", "title": "Theirs"})

    async def go():
        app = TaskEditor(Service(srv), "tk-a")
        app.base_updated_at = "T1"  # as if loaded before their edit landed
        async with app.run_test(size=(120, 40)) as pilot:
            app.base_updated_at = "T1"
            app.query_one("#description", TextArea).text = "my long description"
            await pilot.press("ctrl+s")
            await pilot.pause()
            assert isinstance(app.screen, Choice)
            assert not srv.named("task_update")
            await pilot.click("#reload")
            await pilot.pause()
            return (
                app.query_one("#title", Input).value,
                app.query_one("#description", TextArea).text,
                app.base_updated_at,
            )

    assert run(go()) == ("Theirs", "my long description", "T2")


def test_a_refusal_keeps_the_buffer_and_shows_the_reason():
    srv = FakeSrv(
        task=TASK, task_update={"closed": False, "held_by": "bob", "remedy": "force"}
    )

    async def go():
        app = TaskEditor(Service(srv), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#status", Select).value = "closed"
            app.query_one("#description", TextArea).text = "keep me"
            await pilot.press("ctrl+s")
            await pilot.pause()
            return (
                app.is_running,
                str(app.query_one("#banner").render()),
                app.query_one("#description", TextArea).text,
            )

    running, banner, text = run(go())
    assert running and "bob" in banner and text == "keep me"


def test_result_type_is_exported():
    assert SaveResult("saved").ok


class AsyncSrv:
    """Tools shaped like the real ones: ``task_create`` is a coroutine taking ``ctx``.

    The CLI's tool dispatch drives those with ``asyncio.run``, which raises when
    called on Textual's running loop. A synchronous fake cannot reproduce that.
    """

    def __init__(self):
        self.created: list[dict] = []
        self.ctx_seen: list[object] = []

    async def task_create(self, *, ctx=None, **kwargs):
        self.ctx_seen.append(ctx)
        self.created.append(kwargs)
        return {"slug": "tk-async", "status": "open"}


def test_saving_an_async_tool_does_not_nest_event_loops():
    srv = AsyncSrv()

    async def go():
        app = TaskEditor(Service(srv))
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#title", Input).value = "Async tool"
            await pilot.press("ctrl+s")
            await pilot.pause(0.5)
        return app.return_value

    result = run(go())
    assert result is not None and result.ok, result
    assert result.slug == "tk-async"
    assert srv.created[0]["title"] == "Async tool"
    # No terminal prompt may reach a tool while the editor owns the terminal.
    assert srv.ctx_seen == [None]


def test_an_exception_in_a_tool_keeps_the_editor_open_with_the_buffer():
    class Boom:
        def task_create(self, **_kwargs):
            raise RuntimeError("store is down")

    async def go():
        app = TaskEditor(Service(Boom()))
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#title", Input).value = "keep me"
            await pilot.press("ctrl+s")
            await pilot.pause(0.5)
            return (
                app.is_running,
                str(app.query_one("#banner").render()),
                drafts.load(NEW_KEY),
            )

    running, banner, draft = run(go())
    assert running and "store is down" in banner
    assert draft is not None and draft.form.title == "keep me"


def test_against_a_real_graph_a_new_task_persists(server):
    """The reported failure: ``task new`` died on save and wrote nothing."""

    async def go():
        app = TaskEditor(Service(server))
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#title", Input).value = "Persist me"
            app.query_one("#tags", Input).value = "manual"
            app.query_one("#description", TextArea).text = "para one\n\npara two"
            await pilot.press("ctrl+s")
            await pilot.pause(1.0)
        return app.return_value

    result = run(go())
    assert result is not None and result.ok, result
    stored = server.task_get(result.slug)
    assert stored["title"] == "Persist me"
    assert stored["description"] == "para one\n\npara two"
    assert stored["tags"] == ["manual"]


def test_a_draft_does_not_revert_what_changed_on_the_server_since():
    # Draft written while the task was p2/open; someone has since made it p0/closed.
    old = TaskForm.from_task(TASK)
    drafts.save(
        drafts.task_key("local", "tk-a"),
        TaskForm.from_task({**TASK, "description": "my text"}),
        old,
    )
    srv = FakeSrv(
        task={**TASK, "priority": "p0", "status": "closed", "updated_at": "T2"}
    )

    async def go():
        app = TaskEditor(Service(srv), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.press("ctrl+s")
            await pilot.pause(0.5)
        return app.return_value

    assert run(go()).kind == "saved"
    # Only the description the user edited is written back.
    assert srv.named("task_update") == [{"slug": "tk-a", "description": "my text"}]


def test_new_task_drafts_do_not_cross_repos():
    drafts.save(
        drafts.new_key("local", "https://github.com/other/repo"),
        TaskForm(title="other repo's draft"),
        TaskForm(),
    )

    async def go():
        app = TaskEditor(Service(FakeSrv()), None)
        async with app.run_test(size=(120, 40)):
            return app.query_one("#title", Input).value

    assert run(go()) == ""


def test_escape_and_ctrl_s_do_nothing_beneath_a_prompt():
    srv = FakeSrv(task={**TASK, "updated_at": "T2"})

    async def go():
        app = TaskEditor(Service(srv), "tk-a")
        async with app.run_test(size=(120, 40)) as pilot:
            app.base_updated_at = "T1"
            app.query_one("#title", Input).value = "mine"
            await pilot.press("ctrl+s")
            await pilot.pause()
            depth = len(app.screen_stack)
            assert isinstance(app.screen, Choice)
            await pilot.press("escape")
            await pilot.press("ctrl+s")
            await pilot.pause()
            return depth, len(app.screen_stack), app.is_running

    depth, after, running = run(go())
    assert running and after == depth


def test_escape_closes_an_open_dropdown_without_cancelling_the_editor():
    async def go():
        app = TaskEditor(Service(FakeSrv()), None)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#priority", Select).focus()
            await pilot.press("enter")
            await pilot.pause()
            assert app.query_one("#priority", Select).expanded
            await pilot.press("escape")
            await pilot.pause()
            return app.is_running, app.query_one("#priority", Select).expanded

    running, expanded = run(go())
    assert running and not expanded


def test_a_missing_editor_binary_leaves_the_description_alone(monkeypatch):
    monkeypatch.setenv("VISUAL", "witan-no-such-editor-xyz")

    async def go():
        app = TaskEditor(Service(FakeSrv()), None)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#description", TextArea).text = "typed just now"
            await pilot.press("f2")
            await pilot.pause()
            return app.is_running, app.query_one("#description", TextArea).text

    running, text = run(go())
    assert running and text == "typed just now"


def test_an_unwritable_state_dir_does_not_crash_the_editor(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("not a directory")
    monkeypatch.setenv("XDG_STATE_HOME", str(blocker))

    async def go():
        app = TaskEditor(Service(FakeSrv()), None)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#title", Input).value = "typing"
            await pilot.pause(1.2)
            return app.is_running

    assert run(go())


def test_a_saved_task_leaves_no_draft_behind():
    async def go():
        app = TaskEditor(Service(FakeSrv()), None)
        async with app.run_test(size=(120, 40)) as pilot:
            app.query_one("#title", Input).value = "quick"
            await pilot.press("ctrl+s")  # inside the 0.8s draft debounce
            await pilot.pause(1.5)

    run(go())
    assert drafts.load(NEW_KEY) is None
