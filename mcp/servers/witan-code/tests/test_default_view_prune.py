"""The default view keeps a reindexed file's rows readable for the whole run.

Everyone reads a shared graph's default view, and its writer used to delete a
changed file's rows before loading them again, so the file's symbols and edges
were missing until the load committed. On a --force run, or the first CI run
after an INDEX_VERSION bump, that was every file of the graph. The default view
now loads first and then deletes only what the new parse no longer produces
(`indexer._stale_row_steps`).
"""

import pytest

from .conftest import requires_stack

V1 = """\
class Base:
    pass


class Service(Base):
    def run(self):
        \"\"\"Run it.\"\"\"
        return helper() + gone()


def helper():
    return 1


def gone():
    return 2
"""

# Drops `gone` (a symbol), Service's base (an edge between two survivors) and
# run's docstring (a field), and adds `added` with a call of its own.
V2 = """\
class Base:
    pass


class Service:
    def run(self):
        return helper()


def helper():
    return 1


def added():
    return helper()
"""


@pytest.fixture
def store(sample_repo):
    """``(cfg, reader, file_id)`` for a store holding V1 as ``svc.py``."""
    from witan_code import config as cfg_mod
    from witan_code import indexer
    from witan_code import repo as repo_mod
    from witan_code import store as store_mod
    from witan_code.graph import OmnigraphClient

    (sample_repo / "svc.py").write_text(V1)
    cfg = cfg_mod.load()
    indexer.index_path(sample_repo, config=cfg)
    slug = repo_mod.detect()
    reader = OmnigraphClient(str(store_mod.store_for_repo(slug, cfg)), cfg.queries_dir)
    return cfg, reader, f"{slug}#svc.py"


def _symbols(reader, file_id: str) -> set[str]:
    return {
        row["slug"]
        for row in reader.read(
            "code_read.gq", "symbol_ids_in_file", {"file_id": file_id}
        )
    }


def _edges(reader, file_id: str) -> set[tuple[str, str, str]]:
    from witan_code import indexer

    return {
        (edge, row["src"], row["dst"])
        for edge, (query, _) in indexer._PRUNED_EDGES.items()
        for row in reader.read("code_read.gq", query, {"file_ids": [file_id]})
    }


def _id(file_id: str, name: str) -> str:
    return f"{file_id}::{name}"


@pytest.fixture
def writes(monkeypatch, store):
    """Snapshot the file's symbols and edges before every write to the store."""
    from witan_code.graph import OmnigraphClient

    _, reader, file_id = store
    seen: list[tuple[str, set[str], set[tuple[str, str, str]]]] = []

    def watching(name):
        real = getattr(OmnigraphClient, name)

        def wrapper(self, *args, **kwargs):
            seen.append((name, _symbols(reader, file_id), _edges(reader, file_id)))
            return real(self, *args, **kwargs)

        monkeypatch.setattr(OmnigraphClient, name, wrapper)

    watching("load")
    watching("change_many")
    return seen


@requires_stack
def test_a_changed_file_keeps_its_symbols_and_edges_at_every_write(
    sample_repo, store, writes
):
    from witan_code import indexer

    cfg, reader, file_id = store
    before_symbols, before_edges = _symbols(reader, file_id), _edges(reader, file_id)
    (sample_repo / "svc.py").write_text(V2)
    indexer.index_path(sample_repo, config=cfg)
    after_symbols, after_edges = _symbols(reader, file_id), _edges(reader, file_id)

    kept_symbols = before_symbols & after_symbols
    kept_edges = before_edges & after_edges
    assert _id(file_id, "Service.run") in kept_symbols
    assert ("Calls", _id(file_id, "Service.run"), _id(file_id, "helper")) in kept_edges
    # The load, then the prune: both found the file whole.
    assert [name for name, _, _ in writes][:2] == ["load", "change_many"]
    for name, symbols, edges in writes:
        assert kept_symbols <= symbols, name
        assert kept_edges <= edges, name


@requires_stack
def test_the_prune_removes_what_the_new_parse_no_longer_produces(sample_repo, store):
    from witan_code import indexer

    cfg, reader, file_id = store
    assert ("Inherits", _id(file_id, "Service"), _id(file_id, "Base")) in _edges(
        reader, file_id
    )
    (sample_repo / "svc.py").write_text(V2)
    stats = indexer.index_path(sample_repo, config=cfg)
    assert stats.indexed == 1

    symbols = _symbols(reader, file_id)
    assert _id(file_id, "gone") not in symbols
    assert _id(file_id, "added") in symbols
    edges = _edges(reader, file_id)
    assert ("Inherits", _id(file_id, "Service"), _id(file_id, "Base")) not in edges
    assert ("Calls", _id(file_id, "added"), _id(file_id, "helper")) in edges
    assert not any(_id(file_id, "gone") in (src, dst) for _, src, dst in edges)
    [run] = reader.read(
        "code_read.gq", "get_symbol", {"id": _id(file_id, "Service.run")}
    )
    assert run["docstring"] is None
    callers = reader.read("code_read.gq", "callers", {"id": _id(file_id, "helper")})
    assert {c["qualified_name"] for c in callers} == {"Service.run", "added"}


