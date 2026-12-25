"""The connection to an AI program that has started this process."""

from __future__ import annotations

import asyncio
import io
import os
import sys
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from typing import Any

from mcp.server.stdio import stdio_server
from pycordis import Context

from .server import create_server

# Whether this process belongs to an AI program that uses the standard input.
is_reserved = False
# Largest number of bytes read at once.
_CHUNK = 65536


def _take_input() -> AsyncIterator[str]:
    """Return the lines of the standard input, which is empty for everyone else from now on.

    The library can read it by itself, but then the process could not end before
    the AI program closes the connection, since such a read cannot be interrupted.
    For the same reason, the input is not given back.
    """
    # Event loop that receives the lines.
    loop = asyncio.get_running_loop()
    # Lines that were read, followed by `None` at the end.
    lines: asyncio.Queue[str | None] = asyncio.Queue()
    # Copy of the input for this connection only.
    source = os.dup(0)
    # Input of everyone else.
    empty = os.open(os.devnull, os.O_RDONLY)
    os.dup2(empty, 0)
    os.close(empty)

    def read() -> None:
        """Read until the end. It uses no buffered file, whose lock could block the end of the process."""
        # Start of an incomplete line.
        rest = b""
        with suppress(RuntimeError):  # the event loop is closed
            while True:
                try:
                    # Next part, which is empty at the end.
                    data = os.read(source, _CHUNK)
                except OSError:
                    data = b""
                if not data:
                    loop.call_soon_threadsafe(lines.put_nowait, None)
                    return
                # Lines, the last of which is incomplete.
                parts = data.split(b"\n")
                parts[0] = rest + parts[0]
                rest = parts.pop()
                for line in parts:
                    loop.call_soon_threadsafe(lines.put_nowait, line.decode("utf-8", "replace"))

    async def iterate() -> AsyncIterator[str]:
        """Return the lines one after the other."""
        while (line := await lines.get()) is not None:
            yield line

    threading.Thread(target=read, name="pycordis-mcp-input", daemon=True).start()
    return iterate()


def _is_disconnected(error: BaseException) -> bool:
    """Return whether an error only means that the AI program is gone.

    Args:
        error: error of the connection.
    """
    if isinstance(error, BaseExceptionGroup):
        return all(_is_disconnected(item) for item in error.exceptions)
    return isinstance(error, OSError)


@asynccontextmanager
async def open_stdio() -> AsyncIterator[Callable[[Context], Awaitable[None]]]:
    """Reserve the standard input and output for an AI program.

    Open it before the application is loaded: from then on, all other output of
    this process and of the programs that it starts goes to the standard error.

    The result is a function that serves an application until the AI program ends the connection.
    """
    global is_reserved
    is_reserved = True
    # Event loop of the application.
    loop = asyncio.get_running_loop()
    # Completes when the output is reserved.
    opened: asyncio.Future[None] = loop.create_future()
    # Application to serve, once it is loaded.
    application: asyncio.Future[Context] = loop.create_future()
    # Completes when the AI program has ended the connection.
    ended: asyncio.Future[None] = loop.create_future()

    # Lines from the AI program.
    source = _take_input()
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            # A pipe on Windows has an encoding that lacks most characters, and a failing `print()` would end a tool.
            stream.reconfigure(encoding=None if stream.isatty() else "utf-8", errors="backslashreplace")

    async def main() -> None:
        """Hold the connection until this task is cancelled."""
        async with stdio_server(stdin=source) as streams:  # type: ignore[arg-type]
            opened.set_result(None)
            # Server of this connection.
            server = create_server(await application)
            await server.run(*streams, server.create_initialization_options())
            ended.set_result(None)
            # The application has not unloaded yet, and may still print.
            await asyncio.Event().wait()

    async def serve(ctx: Context) -> None:
        """Serve an application until the end of the connection.

        Args:
            ctx: root context of the application.
        """
        application.set_result(ctx)
        await asyncio.wait({ended, task}, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            check()

    def check() -> None:
        """Raise the error of the connection, unless the AI program is just gone."""
        # Error of the connection.
        error: Any = task.exception()
        if error is not None and not _is_disconnected(error):
            raise error

    # Task that owns the connection.
    task = loop.create_task(main())
    await asyncio.wait({opened, task}, return_when=asyncio.FIRST_COMPLETED)
    if task.done():
        task.result()
    try:
        yield serve
    finally:
        task.cancel()
        await asyncio.wait({task})
