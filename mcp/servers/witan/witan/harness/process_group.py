"""Run a command in a process group of its own, and stop the whole group.

A harness starts processes of its own (MCP servers, language servers), which
outlive it when only the harness is stopped, and which can hold its stdio open
after it dies.

The group is led by an idle ``cat`` that this process starts and reaps last.
While it is unreaped its pid cannot be reused, so signalling the group can
never reach another program's, even after the harness itself has gone.

The group is not the terminal's foreground one, so Ctrl-C reaches this process
and not the command. A process that moved to a group of its own, as OpenCode's
shell commands do, is not stopped with the group.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import subprocess
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path

EXIT_POLL_SECONDS = 0.05
EXIT_DRAIN_SECONDS = 1.0
"""For the last output of a command that exited to be read."""
STOP_GRACE_SECONDS = 2.0
"""For the command to exit once its stdin closes, and again after SIGTERM."""


class _Group:
    def __init__(self) -> None:
        self._leader = subprocess.Popen(
            ["cat"],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            process_group=0,
        )
        self.id = self._leader.pid

    def signal(self, number: int) -> None:
        # macOS refuses with EPERM when only zombies are left in the group.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(self.id, number)

    def close(self) -> None:
        self.signal(signal.SIGKILL)
        assert self._leader.stdin is not None
        self._leader.stdin.close()
        self._leader.wait()


async def _exited(transport: asyncio.SubprocessTransport) -> None:
    # Process.wait() returns only once the pipes close too, and a child that
    # inherited them can keep them open for as long as it runs.
    while transport.get_returncode() is None:
        await asyncio.sleep(EXIT_POLL_SECONDS)


async def _close_pipes_on_exit(transport: asyncio.SubprocessTransport) -> None:
    await _exited(transport)
    await asyncio.sleep(EXIT_DRAIN_SECONDS)
    transport.close()


async def _exits_within(transport: asyncio.SubprocessTransport, seconds: float) -> bool:
    try:
        async with asyncio.timeout(seconds):
            await _exited(transport)
    except TimeoutError:
        return False
    return True


@contextlib.asynccontextmanager
async def spawn_in_group(
    argv: Sequence[str], *, env: Mapping[str, str], cwd: Path, limit: int
) -> AsyncIterator[asyncio.subprocess.Process]:
    """Start ``argv`` with all three stdio pipes, in a new process group.

    The pipes reach EOF shortly after the command exits, whoever else holds
    them. On the way out its stdin is closed, then the group gets SIGTERM, then
    SIGKILL.

    :param limit: The longest line, in bytes, read from the command.
    """
    loop = asyncio.get_running_loop()
    group = _Group()
    try:
        transport, protocol = await loop.subprocess_exec(
            lambda: asyncio.subprocess.SubprocessStreamProtocol(limit=limit, loop=loop),
            *argv,
            env=dict(env),
            cwd=cwd,
            process_group=group.id,
        )
        watcher = asyncio.create_task(_close_pipes_on_exit(transport))
        process = asyncio.subprocess.Process(transport, protocol, loop)
        try:
            yield process
        finally:
            try:
                assert process.stdin is not None
                process.stdin.close()
                exited = await _exits_within(transport, STOP_GRACE_SECONDS)
                group.signal(signal.SIGTERM)
                if exited:
                    # Whatever it left behind gets a moment too. The leader
                    # keeps the group alive, so there is no telling it is empty.
                    await asyncio.sleep(EXIT_POLL_SECONDS)
                else:
                    await _exits_within(transport, STOP_GRACE_SECONDS)
                group.signal(signal.SIGKILL)
                await _exits_within(transport, STOP_GRACE_SECONDS)
            finally:
                watcher.cancel()
                transport.close()
    finally:
        group.close()
