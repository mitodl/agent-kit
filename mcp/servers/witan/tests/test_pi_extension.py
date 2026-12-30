"""The Pi extension's behaviour, run under Node (tests/pi/)."""

from pathlib import Path

from testsupport.pi_extension import run_node_tests


def test_pi_extension_behaviour():
    run_node_tests(Path(__file__).parent / "pi")
