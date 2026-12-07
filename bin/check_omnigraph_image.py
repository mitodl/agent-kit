#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["cyclopts==5.0.0"]
# ///
"""Fail when a built omnigraph-server image disagrees with its own binaries.

``just check-omnigraph-pins`` holds the Dockerfile's label ARGs to witan-core's
declarations, and ``just check-omnigraph-format`` holds those declarations to
the pinned ``omnigraph`` CLI on the runner. Neither runs anything from the
built image. ol-infrastructure's preview trusts the image's labels, and the pod
runs the image's ``omnigraph-server``, so a server binary that reads a
different storage format or speaks a different HTTP contract than the CLI
beside it and the labels above it would pass both checks and fail at deploy.

From 0.17 (upstream #1549) ``omnigraph-server --version`` prints the same
report as ``omnigraph version`` (the CLI's ``--version`` is still the first line
alone). Captured from the 0.17.1 release::

    omnigraph-server 0.17.1
    internal-schema 18 (serves v14 to v18)
    http-contract 0.14
    commit 5b40a68fc0b29c664b8bc63eae31b2757b0f0f23

The server has no ``--json`` (it accepts the flag and prints the same text), so
this reads the text of both. It runs both binaries in the image, requires their reports
to agree field for field, and holds each schema and contract label to the
server's report. ``org.opencontainers.image.version`` is left out: it carries
the pin, which an ``edge`` build's reported version never equals.

    bin/check_omnigraph_image.py omnigraph-server:qualify
"""

import json
import re
import subprocess
import sys

import cyclopts

app = cyclopts.App(
    name="check-omnigraph-image",
    help="Assert an omnigraph-server image's binaries agree with each other and its labels.",
)

_SCHEMA = re.compile(r"(\d+) \(serves v(\d+) to v(\d+)\)")
INTERNAL_SCHEMA = "edu.mit.ol.omnigraph.internal-schema"
MIN_INTERNAL_SCHEMA = "edu.mit.ol.omnigraph.min-internal-schema"
HTTP_API_CONTRACT = "edu.mit.ol.omnigraph.http-api-contract"


def parse_report(text: str) -> dict[str, str]:
    """Read a version report into its fields.

    The first line is ``<program> <version>``; every other is
    ``<field> <value>``. The program name is dropped, so the server's and the
    CLI's reports compare equal when the builds match.

    :param text: what the binary printed.
    :returns: ``version`` plus one entry per field line.
    :rtype: dict[str, str]
    :raises ValueError: when ``internal-schema`` or ``http-contract`` is
        missing or unreadable. A pre-0.17 ``omnigraph-server --version`` and
        the CLI's ``--version`` print only the first line.
    """
    lines = text.strip().splitlines()
    if not lines or " " not in lines[0]:
        raise ValueError(f"not a version report:\n{text}")
    fields = {"version": lines[0].split(" ", 1)[1]}
    for line in lines[1:]:
        key, _, value = line.partition(" ")
        fields[key] = value
    for key in ("internal-schema", "http-contract"):
        if key not in fields:
            raise ValueError(f"no {key} line in the report:\n{text}")
    if _SCHEMA.fullmatch(fields["internal-schema"]) is None:
        raise ValueError(
            f"internal-schema {fields['internal-schema']!r} is not "
            "'<writes> (serves v<lowest> to v<highest>)'"
        )
    return fields


def _parse(command: str, text: str) -> dict[str, str]:
    """:func:`parse_report`, with ``command`` named in its error."""
    try:
        return parse_report(text)
    except ValueError as exc:
        raise ValueError(f"`{command}`: {exc}") from exc


def problems(labels: dict[str, str], server: str, cli: str) -> list[str]:
    """Return every way an image's binaries and labels disagree.

    :param labels: the image's labels.
    :param server: what ``omnigraph-server --version`` printed in the image.
    :param cli: what ``omnigraph version`` printed in the image.
    :returns: one message per problem; empty when everything agrees.
    :rtype: list[str]
    :raises ValueError: when either report can't be read, naming which.
    """
    served = _parse("omnigraph-server --version", server)
    beside = _parse("omnigraph version", cli)
    found = [
        f"omnigraph-server reports {key} {served.get(key)!r}, but the image's "
        f"omnigraph reports {beside.get(key)!r}."
        for key in sorted(served.keys() | beside.keys())
        if served.get(key) != beside.get(key)
    ]
    writes, lowest, _ = _SCHEMA.fullmatch(served["internal-schema"]).groups()
    expected = {
        INTERNAL_SCHEMA: writes,
        MIN_INTERNAL_SCHEMA: lowest,
        HTTP_API_CONTRACT: served["http-contract"],
    }
    for label, value in expected.items():
        if label not in labels:
            found.append(f"the image has no {label} label.")
        elif labels[label] != value:
            found.append(
                f"the image labels {label}={labels[label]!r}, but its "
                f"omnigraph-server reports {value!r}."
            )
    return found


def _run(*command: str) -> str:
    """Run ``command`` and return its stdout, exiting 2 if it fails."""
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        print(
            f"`{' '.join(command)}` failed ({result.returncode}):\n{result.stderr}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return result.stdout


@app.default
def check(image: str) -> None:
    """Check ``image``'s binaries against each other and its labels.

    :param image: a local image reference, e.g. ``omnigraph-server:qualify``.
    """
    labels = json.loads(
        _run("docker", "image", "inspect", "--format", "{{json .Config.Labels}}", image)
    )
    server = _run(
        "docker", "run", "--rm", "--entrypoint", "omnigraph-server", image, "--version"
    )
    cli = _run("docker", "run", "--rm", "--entrypoint", "omnigraph", image, "version")
    try:
        found = problems(labels or {}, server, cli)
    except ValueError as exc:
        print(f"could not read a version report in {image}: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    if found:
        print(f"{image} disagrees with its own omnigraph binaries:", file=sys.stderr)
        for problem in found:
            print(f"  - {problem}", file=sys.stderr)
        raise SystemExit(1)
    print(f"{image}: omnigraph-server and omnigraph agree, and so do the labels:")
    print(server.strip())


if __name__ == "__main__":
    app()
