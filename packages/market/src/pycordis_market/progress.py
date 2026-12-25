"""Shows in the terminal what a command is doing."""

from __future__ import annotations

import asyncio
import shutil
import sys
import time
from typing import Any, TextIO

from pycordis_cli import measure
from pycordis_i18n import Translator


class ProgressLine:
    """A line with the current step, its start and its duration, which is updated until the block ends.

    If the output is not a terminal, each step is printed once instead. No
    percentage is shown, since pip and uv do not tell how much is left.
    """

    def __init__(self, t: Translator, output: TextIO | None = None, interval: float = 1) -> None:
        """Prepare the line.

        Args:
            t: returns the texts of this package.
            output: receives the line, by default the standard error.
            interval: seconds between two updates.
        """
        self.t = t
        self._output = output or sys.stderr
        self._interval = interval
        # Whether the line can be written again.
        self._is_terminal = self._output.isatty()
        # Current step.
        self._text = ""
        # Start of the command: time of day, and seconds on a clock that is not affected by changes of the former.
        self._start = time.strftime("%H:%M:%S")
        self._begin = time.monotonic()
        # Number of columns that are in use.
        self._width = 0
        # Updates the line.
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> ProgressLine:
        """Start to update the line."""
        if self._is_terminal:
            self._task = asyncio.create_task(self._run())
        return self

    async def __aexit__(self, *error: Any) -> None:
        """Remove the line, so that the result takes its place."""
        if self._task is not None:
            self._task.cancel()
            await asyncio.wait({self._task})
            self._write("")

    def step(self, text: str) -> None:
        """Show a new step.

        Args:
            text: what the command is doing.
        """
        self._text = text
        self._draw()

    async def _run(self) -> None:
        """Update the duration regularly."""
        while True:
            await asyncio.sleep(self._interval)
            self._draw()

    def _draw(self) -> None:
        """Show the current state."""
        if not self._text:
            return
        # Seconds since the start.
        seconds = f"{time.monotonic() - self._begin:.0f}"
        # The complete line.
        line = self.t("progress", step=self._text, start=self._start, seconds=seconds)
        if self._is_terminal:
            self._write(line)
        else:
            print(line, file=self._output, flush=True)

    def _write(self, line: str) -> None:
        """Replace the line.

        Args:
            line: new text, which is cut off at the edge of the terminal.
        """
        # Columns that can be used without a line break.
        columns = max(shutil.get_terminal_size().columns - 1, 1)
        while measure(line) > columns:
            line = line[:-1]
        # Columns of the new text.
        width = measure(line)
        self._output.write("\r" + line + " " * (self._width - width) + ("" if line else "\r"))
        self._output.flush()
        self._width = width
