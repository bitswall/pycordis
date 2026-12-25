"""Tests of the service `std:tools`."""

import asyncio
import datetime
import logging
import threading
import time
from dataclasses import dataclass

import pytest
from pycordis import Context, ValidationError
from pycordis_tools import ToolError, Tools, report_progress


async def setup(**config):
    """Create an application, and return its context and the service."""
    ctx = Context()
    await ctx.use(Tools, config)
    return ctx, ctx["std:tools"]


async def test_call():
    """A function becomes a tool, and stays a function."""
    _, tools = await setup()

    @tools.tool(read_only=True)
    async def demo_add(a: int, b: int = 1) -> int:
        """Add two numbers."""
        return a + b

    @tools.tool
    def demo_change(name: str) -> dict:
        """Change something."""
        return {"name": name}

    assert [(tool.name, tool.read_only) for tool in tools.list()] == [("demo_add", True), ("demo_change", False)]
    assert tools.get("demo_add").description == "Add two numbers."
    assert await demo_add(1) == 2
    call = await tools.call("demo_add", {"a": 2, "b": 3})
    assert call.state == "done" and call.result == 5
    assert (await tools.call("demo_change", {"name": "x"})).result == {"name": "x"}
    with pytest.raises(ToolError, match="demo_other"):
        await tools.call("demo_other")
    with pytest.raises(ToolError, match='"a"'):
        await tools.call("demo_add", {})


async def test_names():
    """Names suit every AI program, and are unique."""
    _, tools = await setup()
    for name in ("", "Demo", "demo.x", "demo-x", "1x", "x" * 65):
        with pytest.raises(ValueError, match="name"):
            tools.tool(name=name)(lambda: None)

    def demo():
        """Do nothing."""

    tools.tool(demo)
    with pytest.raises(ValueError, match="already"):
        tools.tool(demo)
    with pytest.raises(ValueError, match="description"):
        tools.tool(name="empty")(lambda: None)


async def test_tool_leaves_with_its_component():
    """Unloading removes the tool, stops its calls, and tells the users of the service."""
    ctx, tools = await setup()
    changes, stopped = [], []
    tools.on("change", lambda: changes.append([tool.name for tool in tools.list()]))

    def component(ctx):
        """Offer a slow tool."""

        @ctx.std.tools.tool
        async def slow():
            """Wait."""
            try:
                await asyncio.sleep(60)
            finally:
                await asyncio.sleep(0.01)
                stopped.append(True)

    fiber = ctx.inject(["std:tools"], component)
    await fiber
    call = asyncio.ensure_future(tools.call("slow"))
    await asyncio.sleep(0.05)
    await fiber.dispose()
    assert stopped == [True] and changes == [["slow"], []]
    with pytest.raises(ToolError, match="cancelled"):
        await call


async def test_time_limit():
    """A slow tool is stopped, and the caller is told."""
    _, tools = await setup(timeout=0.2)
    stopped = []

    @tools.tool
    async def slow():
        """Wait."""
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            stopped.append(True)
            raise

    @tools.tool(timeout=0.05)
    async def slower():
        """Ignore the cancellation for a while."""
        try:
            await asyncio.sleep(60)
        finally:
            await asyncio.sleep(0.5)

    with pytest.raises(ToolError, match="0.2 seconds"):
        await tools.call("slow")
    assert stopped == [True]
    begin = time.monotonic()
    with pytest.raises(ToolError, match="0.05 seconds"):
        await tools.call("slower")
    assert time.monotonic() - begin < 0.4
    with pytest.raises(ValueError, match="timeout"):
        tools.tool(slow, name="other", timeout=16)
    tools.tool(slow, name="patient", timeout=15)
    with pytest.raises(ToolError, match="0.2 seconds"):
        await tools.call("patient")


