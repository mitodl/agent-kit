"""What the pinned omnigraph binary puts on the wire, asserted directly.

WHY THIS FILE EXISTS. omnigraph 0.9.0 changed how ``export`` renders a
``DateTime`` — naive ISO-8601 string to integer epoch milliseconds — and said
nothing about it in the release notes. What CI reported was::

    TypeError: fromisoformat: argument must be str

raised inside ``_reconcile_nodes``, four layers below the thing that actually
moved, and only raised at all because ``store_merge`` happened to be covered by
a test. Every other parsing site in witan was equally exposed and equally
silent.

So this suite asserts the SHAPE of what the binary returns, one test per
surface witan parses. An undocumented upstream change then arrives as a named
failing assertion that says which surface moved and how — a finding rather than
a puzzle.

★ KEYED ON THE ON-DISK FORMAT VERSION, NOT THE RELEASE. witan supports more
than one representation at once, deliberately: ``_parse_ts`` reads both the
0.8.x string and the 0.9.x integer, because ``witan migrate merge`` accepts an
export taken on another machine and old export files outlive the stores that
produced them. A suite that pinned one release's answer would therefore be
wrong about the other. ``_CONTRACTS`` maps ``internal-schema`` (which
``omnigraph version`` reports) to what that format does, so the suite passes on
every version we have verified — and a version MISSING from the table is a
deliberate, loud failure. That failure is the point: it fires on the bump PR,
before anyone has to debug a TypeError.

WHAT BELONGS HERE: only shapes witan actually depends on. This is not a test
of omnigraph; upstream has its own. Every assertion below should be traceable
to code in ``witan_core``, ``witan``, or ``witan_code`` that would break if it
changed. A contract nobody parses is noise that will one day fail and be
deleted unread rather than investigated.

WHAT DOES NOT BELONG HERE: values that legitimately vary. Timestamps, paths,
row ordering, commit ids. Assert the type and the key, not the reading.

The fixture is deliberately tiny — a handful of rows exercises every shape
below, and a slow contract suite is one people stop running. It uses its own
minimal schema rather than witan's, because these are the binary's contracts,
not witan's schema's, and reaching into a sibling package for a fixture would
couple them for no gain.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from witan_core.omnigraph import store_cli_args
from witan_core.omnigraph_install import _OMNIGRAPH_INTERNAL_SCHEMA
from witan_core.store_indexes import check_store_indexes, rebuild_full_text

_BINARY = shutil.which("omnigraph")

# A CONTRACT SUITE THAT SILENTLY SKIPS IS WORSE THAN NO CONTRACT SUITE: it
# reads as coverage while asserting nothing, and would keep reading that way
# for as long as it took someone to notice. Skipping is right for a contributor
# who has no binary installed; it is never right in CI, where the binary is an
# install step that must have already succeeded. `WITAN_REQUIRE_OMNIGRAPH=1`
# (set in .github/workflows/witan-core-tests.yml) turns the skip into a hard
# failure, so deleting the install step breaks this suite loudly instead of
# quietly retiring it.
_REQUIRED = os.environ.get("WITAN_REQUIRE_OMNIGRAPH", "") not in ("", "0", "false")

pytestmark = pytest.mark.skipif(
    _BINARY is None and not _REQUIRED,
    reason="omnigraph binary not on PATH (set WITAN_REQUIRE_OMNIGRAPH=1 to require it)",
)

# ── The contract table ────────────────────────────────────────────────────
#
# Keyed by `internal-schema`, the on-disk format version `omnigraph version`
# reports. Verified by hand against each binary; see the per-key notes.
#
# TO ADD A VERSION: run the suite against the new binary, read the failures,
# and record what it actually does — do not copy the previous row and hope.
# The 0.9.0 timestamp change looked exactly like "nothing to see here" until
# it was measured.
_CONTRACTS: dict[int, dict] = {
    # omnigraph 0.8.x
    4: {
        # `export` renders DateTime as a naive ISO-8601 string, offset
        # stripped: "2026-01-01T00:00:00".
        "export_datetime": "iso-string",
        # No per-table row cap on a keyed load.
        "keyed_row_cap": None,
        # An unset optional is exported as an explicit `null`.
        "export_null_optional": "explicit-null",
        # Record identity rides inside `data` (the 0.8.1 edge fixture in
        # witan's test_migrate carries `data.id`).
        "export_id": "data",
        # `@key(@src, @dst)` on an edge type does not parse.
        "keyed_edges": False,
        "upgrade_check": None,
        # No branch statements before 0.11 (format 9); see
        # test_a_quote_inside_a_branch_name_parses_and_is_refused_a_layer_down.
        "branch_name_refusal": None,
        # Keys below: None where this suite never measured them
        # (they arrived with 0.18), and the tests skip.
        "upgrade_target": None,
        "stale_full_text": None,
        "unopenable_branch": None,
        "snapshot_released": None,
        "load_source_max_bytes": None,
    },
    # omnigraph 0.9.x and 0.10.x
    6: {
        # `export` renders DateTime as integer epoch MILLISECONDS:
        # 1767225600000. Not microseconds — `commit list` uses those, and the
        # two surfaces genuinely disagree.
        "export_datetime": "epoch-millis",
        # A keyed write (mutate, or load --mode merge) stages at most this
        # many rows per table. Bounds `witan_core.chunking.LOAD_MAX_ROWS`.
        # `--mode overwrite` is exempt.
        "keyed_row_cap": 8192,
        "export_null_optional": "explicit-null",
        # `{"type": "Doc", "data": {"id": "doc-a", ...}}`, and an edge's ULID
        # in `data.id` too. Measured on 0.10.0.
        "export_id": "data",
        "keyed_edges": False,
        "upgrade_check": None,
        "branch_name_refusal": None,
        "upgrade_target": None,
        "stale_full_text": None,
        "unopenable_branch": None,
        "snapshot_released": None,
        "load_source_max_bytes": None,
    },
    # omnigraph 0.11.x. Measured on 0.11.0.
    9: {
        # Back to a naive ISO-8601 string, with no trailing `Z` and no
        # fractional part when it is zero: "2026-01-01T00:00:00".
        "export_datetime": "iso-string",
        "keyed_row_cap": 8192,
        # An unset optional is OMITTED. `store_merge` round-trips exported rows
        # through `load --mode merge`, which is only safe because an absent key
        # nulls the column exactly like an explicit null (measured on 0.10.0
        # and 0.11.0, nodes, lists and edges alike).
        "export_null_optional": "omitted",
        # `{"type": "Doc", "id": "doc-a", "data": {...}}`, and load REFUSES
        # `data.id`. `witan_core.export_rows.normalize_export` depends on this.
        "export_id": "top-level",
        # `edge E: A -> B { @key(@src, @dst) }` parses, and the edge id is its
        # endpoint pair.
        "keyed_edges": True,
        # The `outcome` `upgrade --check --json` reports for each committed
        # store fixture, keyed by the fixture's format. Passing on format 6 is
        # why `witan.server._upgrade_check_passes` also requires
        # `observed_format >= 9`: an in-place conversion keeps unkeyed edges.
        # None on formats 4 and 6: 0.8.1, 0.9.0 and 0.10.0 have no `upgrade`.
        "upgrade_check": {6: "check_passed", 9: "already_current"},
        # The words that refuse a parsed `"` in a branch name. Through
        # format 17 the storage layer refuses it while validating the ref:
        # `Ref is invalid: Branch segment 'we"ird.<ulid>' contains invalid
        # characters`.
        "branch_name_refusal": "Branch segment",
        "upgrade_target": 9,
        "stale_full_text": None,
        "unopenable_branch": None,
        "snapshot_released": None,
        "load_source_max_bytes": None,
    },
    # Format 14. Measured on omnigraph 0.13.0 by running this suite
    # against it; every surface below came out as format 9's.
    14: {
        "export_datetime": "iso-string",
        "keyed_row_cap": 8192,
        "export_null_optional": "omitted",
        "export_id": "top-level",
        "keyed_edges": True,
        # Converts format 9 in place; refuses format 6 with exit 1, which is
        # what sends `witan migrate storage` to the rebuild.
        "upgrade_check": {6: "check_failed", 9: "check_passed"},
        "branch_name_refusal": "Branch segment",
        "upgrade_target": 14,
        "stale_full_text": None,
        "unopenable_branch": None,
        "snapshot_released": None,
        "load_source_max_bytes": None,
    },
    # Format 16. Measured on omnigraph 0.14.0 by running this suite
    # against it; every surface below came out as format 14's. 0.14 takes
    # the store as `--target`, not positionally, on `upgrade` too.
    16: {
        "export_datetime": "iso-string",
        "keyed_row_cap": 8192,
        "export_null_optional": "omitted",
        "export_id": "top-level",
        "keyed_edges": True,
        "upgrade_check": {6: "check_failed", 9: "check_passed"},
        "branch_name_refusal": "Branch segment",
        "upgrade_target": 16,
        "stale_full_text": None,
        "unopenable_branch": None,
        "snapshot_released": None,
        "load_source_max_bytes": None,
    },
    # Format 17. Measured on omnigraph 0.16.0 by running this suite
    # against it; every surface below came out as format 16's.
    17: {
        "export_datetime": "iso-string",
        "keyed_row_cap": 8192,
        "export_null_optional": "omitted",
        "export_id": "top-level",
        "keyed_edges": True,
        "upgrade_check": {6: "check_failed", 9: "check_passed"},
        "branch_name_refusal": "Branch segment",
        "upgrade_target": 17,
        "stale_full_text": None,
        "unopenable_branch": None,
        "snapshot_released": None,
        "load_source_max_bytes": None,
    },
    # Format 18. Measured on omnigraph 0.17.1 by running this suite
    # against it; every surface below but `branch_name_refusal` came out as
    # format 17's.
    18: {
        "export_datetime": "iso-string",
        "keyed_row_cap": 8192,
        "export_null_optional": "omitted",
        "export_id": "top-level",
        "keyed_edges": True,
        "upgrade_check": {6: "check_failed", 9: "check_passed"},
        # 0.17 checks the name as written before any ref exists (upstream
        # #1532): `branch name 'we"ird' contains '"'; only letters, digits,
        # '.', '-', '_' and '/' are allowed`. Still not a parse error.
        "branch_name_refusal": "only letters, digits",
        "upgrade_target": 18,
        "stale_full_text": None,
        "unopenable_branch": None,
        "snapshot_released": None,
        "load_source_max_bytes": None,
    },
    # Format 20. Measured on omnigraph 0.18.0 by running this suite against
    # it. Every surface format 18 had came out the same except
    # `upgrade_target`; the keys after it are new with 0.18.
    20: {
        "export_datetime": "iso-string",
        "keyed_row_cap": 8192,
        "export_null_optional": "omitted",
        "export_id": "top-level",
        "keyed_edges": True,
        "upgrade_check": {6: "check_failed", 9: "check_passed"},
        # `upgrade` converts to 19 (`IN_PLACE_UPGRADE_TARGET`), not the 20 a
        # new graph is born at: "create a fresh graph and load exported data
        # to use v20" (`omnigraph upgrade --help`).
        "upgrade_target": 19,
        "branch_name_refusal": "only letters, digits",
        # Lance 15's analyzer: a full-text index 0.16.0 or 0.17.1 built
        # reports `incompatible` until `index rebuild --kind full-text`, and
        # a branch 0.17.1 created on a format-18 store does not open at all.
        "stale_full_text": {17: True, 18: True},
        "unopenable_branch": {17: False, 18: True},
        # The code a fork from a commit `cleanup` released is refused with.
        "snapshot_released": "snapshot_released",
        # `load_source_max_bytes`' default, enforced on a local load too.
        "load_source_max_bytes": 32 * 1024 * 1024,
    },
}

# One node type carrying every field shape witan reads back (a @key String, an
# indexed String, two DateTimes, an optional left null), plus one edge type.
_SCHEMA = """
node Doc {
    slug: String @key
    title: String @index
    note: String? @index
    created_at: DateTime @index
    updated_at: DateTime
}

