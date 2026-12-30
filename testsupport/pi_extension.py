"""Run a package's ``tests/pi/*.test.mjs`` under Node 22.18+.

Skips locally without such a Node; fails on CI.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def run_node_tests(test_dir: Path) -> None:
    if os.name == "nt":
        pytest.skip("the fake CLI is a POSIX shell script")
    node = shutil.which("node")
    runs_ts = node is not None and (
        subprocess.run(
            [node, "-p", "process.features.typescript"],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        in {"strip", "transform"}
    )
    if not runs_ts:
        message = "no Node on PATH that runs TypeScript (22.18+)"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    files = sorted(test_dir.glob("*.test.mjs"))
    assert files, f"no *.test.mjs in {test_dir}"  # else node discovers others
    result = subprocess.run(
        [
            node,
            "--test",
            "--disable-warning=ExperimentalWarning",
            "--disable-warning=MODULE_TYPELESS_PACKAGE_JSON",
            *map(str, files),
        ],
        cwd=REPO_ROOT,  # a git checkout, for codegraph's session-init
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