async def test_background():
    """Longer work continues, and its state and result can be asked for."""
    _, tools = await setup(timeout=0.05)
    proceed = asyncio.Event()

    @tools.tool(background=True)
    async def work(fail: bool):
        """Work for a while."""
        report_progress("working", 0.4)
        await proceed.wait()
        if fail:
            raise ValueError("broken")
        return "finished"

    call = await tools.call("work", {"fail": False})
    other = await tools.call("work", {"fail": True})
    third = await tools.call("work", {"fail": True})
    assert call.state == "running" and call.message == "working" and call.progress == 0.4 and call.elapsed >= 0.04
    assert abs((datetime.datetime.now().astimezone() - call.started).total_seconds()) < 5
    text = tools.describe(call)
    assert "work" in text and "40%" in text and "working" in text and call.started.strftime("%H:%M:%S") in text
    assert tools.calls() == [call, other, third] and tools.get_call(call.id) is call
    await tools.cancel(third.id)
    assert third.state == "cancelled"
    proceed.set()
    assert await tools.wait(call.id, 1) is call
    await tools.wait(other.id, 1)
    assert call.state == "done" and call.result == "finished"
    assert other.state == "failed" and other.error == "broken"
    with pytest.raises(ToolError, match="nothing"):
        tools.get_call("nothing")


async def test_progress():
    """The caller hears of each report, also from a thread, and regularly in between."""
    _, tools = await setup(interval=0.05)
    loop_thread, seen = threading.get_ident(), []

    @tools.tool(thread=True)
    def work():
        """Work in a thread."""
        assert threading.get_ident() != loop_thread
        report_progress("first")
        time.sleep(0.2)
        report_progress("second", 1)
        time.sleep(0.05)

    def listen(call):
        """Record the progress."""
        assert threading.get_ident() == loop_thread
        seen.append((call.message, call.progress))

    await tools.call("work", on_progress=listen)
    # the thread may start after the first regular message
    seen = [item for item in seen if item != ("", None)]
    assert seen[0] == ("first", None) and seen.count(("first", None)) >= 3 and ("second", 1) in seen
    report_progress("outside of a tool")

    def broken(call):
        """Fail."""
        raise ValueError

    assert (await tools.call("work", on_progress=broken)).state == "done"


async def test_cancelled_thread_stops_at_its_next_report():
    """A thread cannot be interrupted, but ends when it reports."""
    _, tools = await setup(timeout=0.05)
    ended = threading.Event()

    @tools.tool(thread=True)
    def work():
        """Report until it is cancelled."""
        try:
            while True:
                time.sleep(0.01)
                report_progress("busy")
        finally:
            ended.set()

    with pytest.raises(ToolError, match="seconds"):
        await tools.call("work")
    assert await asyncio.to_thread(ended.wait, 2)


async def test_share_is_checked():
    """A share is a number from 0 to 1."""
    for value in (-0.1, 1.1, float("nan"), "1"):
        with pytest.raises(ValueError):
            report_progress("x", value)


async def test_cancelled_caller():
    """Work stops with a caller that leaves within the time limit."""
    _, tools = await setup()
    stopped = []

    @tools.tool(background=True)
    async def slow():
        """Wait."""
        try:
            await asyncio.sleep(60)
        finally:
            stopped.append(True)

    task = asyncio.ensure_future(tools.call("slow"))
    await asyncio.sleep(0.02)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stopped == [True] and tools.calls() == []


@dataclass
class Answer:
    """A result with fields."""

    text: str
    numbers: tuple[int, ...]