edge Cites: Doc -> Doc
"""

_QUERY = """
query all_docs() {
    match {
        $d: Doc
    }
    return {
        $d.slug, $d.title, $d.note, $d.created_at, $d.updated_at
    }
}
"""

# Fixed instants with distinct millisecond components, so a test can tell
# milliseconds from microseconds from seconds by inspection rather than by
# trusting the constant next to it.
_CREATED = "2026-01-01T00:00:00Z"
_UPDATED = "2026-08-10T12:30:45.123Z"
_CREATED_EPOCH_MS = 1767225600000
_UPDATED_EPOCH_MS = 1786365045123

# Comfortably over every cap in _CONTRACTS, so one fixture exercises both the
# "refused" and the "no cap" branch.
_OVER_CAP_ROWS = 9_000


def _run(*args: str, expect_ok: bool = True) -> subprocess.CompletedProcess:
    if _BINARY is None:
        pytest.fail(
            "WITAN_REQUIRE_OMNIGRAPH is set but no `omnigraph` binary is on "
            "PATH. In CI that means the install step did not run — these "
            "contracts assert what the REAL binary returns and cannot be "
            "checked without it."
        )
    result = subprocess.run(
        ["omnigraph", *args],
        capture_output=True,
        text=True,
        timeout=180,
        # Never raises: half the assertions below are about how the binary
        # REFUSES something, and `expect_ok=False` is how they ask for it.
        check=False,
    )
    if expect_ok and result.returncode != 0:
        raise AssertionError(
            f"omnigraph {' '.join(args)} failed ({result.returncode}):\n{result.stderr}"
        )
    return result


def _at(store: str) -> list[str]:
    """The flags addressing ``store`` in the installed binary's dialect, the
    same way witan addresses it (``--store`` before 0.14, ``--target`` after).
    With no binary on PATH it falls through to ``_run``'s own failure."""
    return store_cli_args(store, binary=_BINARY or "omnigraph")


