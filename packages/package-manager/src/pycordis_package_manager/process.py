"""Subprocesses, ported from upstream `packages/package-manager/src/process.ts`."""

from __future__ import annotations

import asyncio
import codecs  # decodes output that is split within a character
import os
import signal
import subprocess  # flags of Windows
import sys
from collections.abc import Callable, Coroutine, Mapping, Sequence
from pathlib import Path
from typing import Any

# Largest number of characters of the output that are kept.
_LIMIT = 65536
# Seconds between the request to end and the forced end of a process.
_KILL_DELAY = 5
# Variables that would redirect an installation, or let modules of the project replace those of pip.
_DROPPED = ("PYTHONPATH", "PYTHONHOME", "PIP_TARGET", "PIP_PREFIX", "PIP_ROOT", "PIP_DRY_RUN", "PIP_REPORT", "PIP_PYTHON")


def create_env() -> dict[str, str]:
    """Return the environment of the package manager; the settings of the user, such as mirrors, are kept."""
    # Variables that are passed on.
    env = {name: value for name, value in os.environ.items() if name.upper() not in _DROPPED}
    env.update({
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "PIP_NO_INPUT": "1",
        "PIP_USER": "0",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONSAFEPATH": "1",
        "PYTHONUNBUFFERED": "1",
    })  # fmt: skip
    return env


class RunError(RuntimeError):
    """A subprocess failed."""

    def __init__(self, message: str, output: str, code: int | None = None) -> None:
        """Create an error.

        Args:
            message: description of the failure.
            output: end of the output of the process.
            code: exit code, unless the process was terminated.
        """
        super().__init__(message)
        self.output = output
        self.code = code


async def settle[T](work: Coroutine[Any, Any, T]) -> T:
    """Wait until `work` ends, even if the waiting task is cancelled; the cancellation is raised afterwards.

    Args:
        work: coroutine that must not be interrupted.
    """
    # The work, which a cancellation of this task does not reach.
    task = asyncio.ensure_future(work)
    # Cancellation received meanwhile.
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait([task])
        except asyncio.CancelledError as error:
            cancelled = error
    # Result of the work, whose own error comes first.
    result = task.result()
    if cancelled is not None:
        raise cancelled
    return result


async def _kill_tree(process: asyncio.subprocess.Process) -> None:
    """Terminate a process with all of its descendants.

    Args:
        process: process started by `run()`.
    """
    if sys.platform == "win32":
        # Program that ends the whole tree.
        killer = await asyncio.create_subprocess_exec(
            "taskkill", "/pid", str(process.pid), "/T", "/F",
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )  # fmt: skip
        await killer.wait()
        return
    for number in (signal.SIGTERM, signal.SIGKILL):
        try:
            # The process leads a group of its own, see `run()`.
            os.killpg(process.pid, number)
            for _ in range(_KILL_DELAY * 10):
                await asyncio.sleep(0.1)
                os.killpg(process.pid, 0)
        except (ProcessLookupError, PermissionError):
            return


async def run(
    command: Sequence[str],
    *,
    cwd: str | Path,
    env: Mapping[str, str],
    timeout: float | None = None,
    on_output: Callable[[str], Any] | None = None,
) -> str:
    """Run a program and return the end of its output, with both streams in the order of arrival.

    The whole process tree is terminated if the calling task is cancelled.

    Args:
        command: program and its arguments.
        cwd: working directory.
        env: environment variables.
        timeout: seconds without output after which the program is terminated.
        on_output: called with each part of the output.
    """
    # Options that make the tree of processes manageable.
    options: dict[str, Any] = (
        {"creationflags": subprocess.CREATE_NO_WINDOW} if sys.platform == "win32" else {"start_new_session": True}
    )
    # The running program.
    process = await asyncio.create_subprocess_exec(
        *command, cwd=cwd, env=dict(env), stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **options,
    )  # fmt: skip
    # Output received so far.
    output = ""
    # Decoder that waits for the rest of an incomplete character.
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    try:
        while True:
            async with asyncio.timeout(timeout):
                # Next part of the output, which is empty at the end.
                chunk = await process.stdout.read(8192)
            if not chunk:
                break
            # The part as text with uniform line endings.
            text = decoder.decode(chunk).replace("\r\n", "\n")
            output = (output + text)[-_LIMIT:]
            if on_output is not None and text:
                on_output(text)
        # Exit code of the program.
        code = await process.wait()
    except TimeoutError:
        await settle(_kill_tree(process))
        raise RunError(f"{command[0]} produced no output for {timeout:g} seconds\n{output}", output) from None
    except BaseException:
        await settle(_kill_tree(process))
        raise
    if code:
        raise RunError(f"{' '.join(command)} exited with code {code}\n{output}", output, code)
    return output
