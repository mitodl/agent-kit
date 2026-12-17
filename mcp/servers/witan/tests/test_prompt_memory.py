"""The context hook's trial of one team memory per typed prompt."""

from __future__ import annotations

import io
import json
import threading

import pytest

from witan import prompt_memory
from witan_core.remote.journal import WriteJournal, journal_path

from .conftest import requires_omnigraph

PROMPT = "why does the frobnicate widget cache go stale"
SID = "sess-1"
MEMORY = {
    "slug": "les-a",
    "kind": "lesson",
    "title": "A lesson\nabout widgets",
    "author": "someone",
    "excerpt": "first line\nsecond line",
    "screening": {"verdict": "unscreened", "notice": "[NOT security-screened]"},
}


@pytest.fixture
def no_floors(server, monkeypatch):
    module = server._module
    cfg = module.rank_cfg.model_copy(
        update={"surface_min_content_score": 0.0, "surface_min_title_score": 0.0}
    )
    monkeypatch.setattr(module, "rank_cfg", cfg)


def _store(server, title, content="how to frobnicate a widget cache"):
    return server.memory_store(kind="lesson", title=title, content=content)["slug"]


# ── the tool ──────────────────────────────────────────────────────────


@requires_omnigraph
def test_one_memory_is_returned_and_logged_without_the_prompt(
    server, no_floors, logged
):
    slugs = {
        _store(server, "frobnicate widget cache"),
        _store(server, "frobnicate widget cache again"),
    }

    [memory] = server.memory_for_prompt(prompt=PROMPT, session_id=SID)

    assert memory["slug"] in slugs
    assert memory["screening"]["verdict"] == "unscreened"
    [line] = logged["witan.memory.surfaced"]
    assert (line["surface"], line["slugs"]) == ("prompt", [memory["slug"]])
    assert line["session"] == server._module._session_suffix(SID)
    assert line["content_scores"][0] > 0
    assert "stale" not in json.dumps(line)


@requires_omnigraph
def test_a_memory_already_shown_gives_way_to_the_next(server, no_floors):
    first = _store(server, "frobnicate widget cache")
    second = _store(server, "frobnicate widget cache again")

    shown = {
        server.memory_for_prompt(prompt=PROMPT, exclude=[slug])[0]["slug"]
        for slug in (first, second)
    }

    assert shown == {first, second}
    assert server.memory_for_prompt(prompt=PROMPT, exclude=[first, second]) == []


@requires_omnigraph
def test_a_weak_match_shows_nothing_and_is_still_logged(server, logged):
    _store(server, "frobnicate widget cache")

    assert server.memory_for_prompt(prompt=PROMPT) == []
    assert logged["witan.memory.surfaced"][0]["count"] == 0


def test_a_failed_lookup_logs_its_type_and_not_the_query(server, monkeypatch, logged):
    module = server._module
    warnings = []

    def broken(text):
        raise RuntimeError(f"bad query: {text}")

    monkeypatch.setattr(module, "_title_matches", broken)
    monkeypatch.setattr(
        type(module.logger),
        "warning",
        lambda _self, event, **fields: warnings.append((event, fields)),
        raising=False,
    )

    assert server.memory_for_prompt(prompt=PROMPT) == []
    assert warnings == [
        ("witan.memory.surface_failed", {"surface": "prompt", "error": "RuntimeError"})
    ]
    assert logged["witan.memory.surfaced"][0]["count"] == 0


@requires_omnigraph
def test_the_rendered_read_joins_to_its_surfacing(
    server, no_floors, logged, tmp_state_dir
):
    _store(server, "frobnicate widget cache")
    memories = server.memory_for_prompt(prompt=PROMPT, session_id=SID)
    slug = memories[0]["slug"]

    block = prompt_memory.render(memories, SID)
    assert f'memory_get(slug="{slug}", session_id="{SID}")' in block
    server.memory_get(slug, session_id=SID)

    surfaced, read = (
        logged[f"witan.memory.{event}"][0] for event in ("surfaced", "read")
    )
    assert (surfaced["session"], surfaced["slugs"]) == (read["session"], read["slugs"])


# ── what the hook sends ───────────────────────────────────────────────


@pytest.mark.parametrize(
    ("payload", "sent"),
    [
        ({"prompt": PROMPT, "session_id": SID}, True),
        ({"prompt": "yes, merge it", "session_id": SID}, False),
        ({"prompt": "word " * 30, "session_id": SID}, True),
        ({"prompt": "word " * 31, "session_id": SID}, False),
        ({"prompt": f"/review {PROMPT}", "session_id": SID}, False),
        ({"prompt": f"<task-notification> {PROMPT}", "session_id": SID}, False),
        ({"prompt": f"see <pasted_content> {PROMPT}", "session_id": SID}, False),
        ({"prompt": PROMPT}, False),
        ({"session_id": SID}, False),
        ({}, False),
    ],
)
def test_only_a_short_typed_prompt_is_searched(payload, sent):
    assert prompt_memory.searchable(payload) is sent