def _doc(slug: str, note: str | None = None) -> dict:
    return {
        "type": "Doc",
        "data": {
            "slug": slug,
            "title": "t",
            "note": note,
            "created_at": _CREATED,
            "updated_at": _UPDATED,
        },
    }


@pytest.fixture(scope="module")
def reader_schema() -> int:
    """The on-disk format version this binary reads, from `omnigraph version`."""
    out = _run("version").stdout
    line = next(
        (ln for ln in out.splitlines() if ln.strip().startswith("internal-schema")),
        None,
    )
    if line is None:
        pytest.fail(
            f"`omnigraph version` no longer reports internal-schema:\n{out}\n"
            "This suite depends on that line."
        )
    # `internal-schema 9` on 0.11; `internal-schema 14 (serves v14 to v14)`
    # on 0.13. The number is the second token on both.
    return int(line.split()[1])


@pytest.fixture(scope="module")
def contract(reader_schema: int) -> dict:
    """What this format version is known to do — or a loud failure if unknown."""
    if reader_schema not in _CONTRACTS:
        pytest.fail(
            f"omnigraph internal-schema {reader_schema} is not in _CONTRACTS.\n"
            "An on-disk format version landed that nobody verified these wire "
            "contracts against. Run this suite's surfaces by hand against the "
            "new binary, record what it ACTUALLY does, and add a row — the "
            "0.9.0 DateTime change was invisible until it was measured.\n"
            f"Known versions: {sorted(_CONTRACTS)}"
        )
    return _CONTRACTS[reader_schema]


@pytest.fixture(scope="module")
def store(tmp_path_factory) -> str:
    """A tiny graph: two Doc rows and one Cites edge between them."""
    tmp = tmp_path_factory.mktemp("contract")
    schema = tmp / "contract.pg"
    schema.write_text(_SCHEMA)
    path = str(tmp / "contract.omni")
    _run("init", "--schema", str(schema), path)

    data = tmp / "seed.jsonl"
    data.write_text(
        "\n".join(
            json.dumps(r)
            for r in (
                _doc("doc-a"),
                _doc("doc-b", note="annotated"),
                {"edge": "Cites", "from": "doc-a", "to": "doc-b"},
            )
        )
        + "\n"
    )
    _run("load", *_at(path), "--data", str(data), "--mode", "merge")
    return path


@pytest.fixture(scope="module")
def query_file(tmp_path_factory) -> str:
    path = tmp_path_factory.mktemp("contract-q") / "contract.gq"
    path.write_text(_QUERY)
    return str(path)


@pytest.fixture(scope="module")
def bulk_data(tmp_path_factory) -> str:
    """More rows of one type than any known cap allows."""
    path = tmp_path_factory.mktemp("contract-bulk") / "bulk.jsonl"
    path.write_text(
        "\n".join(json.dumps(_doc(f"bulk-{i:06d}")) for i in range(_OVER_CAP_ROWS))
        + "\n"
    )
    return str(path)


@pytest.fixture
def scratch_store(tmp_path) -> str:
    """A throwaway empty graph, one per test.

    The bulk-load tests below MUTATE what they load into — `--mode overwrite`
    truncates a table outright, which orphans the `store` fixture's Cites edge
    and fails every later test with `src 'doc-a' not found in Doc`. Function
    scope, so they cannot reach each other either.
    """
    schema = tmp_path / "contract.pg"
    schema.write_text(_SCHEMA)
    path = str(tmp_path / "scratch.omni")
    _run("init", "--schema", str(schema), path)
    return path


def _export_records(store: str) -> list[dict]:
    out = _run("export", *_at(store)).stdout
    return [json.loads(line) for line in out.splitlines() if line.strip()]


def _export_node(store: str, slug: str) -> dict:
    """One exported NODE by slug.

    Filtering on "type" first is not incidental: an edge record carries a
    `data` key too, so reaching straight for `record["data"]["slug"]` across a
    whole export raises KeyError on the first edge.
    """
    nodes = [r for r in _export_records(store) if "type" in r]
    return next(n for n in nodes if n["data"]["slug"] == slug)


def test_the_format_version_is_one_we_have_verified(contract):
    """Guard for the whole suite. Fails first, and with instructions, when an
    unrecognised on-disk format appears — rather than letting the individual
    shape tests fail one by one with narrower messages."""
    assert contract


