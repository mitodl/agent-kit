"""One team memory matching what the user just typed, for the context hook.

A trial, off unless ``WITAN_PROMPT_MEMORY`` is ``1``: it sends what someone types
to a server their team shares, so each person turns it on for themselves.
Memories surfaced on a ``task_claim`` get opened in about 2.3% of cases, and this
stays only if its own do at least as often. That is measured in the deployment's
logs, so there is no lookup on a local store.

What is sent is bounded by what BM25 can judge. Its score is a sum over the
query's terms, so a long prompt clears any fixed floor on ordinary words: of one
person's typed prompts, 68% of those of 31 to 60 words and all of the longer ones
matched something, mostly unrelated, against 22% at 16 to 30 words. At three
words or fewer ("yes, merge it") nothing matched. Of 400 more prompts inside the
limits, 10% matched, and about a third of those matches looked useful.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path

from witan_core.observability import get_logger

from . import provenance, session_state

logger = get_logger("witan.prompt_memory")

ENABLED_ENV = "WITAN_PROMPT_MEMORY"
BUDGET_SECONDS = 5.0
"""How long the hook waits for the lookup, which runs beside its other reads.

A match that arrives later is dropped, though the server has logged it as
surfaced, and it can match again on a later prompt. So measure the open rate per
distinct (session, slug), and read it as a lower bound.
"""

_MIN_WORDS = 4
_MAX_WORDS = 30


def enabled() -> bool:
    return os.environ.get(ENABLED_ENV) == "1"


def searchable(payload: dict) -> bool:
    """Whether a hook payload carries a prompt worth matching.

    The hook also fires for text nobody typed: a harness message arrives in an
    XML-style tag (``<task-notification>``) and a slash command as ``/name``.
    Pasted text is not typed either, and a few words of it can be a whole log,
    but only Claude Code's ``<pasted_content>`` tag gives it away. A short paste
    the client leaves unmarked is sent.

    A payload with no session id is refused too. Without one the same memory
    would be shown on every prompt, and a read could not be tied to it.

    :param payload: The hook's stdin JSON.
    """
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not payload.get("session_id"):
        return False
    prompt = prompt.strip()
    if prompt.startswith(("<", "/")) or "<pasted_content" in prompt:
        return False
    return _MIN_WORDS <= len(prompt.split()) <= _MAX_WORDS


def _shown_file(session_id: str) -> Path:
    digest = hashlib.sha256(session_id.encode()).hexdigest()[:16]
    return session_state.session_state_dir() / f"witan-shown-{digest}.json"


def shown(session_id: str) -> list[str]:
    """Slugs already shown in this session; ``[]`` when the record is unusable.

    Losing the record shows a memory a second time, so it can live in the temp
    dir.
    """
    try:
        slugs = json.loads(_shown_file(session_id).read_text())
    except (OSError, ValueError):
        return []
    return slugs if isinstance(slugs, list) else []


def lookup(call: Callable[..., list[dict]], payload: dict) -> list[dict]:
    """The memory matching ``payload``'s prompt; ``[]`` for none or a failure.

    :param call: The deployment's ``memory_for_prompt``.
    :param payload: A hook payload that :func:`searchable` accepted.
    """
    try:
        return call(
            prompt=payload["prompt"].strip(),
            exclude=shown(payload["session_id"]),
            session_id=payload["session_id"],
        )
    except (Exception, SystemExit) as exc:  # noqa: BLE001 -- never fail the hook
        # The type only: the message could quote the prompt.
        logger.debug("witan.prompt_memory.failed", error=type(exc).__name__)
        return []


def render(memories: list[dict], session_id: str) -> str:
    """The block to inject for ``memories``, recording them as shown.

    It spells out the ``memory_get`` call with the session id, because that is
    what ties the read to this surfacing in the logs: the hook is its own
    process, so its client instance is never the agent's.
    """
    if not memories:
        return ""
    lines = [
        "## Team Memory That May Match This Prompt",
        "",
        provenance.TEAMMATE_NOTES,
        "",
    ]
    for m in memories:
        author, title, excerpt = (
            " ".join(m[field].split()) for field in ("author", "title", "excerpt")
        )
        lines += [f"- **{title}** ({author})", f"  {excerpt}"]
        if notice := m["screening"].get("notice"):
            lines.append(f"  {notice}")
        lines.append(
            f'  Full text: `memory_get(slug="{m["slug"]}", session_id="{session_id}")`'
        )
    session_state.write_private(
        _shown_file(session_id),
        json.dumps([*shown(session_id), *(m["slug"] for m in memories)]),
    )
    return "\n".join(lines)
