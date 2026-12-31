"""Harness adapters: start, watch and resume a coding agent session.

Every adapter normalizes its harness's output into ACP v1 session updates
(:mod:`.acp`) and appends them to a per-session JSONL event log. Native
adapters drive a harness's own CLI; an ACP adapter can drive any agent that
speaks the protocol and relay its updates as they are.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .base import (
    AgentSession,
    Capability,
    Exit,
    HarnessAdapter,
    ResumeUnavailable,
    SessionRef,
    SessionSpec,
    Unsupported,
)
from .claude import ClaudeAdapter
from .native import CliAdapter
from .pi import PiAdapter
from .transport import read_event_log

if TYPE_CHECKING:
    from .acp_adapter import AcpAdapter

ADAPTERS: dict[str, type[CliAdapter]] = {
    ClaudeAdapter.name: ClaudeAdapter,
    PiAdapter.name: PiAdapter,
}
"""Native adapters by the name ``WorkflowSession.harness`` records."""

ACP_HARNESSES = ("opencode",)
"""Harnesses run through :class:`.acp_adapter.AcpAdapter`. Only ones whose
permission requests were checked against a real run: an agent that acts
without asking leaves the runner's policy nothing to decide."""


def adapter_for(harness: str) -> CliAdapter | AcpAdapter:
    """The adapter that runs ``harness``.

    :raises ImportError: for an ACP harness without the ``acp`` extra.
    :raises ValueError: for a harness no adapter runs.
    """
    if harness in ADAPTERS:
        return ADAPTERS[harness]()
    if harness not in ACP_HARNESSES:
        known = ", ".join([*ADAPTERS, *ACP_HARNESSES])
        raise ValueError(f"no adapter runs {harness!r}; expected one of {known}")
    try:
        from .acp_adapter import AcpAdapter
    except ModuleNotFoundError as exc:
        if exc.name != "acp":
            raise
        raise ImportError(
            f"running {harness} needs the acp extra: "
            "uv tool install 'witan-council[acp]'"
        ) from exc
    return AcpAdapter(harness)


__all__ = [
    "ACP_HARNESSES",
    "ADAPTERS",
    "AgentSession",
    "Capability",
    "ClaudeAdapter",
    "Exit",
    "HarnessAdapter",
    "PiAdapter",
    "ResumeUnavailable",
    "SessionRef",
    "SessionSpec",
    "Unsupported",
    "adapter_for",
    "read_event_log",
]