def test_the_declared_format_has_verified_contracts():
    """`_OMNIGRAPH_INTERNAL_SCHEMA` is what `bin/check_omnigraph_format.py`
    holds the binary to; `_CONTRACTS` is what this suite knows how to check.
    Declaring a format whose wire shapes nobody verified would let the format
    check pass while these assertions ran against guesses — so the two move
    together or not at all."""
    assert _OMNIGRAPH_INTERNAL_SCHEMA in _CONTRACTS, (
        f"the repo declares storage format {_OMNIGRAPH_INTERNAL_SCHEMA} but "
        "_CONTRACTS has no entry for it. Verify the export/query shapes "
        "against that binary and record them before declaring it."
    )


def test_the_binary_on_path_is_the_declared_format(reader_schema):
    """The same assertion `bin/check_omnigraph_format.py` makes, so a developer
    running the suite locally against a mismatched binary is told why rather
    than watching shape assertions fail for reasons that look unrelated.

    Not a duplicate of that script: the script is the CI gate and runs without
    the test environment; this is the local ergonomics.
    """
    assert reader_schema == _OMNIGRAPH_INTERNAL_SCHEMA, (
        f"the omnigraph on PATH reads storage format {reader_schema}, but this "
        f"repo declares {_OMNIGRAPH_INTERNAL_SCHEMA}. Run "
        "`just check-omnigraph-format` for what that means."
    )


# ── export ────────────────────────────────────────────────────────────────
#
# Parsed by `witan.server.store_merge` (`_classify_rows`, `_reconcile_nodes`)
# and by `witan migrate merge` reading a .jsonl export from another machine.


def test_export_node_records_keep_the_type_data_shape(store):
    """`_classify_rows` splits nodes from edges on the presence of "type"."""
    nodes = [r for r in _export_records(store) if "type" in r]

    assert len(nodes) == 2, f"expected 2 Doc rows, got {len(nodes)}"
    for node in nodes:
        assert node["type"] == "Doc"
        assert isinstance(node["data"], dict)
        assert "slug" in node["data"]


def test_export_edge_records_carry_edge_from_to_and_no_type(store):
    """An edge is `{"edge", "from", "to"}` and carries NO "type" key — that
    asymmetry is the only discriminator `_classify_rows` has."""
    edges = [r for r in _export_records(store) if "type" not in r]

    assert len(edges) == 1, f"expected 1 Cites edge, got {len(edges)}"
    edge = edges[0]
    assert edge["edge"] == "Cites"
    assert edge["from"] == "doc-a"
    assert edge["to"] == "doc-b"
    assert "type" not in edge


def test_export_datetime_matches_this_formats_representation(store, contract):
    """THE 0.9.0 REGRESSION, pinned per format version.

    `witan.server._parse_ts` reads both representations. This asserts the
    binary is still producing the one its format is recorded as producing —
    so a third representation, or a version silently switching, is caught
    here instead of inside a merge.
    """
    doc = _export_node(store, "doc-a")
    created = doc["data"]["created_at"]
    updated = doc["data"]["updated_at"]
    expected = contract["export_datetime"]

    if expected == "epoch-millis":
        assert isinstance(created, int), (
            f"export created_at is {type(created).__name__} ({created!r}), "
            "expected int epoch milliseconds for this format version"
        )
        assert created == _CREATED_EPOCH_MS
        assert updated == _UPDATED_EPOCH_MS
    elif expected == "iso-string":
        assert isinstance(created, str), (
            f"export created_at is {type(created).__name__} ({created!r}), "
            "expected an ISO-8601 string for this format version"
        )
        assert created.startswith("2026-01-01T00:00:00")
        assert updated.startswith("2026-08-10T12:30:45")
    else:  # pragma: no cover - guards a typo'd _CONTRACTS entry
        pytest.fail(f"unknown export_datetime contract {expected!r}")


def test_export_epoch_datetimes_are_milliseconds_not_microseconds(store, contract):
    """Pinned separately from the type, because the SCALE is the trap:
    `commit list` reports microseconds for its own timestamps (see
    test_commit_list_timestamps_are_microseconds). Misreading one as the other
    raises nothing — it dates every row to 1970 and inverts merge decisions."""
    if contract["export_datetime"] != "epoch-millis":
        pytest.skip("this format renders export DateTimes as strings")

    doc = _export_node(store, "doc-a")
    seconds = doc["data"]["created_at"] / 1_000

    assert 1_760_000_000 < seconds < 1_800_000_000, (
        f"created_at={doc['data']['created_at']} does not read as epoch "
        "MILLISECONDS for a 2026 date; the scale changed"
    )


def test_export_renders_an_unset_optional_as_this_format_does(store, contract):
    """`store_merge` round-trips whole exported rows back through `load`. An
    omitted key is safe there only because `load --mode merge` nulls an absent
    column the same as an explicit null; a format that changed either half
    needs that rechecked."""
    doc = _export_node(store, "doc-a")
    expected = contract["export_null_optional"]

    if expected == "explicit-null":
        assert "note" in doc["data"], "unset optional dropped its key entirely"
        assert doc["data"]["note"] is None
    elif expected == "omitted":
        assert "note" not in doc["data"], (
            f"unset optional is exported as {doc['data'].get('note', '<absent>')!r}; "
            "this format is recorded as omitting it"
        )
    else:  # pragma: no cover - guards a typo'd _CONTRACTS entry
        pytest.fail(f"unknown export_null_optional contract {expected!r}")


def test_export_carries_record_identity_where_this_format_puts_it(store, contract):
    """`witan_core.export_rows.normalize_export` moves `data.id` to the top level
    for a format-9 load. If an export put identity somewhere else again, that
    rewrite would silently stop applying."""
    records = _export_records(store)
    expected = contract["export_id"]

    for record in records:
        if expected == "data":
            assert "id" in record["data"] and "id" not in record, record
        elif expected == "top-level":
            assert "id" in record and "id" not in record["data"], record
        else:  # pragma: no cover - guards a typo'd _CONTRACTS entry
            pytest.fail(f"unknown export_id contract {expected!r}")


# ── keyed edges ───────────────────────────────────────────────────────────
#
# Every witan edge type is keyed on its endpoints from format 9. Parsed by
# `witan_core.export_rows.normalize_export`, which drops an exported edge id
# and collapses duplicate pairs before a load.

_KEYED_SCHEMA = """
node Doc {
    slug: String @key
    title: String @index
    note: String? @index
    created_at: DateTime @index
    updated_at: DateTime
}

edge Cites: Doc -> Doc { @key(@src, @dst) }
"""


