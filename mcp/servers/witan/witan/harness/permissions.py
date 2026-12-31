"""What a runner lets an ACP harness do without asking a person.

A runner answers ``session/request_permission`` itself. It allows ``read``,
``search``, ``edit`` and ``execute`` tool calls that name at least one location,
when every location resolves inside the session's worktree. Everything else goes
to a person.

This is a check on what the harness says, not a sandbox:

- An ``execute`` call's location is the directory the command starts in.
  ``cat ~/.ssh/config`` run from the worktree is allowed, because nothing in
  the request says what the command touches.
- Only tool calls the harness asks about are checked. One it runs without
  asking, because of its own configuration, never gets here.
- What a command starts runs unchecked, and may outlive the session.
- Paths are resolved when the request arrives. A symlink swapped in between
  the answer and the call is not caught.

Containing a worker that is wrong or hostile takes a container or a separate
user account.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ALLOWED_KINDS = frozenset({"read", "search", "edit", "execute"})

_URI = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass(frozen=True)
class ToolCallFacts:
    """What the harness has said about one tool call so far.

    :param kinds: Every kind it gave. A request can disagree with the update
        before it (OpenCode asks about a path outside its directory as
        ``other``, on a call it announced as ``read``), so all must be allowed.
    :param locations: The paths it named, in ``locations``, its diffs and its
        raw input.
    """

    kinds: frozenset[str] = frozenset()
    locations: tuple[Any, ...] = ()

    def updated(self, call: Mapping[str, Any]) -> ToolCallFacts:
        """These facts after a ``tool_call`` or ``tool_call_update``, whose
        locations replace the earlier ones when it has any."""
        return ToolCallFacts(self._kinds(call), _locations(call) or self.locations)

    def with_request(self, call: Mapping[str, Any]) -> ToolCallFacts:
        """These facts and a permission request's own ``toolCall``, whose
        locations add to the earlier ones."""
        return ToolCallFacts(self._kinds(call), self.locations + _locations(call))

    def _kinds(self, call: Mapping[str, Any]) -> frozenset[str]:
        kind = call.get("kind")
        return self.kinds | {str(kind)} if kind else self.kinds


def _field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, Mapping) else None


def _locations(call: Mapping[str, Any]) -> tuple[Any, ...]:
    raw = call.get("rawInput")
    files = _field(raw, "files")
    if not isinstance(files, list):
        files = []
    paths = [_field(item, "path") for item in call.get("locations") or ()]
    if not files:
        # OpenCode's patch tool joins the names of the files it changes with
        # ", ". Taken as one path, that is a harmless file nobody has.
        paths = [_Joined(p) if isinstance(p, str) and ", " in p else p for p in paths]
    for item in files:
        paths.append(_field(item, "filePath"))
        if (moved := _field(item, "movePath")) is not None:
            paths.append(moved)
    paths += [
        _field(item, "path")
        for item in call.get("content") or ()
        if _field(item, "type") == "diff"
    ]
    if not paths and call.get("kind") == "search" and _field(raw, "pattern"):
        # A search that names no path covers the worktree.
        paths = [_field(raw, "path") or "."]
    return tuple(paths)


class _Joined(str):
    """A location that may be several paths in one string."""


def _inside(path: Any, worktree: Path) -> bool:
    # A harness may expand `~` or read a URI where joining either to the
    # worktree would make it look like a file in there.
    if not isinstance(path, str) or not path or path[0] == "~" or _URI.match(path):
        return False
    try:
        return (worktree / path).resolve().is_relative_to(worktree.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def _reaches(path: str, worktree: Path, names: Collection[str]) -> bool:
    """Whether ``path``, as given or resolved, goes through one of ``names``."""
    given = worktree / path
    parts = {
        part.casefold()
        for p in (given, given.resolve())
        for part in (p.relative_to(worktree) if p.is_relative_to(worktree) else p).parts
    }
    return not parts.isdisjoint(name.casefold() for name in names)


def refusal(
    facts: ToolCallFacts, worktree: Path, reserved: Collection[str] = ()
) -> str | None:
    """Why a person has to decide this call, or ``None`` when it is allowed.

    :param reserved: File and directory names no edit may go through, in any
        case: the harness's own config, which could loosen what it asks about.
    """
    if outside := [p for p in facts.locations if not _inside(p, worktree)]:
        return f"outside the worktree {worktree}: {', '.join(map(str, outside))}"
    if not facts.kinds:
        return "the request does not say what kind of tool call it is"
    if other := sorted(facts.kinds - ALLOWED_KINDS):
        return f"{', '.join(other)} calls need a person"
    if not facts.locations:
        return "the request names no location"
    if joined := [p for p in facts.locations if isinstance(p, _Joined)]:
        return f"this may be one path or several: {'; '.join(joined)}"
    if "edit" in facts.kinds and (
        config := [p for p in facts.locations if _reaches(p, worktree, reserved)]
    ):
        return f"an edit of the harness's own config: {', '.join(config)}"
    return None


def allow_once(options: Iterable[Mapping[str, Any]]) -> str | None:
    """The id of the option that allows this call alone. An ``allow_always``
    would answer later calls that were never checked, so it is not used."""
    return next((o["optionId"] for o in options if o.get("kind") == "allow_once"), None)
