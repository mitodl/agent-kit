"""The compose screen: metadata fields on top, a large description pane below.

Keys: ``Ctrl-S`` saves and closes, ``F2`` edits the description in ``$EDITOR``,
``Esc`` cancels (asking first when there is unsaved work).
"""

from __future__ import annotations

import asyncio
import os
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import ClassVar

from textual import on
from textual.app import App, ComposeResult, SuspendNotSupported
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import (
    Button,
    Footer,
    Header,
    Input,
    Label,
    Select,
    Static,
    TextArea,
)

from . import drafts
from .service import (
    TASK_PRIORITIES,
    TASK_STATUSES,
    TASK_TYPES,
    SaveResult,
    TaskForm,
    TaskService,
    split_list,
    split_slugs,
)


class Choice(ModalScreen[str]):
    """A small modal: a prompt and a row of buttons, dismissing with the button id."""

    def __init__(self, prompt: str, options: list[tuple[str, str]]) -> None:
        super().__init__()
        self._prompt = prompt
        self._options = options

    def compose(self) -> ComposeResult:
        with Vertical(id="choice"):
            yield Label(self._prompt, id="choice-prompt")
            with Horizontal(id="choice-buttons"):
                for button_id, label in self._options:
                    yield Button(label, id=button_id)

    @on(Button.Pressed)
    def _pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id or "")