@pytest.fixture
def keyed_store(tmp_path, contract) -> str:
    if not contract["keyed_edges"]:
        pytest.skip("this format has no keyed edges")
    schema = tmp_path / "keyed.pg"
    schema.write_text(_KEYED_SCHEMA)
    path = str(tmp_path / "keyed.omni")
    _run("init", "--schema", str(schema), path)
    docs = tmp_path / "docs.jsonl"
    docs.write_text(json.dumps(_doc("doc-a")) + "\n" + json.dumps(_doc("doc-b")) + "\n")
    _run("load", *_at(path), "--data", str(docs), "--mode", "merge")
    return path


def _load_edges(store: str, edges: list[dict], expect_ok: bool = True):
    data = f"{store}.edges.jsonl"
    with open(data, "w") as fh:
        fh.writelines(json.dumps(e) + "\n" for e in edges)
    return _run(
        "load", *_at(store), "--data", data, "--mode", "merge", expect_ok=expect_ok
    )


def test_a_keyed_edges_exported_id_is_its_endpoint_pair(keyed_store):
    """Why `normalize_export` can drop an edge id instead of carrying it: the
    engine derives it, so nothing is lost."""
    _load_edges(keyed_store, [{"edge": "Cites", "from": "doc-a", "to": "doc-b"}])

    (edge,) = [r for r in _export_records(keyed_store) if "type" not in r]

    assert isinstance(edge["id"], str)
    assert json.loads(edge["id"]) == ["doc-a", "doc-b"]


def test_a_keyed_edge_refuses_an_explicit_id_that_is_not_its_key(keyed_store):
    """What a 0.10 export's edge ULID meets on a format-9 load, and why
    `normalize_export` drops it rather than relocating it."""
    result = _load_edges(
        keyed_store,
        [
            {
                "edge": "Cites",
                "id": "01M2KBRXAHRB1D0AH4NNNYE8E8",
                "from": "doc-a",
                "to": "doc-b",
            }
        ],
        expect_ok=False,
    )

    assert result.returncode != 0
    assert "canonical @key id" in result.stderr, result.stderr


def test_a_keyed_load_refuses_a_duplicate_pair_in_one_file(keyed_store):
    """Why `normalize_export` collapses duplicate pairs over the whole export:
    one duplicate fails the entire load, not just its own row."""
    edge = {"edge": "Cites", "from": "doc-a", "to": "doc-b"}
    result = _load_edges(keyed_store, [edge, edge], expect_ok=False)

    assert result.returncode != 0
    assert "@unique violation" in result.stderr, result.stderr


def test_export_is_jsonl_one_record_per_line(store):
    """`witan_core.chunking` and `witan.remote.proxy._read_export` both read an
    export line-by-line, and `OmnigraphClient.export` streams it to a file
    precisely so it is never materialised whole."""
    lines = [ln for ln in _run("export", *_at(store)).stdout.splitlines() if ln]

    assert len(lines) == 3
    for line in lines:
        assert isinstance(json.loads(line), dict)


# ── query ─────────────────────────────────────────────────────────────────
#
# Parsed by `OmnigraphClient.read` — every memory/task/workflow read in witan.
# Checked alongside export deliberately: these two surfaces render DateTime
# DIFFERENTLY as of 0.9.0, and that asymmetry is load-bearing.


def _query_rows(store: str, query_file: str) -> list[dict]:
    out = _run(
        "query", *_at(store), "--query", query_file, "all_docs", "--format", "json"
    ).stdout
    parsed = json.loads(out)
    assert isinstance(parsed, dict), f"expected an envelope object, got {type(parsed)}"
    return parsed["rows"]


def test_query_wraps_rows_in_an_envelope(store, query_file):
    """`read` unwraps `{"rows": [...]}` and falls back to a bare list."""
    rows = _query_rows(store, query_file)

    assert isinstance(rows, list)
    assert len(rows) == 2


def test_query_row_keys_carry_the_binding_prefix(store, query_file):
    """`read` strips the alias with `k.split(".", 1)[-1]`, so "d.slug" becomes
    "slug". If the keys changed SHAPE — nested, or a different separator —
    every field lookup in witan silently returns nothing."""
    row = _query_rows(store, query_file)[0]

    assert "d.slug" in row, f"expected alias-prefixed keys, got {sorted(row)}"
    stripped = {k.split(".", 1)[-1]: v for k, v in row.items()}
    assert stripped["slug"] in {"doc-a", "doc-b"}


def test_query_renders_datetimes_as_iso_strings_on_every_format(store, query_file):
    """The query path did NOT change in 0.9.0 while export did. That asymmetry
    is why only `store_merge` broke and the dozen other `fromisoformat` call
    sites did not. Asserted unconditionally, across all format versions,
    because a release that unified the two would affect all of them at once."""
    row = _query_rows(store, query_file)[0]
    created = row["d.created_at"]

    assert isinstance(created, str), (
        f"query created_at is {type(created).__name__} ({created!r}), expected "
        "an ISO-8601 string — the query path has adopted export's epoch "
        "representation and every fromisoformat call site in witan is affected"
    )
    assert created.startswith("2026-01-01T00:00:00")


# ── commit list ───────────────────────────────────────────────────────────
#
# Parsed by `witan_code.graph.branch_last_write`, which drives the view reaper.


def _commits(store: str, branch: str = "main") -> list[dict]:
    out = _run("commit", "list", *_at(store), "--branch", branch, "--json").stdout
    parsed = json.loads(out)
    assert isinstance(parsed, dict), f"expected an envelope object, got {type(parsed)}"
    return parsed["commits"]


#: The branch a commit landed on, as `commit list --json` spells it. Renamed
#: `manifest_branch` → `graph_branch` by upstream's 2026-08-20 vocabulary sweep
#: (ecf1d6aedd, #538) with no version bump, so both builds are in the wild and
#: `witan_code.graph.branch_last_write` reads either. These tests check the
#: same way, so they pass on either binary and still fail if BOTH disappear.
_BRANCH_KEYS = ("manifest_branch", "graph_branch")


def _branch_of(commit):
    """The commit's branch tag under whichever key this build uses, or None."""
    for key in _BRANCH_KEYS:
        if key in commit:
            return commit[key]
    return None


