"""External references: what a linked URL names (ADR 0014).

Pure functions over URLs and records. The fenced writes that store an
``ExternalRef`` are in :mod:`witan.server`.
"""

from __future__ import annotations

import re
import string
from collections.abc import Callable
from typing import Literal, NamedTuple

from . import live_pr
from .config import TrackerConfig


class Ref(NamedTuple):
    slug: str
    provider: str
    item: str
    url: str
    kind: str
    """``issue``, ``pr``, ``web``, or ``text`` for a value that is no URL.

    A ``text`` reference has no slug: nothing links to it.
    """


_WEB_URL = re.compile(
    r"^(?P<scheme>(?ai:https?))://(?P<authority>[^/?#]+)(?P<rest>.*)$"
)
_ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)
_DEFAULT_PORTS = {"http": ":80", "https": ":443"}


def is_url(value: str) -> bool:
    """Whether ``value`` is a single http(s) URL."""
    return not live_pr.has_gap(value) and _WEB_URL.match(value) is not None


def _web_url(url: str) -> str:
    """``url`` with its scheme and host lowercased and a default port dropped."""
    scheme, authority, rest = _WEB_URL.match(url).group("scheme", "authority", "rest")
    scheme = scheme.lower()
    userinfo, at, host = authority.rpartition("@")
    # ASCII only: `str.lower` turns KELVIN SIGN into `k`, another host's name.
    host = host.translate(_ASCII_LOWER).removesuffix(_DEFAULT_PORTS[scheme])
    return f"{scheme}://{userinfo}{at}{host}{rest}"


def parse_ref(url: str) -> Ref:
    """The reference ``url`` names.

    A GitHub issue or pull request URL is read whatever is configured. Any
    other http(s) URL, GitHub's other pages and doubtful spellings of an issue
    included, is a ``web`` reference. Anything else is ``text``.
    """
    url = url.strip()
    if not url:
        raise ValueError("a reference URL cannot be blank")
    if parsed := live_pr.parse(url):
        kind, canonical, item = parsed
        return Ref(f"github:{item.lower()}", "github", item, canonical, kind)
    if not is_url(url):
        return Ref("", "", url, url, "text")
    url = _web_url(url)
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


def note_line(ref: Ref) -> str:
    """The description line that keeps an association no field can hold."""
    return f"Related tracker item: {ref.url}"


def with_urls(row: dict, urls: dict[str, str]) -> dict:
    """``row`` with ``tracker_url`` and ``change_urls`` for the references it names.

    ``urls`` maps an ``ExternalRef`` slug to its URL.
    """
    tracker, changes = row.get("tracker_ref"), row.get("change_refs") or []
    if tracker in urls:
        row = {**row, "tracker_url": urls[tracker]}
    if changes:
        row = {**row, "change_urls": [urls[s] for s in changes if s in urls]}
    return row


def attach(
    read: Callable, node_type: Literal["Task", "WorkflowProject"], rows: list[dict]
) -> list[dict]:
    """``rows`` from a list read, with the reference fields of those that have any.

    The list queries do not select them: the context hook runs those against a
    local store that may not have the fields yet. ``read`` is a client's.
    """
    if not rows:
        return rows
    query = "task_refs_by_slugs" if node_type == "Task" else "project_refs_by_slugs"
    named = {
        r["slug"]: {k: v for k, v in r.items() if k != "slug" and v}
        for r in read("read.gq", query, {"slugs": [r["slug"] for r in rows]})
    }
    slugs = sorted(
        {
            slug
            for fields in named.values()
            for slug in [fields.get("tracker_ref"), *fields.get("change_refs", [])]
            if slug
        }
    )
    if not slugs:
        return rows
    urls = {
        r["slug"]: r["url"] for r in read("read.gq", "external_refs", {"slugs": slugs})
    }
    return [with_urls({**row, **named.get(row["slug"], {})}, urls) for row in rows]


def item_urls(record: dict, field: str) -> list[str]:
    """What ``record`` is the work for: ``tracker_url``, then the old ``field``
    when it names something no other reference of the record does. A value set
    there after the migration would otherwise be hidden.
    """
    tracker, old = record.get("tracker_url"), record.get(field)
    if not tracker:
        return [old] if old else []

    def names(url: str) -> str:
        return parse_ref(url).slug or url

    known = [tracker, *(record.get("change_urls") or []), record.get("github_pr")]
    known = {names(url) for url in known if url and url.strip()}
    differs = old and old.strip() and names(old) not in known
    return [tracker, old] if differs else [tracker]


def url_of(slug: str) -> str:
    """A URL for ``slug`` when its node is not at hand."""
    provider, _, item = slug.partition(":")
    if provider != "github":
        return item
    repo, _, number = item.partition("#")
    return f"https://github.com/{repo}/issues/{number}"


def with_note(description: str | None, ref: Ref) -> str:
    """``description`` with ``ref``'s note line added."""
    return f"{description or ''}\n\n{note_line(ref)}".lstrip()


def carried(record: dict, ref: Ref) -> bool:
    """Whether ``record`` still names ``ref`` without its old-field value.

    ``record`` is a task or project row. This is what the later removal of
    ``external_uri`` and ``github_issue`` has to check first.
    """
    github_pr = record.get("github_pr")
    pr = live_pr.parse(github_pr) if github_pr else None
    # Whole lines, and not `splitlines`: a free-text value can hold line breaks.
    description = f"\n{record.get('description') or ''}\n"
    return f"\n{note_line(ref)}\n" in description or (
        bool(ref.slug)
        and (
            record.get("tracker_ref") == ref.slug
            or ref.slug in (record.get("change_refs") or [])
            or bool(pr and f"github:{pr[2].lower()}" == ref.slug)
        )
    )
