"""Tests of the MCP server, with the client of the official library."""

import asyncio

import pytest

pytest.importorskip("mcp.server.lowlevel", reason="the MCP library is not installed")

from mcp.client.client import Client  # noqa: E402
from pycordis import Context, ValidationError  # noqa: E402
from pycordis_mcp import Mcp, McpError, create_server, prepare  # noqa: E402
from pycordis_tools import Tools, report_progress  # noqa: E402

# Both generations of the protocol.
MODES = ["legacy", "auto"]


async def setup(tools=None, **config):
    """Create an application with some tools, and return its context."""
    ctx = Context()
    await ctx.use(Tools, tools or {})
    await ctx.use(Mcp, config)

    @ctx.std.tools.tool(read_only=True)
    async def demo_add(a: int, b: int = 1) -> int:
        """Add two numbers.

        Args:
            a: the first one.
        """
        return a + b

    @ctx.std.tools.tool
    async def demo_write(text: str) -> dict:
        """Write a text."""
        return {"text": text}

    return ctx


@pytest.mark.parametrize("mode", MODES)
async def test_read_only_by_default(mode):
    """An AI program sees and calls tools that change nothing."""
    ctx = await setup()
    async with Client(create_server(ctx), mode=mode) as client:
        (tool,) = (await client.list_tools()).tools
        assert (tool.name, tool.description) == ("demo_add", "Add two numbers.")
        assert tool.input_schema["properties"]["a"] == {"type": "integer", "description": "the first one."}
        assert tool.annotations.read_only_hint is True
        result = await client.call_tool("demo_add", {"a": 2, "b": 3})
        assert result.content[0].text == "5" and not result.is_error
        for name, values, message in (
            ("demo_write", {"text": "x"}, "allow"), ("nothing", {}, "nothing"), ("demo_add", {"a": "x"}, '"a" must be an integer'),
        ):  # fmt: skip
            result = await client.call_tool(name, values)
            assert result.is_error and message in result.content[0].text


async def test_permissions():
    """Tools that change something are allowed by name, and `deny` comes first."""
    ctx = await setup(allow=["demo_write"], deny=["demo_add"])
    async with Client(create_server(ctx)) as client:
        (tool,) = (await client.list_tools()).tools
        assert tool.name == "demo_write" and tool.annotations.read_only_hint is False
        assert (await client.call_tool("demo_write", {"text": "你好"})).content[0].text == '{"text": "你好"}'
        assert (await client.call_tool("demo_add", {"a": 1})).is_error
    for config in ({"allow": "demo_write"}, {"alow": []}, {"deny": [1]}, []):
        with pytest.raises(ValidationError):
            await Context().use(Mcp, config)


@pytest.mark.parametrize("mode", MODES)
async def test_background_and_progress(mode):
    """The AI program sees the progress, and asks for the result of longer work."""
    ctx = await setup({"timeout": 0.3, "interval": 0.05}, allow=["demo_install"])
    proceed = asyncio.Event()

    @ctx.std.tools.tool(background=True)
    async def demo_install():
        """Install something."""
        report_progress("downloading", 0.5)
        await proceed.wait()
        return "installed"

    seen = []

    async def listen(progress, total, message):
        """Record the progress."""
        seen.append((progress, total, message))

    async with Client(create_server(ctx), mode=mode) as client:
        assert [tool.name for tool in (await client.list_tools()).tools] == ["call_cancel", "call_result", "demo_add", "demo_install"]
        result = await client.call_tool("demo_install", {}, progress_callback=listen)
        text, (call,) = result.content[0].text, ctx.std.tools.calls()
        assert not result.is_error and call.id in text and "call_result" in text and "50% downloading" in text
        assert len(seen) >= 3 and all("50% downloading" in message and "started" in message for _, _, message in seen)
        values = [progress for progress, _, _ in seen]
        assert values == sorted(set(values)) and all(abs(progress / total - 0.5) < 0.01 for progress, total, _ in seen)
        # still running
        assert call.id in (await client.call_tool("call_result", {"id": call.id})).content[0].text
        proceed.set()
        assert (await client.call_tool("call_result", {"id": call.id})).content[0].text == "installed"
        proceed.clear()
        await client.call_tool("demo_install", {})
        other = ctx.std.tools.calls()[-1]
        assert "cancelled" in (await client.call_tool("call_cancel", {"id": other.id})).content[0].text
        assert other.state == "cancelled"
        assert (await client.call_tool("call_result", {"id": "nothing"})).is_error


async def test_long_result():
    """A very long result is cut off, and says so."""
    ctx = await setup()

    @ctx.std.tools.tool(read_only=True)
    def demo_long():
        """Return a long text."""
        return "x" * 200_000

    async with Client(create_server(ctx)) as client:
        text = (await client.call_tool("demo_long", {})).content[0].text
        assert 100_000 < len(text) < 100_300 and "200000" in text


async def test_change_is_announced():
    """AI programs hear of new tools, and of a changed configuration."""
    ctx = await setup()
    changed = asyncio.Event()

    async def handle(message):
        """Notice the notification of the older protocol."""
        if type(message).__name__ == "ToolListChangedNotification":
            changed.set()

    server = create_server(ctx)
    async with Client(server, mode="legacy", message_handler=handle) as old, Client(server) as new:
        assert old.server_capabilities.tools.list_changed and new.server_capabilities.tools.list_changed
        await old.list_tools()
        async with new.listen(tools_list_changed=True) as subscription:

            @ctx.std.tools.tool(read_only=True)
            def demo_new():
                """Be new."""

            async with asyncio.timeout(3):
                await changed.wait()
                async for _ in subscription:
                    break
            assert "demo_new" in [tool.name for tool in (await new.list_tools(cache_mode="bypass")).tools]


async def test_configuration_can_change_while_connected():
    """A connection always follows the current permissions, and offers nothing without the service."""
    ctx = Context()
    await ctx.use(Tools)
    fiber = ctx.use(Mcp, {"allow": ["demo_write"]})
    await fiber

    @ctx.std.tools.tool
    def demo_write():
        """Write."""

    async with Client(create_server(ctx)) as client:

        async def names():
            """Return the names of the offered tools."""
            return [tool.name for tool in (await client.list_tools(cache_mode="bypass")).tools]

        assert await names() == ["demo_write"]
        await fiber.update({"allow": []})
        await fiber
        assert await names() == [] and (await client.call_tool("demo_write", {})).is_error
        await fiber.dispose()
        assert await names() == [] and (await client.call_tool("demo_write", {})).is_error


async def test_missing_services_are_added():
    """An application without these entries offers its read-only tools."""
    ctx = Context()

    def component(ctx):
        """Offer a tool."""
        ctx.std.tools.tool(read_only=True, name="demo", description="Do something.")(lambda: None)

    ctx.inject(["std:tools"], component)
    await prepare(ctx)
    assert [tool.name for tool in ctx.std.mcp.list()] == ["demo"]
    await prepare(ctx)


async def test_mistake_in_the_config_is_not_ignored():
    """A wrong entry must not be replaced by the defaults, which could allow more."""
    ctx = Context()
    fiber = ctx.use(Mcp, {"dney": ["demo"]})
    await fiber.settle()
    with pytest.raises(McpError, match="pycordis_mcp"):
        await prepare(ctx)