def test_commit_list_wraps_commits_in_an_envelope(store):
    """`branch_last_write` reads `{"commits": [...]}` and RAISES on an
    unexpected shape rather than degrading, because a silent None would turn
    the reaper into a no-op that reports success while branches accumulate."""
    commits = _commits(store)

    assert isinstance(commits, list) and commits
    assert all(any(k in c for k in _BRANCH_KEYS) for c in commits), (
        "no commit carries a branch tag under any known key; "
        "witan_code.graph.branch_last_write filters on one of "
        f"{_BRANCH_KEYS} and would return None for every branch"
    )
    assert all("created_at" in c for c in commits)


def test_a_branchs_own_commits_are_tagged_with_its_name(scratch_store):
    """The exact contract `witan_code.graph.branch_last_write` filters on:
    `row["manifest_branch"] == <branch>` selects the writes that belong to a
    view rather than the ones it inherited from main.

    Tested on a NAMED branch, not on main, because the branch tag is null
    for main-line commits — which is correct and is why the reaper documents
    "None means the branch has no commits of its own". A test asserting main
    were tagged would be asserting the opposite of the real behaviour.
    """
    _run("branch", "create", "view-x", *_at(scratch_store))

    before = _commits(scratch_store, "view-x")
    assert not [c for c in before if _branch_of(c) == "view-x"], (
        "a freshly created branch already has commits of its own; the reaper's "
        "'no commits of its own' signal no longer means what it reads as"
    )

    data = f"{scratch_store}.branch.jsonl"
    with open(data, "w") as fh:
        fh.write(json.dumps(_doc("on-the-branch")) + "\n")
    _run(
        "load",
        *_at(scratch_store),
        "--data",
        data,
        "--mode",
        "merge",
        "--branch",
        "view-x",
    )

    tagged = [c for c in _commits(scratch_store, "view-x") if _branch_of(c)]
    assert tagged, "a write to view-x produced no commit tagged with that branch"
    assert all(_branch_of(c) == "view-x" for c in tagged)


def test_commit_list_timestamps_are_microseconds(store):
    """The other half of the scale trap. `branch_last_write` divides
    `created_at` by 1_000_000 — a DIFFERENT divisor from export's, on purpose.
    If these two surfaces ever converge, both call sites need revisiting."""
    stamps = [c["created_at"] for c in _commits(store) if "created_at" in c]

    assert stamps, "no commit carried a created_at"
    for stamp in stamps:
        assert isinstance(stamp, (int, float))
        seconds = stamp / 1_000_000
        assert 1_700_000_000 < seconds < 2_000_000_000, (
            f"commit created_at={stamp} does not read as epoch MICROseconds; "
            "witan_code.graph.branch_last_write divides by 1_000_000"
        )


# ── branch list ───────────────────────────────────────────────────────────


def test_branch_list_is_a_query_statement_returning_name_rows(store):
    """The exact contract `witan_code.graph.list_branches` reads: 0.11 serves
    `branch list` as a GQ statement on the canonical read route (RFC 0055),
    answering the same `rows` envelope a named query does, one `{"name": ...}`
    per branch."""
    parsed = json.loads(
        _run("query", *_at(store), "-e", "branch list", "--format", "json").stdout
    )

    assert parsed["columns"] == ["name"]
    assert "main" in [row["name"] for row in parsed["rows"]]


def test_a_branch_statement_needs_its_name_quoted(store):
    """Why `witan_code.graph._gq_branch_name` exists. An unquoted name is a
    parse error, so interpolating one straight into the statement would fail
    every create and delete on a view whose name carries a `/` or a `.`, which
    every namespaced view's does."""
    unquoted = _run(
        "mutate",
        *_at(store),
        "-e",
        "branch create act-x/v from main",
        expect_ok=False,
    )
    assert "parse error" in unquoted.stderr

    quoted = _run("mutate", *_at(store), "-e", 'branch create "act-x/v" from main')
    assert "act-x/v" in quoted.stdout


def test_a_quote_inside_a_branch_name_parses_and_is_refused_a_layer_down(
    store, contract
):
    """★ THE REASON `_gq_branch_name` REFUSES A `"`, WHICH IS NOT THE OBVIOUS
    ONE. GQ honours `\\"` inside a quoted string, so the parser accepts it and
    builds the name `we"ird`. The refusal comes afterwards: from the storage
    layer validating the ref through 0.16, and from the engine's own name
    check from 0.17 on (see ``branch_name_refusal`` in the contract table).

    Pinned because the wrong reading ("a `"` is a parse error, so it can never
    mean anything") is exactly what would justify widening that charset later.
    It parses; what stops it is one level down."""
    escaped = _run(
        "mutate",
        *_at(store),
        "-e",
        'branch create "we\\"ird" from main',
        expect_ok=False,
    )

    assert "parse error" not in escaped.stderr
    assert contract["branch_name_refusal"] in escaped.stderr
    assert 'we"ird' in escaped.stderr


@pytest.mark.parametrize(
    "name",
    [
        # Ll — the easy case, and the one an ASCII-only guard already fails.
        "café",
        # Lo + Cyrillic Ll, with the `/` and `_` a view name really carries.
        "act-x/дом_v1",
        # ★ Lo + Mc, and Lo + Mn. These are the ones `\w` and `str.isalnum`
        # BOTH reject: omnigraph's "alphanumeric" is Rust's, whose alphabetic
        # half is the Unicode `Alphabetic` property, and that includes
        # `Other_Alphabetic` — the combining vowel signs. A guard built on
        # `\w` is therefore narrower than the engine, which is the direction
        # that strands the reaper.
        "कि",
        "אָ",
    ],
)
def test_branch_segments_may_be_unicode_alphabetic(store, name):
    """omnigraph's validator says "Only alphanumeric, '.', '-', '_' are
    allowed" per `/`-separated segment, and its "alphanumeric" is Unicode's,
    not ASCII's and not Python's. `witan_code.graph._is_quotable_branch` has to
    match the ENGINE's rule: narrower, and the reaper refuses to delete views
    omnigraph created quite happily."""
    created = _run("mutate", *_at(store), "-e", f'branch create "{name}" from main')
    assert name in created.stdout

    rows = json.loads(
        _run("query", *_at(store), "-e", "branch list", "--format", "json").stdout
    )["rows"]
    assert name in [row["name"] for row in rows]


