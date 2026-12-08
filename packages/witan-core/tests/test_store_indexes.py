"""The wording `witan setup` prints from `store_indexes.upgrade_note`. The
index checks themselves run against the real binary in test_binary_contract."""

import pytest

from witan_core import store_indexes
from witan_core.store_indexes import StoreIndexCheck

_REMEDY = "Run `witan migrate storage`."


@pytest.mark.parametrize(
    ("check", "expected"),
    [
        (StoreIndexCheck("/g.omni", (), ()), None),
        (
            StoreIndexCheck("/g.omni", ("main", "feat"), ()),
            "/g.omni: full-text indexes need a rebuild on main, feat. " + _REMEDY,
        ),
        (
            StoreIndexCheck("/g.omni", ("main",), ("feat",)),
            "/g.omni: full-text indexes need a rebuild on main; branches with no "
            "native ref do not open: feat. " + _REMEDY,
        ),
    ],
    ids=["fine", "stale-full-text", "both"],
)
def test_the_note_names_each_finding_and_the_remedy(monkeypatch, check, expected):
    monkeypatch.setattr(store_indexes, "check_store_indexes", lambda _b, _s: check)

    assert store_indexes.upgrade_note("omnigraph", "/g.omni", _REMEDY) == expected


def test_a_store_the_binary_cannot_check_still_gets_the_remedy(monkeypatch):
    def _fails(_binary, store):
        raise RuntimeError(f"omnigraph branch list failed on {store}:\nError: boom")

    monkeypatch.setattr(store_indexes, "check_store_indexes", _fails)

    assert store_indexes.upgrade_note("omnigraph", "/g.omni", _REMEDY) == (
        "/g.omni: the installed omnigraph cannot check it (Error: boom). " + _REMEDY
    )
