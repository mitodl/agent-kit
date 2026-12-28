"""External references: what a linked URL names (ADR 0014).

Pure functions over URLs and records. The fenced writes that store an
``ExternalRef`` are in :mod:`witan.server`.
"""

from __future__ import annotations

from typing import NamedTuple

from . import live_pr
from .config import TrackerConfig


class Ref(NamedTuple):
    slug: str
    provider: str
    item: str
    url: str
    kind: str
    """``issue``, ``pr`` or ``web``."""


def parse_ref(url: str) -> Ref:
    """The reference ``url`` names.

    A GitHub issue or pull request URL is read whatever is configured. Anything
    else, GitHub's other pages included, is a ``web`` reference to the URL as
    given.
    """
    url = url.strip()
    if not url:
        raise ValueError("a reference URL cannot be blank")
    if parsed := live_pr.parse(url):
        kind, canonical, item = parsed
        return Ref(f"github:{item.lower()}", "github", item, canonical, kind)
    return Ref(f"web:{url}", "web", url, url, "web")


def tracker_for(trackers: list[TrackerConfig], ref: Ref) -> str | None:
    """The first configured tracker whose ``repos`` hold ``ref``'s item."""
    repo = ref.item.partition("#")[0].lower()
    return next(
        (
            t.name
            for t in trackers
            if t.provider == ref.provider and repo in (r.lower() for r in t.repos)
        ),
        None,
    )