# ── version / snapshot ────────────────────────────────────────────────────
#
# The storage-format version, from both sides. These two lines are what makes
# a format break detectable mechanically instead of by reading release notes.


def test_snapshot_reports_the_stores_internal_schema(store):
    """The store's own format version. Paired with the reader's, it says
    exactly which deployed graphs need rebuilding — without opening each one
    and catching the failure."""
    out = _run("snapshot", *_at(store)).stdout

    line = next(
        (
            ln
            for ln in out.splitlines()
            if ln.strip().startswith("internal_schema_version")
        ),
        None,
    )
    assert line is not None, (
        f"`omnigraph snapshot` no longer reports internal_schema_version:\n{out}\n"
        "The deployed migration depends on this to decide what to rebuild."
    )
    assert int(line.split(":")[-1]) > 0


def _store_format(store: str) -> int:
    return int(
        next(
            ln
            for ln in _run("snapshot", *_at(store)).stdout.splitlines()
            if "internal_schema_version" in ln
        ).split(":")[-1]
    )


def test_a_freshly_written_store_matches_the_reader(store, reader_schema):
    """A store this binary just created must be readable by it. Trivially true
    today, and the canary for a build whose writer and reader disagree."""
    assert _store_format(store) == reader_schema


# ── upgrade, as `witan migrate storage` drives it ─────────────────────────
#
# `witan.server._upgrade_check_passes` parses `upgrade --check --json` and
# picks the in-place route or the rebuild from it; `_upgrade_in_place` then
# runs `upgrade` and trusts the store to snapshot at the new format. Testing
# that needs a store an OLDER binary wrote, and CI has only the pinned one, so
# the stores are committed: one `Doc { slug: String @key, title: String }`
# row, `doc-a`, written with `init` + `load --mode merge` by omnigraph 0.10.0
# (format-6.omni) and 0.11.0 (format-9.omni). Rebuild them only with those
# binaries. prek.toml keeps its fixers off them: the manifests sniff as text.

_STORE_FIXTURES = Path(__file__).parent / "fixtures" / "omnigraph-stores"


def _fixture_store(tmp_path: Path, source_format: int) -> str:
    """A writable copy: a check writes nothing, but `upgrade` rewrites in place."""
    path = tmp_path / f"format-{source_format}.omni"
    shutil.copytree(_STORE_FIXTURES / f"format-{source_format}.omni", path)
    return str(path)


@pytest.mark.parametrize("source_format", [6, 9])
def test_upgrade_check_reports_each_fixture_as_this_format_does(
    tmp_path, contract, source_format
):
    """The exit code and the two fields `_upgrade_check_passes` routes on. A
    refusal only has to exit non-zero: that, not its output, is what sends a
    store to the rebuild, so nothing is asserted about what it prints."""
    if contract["upgrade_check"] is None:
        pytest.skip("this format's binary has no `upgrade` command")
    expected = contract["upgrade_check"][source_format]
    store = _fixture_store(tmp_path, source_format)

    result = _run("upgrade", "--check", "--json", *_at(store), expect_ok=False)

    if expected == "check_failed":
        assert result.returncode != 0, result.stdout
        return
    assert result.returncode == 0, result.stderr
    try:
        report = json.loads(result.stdout)
    except json.JSONDecodeError:
        pytest.fail(
            "`upgrade --check --json` exited 0 without a JSON object on "
            "stdout, which `_upgrade_check_passes` parses:\n" + result.stdout
        )
    assert report["outcome"] == expected, report
    assert report["observed_format"] == source_format, report


def test_upgrade_converts_a_store_its_check_passes(tmp_path, contract):
    """What the in-place route relies on: `upgrade` exits 0, the store then
    reads at the format this binary upgrades to, and its rows are still
    there."""
    if contract["upgrade_check"] is None:
        pytest.skip("this format's binary has no `upgrade` command")
    (source_format,) = (
        fmt
        for fmt, outcome in contract["upgrade_check"].items()
        if outcome == "check_passed"
    )
    store = _fixture_store(tmp_path, source_format)

    _run("upgrade", *_at(store))

    assert _store_format(store) == contract["upgrade_target"]
    assert [r["id"] for r in _export_records(store)] == ["doc-a"]


# ── limits and the error text witan pattern-matches ───────────────────────
#
# Not cosmetic. `_classify_cli_error` routes retry/repair/abort on substring
# matches, and a wording change silently reclassifies a failure — the worst
# kind of break, because nothing raises.


def test_keyed_load_respects_this_formats_row_cap(scratch_store, bulk_data, contract):
    """Bounds `witan_core.chunking.LOAD_MAX_ROWS`. On a format with no cap this
    asserts the load is accepted, so a cap appearing where there was none is
    caught just as loudly as one changing."""
    cap = contract["keyed_row_cap"]
    result = _run(
        "load",
        *_at(scratch_store),
        "--data",
        bulk_data,
        "--mode",
        "merge",
        expect_ok=False,
    )

    if cap is None:
        assert result.returncode == 0, (
            f"{_OVER_CAP_ROWS} rows in one keyed load were REFUSED on a format "
            "recorded as having no per-table row cap. A cap has appeared — set "
            "keyed_row_cap in _CONTRACTS and check chunking.LOAD_MAX_ROWS:\n"
            + result.stderr
        )
        return

    assert _OVER_CAP_ROWS > cap, "fixture must exceed the cap to test it"
    assert result.returncode != 0, (
        f"{_OVER_CAP_ROWS} rows in one keyed load were accepted, but this "
        f"format is recorded as capping keyed writes at {cap} rows per table. "
        "The cap has been raised or removed; revisit chunking.LOAD_MAX_ROWS."
    )
    stderr = result.stderr.lower()
    assert "resource limit exceeded" in stderr
    # "keyed rows" became "keyed entities" in upstream's 2026-08-20 vocabulary
    # sweep (ecf1d6aedd, #538), with no version bump — both builds are in the
    # wild. Only the human-facing wording changed; the cap itself did not.
    assert "keyed rows" in stderr or "keyed entities" in stderr, (
        f"the refusal no longer says which limit was hit:\n{result.stderr}"
    )
    assert "doc" in stderr, "the refusal no longer names the table it applies to"
    assert str(cap) in result.stderr, (
        f"the refusal no longer states the {cap}-row limit, so chunking cannot "
        f"be tuned from it:\n{result.stderr}"
    )


