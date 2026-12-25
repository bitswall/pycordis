"""Tests of the progress of the commands."""

import asyncio
import io

from pycordis_market.market import TEXTS
from pycordis_market.progress import ProgressLine


class Terminal(io.StringIO):
    """An output that claims to be a terminal."""

    def isatty(self):
        """Return that this is a terminal."""
        return True


async def test_terminal():
    """One line shows the step, the start and the duration, and disappears at the end."""
    output = Terminal()
    async with ProgressLine(TEXTS.bind(), output, interval=0.05) as progress:
        progress.step("downloading")
        await asyncio.sleep(0.2)
        progress.step("安装")
    text = output.getvalue()
    assert text.count("downloading") >= 3 and "started" in text and "0 s" in text and "安装" in text
    assert "\n" not in text and text.endswith("\r") and text.split("\r")[-2].strip() == ""


async def test_file():
    """Without a terminal, each step is one line."""
    output = io.StringIO()
    async with ProgressLine(TEXTS.bind(), output, interval=0.05) as progress:
        progress.step("downloading")
        await asyncio.sleep(0.12)
        progress.step("installing")
    lines = output.getvalue().splitlines()
    assert len(lines) == 2 and "downloading" in lines[0] and "installing" in lines[1]
