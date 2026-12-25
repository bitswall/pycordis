"""One call of a tool, and the progress that the tool reports."""

from __future__ import annotations

import asyncio
import contextvars
import datetime
import logging
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

# Receives the errors of tools and listeners.
logger = logging.getLogger("pycordis.tools")


class ToolError(Exception):
    """An error whose message is meant for the caller of a tool. A tool may raise it on purpose."""


class Call:
    """State of one call of a tool. Only the service changes it."""

    def __init__(self, tool: str) -> None:
        """Start the clock.

        Args:
            tool: name of the tool.
        """
        # Identifier with which the state can be asked for.
        self.id = uuid.uuid4().hex[:12]
        self.tool = tool
        # "running", "done", "failed" or "cancelled".
        self.state = "running"
        # Time of the start, in the time zone of the computer.
        self.started = datetime.datetime.now().astimezone()
        # Step reported by the tool.
        self.message = ""
        # Finished share from 0 to 1, if it is known.
        self.progress: float | None = None
        # Result, if the tool is done.
        self.result: Any = None
        # Message of the error, if the tool failed.
        self.error: str | None = None
        # Start, on a clock that is not affected by changes of the system time.
        self._begin = time.monotonic()
        # End on the same clock, or `None` while the call is running.
        self._end: float | None = None

    @property
    def elapsed(self) -> float:
        """Seconds since the start, or until the end of a call that has ended."""
        return (time.monotonic() if self._end is None else self._end) - self._begin


class Run:
    """The work behind a `Call`."""

    def __init__(self, tool: str) -> None:
        """Create the work; `task` is set by the service.

        Args:
            tool: name of the tool.
        """
        # State shown to the caller.
        self.call = Call(tool)
        # Task of the work.
        self.task: asyncio.Task[None]
        # Whether the work was asked to stop, which is also read by the thread of the tool.
        self.stopping = False
        # Whether the caller was told that the work continues, so that its result must be kept.
        self.kept = False
        # Functions called with the `Call` at each report.
        self.listeners: list[Callable[[Call], Any]] = []
        # Event loop.
        self.loop = asyncio.get_running_loop()
        # Thread of the event loop.
        self.thread = threading.get_ident()

    def notify(self) -> None:
        """Tell the listeners about the current state. Their errors do not affect the tool."""
        for listener in list(self.listeners):
            try:
                listener(self.call)
            except Exception:
                logger.exception("a listener for the progress of %s failed", self.call.tool)

    def report(self, message: str, share: float | None) -> None:
        """Record the progress, unless the call has ended.

        Args:
            message: current step.
            share: finished share, or `None`.
        """
        if self.call.state == "running":
            self.call.message, self.call.progress = message, share
            self.notify()

    def finish(self, state: str, result: Any = None, error: str | None = None) -> None:
        """Record the end.

        Args:
            state: final state.
            result: result of the tool.
            error: message for the caller.
        """
        self.call.state, self.call.result, self.call.error = state, result, error
        self.call._end = time.monotonic()

    def stop(self) -> None:
        """Ask the work to stop. A thread stops at its next report."""
        if not self.task.done():
            self.stopping = True
            self.task.cancel()


# Work of the tool that is running in the current task or thread.
current: contextvars.ContextVar[Run | None] = contextvars.ContextVar("pycordis_tools_run", default=None)


def report_progress(message: str, share: float | None = None) -> None:
    """Tell the caller of the current tool what is happening. Outside of a tool, nothing happens.

    It can be used in a thread too, where it raises `asyncio.CancelledError` once the call is cancelled.

    Args:
        message: current step.
        share: finished share from 0 to 1, only if it is really known.
    """
    if share is not None and not (type(share) in (int, float) and 0 <= share <= 1):
        raise ValueError(f"share must be a number from 0 to 1, not {share!r}")
    # Work that calls this function.
    run = current.get()
    if run is None:
        return
    if threading.get_ident() == run.thread:
        run.report(message, share)
        return
    if run.stopping:
        raise asyncio.CancelledError
    run.loop.call_soon_threadsafe(run.report, message, share)
