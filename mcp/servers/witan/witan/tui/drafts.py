"""Autosaved drafts, so a crash or a refused write never loses a description.

A draft is local scratch: cheap to lose, and the graph is the durable record.
It lives under ``$XDG_STATE_HOME/witan/drafts`` (``~/.local/state`` by
default) and is deleted once the task is saved.

A draft keeps the form the editor was diffing against (``base``) beside the
edited one. Restoring onto a task that has moved on since then has to carry only
what the user changed; carrying every field would write the old values of the
ones they never touched back over someone else's edits (see :func:`merge`).
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from .service import TaskForm


@dataclass(frozen=True)
class Draft:
    form: TaskForm
    base: TaskForm


def _digest(*parts: str) -> str:
    return hashlib.sha1("\0".join(parts).encode(), usedforsecurity=False).hexdigest()[
        :10
    ]


def new_key(store: str, repo: str) -> str:
    """The draft key for a new task.

    Namespaced by the store it will be written to and by repo, so a draft
    written against one deployment or repo is never restored into another.
    """
    return "new-" + _digest(store, repo)


def task_key(store: str, slug: str) -> str:
    """The draft key for an edit of ``slug``, namespaced by store.

    ``--target`` switches between stores that reuse the same slugs.
    """
    return f"{slug}-{_digest(store)}"


def drafts_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "witan" / "drafts"


def _path(key: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in key)
    return drafts_dir() / f"{safe}.json"


def save(key: str, form: TaskForm, base: TaskForm) -> None:
    path = _path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"form": form.to_json(), "base": base.to_json()}))
    tmp.replace(path)


def load(key: str) -> Draft | None:
    try:
        data = json.loads(_path(key).read_text())
        return Draft(TaskForm.from_json(data["form"]), TaskForm.from_json(data["base"]))
    except (OSError, ValueError, TypeError, KeyError):
        return None


def discard(key: str) -> None:
    _path(key).unlink(missing_ok=True)


def merge(draft: Draft, current: TaskForm) -> TaskForm:
    """``current`` with the fields the user edited in ``draft`` laid over it.

    A field counts as edited when the draft's form differs from the draft's own
    base. Every other field keeps its current value, so changes made by others
    since the draft was written survive.
    """
    edited = {
        name: getattr(draft.form, name)
        for name in TaskForm.__dataclass_fields__
        if getattr(draft.form, name) != getattr(draft.base, name)
    }
    return TaskForm(**{**current.__dict__, **edited})
