"""What a runner lets an ACP harness do without asking a person.

A runner answers ``session/request_permission`` itself. It allows ``read``,
``edit`` and ``execute`` tool calls that name at least one location, when every
location resolves inside the session's worktree. Everything else goes to a
person.

This is a check on what the harness says, not a sandbox:

- An ``execute`` call's location is the directory the command starts in.
  ``cat ~/.ssh/config`` run from the worktree is allowed, because nothing in
  the request says what the command touches.
- Only tool calls the harness asks about are checked. One it runs without
  asking, because of its own configuration, never gets here.
- Paths are resolved when the request arrives. A symlink swapped in between
  the answer and the call is not caught.

Containing a worker that is wrong or hostile takes a container or a separate
user account.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ALLOWED_KINDS = frozenset({"read", "edit", "execute"})

_URI = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")


@dataclass(frozen=True)
class ToolCallFacts:
    """What the harness has said about one tool call so far.

    :param kinds: Every kind it gave. A request can disagree with the update
        before it (OpenCode asks about a path outside its directory as
        ``other``, on a call it announced as ``read``), so all must be allowed.
    :param locations: The paths it named.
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


def _locations(call: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(
        item.get("path") if isinstance(item, Mapping) else None
        for item in call.get("locations") or ()
    )


def _inside(path: Any, worktree: Path) -> bool:
    # A harness may expand `~` or read a URI where joining either to the
    # worktree would make it look like a file in there.
    if not isinstance(path, str) or not path or path[0] == "~" or _URI.match(path):
        return False
    try:
        return (worktree / path).resolve().is_relative_to(worktree.resolve())
    except (OSError, RuntimeError, ValueError):
        return False


def refusal(facts: ToolCallFacts, worktree: Path) -> str | None:
    """Why a person has to decide this call, or ``None`` when it is allowed."""
    if outside := [p for p in facts.locations if not _inside(p, worktree)]:
        return f"outside the worktree {worktree}: {', '.join(map(str, outside))}"
    if not facts.kinds:
        return "the request does not say what kind of tool call it is"
    if other := sorted(facts.kinds - ALLOWED_KINDS):
        return f"{', '.join(other)} calls need a person"
    if not facts.locations:
        return "the request names no location"
    return None


def allow_once(options: Iterable[Mapping[str, Any]]) -> str | None:
    """The id of the option that allows this call alone. An ``allow_always``
    would answer later calls that were never checked, so it is not used."""
    return next((o["optionId"] for o in options if o.get("kind") == "allow_once"), None)
