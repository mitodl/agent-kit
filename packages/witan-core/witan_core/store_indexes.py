"""What a local store needs before omnigraph 0.18 can search all of it.

omnigraph 0.18.0 opens a standalone store an older release wrote (format 16, 17
or 18) where it stands, but two things in it do not carry over, and neither
shows up until a read reaches them:

* Lance 15 changed the full-text analyzer. Every full-text index built before
  0.18 refuses ``search()``/``bm25()`` with "full-text index '<name>' requires
  rebuild" until ``omnigraph index rebuild --kind full-text`` runs on its
  branch. Other reads keep working. ``index status`` reports each such index
  ``incompatible`` with remedy ``full_text_rebuild``.
* 0.17 wrote no native ref for a branch it created on a format-18 store, and
  0.18 cannot open that branch at all ("has stored versions but its native ref
  could not be verified"). Upstream's remedy is to export with the binary that
  wrote it and rebuild.

Both measured on the 0.18.0 binary against stores 0.16.0 and 0.17.1 created
(``tests/fixtures/omnigraph-stores/format-17.omni`` and ``format-18.omni``).
The rebuild is one-way: 0.17.1 refuses search on an index 0.18 rebuilt.

Local stores only. A served graph is checked by the server's own ``index
status``, and a deployed cluster is rebuilt by ol-infrastructure's migration.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass

from .omnigraph import _cli_failure, store_cli_args

#: How 0.18.0 refuses a branch 0.17 created without a native ref.
UNVERIFIED_BRANCH_REF = "native ref could not be verified"


@dataclass(frozen=True)
class StoreIndexCheck:
    """What ``index status`` said about each branch of one local store.

    :param store: the store's path.
    :param full_text_rebuild: branches holding a full-text index the binary
        reports ``incompatible``.
    :param unopenable: branches the binary cannot open because their native
        ref is missing.
    """

    store: str
    full_text_rebuild: tuple[str, ...]
    unopenable: tuple[str, ...]

    @property
    def ok(self) -> bool:
        """Whether every branch opens and every full-text index serves."""
        return not self.full_text_rebuild and not self.unopenable

    def describe(self) -> str:
        """The findings as one clause, e.g. for ``witan setup`` to print."""
        found = []
        if self.full_text_rebuild:
            found.append(
                "full-text indexes need a rebuild on "
                + ", ".join(self.full_text_rebuild)
            )
        if self.unopenable:
            found.append(
                "branches with no native ref do not open: " + ", ".join(self.unopenable)
            )
        return "; ".join(found)


def upgrade_note(binary: str, store: str, remedy: str) -> str | None:
    """One line saying what ``store`` needs and which command does it, or
    ``None`` when it needs nothing.

    For ``witan setup`` and ``witan-code setup`` after they install a binary,
    which only report: a rebuild is a write, and a running ``witan serve`` may
    have the store open.

    :param binary: the omnigraph binary just installed.
    :param store: a local store's path.
    :param remedy: the sentence that says what fixes it, e.g. ``Run `witan
        migrate storage`.``
    :rtype: str | None
    """
    try:
        check = check_store_indexes(binary, store)
    except RuntimeError as exc:
        why = str(exc).splitlines()[-1].strip()
        return f"{store}: the installed omnigraph cannot check it ({why}). {remedy}"
    if check.ok:
        return None
    return f"{store}: {check.describe()}. {remedy}"


def _run(binary: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([binary, *args], capture_output=True, text=True, check=False)


def _failure_text(result: subprocess.CompletedProcess) -> str:
    """The error itself. ``branch list --json`` prints it on stdout and only
    the resolved target on stderr; ``index status`` and ``index rebuild`` print
    it on stderr (measured on 0.18.0 and 0.18.1)."""
    return _cli_failure(result.stdout, result.stderr).message.strip()


def _branches(binary: str, store: str) -> list[str]:
    result = _run(
        binary, "branch", "list", "--json", *store_cli_args(store, binary=binary)
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"omnigraph branch list failed on {store}:\n{_failure_text(result)}"
        )
    return json.loads(result.stdout)["branches"]


def check_store_indexes(binary: str, store: str) -> StoreIndexCheck:
    """Run ``index status`` on every branch of ``store`` and sort the findings.

    Writes nothing, so it is safe while a ``witan serve`` has the store open.

    :param binary: the omnigraph binary to judge the store by.
    :param store: a local store's path.
    :returns: the branches needing a full-text rebuild and the ones that do not
        open.
    :rtype: StoreIndexCheck
    :raises RuntimeError: when the binary cannot list the store's branches, or
        ``index status`` fails on a branch for any reason but a missing native
        ref.
    """
    rebuild: list[str] = []
    unopenable: list[str] = []
    for branch in _branches(binary, store):
        result = _run(
            binary,
            "index",
            "status",
            "--json",
            "--branch",
            branch,
            *store_cli_args(store, binary=binary),
        )
        if result.returncode != 0:
            if UNVERIFIED_BRANCH_REF in result.stderr:
                unopenable.append(branch)
                continue
            raise RuntimeError(
                f"omnigraph index status failed on {store} branch {branch}:\n"
                f"{_failure_text(result)}"
            )
        indexes = json.loads(result.stdout)["indexes"]
        if any(
            index["kind"] == "full_text" and index["state"] == "incompatible"
            for index in indexes
        ):
            rebuild.append(branch)
    return StoreIndexCheck(store, tuple(rebuild), tuple(unopenable))


def rebuild_full_text(binary: str, store: str, branch: str) -> None:
    """Rebuild every full-text index on one branch of ``store`` with
    ``binary``'s analyzer.

    A write: the caller holds the store's lock and has a copy to go back to,
    because an older binary cannot search the result.

    :param binary: the omnigraph binary whose analyzer to build with.
    :param store: a local store's path.
    :param branch: the branch to rebuild.
    :raises RuntimeError: when the rebuild fails.
    """
    result = _run(
        binary,
        "index",
        "rebuild",
        "--kind",
        "full-text",
        "--branch",
        branch,
        *store_cli_args(store, binary=binary),
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"omnigraph index rebuild --kind full-text failed on {store} branch "
            f"{branch}:\n{_failure_text(result)}"
        )
