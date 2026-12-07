"""Tests for bin/check_omnigraph_image.py.

Docker is never reached: the checks run on reports captured verbatim from the
0.17.1 release binaries (``omnigraph-server --version`` and
``omnigraph version``) and on the labels docker/omnigraph-server.Dockerfile
stamps for that release. Each failing case edits one value of the real report
rather than writing a report from memory.

    uv run --no-project --with cyclopts==5.0.0 python -m unittest discover -s tests/bin
"""

import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "bin/check_omnigraph_image.py"
spec = importlib.util.spec_from_file_location("check_omnigraph_image", SCRIPT)
coi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(coi)

SERVER_0171 = (
    "omnigraph-server 0.17.1\n"
    "internal-schema 18 (serves v14 to v18)\n"
    "http-contract 0.14\n"
    "commit 5b40a68fc0b29c664b8bc63eae31b2757b0f0f23\n"
)
CLI_0171 = (
    "omnigraph 0.17.1\n"
    "internal-schema 18 (serves v14 to v18)\n"
    "http-contract 0.14\n"
    "commit 5b40a68fc0b29c664b8bc63eae31b2757b0f0f23\n"
)
LABELS_0171 = {
    "org.opencontainers.image.version": "0.17.1",
    coi.INTERNAL_SCHEMA: "18",
    coi.MIN_INTERNAL_SCHEMA: "14",
    coi.HTTP_API_CONTRACT: "0.14",
}


class ParseReport(unittest.TestCase):
    def test_reads_the_0171_server_report(self):
        self.assertEqual(
            coi.parse_report(SERVER_0171),
            {
                "version": "0.17.1",
                "internal-schema": "18 (serves v14 to v18)",
                "http-contract": "0.14",
                "commit": "5b40a68fc0b29c664b8bc63eae31b2757b0f0f23",
            },
        )

    def test_the_server_and_cli_reports_differ_only_in_program_name(self):
        self.assertEqual(coi.parse_report(SERVER_0171), coi.parse_report(CLI_0171))

    def test_the_clis_version_flag_is_not_the_report(self):
        # `omnigraph --version` in 0.17.1 still prints only this line; the
        # report is `omnigraph version`.
        with self.assertRaisesRegex(ValueError, "internal-schema"):
            coi.parse_report("omnigraph 0.17.1\n")

    def test_a_report_without_the_contract_is_refused(self):
        without = SERVER_0171.replace("http-contract 0.14\n", "")
        with self.assertRaisesRegex(ValueError, "http-contract"):
            coi.parse_report(without)

    def test_an_unreadable_schema_range_is_refused(self):
        moved = SERVER_0171.replace("(serves v14 to v18)", "(serves 14..18)")
        with self.assertRaisesRegex(ValueError, "internal-schema"):
            coi.parse_report(moved)


class Problems(unittest.TestCase):
    def test_the_0171_image_agrees(self):
        self.assertEqual(coi.problems(LABELS_0171, SERVER_0171, CLI_0171), [])

    def test_a_server_from_another_build_is_named(self):
        other = SERVER_0171.replace("5b40a68f", "00000000")
        [found] = coi.problems(LABELS_0171, other, CLI_0171)
        self.assertIn("commit", found)

    def test_a_server_on_another_format_fails_on_the_cli_and_the_label(self):
        other = SERVER_0171.replace("internal-schema 18", "internal-schema 19")
        found = coi.problems(LABELS_0171, other, CLI_0171)
        self.assertEqual(len(found), 2)
        self.assertIn("internal-schema", found[0])
        self.assertIn(coi.INTERNAL_SCHEMA, found[1])

    def test_each_label_is_held_to_the_server(self):
        for label, wrong in (
            (coi.INTERNAL_SCHEMA, "17"),
            (coi.MIN_INTERNAL_SCHEMA, "15"),
            (coi.HTTP_API_CONTRACT, "0.13"),
        ):
            with self.subTest(label=label):
                labels = {**LABELS_0171, label: wrong}
                [found] = coi.problems(labels, SERVER_0171, CLI_0171)
                self.assertIn(label, found)

    def test_a_missing_label_is_named(self):
        labels = {k: v for k, v in LABELS_0171.items() if k != coi.HTTP_API_CONTRACT}
        [found] = coi.problems(labels, SERVER_0171, CLI_0171)
        self.assertIn(f"no {coi.HTTP_API_CONTRACT} label", found)

    def test_an_unreadable_report_names_its_command(self):
        with self.assertRaisesRegex(ValueError, "`omnigraph version`"):
            coi.problems(LABELS_0171, SERVER_0171, "omnigraph 0.17.1\n")

    def test_the_version_label_is_not_held_to_the_binary(self):
        labels = {**LABELS_0171, "org.opencontainers.image.version": "0.17.0"}
        self.assertEqual(coi.problems(labels, SERVER_0171, CLI_0171), [])


if __name__ == "__main__":
    unittest.main()
