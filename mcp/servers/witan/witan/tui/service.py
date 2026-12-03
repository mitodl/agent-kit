"""The adapter between the task editor and the witan tool surface.

The UI never imports ``witan.server``: it goes through :class:`TaskService`,
which dispatches through the CLI's ``_srv()`` (in-process, or the remote proxy
when a deployment is configured) and turns each answer into a
:class:`SaveResult` the screen can render. That keeps the form testable with a
fake and the Textual code free of tool-result shapes.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from ..prompts import prompts_off

TASK_TYPES = ("bug", "feature", "task", "chore", "epic")
TASK_PRIORITIES = ("p0", "p1", "p2", "p3")
TASK_STATUSES = ("open", "in_progress", "blocked", "closed")


def split_list(text: str) -> list[str]:
    """``"a, b c ,d"`` -> ``["a", "b c", "d"]``: commas separate, spaces stay.

    For tags, which may contain spaces. Slugs use :func:`split_slugs`.
    """
    return [part.strip() for part in text.split(",") if part.strip()]


def split_slugs(text: str) -> list[str]:
    """``"tk-a, tk-b tk-c"`` -> three slugs; commas and whitespace both split."""
    return [part for part in text.replace(",", " ").split() if part]


@dataclass(frozen=True)
class TaskForm:
    """The editable fields of a task, as the form holds them."""

    title: str = ""
    description: str = ""
    type: str = "task"
    priority: str = "p2"
    status: str = "open"
    repo: str = ""
    assignee: str = ""
    external_uri: str = ""
    tags: tuple[str, ...] = ()
    parent: str = ""
    blocked_by: tuple[str, ...] = ()

    @classmethod
    def from_task(cls, task: dict) -> TaskForm:
        return cls(
            title=task.get("title") or "",
            description=task.get("description") or "",
            type=task.get("type") or "task",
            priority=task.get("priority") or "p2",
            status=task.get("status") or "open",
            repo=task.get("repo") or "",
            assignee=task.get("assignee") or "",
            external_uri=task.get("external_uri") or "",
            tags=tuple(task.get("tags") or ()),
            parent=task.get("parent_slug") or "",
            blocked_by=tuple(task.get("blocked_by") or ()),
        )

    def to_json(self) -> dict:
        data = dict(self.__dict__)
        data["tags"] = list(self.tags)
        data["blocked_by"] = list(self.blocked_by)
        return data

    @classmethod
    def from_json(cls, data: dict) -> TaskForm:
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        known["tags"] = tuple(known.get("tags") or ())
        known["blocked_by"] = tuple(known.get("blocked_by") or ())
        return cls(**known)

    def problems(self) -> list[str]:
        """Reasons this form cannot be saved, in the order the screen shows them."""
        found = []
        if not self.title.strip():
            found.append("A title is required.")
        for name, value, allowed in (
            ("type", self.type, TASK_TYPES),
            ("priority", self.priority, TASK_PRIORITIES),
            ("status", self.status, TASK_STATUSES),
        ):
            if value not in allowed:
                found.append(f"{name} must be one of {', '.join(allowed)}.")
        for name, slugs in (
            ("parent", [self.parent] if self.parent else []),
            ("blocked by", self.blocked_by),
        ):
            bad = [s for s in slugs if not s.startswith("tk-")]
            if bad:
                found.append(f"{name} takes tk- task slugs, not {', '.join(bad)}.")
        return found


@dataclass(frozen=True)
class SaveResult:
    """What a save came to.

    ``kind``:
      ``saved``    written; ``slug`` is set, ``similar`` lists near-duplicates.
      ``queued``   a deployment was unreachable and the write sits in the journal.
      ``refused``  the server declined; ``message`` carries its reason and remedy.
      ``stale``    the task changed since it was loaded; nothing was written.
      ``missing``  no such task.
      ``invalid``  the form failed local validation; ``message`` lists why.
    """

    kind: str
    slug: str | None = None
    message: str = ""
    similar: tuple[dict, ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return self.kind in ("saved", "queued")


def _refusal(result: Any) -> str | None:
    """The server's refusal text if ``result`` is one, else ``None``.

    Refusals are status objects: ``reason`` plus ``remedy``. A held close
    answers ``closed: False`` with ``held_by`` instead.
    """
    if not isinstance(result, dict):
        return None
    if result.get("closed") is False:
        return (
            f"Not closed: held by {result.get('held_by', 'someone else')}. "
            f"{result.get('remedy', '')}"
        ).strip()
    if result.get("reason") and (result.get("remedy") or result.get("refused")):
        return f"{result['reason']}: {result.get('remedy', '')}".rstrip(": ")
    return None


def queued_message(result: Any) -> str | None:
    """The line for the proxy's "queued in the journal" answer, else ``None``.

    A deployed witan that cannot be reached answers a write with a ``buffered``
    result instead of the tool's own (see ``witan journal``). The CLI and the
    editor both render it, so the wording lives here once.
    """
    if isinstance(result, dict) and result.get("buffered"):
        return (
            f"Queued as journal entry {result.get('journal_id')} "
            f"({result.get('pending')} pending). {result.get('note', '')}"
        ).strip()
    return None


_queued = queued_message


class TaskService:
    """Load, create and update tasks through the witan tool surface.

    ★ EVERY METHOD BLOCKS, AND MUST NOT RUN ON AN EVENT LOOP. The CLI's tool
    dispatch drives async tools (``task_create`` is one) and the remote proxy
    with ``asyncio.run``, which raises inside a running loop. Textual's loop is
    always running, so the screen calls these through ``asyncio.to_thread``
    (see ``TaskEditor``) and each call there gets its own fresh loop.
    """

    def __init__(self, srv: Any = None, *, call: Callable | None = None) -> None:
        self._srv_obj = srv
        self._call_fn = call

    # -- dispatch ---------------------------------------------------------

    def _tool(self, name: str) -> Callable:
        if self._srv_obj is None:
            from ..cli._common import _srv

            self._srv_obj = _srv()
        tool = getattr(self._srv_obj, name)
        if self._call_fn is not None:
            call = self._call_fn(tool)
        else:
            from ..cli._common import _fn

            call = _fn(tool)

        def quiet(*args: Any, **kwargs: Any) -> Any:
            # The editor owns the terminal, so a tool must not prompt on it: a
            # console ask (the repo URI, a steal offer) would fight Textual for
            # stdin. Each ask takes its non-interactive default instead.
            with prompts_off():
                return call(*args, **kwargs)

        return quiet

    def store_id(self) -> str:
        """Which store this editor writes to, so drafts never cross stores.

        A deployed witan's endpoint, else ``local``. ``--target`` switches
        between stores that reuse the same task slugs, so a draft written
        against one must not be restored into another.
        """
        try:
            from .. import config as cfg_module
            from ..cli.selected_target import selected_target

            remote = cfg_module.load_remote_config(target=selected_target())
            return remote.url if remote is not None else "local"
        except Exception:  # noqa: BLE001 - a namespace only; never block the editor
            return "local"

    def default_repo(self) -> str:
        """The repo a new task lands on when the form leaves it blank."""
        try:
            from ..cli._common import _detect_repo_for_display

            return _detect_repo_for_display() or ""
        except Exception:  # noqa: BLE001 - a hint only; never block the editor
            return ""

    # -- reads ------------------------------------------------------------

    def load(self, slug: str) -> dict | None:
        """The full task node (with comments, links), or ``None``."""
        return self._tool("task_get")(slug=slug)

    # -- writes -----------------------------------------------------------

    def create(self, form: TaskForm) -> SaveResult:
        problems = form.problems()
        if problems:
            return SaveResult("invalid", message=" ".join(problems))
        result = self._tool("task_create")(
            title=form.title.strip(),
            description=form.description,
            type=form.type,
            priority=form.priority,
            repo=form.repo.strip() or None,
            parent=form.parent or None,
            blocked_by=list(form.blocked_by) or None,
            external_uri=form.external_uri.strip() or None,
            tags=list(form.tags) or None,
        )
        if (note := _queued(result)) is not None:
            return SaveResult("queued", message=note)
        if (why := _refusal(result)) is not None:
            return SaveResult("refused", message=why)
        return SaveResult(
            "saved",
            slug=result["slug"],
            similar=tuple(result.get("similar") or ()),
        )

    def diff(self, base: TaskForm, form: TaskForm) -> dict[str, Any]:
        """The ``task_update`` arguments for what changed between two forms.

        Only changed fields go out, which both keeps an edit from rewriting
        what the user never touched and narrows the lost-update window.
        A blank assignee or repo is never sent: the server reads the first as
        "leave alone" and refuses the second.
        """
        changes: dict[str, Any] = {}
        for name in ("title", "description", "type", "priority", "status"):
            if getattr(form, name) != getattr(base, name):
                value = getattr(form, name)
                changes[name] = value.strip() if name == "title" else value
        for name in ("repo", "assignee", "external_uri"):
            new = getattr(form, name).strip()
            if new != getattr(base, name).strip() and (new or name == "external_uri"):
                changes[name] = new
        if form.tags != base.tags:
            changes["tags"] = list(form.tags)
        return changes

    def update(
        self,
        slug: str,
        base: TaskForm,
        form: TaskForm,
        *,
        base_updated_at: str | None = None,
        overwrite: bool = False,
    ) -> SaveResult:
        """Write what changed. Refuses (``stale``) if the task moved since load.

        The staleness check re-reads the task just before writing, so it is
        best effort: a write landing between that read and ours still wins.
        """
        problems = form.problems()
        if problems:
            return SaveResult("invalid", message=" ".join(problems))

        current = self.load(slug)
        if current is None:
            return SaveResult("missing", slug=slug, message=f"No task {slug!r}.")
        if (
            not overwrite
            and base_updated_at
            and current.get("updated_at") != base_updated_at
        ):
            return SaveResult(
                "stale",
                slug=slug,
                message=(
                    f"{slug} changed since you opened it "
                    f"(now updated {current.get('updated_at')})."
                ),
            )

        # Everything that can be checked before the first write is checked
        # here: a mistyped slug found after the field update has landed leaves a
        # half-applied edit, and one found after an unlink has already removed
        # the dependency it was meant to replace.
        added_blockers = sorted(set(form.blocked_by) - set(base.blocked_by))
        new_parent = form.parent if form.parent != base.parent else ""
        for what, target in [("parent", new_parent)] + [
            ("blocker", b) for b in added_blockers
        ]:
            if not target:
                continue
            if target == slug:
                return SaveResult(
                    "invalid", slug=slug, message=f"{slug} cannot be its own {what}."
                )
            if self.load(target) is None:
                return SaveResult(
                    "invalid",
                    slug=slug,
                    message=f"No task {target!r} to use as {what}.",
                )

        changes = self.diff(base, form)
        parent_changed = form.parent != base.parent
        if parent_changed and form.parent:
            changes["parent"] = form.parent
        # An unreachable deployment queues each write in the journal rather
        # than failing it, and replay is oldest-first, so the link writes that
        # follow the update are queued behind it instead of being dropped.
        queued: list[str] = []
        warnings: list[str] = []
        if changes:
            result = self._tool("task_update")(slug=slug, **changes)
            if (note := _queued(result)) is not None:
                queued.append(note)
            elif not result:
                return SaveResult("missing", slug=slug, message=f"No task {slug!r}.")
            elif (why := _refusal(result)) is not None:
                return SaveResult("refused", slug=slug, message=why)
            elif isinstance(result, dict) and result.get("warning"):
                # Closing a task can leave dependents that could not be reopened.
                warnings.append(str(result["warning"]))

        link = self._tool("task_link")

        def relink(what: str, **kwargs: Any) -> bool:
            # A failed link must not read as a failed save: the update above
            # has already landed, so raising would leave a half-written task
            # and a stale-looking editor. Report it and carry on.
            try:
                answer = link(**kwargs)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"{what}: {type(exc).__name__}: {exc}")
                return False
            if (note := _queued(answer)) is not None:
                queued.append(note)
            elif (why := _refusal(answer)) is not None:
                warnings.append(f"{what}: {why}")
                return False
            return True

        # Additions first: when a replacement fails, the dependency it was
        # meant to replace is still in place rather than already removed.
        added_ok = True
        for blocker in added_blockers:
            added_ok &= relink(
                f"blocked by {blocker}",
                from_slug=blocker,
                to_slug=slug,
                kind="blocks",
            )
        removed_blockers = sorted(set(base.blocked_by) - set(form.blocked_by))
        # The parent to drop is the one stored now, not the one the editor
        # opened with: after a concurrent re-parent and an overwrite, removing
        # the stale one would leave the stored edge behind. Re-parenting leaves
        # the old edge, and clearing has no task_update form, so both go
        # through task_link.
        # The parent the editor opened with can differ from the stored one, and
        # task_update leaves its edge behind too, so both are dropped (removing
        # an edge that is not there is a no-op).
        stored_parent = current.get("parent_slug") or ""
        drop_parents = (
            sorted({p for p in (stored_parent, base.parent) if p and p != form.parent})
            if parent_changed
            else []
        )
        # The new parent is already written by task_update above, so replacing
        # the old one never depends on a blocker addition having worked.
        for old_parent in drop_parents:
            relink(
                f"unparent from {old_parent}",
                from_slug=old_parent,
                to_slug=slug,
                kind="parent",
                remove=True,
            )
        if not added_ok and removed_blockers:
            warnings.append(
                "Kept the existing blockers: a new link failed, so nothing was "
                "unblocked."
            )
        else:
            for blocker in removed_blockers:
                relink(
                    f"unblock from {blocker}",
                    from_slug=blocker,
                    to_slug=slug,
                    kind="blocks",
                    remove=True,
                )
        if queued:
            extra = f" (+{len(queued) - 1} more queued)" if len(queued) > 1 else ""
            return SaveResult(
                "queued",
                slug=slug,
                message=queued[0] + extra,
                warnings=tuple(warnings),
            )
        return SaveResult("saved", slug=slug, warnings=tuple(warnings))


def with_changes(form: TaskForm, **changes: Any) -> TaskForm:
    """``form`` with some fields replaced (a thin ``dataclasses.replace``)."""
    return replace(form, **changes)