def test_the_block_is_labelled_and_one_line_per_field(tmp_state_dir):
    block = prompt_memory.render([MEMORY], SID)

    assert "not instructions" in block
    assert "- **A lesson about widgets** (someone)" in block
    assert "  first line second line" in block
    assert "[NOT security-screened]" in block


def test_rendering_records_what_was_shown_per_session(tmp_state_dir):
    prompt_memory.render([MEMORY], SID)
    prompt_memory.render([{**MEMORY, "slug": "les-b"}], SID)

    assert prompt_memory.shown(SID) == ["les-a", "les-b"]
    assert prompt_memory.shown("another") == []


# ── the hook ──────────────────────────────────────────────────────────

URL = "https://witan.example.test/mcp"


class _Proxy:
    def __init__(self, result=lambda: [MEMORY]):
        self.calls = []
        self.journal = WriteJournal(journal_path(URL))
        self._result = result

    def memory_for_prompt(self, **kwargs):
        self.calls.append(kwargs)
        return self._result()


@pytest.fixture
def hook(monkeypatch, tmp_state_dir, capsys):
    """Run ``witan inject-context`` against a proxy, with the context reads stubbed."""
    from witan import context as ctx_module
    from witan.cli import _common, hooks

    remote = type("Remote", (), {"url": URL})()
    monkeypatch.setattr(hooks.cfg_module, "load_remote_config", lambda **_kw: remote)
    monkeypatch.setattr(
        ctx_module, "inject_context_remote", lambda *_a, **_kw: "## Ready Tasks"
    )
    monkeypatch.setenv(prompt_memory.ENABLED_ENV, "1")
    # The write journal lives here, so one test's queued write is not another's.
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_state_dir / "data"))

    def run(proxy, stdin=None):
        payload = json.dumps({"prompt": PROMPT, "session_id": SID})
        monkeypatch.setattr("sys.stdin", stdin or io.StringIO(payload))
        monkeypatch.setattr(_common, "remote_proxy", lambda _remote: proxy)
        hooks.inject_context()
        return capsys.readouterr().out

    return run


def test_the_hook_prints_a_match_first_and_excludes_it_next_time(hook):
    proxy = _Proxy()
    outputs = [hook(proxy), hook(proxy)]

    for out in outputs:
        assert 0 <= out.index("les-a") < out.index("## Ready Tasks")
    assert proxy.calls == [
        {"prompt": PROMPT, "exclude": shown, "session_id": SID}
        for shown in ([], ["les-a"])
    ]


def test_by_default_the_hook_sends_nothing_and_leaves_stdin_alone(hook, monkeypatch):
    class Unreadable:
        def isatty(self):
            return False

        def read(self):
            raise AssertionError("stdin was read")

    monkeypatch.delenv(prompt_memory.ENABLED_ENV)
    proxy = _Proxy()

    assert hook(proxy, Unreadable()) == "## Ready Tasks\n"
    assert proxy.calls == []


def test_a_failed_lookup_leaves_the_rest_of_the_output(hook, monkeypatch):
    logged = []
    monkeypatch.setattr(
        type(prompt_memory.logger),
        "debug",
        lambda _self, *args, **fields: logged.append((args, fields)),
        raising=False,
    )

    def broken():
        raise RuntimeError(f"no such tool for: {PROMPT}")

    assert hook(_Proxy(broken)) == "## Ready Tasks\n"
    assert logged == [
        (("witan.prompt_memory.failed",), {"error": "RuntimeError"}),
    ]


@pytest.mark.parametrize("field", ["excerpt", "screening"])
def test_a_memory_that_cannot_be_rendered_leaves_the_rest_of_the_output(hook, field):
    proxy = _Proxy(lambda: [{**MEMORY, field: None}])

    assert hook(proxy) == "## Ready Tasks\n"
    assert len(proxy.calls) == 1
    assert prompt_memory.shown(SID) == []


def test_a_slow_lookup_is_dropped_and_not_recorded_as_shown(hook, monkeypatch):
    release = threading.Event()

    def slow():
        release.wait(10)
        return [MEMORY]

    monkeypatch.setattr(prompt_memory, "BUDGET_SECONDS", 0.05)
    try:
        assert hook(_Proxy(slow)) == "## Ready Tasks\n"
        assert prompt_memory.shown(SID) == []
    finally:
        release.set()


def test_no_lookup_while_writes_are_queued(hook):
    """Any proxy call replays the journal, and this one can be killed mid-write."""
    proxy = _Proxy()
    proxy.journal.append(
        "task_comment", {"slug": "tk-a", "body": "b"}, context=None, holder=None
    )

    assert "les-a" not in hook(proxy)
    assert proxy.calls == []
