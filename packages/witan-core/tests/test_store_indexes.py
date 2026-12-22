"""The wording `witan setup` prints from `store_indexes.upgrade_note`. The
index checks themselves run against the real binary in test_binary_contract."""

import subprocess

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


_TARGET_LINE = "target /g.omni (inline): direct graph /g.omni; provider=Local\n"
_SKILL_HINT = (
    "hint: `omnigraph skill show` prints the guide to Omnigraph's query "
    "language, commands and errors\n"
)


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [
        # Where 0.18.0 and 0.18.1 print a `--json` call's error (measured).
        (
            '{"error": "no graph at \'/g.omni\'", "code": "not_found"}',
            _TARGET_LINE + _SKILL_HINT,
        ),
        ("", _TARGET_LINE + "no graph at '/g.omni' (not_found)\n" + _SKILL_HINT),
    ],
)
def test_the_note_gives_the_error_the_binary_reported(monkeypatch, stdout, stderr):
    monkeypatch.setattr(
        store_indexes,
        "_run",
        lambda *args: subprocess.CompletedProcess(args, 1, stdout, stderr),
    )

    assert store_indexes.upgrade_note("omnigraph", "/g.omni", _REMEDY) == (
        "/g.omni: the installed omnigraph cannot check it "
        "(no graph at '/g.omni' (not_found)). " + _REMEDY
    )