def test_overwrite_is_never_subject_to_the_row_cap(scratch_store, bulk_data):
    """Why `witan_code.graph.load` must never chunk overwrite: it TRUNCATES the
    table rather than upserting, so splitting it would make each batch erase
    the one before. That is only safe because overwrite is exempt from the cap
    — asserted on every format version, since the exemption is the load-bearing
    part."""
    result = _run(
        "load",
        *_at(scratch_store),
        "--data",
        bulk_data,
        "--mode",
        "overwrite",
        "--yes",
        expect_ok=False,
    )

    assert result.returncode == 0, (
        f"`--mode overwrite` was refused for {_OVER_CAP_ROWS} rows. It is no "
        "longer exempt from the keyed-row cap, and witan_code.graph.load's "
        "never-chunk-overwrite rule needs revisiting:\n" + result.stderr
    )


# ── what 0.18 asks of a local store an older release wrote ───────────────
#
# `witan_core.store_indexes` drives `witan migrate storage`'s full-text
# rebuild and the findings `witan setup` prints. The stores are committed, like
# the upgrade fixtures above: `Doc { slug: String @key, title: String @index }`
# with `doc-a` ("running tests") and `doc-b`, loaded and `index build`, by
# omnigraph 0.16.0 (format-17.omni) and 0.17.1 (format-18.omni, which also has
# `branch create feat`). Rebuild them only with those binaries.
#
# format-17.omni has no branch because a branch's manifest names the absolute
# path of the store it was created in, so a committed one opens only on the
# machine that built it ("storage: Not found: <that path>/__manifest/data/…").
# format-18.omni's `feat` carries the same path, and is kept because 0.18
# refuses it on the missing native ref before it reads any data.

_FIXTURE_SEARCH = """
query find($q: String) {
    match {
        $d: Doc
        search($d.title, $q)
    }
    return { $d.slug }
}
"""


@pytest.mark.parametrize("source_format", [17, 18])
def test_index_status_reports_an_older_stores_indexes_as_this_format_does(
    tmp_path, contract, source_format
):
    if contract["stale_full_text"] is None:
        pytest.skip("not measured on this format")
    store = _fixture_store(tmp_path, source_format)

    check = check_store_indexes(_BINARY, store)

    assert ("main" in check.full_text_rebuild) is contract["stale_full_text"][
        source_format
    ]
    assert ("feat" in check.unopenable) is contract["unopenable_branch"][source_format]


def test_a_full_text_rebuild_lets_an_older_store_search_again(tmp_path, contract):
    """The fix `witan migrate storage` applies, end to end: `search()` is
    refused with the wording `_FULL_TEXT_REBUILD_REQUIRED` matches, then
    answers once every flagged branch is rebuilt."""
    if contract["stale_full_text"] is None:
        pytest.skip("not measured on this format")
    store = _fixture_store(tmp_path, 17)
    query = tmp_path / "find.gq"
    query.write_text(_FIXTURE_SEARCH)

    def search(branch: str) -> subprocess.CompletedProcess:
        return _run(
            "query",
            *_at(store),
            "--query",
            str(query),
            "find",
            "--params",
            json.dumps({"q": "tests"}),
            "--branch",
            branch,
            "--format",
            "json",
            expect_ok=False,
        )

    refused = search("main")
    assert refused.returncode != 0
    assert "index rebuild --kind full-text" in refused.stdout + refused.stderr

    for branch in check_store_indexes(_BINARY, store).full_text_rebuild:
        rebuild_full_text(_BINARY, store, branch)

    assert check_store_indexes(_BINARY, store).ok
    answered = search("main")
    assert answered.returncode == 0, answered.stderr
    assert "doc-a" in answered.stdout


def test_a_fork_from_a_released_commit_is_refused_by_its_code(scratch_store, contract):
    """`omnigraph_http.SNAPSHOT_RELEASED` keys on this code. Measured on a
    local store; omnigraph-server 0.18.0 answers the same body with HTTP 410
    for `POST /graphs/<id>/branches` with that `from_commit`."""
    if contract["snapshot_released"] is None:
        pytest.skip("not measured on this format")
    for slug in ("doc-a", "doc-b", "doc-c"):
        data = Path(scratch_store).with_name(f"{slug}.jsonl")
        data.write_text(json.dumps(_doc(slug)) + "\n")
        _run("load", *_at(scratch_store), "--data", str(data), "--mode", "merge")
    commits = json.loads(_run("commit", "list", "--json", *_at(scratch_store)).stdout)
    oldest_load = commits["commits"][-2]["graph_commit_id"]
    _run("cleanup", "--keep", "1", "--confirm", *_at(scratch_store))

    result = _run(
        "branch",
        "create",
        "--from-commit",
        oldest_load,
        "--json",
        *_at(scratch_store),
        "old",
        expect_ok=False,
    )

    assert result.returncode != 0
    refusal = json.loads(result.stdout)
    assert refusal["code"] == contract["snapshot_released"]
    assert refusal["disposition"] == {"effects": "none", "action": "fix"}


def test_a_load_over_the_source_limit_is_refused_locally(scratch_store, contract):
    """Bounds every chunked load in witan (`chunking.LOAD_MAX_BYTES`,
    `MCP_LOAD_MAX_BYTES`) and the reason `witan migrate storage` loads its
    rebuild in batches."""
    limit = contract["load_source_max_bytes"]
    if limit is None:
        pytest.skip("not measured on this format")
    data = Path(scratch_store).with_name("big.jsonl")
    row = json.dumps(_doc("doc-big", note="x" * 1_000_000)) + "\n"
    data.write_text(row * (limit // len(row) + 1))

    result = _run(
        "load",
        *_at(scratch_store),
        "--data",
        str(data),
        "--mode",
        "merge",
        expect_ok=False,
    )

    assert result.returncode != 0
    assert "load_source_max_bytes" in result.stderr
    assert str(limit) in result.stderr
