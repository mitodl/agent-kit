"""Parsing a real-sized file repeatedly in one process must not crash.

py-tree-sitter 0.26.0 returned a borrowed reference from ``Point.row``, so
any row above 256 (not an immortal small int) was freed while still in use,
and ``witan-code index`` segfaulted after a few real files. Every other
fixture here is a few lines long and could not see it. The parse runs in a
child process so a segfault fails this test instead of killing pytest.
"""

import subprocess
import sys
import textwrap

CLASSES = 200
HEADER_LINES = 3
LINES_PER_CLASS = 7


def _large_module() -> str:
    blocks = [
        f"class C{i}:\n"
        f"    def m{i}(self, a):\n"
        f"        return helper(a)\n\n"
        f"    def n{i}(self):\n"
        f"        return self.m{i}(1)\n\n"
        for i in range(CLASSES)
    ]
    return "def helper(a):\n    return a\n\n" + "".join(blocks)


def test_repeated_parses_of_a_file_past_line_256_do_not_crash(tmp_path):
    source = tmp_path / "big.py"
    source.write_text(_large_module())
    last = f"C{CLASSES - 1}"
    child = textwrap.dedent(
        f"""
        from pathlib import Path
        from witan_code import indexer

        path = Path({str(source)!r})
        raw = path.read_bytes()
        for i in range(5):
            parsed = indexer._parse_file(
                raw, path, indexer._EXT_TO_SPEC[".py"], "t", f"t#{{i}}", "big.py", "h"
            )
        lines = [s.start_line for s in parsed.symbols if s.name == {last!r}]
        print(len(parsed.symbols), *lines)
        """
    )
    result = subprocess.run(
        [sys.executable, "-X", "faulthandler", "-c", child],
        capture_output=True,
        check=False,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    count, *lines = map(int, result.stdout.split())
    # the module, helper(), then each class and its two methods
    assert count == 2 + 3 * CLASSES
    assert lines == [HEADER_LINES + 1 + LINES_PER_CLASS * (CLASSES - 1)]