async def test_results_and_errors(caplog):
    """Results can be written as JSON; errors are logged completely, and reported briefly."""
    _, tools = await setup()

    @tools.tool
    def answer():
        """Return an object."""
        return Answer("x", (1, 2))

    @tools.tool
    def wrong():
        """Return something else."""
        return object()

    @tools.tool
    def fail():
        """Fail."""
        raise ValueError("no city")

    @tools.tool
    def refuse():
        """Refuse on purpose."""
        raise ToolError("not today")

    assert (await tools.call("answer")).result == {"text": "x", "numbers": [1, 2]}
    with pytest.raises(ToolError, match="JSON"):
        await tools.call("wrong")
    caplog.clear()
    with caplog.at_level(logging.ERROR), pytest.raises(ToolError, match="^no city$"):
        await tools.call("fail")
    assert "Traceback" in caplog.text
    caplog.clear()
    with pytest.raises(ToolError, match="not today"):
        await tools.call("refuse")
    assert not caplog.records


async def test_finished_calls_are_forgotten():
    """Only the latest results are kept."""
    _, tools = await setup(timeout=0.01, history=2)

    @tools.tool(background=True)
    async def work(number: int):
        """Work."""
        await asyncio.sleep(0.05)
        return number

    calls = [await tools.call("work", {"number": number}) for number in range(4)]
    # one call of wait() is limited like any other call
    while calls[-1].state == "running":
        await tools.wait(calls[-1].id)
    # old results are cleared right after the end of a call
    await asyncio.sleep(0)
    assert [call.result for call in tools.calls()] == [2, 3]


async def test_options():
    """The limit of 15 seconds cannot be raised."""
    for config in ({"timeout": 16}, {"timeout": 0}, {"interval": 0}, {"history": -1}, {"other": 1}, []):
        with pytest.raises(ValidationError):
            await Context().use(Tools, config)
    assert (await setup())[1].config["timeout"] == 15


async def test_cancelled_before_the_start():
    """Work that is stopped before its first step ends like any other."""
    ctx, tools = await setup()

    def component(ctx):
        """Offer a tool."""

        @ctx.std.tools.tool(background=True)
        async def slow():
            """Wait."""
            await asyncio.sleep(60)

    fiber = ctx.inject(["std:tools"], component)
    await fiber
    call = asyncio.ensure_future(tools.call("slow"))
    # the call has started, but not the function
    while not tools.calls():
        await asyncio.sleep(0)
        if tools.calls():
            tools._runs[tools.calls()[0].id].stop()
    with pytest.raises(ToolError, match="cancelled"):
        await call


async def test_tool_that_unloads_its_own_component():
    """Such a tool is cancelled, and nothing waits for itself."""
    ctx, tools = await setup()
    fibers = []

    def component(ctx):
        """Offer the tool."""

        @ctx.std.tools.tool
        async def leave():
            """Unload the component."""
            await fibers[0].dispose()

    fibers.append(ctx.inject(["std:tools"], component))
    await fibers[0]
    with pytest.raises(ToolError, match="cancelled"):
        await tools.call("leave")
    assert tools.list() == []


async def test_waiting_does_not_stop_the_work():
    """A caller that stops waiting for a background call leaves it alone."""
    _, tools = await setup(timeout=0.05)

    @tools.tool(background=True)
    async def work():
        """Work."""
        await asyncio.sleep(0.3)
        return 1

    call = await tools.call("work")
    waiting = asyncio.ensure_future(tools.wait(call.id))
    await asyncio.sleep(0.01)
    waiting.cancel()
    await asyncio.wait([waiting])
    assert (await tools.wait(call.id, 60)).state == "running"
    while call.state == "running":
        await tools.wait(call.id)
    assert call.result == 1 and "done" in tools.describe(call)


async def test_number_of_messages():
    """The end of the time limit causes no burst of messages, even with the coarse clock of older versions on Windows."""
    _, tools = await setup(timeout=0.23, interval=0.05)
    seen = []

    @tools.tool(background=True)
    async def work():
        """Work."""
        await asyncio.sleep(0.5)

    def listen(call):
        """Record the message, and keep the event loop busy as if it was sent."""
        seen.append(call.elapsed)
        asyncio.get_running_loop().call_soon(int)

    for _ in range(4):
        seen.clear()
        await tools.call("work", on_progress=listen)
        assert 1 <= len(seen) <= 5
