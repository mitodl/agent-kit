"""Autosaved drafts, so a crash or a refused write never loses a description.

A draft is local scratch: cheap to lose, and the graph is the durable record.
It lives under ``$XDG_STATE_HOME/witan/drafts`` (``~/.local/state`` by
default) and is deleted once the task is saved.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from .service import TaskForm

NEW_KEY = "new"


def drafts_dir() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "witan" / "drafts"


def _path(key: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in key)
    return drafts_dir() / f"{safe}.json"


def save(key: str, form: TaskForm) -> None:
    path = _path(key)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(form.to_json()))
    tmp.replace(path)


def load(key: str) -> TaskForm | None:
    try:
        return TaskForm.from_json(json.loads(_path(key).read_text()))
    except (OSError, ValueError, TypeError):
        return None


def discard(key: str) -> None:
    _path(key).unlink(missing_ok=True)
