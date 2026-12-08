"""What `reindex --rebuild` and `setup` make of a local code graph omnigraph
0.18 opens but cannot fully use: a full-text index an older release built, or
a branch view 0.17 created with no native ref. `store_health` (a count read)
passes on both, so without the index check `--rebuild` left them alone."""

from types import SimpleNamespace

import pytest

from witan_code import cli as cli_module
from witan_code import config as cfg_module
from witan_code import setup as code_setup
from witan_code import store as store_module
from witan_core import store_indexes
from witan_core.store_indexes import StoreIndexCheck

_LOCAL = SimpleNamespace(is_cluster=False)


def _ref(uri: str, *, remote: bool = False):
    return SimpleNamespace(uri=uri, is_remote=remote)


@pytest.fixture
def index_check(monkeypatch):
    """Answers the index check with whatever the test puts in ``result``."""
    state = {"result": StoreIndexCheck("s", (), ()), "asked": []}

    def _check(_binary, store):
        state["asked"].append(store)
        return state["result"]

    monkeypatch.setattr(store_indexes, "check_store_indexes", _check)
    monkeypatch.setattr(store_module, "_binary", lambda: "omnigraph")
    return state


def _health(monkeypatch, ok: bool):
    monkeypatch.setattr(
        store_module, "store_health", lambda *_a, **_k: SimpleNamespace(ok=ok)
    )


@pytest.mark.parametrize(
    ("healthy", "check", "expected"),
    [
        (False, StoreIndexCheck("s", (), ()), True),
        (True, StoreIndexCheck("s", ("main",), ()), True),
        (True, StoreIndexCheck("s", (), ("feat",)), True),
        (True, StoreIndexCheck("s", (), ()), False),
    ],
    ids=["unreadable", "stale-full-text", "unopenable-branch", "fine"],
)
def test_a_local_graph_is_rebuilt_for_what_the_index_check_finds(
    monkeypatch, index_check, healthy, check, expected
):
    _health(monkeypatch, healthy)
    index_check["result"] = check

    assert (
        cli_module._needs_rebuild(store_module, _ref("/g.omni"), None, bridge=False)
        is expected
    )


def test_a_served_graph_is_not_index_checked(monkeypatch, index_check):
    """`index status` runs against a local path; a served graph is rebuilt by
    its deployment, not by a client's reindex."""
    _health(monkeypatch, True)

    remote = _ref("https://graph.example", remote=True)
    assert not cli_module._needs_rebuild(store_module, remote, None, bridge=True)
    assert index_check["asked"] == []


def test_setup_names_the_reindex_for_each_local_graph_that_needs_it(
    tmp_path, monkeypatch
):
    repo = tmp_path / "repo.omni"
    bridge = tmp_path / "bridge.omni"
    repo.mkdir()
    bridge.mkdir()
    monkeypatch.setattr(cfg_module, "every_target_config", lambda: [_LOCAL])
    monkeypatch.setattr(
        store_module,
        "per_repo_stores",
        lambda _cfg: [
            _ref(str(repo)),
            _ref(str(tmp_path / "gone.omni")),
            _ref("https://graph.example", remote=True),
        ],
    )
    monkeypatch.setattr(store_module, "bridge_store", lambda _cfg: _ref(str(bridge)))
    asked: list[tuple[str, str]] = []

    def _note(_binary, store, remedy):
        asked.append((store, remedy))
        return None if store == str(bridge) else f"{store}: stale. {remedy}"

    monkeypatch.setattr(store_indexes, "upgrade_note", _note)

    notes = code_setup.code_store_upgrade_notes(tmp_path / "omnigraph", "witan code")

    assert asked == [
        (str(repo), "Run `witan code reindex --rebuild` in its checkout."),
        (str(bridge), "Run `witan code reindex --rebuild` in any indexed checkout."),
    ]
    assert notes == [
        f"{repo}: stale. Run `witan code reindex --rebuild` in its checkout."
    ]


def test_setup_on_a_served_install_asks_the_server_nothing(tmp_path, monkeypatch):
    """Every graph is remote then, and listing them is a call to the server."""
    monkeypatch.setattr(
        cfg_module, "every_target_config", lambda: [SimpleNamespace(is_cluster=True)]
    )
    monkeypatch.setattr(
        store_module, "bridge_store", lambda _cfg: pytest.fail("resolved a bridge")
    )
    monkeypatch.setattr(
        store_module, "per_repo_stores", lambda _cfg: pytest.fail("listed graphs")
    )

    assert code_setup.code_store_upgrade_notes(tmp_path / "omnigraph", "witan") == []


def test_setup_checks_every_targets_graphs_not_only_the_current_ones(
    tmp_path, monkeypatch
):
    """`setup` runs from wherever the user is, which routes to one target. The
    local graphs of every other target are just as stale after an upgrade."""
    for name in ("a.omni", "c.omni", "bridge.omni"):
        (tmp_path / name).mkdir()
    graphs = {
        "local-a": [str(tmp_path / "a.omni")],
        "served": ["https://graph.example"],
        "local-c": [str(tmp_path / "c.omni")],
    }
    monkeypatch.setattr(
        cfg_module,
        "every_target_config",
        lambda: [SimpleNamespace(name=n, is_cluster=n == "served") for n in graphs],
    )
    monkeypatch.setattr(
        store_module, "bridge_store", lambda _cfg: _ref(str(tmp_path / "bridge.omni"))
    )
    monkeypatch.setattr(
        store_module,
        "per_repo_stores",
        lambda cfg: [_ref(u) for u in graphs[cfg.name]],
    )
    asked: list[str] = []
    monkeypatch.setattr(
        store_indexes, "upgrade_note", lambda _b, store, _r: asked.append(store)
    )

    code_setup.code_store_upgrade_notes(tmp_path / "omnigraph", "witan code")

    assert asked == [
        str(tmp_path / "a.omni"),
        str(tmp_path / "bridge.omni"),
        str(tmp_path / "c.omni"),
    ]


def test_setup_skips_an_mcp_config_with_no_endpoint_without_resolving_it(
    tmp_path, monkeypatch
):
    """Global `code_transport = "mcp"` with `remote_url` only on named targets:
    the untargeted config has no endpoint, and resolving its bridge raises.
    A cluster config holds no local graph, so the scan never asks."""
    config = tmp_path / "config.toml"
    config.write_text(
        'code_transport = "mcp"\n'
        f'code_dir = "{tmp_path / "code"}"\n'
        "[targets.work]\n"
        'remote_url = "https://witan.example/mcp"\n'
        'match_orgs = ["example"]\n'
    )
    monkeypatch.setenv("WITAN_CONFIG", str(config))
    for var in ("WITAN_TARGET", "WITAN_CODE_TRANSPORT", "WITAN_CODE_SERVER"):
        monkeypatch.delenv(var, raising=False)

    assert code_setup.code_store_upgrade_notes(tmp_path / "omnigraph", "witan") == []