class TaskEditor(App[SaveResult | None]):
    """Create (``slug is None``) or edit one task."""

    TITLE = "witan task"
    CSS = """
    #meta { height: auto; padding: 0 1; }
    .row { height: auto; }
    .row Label { width: 12; padding-top: 1; }
    .row Input, .row Select { width: 1fr; }
    #context { color: $text-muted; padding: 0 1; height: auto; }
    #banner { color: $warning; padding: 0 1; height: auto; }
    #description { height: 1fr; margin: 0 1; }
    Choice { align: center middle; }
    #choice { width: 70; height: auto; padding: 1 2; border: thick $accent; background: $surface; }
    #choice-buttons { height: auto; margin-top: 1; }
    """
    BINDINGS: ClassVar[list[Binding]] = [
        Binding("ctrl+s", "save", "Save", priority=True),
        Binding("f2", "external_editor", "$EDITOR", priority=True),
        Binding("escape", "cancel", "Cancel"),
    ]

    def __init__(self, service: TaskService, slug: str | None = None) -> None:
        super().__init__()
        self.service = service
        self.slug = slug
        self.base = TaskForm()
        self.base_updated_at: str | None = None
        self._task: dict = {}
        self._loading = True
        self._saving = False
        self._draft_timer = None
        self._draft_key = drafts.new_key("local", "")

    # -- layout -----------------------------------------------------------

    def compose(self) -> ComposeResult:
        editing = self.slug is not None
        yield Header()
        with Vertical(id="meta"):
            with Horizontal(classes="row"):
                yield Label("Title:")
                yield Input(id="title", placeholder="What the work is")
            with Horizontal(classes="row"):
                yield Label("Type:")
                yield Select(
                    [(t, t) for t in TASK_TYPES],
                    id="type",
                    allow_blank=False,
                    value="task",
                )
                yield Label("Priority:")
                yield Select(
                    [(p, p) for p in TASK_PRIORITIES],
                    id="priority",
                    allow_blank=False,
                    value="p2",
                )
                yield Label("Status:")
                yield Select(
                    [(s, s) for s in TASK_STATUSES],
                    id="status",
                    allow_blank=False,
                    value="open",
                    disabled=not editing,
                )
            with Horizontal(classes="row"):
                yield Label("Repo:")
                yield Input(id="repo", placeholder="repo URI (default: this checkout)")
                yield Label("Assignee:")
                yield Input(id="assignee", disabled=not editing)
            with Horizontal(classes="row"):
                yield Label("Tags:")
                yield Input(id="tags", placeholder="comma separated")
                yield Label("Link:")
                yield Input(id="external_uri", placeholder="issue / PR URL")
            with Horizontal(classes="row"):
                yield Label("Parent:")
                yield Input(id="parent", placeholder="tk-…")
                yield Label("Blocked by:")
                yield Input(id="blocked_by", placeholder="tk-…, tk-…")
        yield Static("", id="context")
        yield Static("", id="banner")
        yield TextArea("", id="description", soft_wrap=True, show_line_numbers=False)
        yield Footer()

    # -- load -------------------------------------------------------------

    async def on_mount(self) -> None:
        store = await asyncio.to_thread(self.service.store_id)
        if self.slug is None:
            self.sub_title = "new task"
            self.base = TaskForm(
                repo=await asyncio.to_thread(self.service.default_repo)
            )
            self._draft_key = drafts.new_key(store, self.base.repo)
            self._fill(self.base)
        else:
            task = await asyncio.to_thread(self.service.load, self.slug)
            if task is None:
                self.exit(
                    SaveResult(
                        "missing", slug=self.slug, message=f"No task {self.slug!r}."
                    )
                )
                return
            self._draft_key = drafts.task_key(store, self.slug)
            self._adopt(task)
        self._restore_draft()
        self._loading = False
        self.query_one("#title", Input).focus()

    def _restore_draft(self) -> None:
        draft = drafts.load(self._draft_key)
        if draft is None:
            return
        # Only what the user edited is laid over the task as it is now.
        restored = drafts.merge(draft, self.base)
        if restored != self.base:
            self._fill(restored)
            self.notify("Restored an unsaved draft.", severity="warning")

    def _adopt(self, task: dict) -> None:
        """Take ``task`` as the base the form is diffed against."""
        self._task = task
        self.base = TaskForm.from_task(task)
        self.base_updated_at = task.get("updated_at")
        self.sub_title = self.slug or ""
        self._fill(self.base)
        bits = []
        if task.get("assignee") and task.get("status") == "in_progress":
            bits.append(f"claimed by {task['assignee']}")
        if task.get("outcome"):
            bits.append(f"outcome: {task['outcome']}")
        if task.get("comments"):
            bits.append(f"{len(task['comments'])} comment(s)")
        if task.get("children"):
            bits.append(f"{len(task['children'])} child task(s)")
        self.query_one("#context", Static).update(" · ".join(bits))

    def _fill(self, form: TaskForm) -> None:
        was, self._loading = self._loading, True
        try:
            self.query_one("#title", Input).value = form.title
            self.query_one("#repo", Input).value = form.repo
            self.query_one("#assignee", Input).value = form.assignee
            self.query_one("#tags", Input).value = ", ".join(form.tags)
            self.query_one("#external_uri", Input).value = form.external_uri
            self.query_one("#parent", Input).value = form.parent
            self.query_one("#blocked_by", Input).value = ", ".join(form.blocked_by)
            for name in ("type", "priority", "status"):
                self.query_one(f"#{name}", Select).value = getattr(form, name)
            self.query_one("#description", TextArea).text = form.description
        finally:
            self._loading = was

    def read_form(self) -> TaskForm:
        def text(name: str) -> str:
            return self.query_one(f"#{name}", Input).value.strip()

        def pick(name: str, fallback: str) -> str:
            value = self.query_one(f"#{name}", Select).value
            return value if isinstance(value, str) else fallback

        tags_text = text("tags")
        return TaskForm(
            title=text("title"),
            description=self.query_one("#description", TextArea).text,
            type=pick("type", "task"),
            priority=pick("priority", "p2"),
            status=pick("status", "open"),
            repo=text("repo"),
            assignee=text("assignee"),
            external_uri=text("external_uri"),
            # An untouched field keeps the stored tags exactly, so a tag that
            # itself holds a comma is not split by the round trip.
            tags=(
                self.base.tags
                if tags_text == ", ".join(self.base.tags)
                else tuple(split_list(tags_text))
            ),
            parent=text("parent"),
            blocked_by=tuple(split_slugs(text("blocked_by"))),
        )

    @property
    def dirty(self) -> bool:
        return self.read_form() != self.base

    # -- drafts -----------------------------------------------------------

    def _queue_draft(self) -> None:
        if self._loading:
            return
        self._stop_draft_timer()
        self._draft_timer = self.set_timer(0.8, self._write_draft)

    def _stop_draft_timer(self) -> None:
        if self._draft_timer is not None:
            self._draft_timer.stop()
            self._draft_timer = None

    def _write_draft(self) -> bool:
        """Persist the buffer as a draft; whether it is safe to close over."""
        self._stop_draft_timer()
        if not self.dirty:
            # Text typed and then reverted must not come back as a "restored"
            # draft on the next open.
            self._drop_draft()
            return True
        try:
            drafts.save(self._draft_key, self.read_form(), self.base)
        except OSError as exc:
            # A read-only or full state directory must not take the editor, and
            # the buffer in it, down with it.
            self.notify(f"Could not save a draft: {exc}", severity="warning")
            return False
        return True

    def _drop_draft(self) -> bool:
        """Remove the draft; whether it is gone.

        Callers after a committed save, or on a clean form, can ignore a
        failure: nothing is lost. An explicit Discard cannot, since a draft
        left on disk would be restored on the next open.
        """
        self._stop_draft_timer()
        try:
            drafts.discard(self._draft_key)
        except OSError as exc:
            self.notify(f"Could not remove the draft: {exc}", severity="warning")
            return False
        return True

    @on(Input.Changed)
    @on(Select.Changed)
    @on(TextArea.Changed)
    def _changed(self) -> None:
        self._queue_draft()

    # -- actions ----------------------------------------------------------

    def _banner(self, text: str) -> None:
        self.query_one("#banner", Static).update(text)

    def _modal_open(self) -> bool:
        """Whether a prompt is on top, so editor keys must not act beneath it."""
        return isinstance(self.screen, ModalScreen)

    async def action_save(self) -> None:
        if not self._modal_open():
            await self._save(overwrite=False)

    async def _save(self, *, overwrite: bool) -> None:
        if self._saving:
            return
        self._saving = True
        try:
            form = self.read_form()
            if self.slug is None:
                result = await asyncio.to_thread(self.service.create, form)
            else:
                result = await asyncio.to_thread(
                    lambda: self.service.update(
                        self.slug,
                        self.base,
                        form,
                        base_updated_at=self.base_updated_at,
                        overwrite=overwrite,
                    )
                )
        except Exception as exc:  # noqa: BLE001 - a failed save must not close the editor
            self._banner(f"Save failed: {type(exc).__name__}: {exc}")
            self._write_draft()
            return
        finally:
            self._saving = False
        if result.kind == "stale":
            self._banner(result.message)
            self.push_screen(
                Choice(
                    f"{result.message}",
                    [
                        ("reload", "Reload (keep my description)"),
                        ("overwrite", "Overwrite"),
                        ("back", "Keep editing"),
                    ],
                ),
                lambda pick: self.run_worker(self._on_stale(pick, form)),
            )
            return
        if not result.ok:
            # Keep the buffer; the draft already holds it.
            self._banner(result.message)
            self._write_draft()
            return
        self._drop_draft()
        self.exit(result)

    async def _on_stale(self, pick: str | None, mine: TaskForm) -> None:
        if pick == "overwrite":
            await self._save(overwrite=True)
        elif pick == "reload" and self.slug is not None:
            task = await asyncio.to_thread(self.service.load, self.slug)
            if task is None:
                self._banner(f"No task {self.slug!r}.")
                return
            before = self.base
            self._adopt(task)
            # Lay only what the user edited over the latest task. Carrying the
            # whole old form back, or the old description when it was never
            # touched, would revert a teammate's newer values with no warning.
            merged = drafts.merge(drafts.Draft(mine, before), self.base)
            self._fill(merged)
            self._banner(
                "Reloaded. Your edits were kept over the latest task."
                if merged != self.base
                else "Reloaded the latest task."
            )

    def action_cancel(self) -> None:
        # A save still in flight (the Overwrite worker keeps keys live) may land
        # after we exit; closing now would report "nothing saved" wrongly.
        if self._modal_open() or self._saving:
            return
        if not self.dirty:
            self._drop_draft()
            self.exit(None)
            return

        def decide(pick: str | None) -> None:
            if pick == "discard":
                # Stay open if the draft could not be removed: closing would
                # bring the discarded changes back on the next open.
                if self._drop_draft():
                    self.exit(None)
            elif pick == "keep-draft" and self._write_draft():
                # Only close once the draft is on disk; otherwise stay put.
                self.exit(None)

        self.push_screen(
            Choice(
                "You have unsaved changes.",
                [
                    ("keep-draft", "Close, keep draft"),
                    ("discard", "Discard"),
                    ("back", "Keep editing"),
                ],
            ),
            decide,
        )

    def action_external_editor(self) -> None:
        if self._modal_open() or self._saving:
            return
        area = self.query_one("#description", TextArea)
        try:
            command = shlex.split(
                os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
            )
        except ValueError as exc:
            self.notify(f"Cannot parse $EDITOR: {exc}", severity="error")
            return
        # What was typed in the last moments is not in the draft yet.
        self._write_draft()
        with tempfile.NamedTemporaryFile("w+", suffix=".md", delete=False) as handle:
            handle.write(area.text)
            path = Path(handle.name)
        try:
            with self.suspend():
                subprocess.run([*command, str(path)], check=False)
            area.text = path.read_text()
        except (OSError, UnicodeDecodeError, SuspendNotSupported) as exc:
            # A missing editor binary, a file it left unreadable, or a driver
            # that cannot hand over the terminal: the description stays as it was.
            self.notify(f"$EDITOR failed: {exc}", severity="error")
        finally:
            path.unlink(missing_ok=True)