@requires_stack
def test_an_unchanged_reparse_deletes_nothing(sample_repo, store, writes):
    from witan_code import indexer

    cfg, reader, file_id = store
    before = _symbols(reader, file_id), _edges(reader, file_id)
    stats = indexer.index_path(sample_repo, config=cfg, force=True)
    assert stats.indexed == 1
    # A load and no delete phase write: nothing was stale, so nothing was held
    # back for a second load either.
    assert [name for name, _, _ in writes] == ["load"]
    assert (_symbols(reader, file_id), _edges(reader, file_id)) == before


@requires_stack
def test_a_run_that_dies_before_the_prune_is_pruned_by_the_next(
    sample_repo, store, monkeypatch
):
    from witan_code import indexer
    from witan_code.graph import OmnigraphClient

    cfg, reader, file_id = store
    real = OmnigraphClient.change_many

    def dies(self, *args, **kwargs):
        raise RuntimeError("killed between the load and the prune")

    monkeypatch.setattr(OmnigraphClient, "change_many", dies)
    (sample_repo / "svc.py").write_text(V2)
    with pytest.raises(indexer.IndexFailed):
        indexer.index_path(sample_repo, config=cfg)
    # Loaded, not pruned: the old symbol is still there...
    assert _id(file_id, "gone") in _symbols(reader, file_id)

    # ...and the file's hash was held back, so an ordinary run with no change
    # on disk parses it again and finishes the prune.
    monkeypatch.setattr(OmnigraphClient, "change_many", real)
    stats = indexer.index_path(sample_repo, config=cfg)
    assert stats.indexed == 1
    assert _id(file_id, "gone") not in _symbols(reader, file_id)


@requires_stack
def test_a_narrowed_all_drops_the_package_reexport(tmp_path, monkeypatch):
    """A re-export reads the submodule's ``__all__``, so an ``__init__`` this
    run does not change can stop re-exporting a symbol that still exists. The
    re-linked ``__init__``'s edge has to be pruned, not only its own rows."""
    from witan_code import config as cfg_mod
    from witan_code import indexer
    from witan_code import store as store_mod
    from witan_code.graph import OmnigraphClient

    from .conftest import git, git_checkout

    repo = "https://github.com/test/cgall"
    monkeypatch.setenv("WITAN_REPO", repo)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    src = git_checkout(
        tmp_path / "repo",
        files={
            "pkg/__init__.py": "from .sub import *\n",
            "pkg/sub.py": "def x():\n    return 1\n\n\ndef y():\n    return 2\n",
        },
    )
    cfg = cfg_mod.load()
    indexer.index_path(src, config=cfg)
    reader = OmnigraphClient(str(store_mod.store_for_repo(repo, cfg)), cfg.queries_dir)

    def importers(name: str) -> list[str]:
        rows = reader.read(
            "code_read.gq", "importing_files", {"id": f"{repo}#pkg/sub.py::{name}"}
        )
        return [row["slug"] for row in rows]

    init = f"{repo}#pkg/__init__.py"
    assert importers("x") == importers("y") == [init]

    (src / "pkg/sub.py").write_text(
        "__all__ = ['y']\n\n\ndef x():\n    return 1\n\n\ndef y():\n    return 2\n"
    )
    git(src, "commit", "-qam", "narrow")
    stats = indexer.index_path(src, config=cfg)
    assert stats.indexed == 1
    assert importers("x") == []
    assert importers("y") == [init]


@requires_stack
def test_an_implementation_beside_a_stub_moves_an_unchanged_callers_edges(
    tmp_path, monkeypatch
):
    """A ``.py`` shadows its ``.pyi`` in module resolution, so adding one moves
    an unchanged caller's edges off a stub symbol that still exists. The
    re-linked caller's old edges into the edited stub have to be pruned."""
    from witan_code import config as cfg_mod
    from witan_code import indexer
    from witan_code import store as store_mod
    from witan_code.graph import OmnigraphClient

    from .conftest import git, git_checkout

    repo = "https://github.com/test/cgstub"
    monkeypatch.setenv("WITAN_REPO", repo)
    monkeypatch.setenv("WITAN_CODE_DIR", str(tmp_path / "code"))
    src = git_checkout(
        tmp_path / "repo",
        files={
            "mod.pyi": "def f() -> int: ...\n",
            "app.py": "from mod import f\n\n\ndef main():\n    return f()\n",
        },
    )
    cfg = cfg_mod.load()
    indexer.index_path(src, config=cfg)
    reader = OmnigraphClient(str(store_mod.store_for_repo(repo, cfg)), cfg.queries_dir)
    main = f"{repo}#app.py::main"
    stub, impl = f"{repo}#mod.pyi::f", f"{repo}#mod.py::f"
    assert ("Calls", main, stub) in _edges(reader, f"{repo}#app.py")

    (src / "mod.pyi").write_text("def f() -> int: ...\ndef g() -> int: ...\n")
    (src / "mod.py").write_text("def f():\n    return 1\n\n\ndef g():\n    return 2\n")
    git(src, "add", "-A")
    git(src, "commit", "-qm", "implement")
    stats = indexer.index_path(src, config=cfg)
    assert stats.indexed == 2
    edges = _edges(reader, f"{repo}#app.py")
    assert {e for e in edges if e[1] == main} == {
        ("Calls", main, impl),
        ("References", main, impl),
    }
