"""Tests of connections to a running application."""

import asyncio
import contextlib
import logging
import os
import pathlib
import re
import secrets
import signal
import socket
import subprocess
import sys
import threading

import pytest

pytest.importorskip("mcp.server.lowlevel", reason="the MCP library is not installed")

import httpx2  # noqa: E402
from mcp.client.client import Client  # noqa: E402
from mcp.client.streamable_http import streamable_http_client  # noqa: E402
from pycordis import Context, ValidationError  # noqa: E402
from pycordis_mcp import Mcp, stdio  # noqa: E402
from pycordis_tools import Tools  # noqa: E402

# Root of the repository.
ROOT = pathlib.Path(__file__).resolve().parents[2]
# Seconds for one test, some of which start a process.
TEST_TIMEOUT = 40
# Key of these tests only.
KEY = secrets.token_urlsafe(32)
# First message of an older AI program.
HELLO = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
}  # fmt: skip


def find_port():
    """Return a port that is free at the moment."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def is_open(port):
    """Return whether something accepts connections."""
    with socket.socket() as sock:
        sock.settimeout(1)
        return sock.connect_ex(("127.0.0.1", port)) == 0


async def setup(port, key=KEY, wait=True, **config):
    """Create an application that accepts connections, and return its context and the handle of the service."""
    ctx = Context()
    await ctx.use(Tools)
    fiber = ctx.use(Mcp, {"http": {"port": port, "key": key}, **config})
    await fiber

    @ctx.std.tools.tool(read_only=True)
    async def demo_add(a: int, b: int) -> int:
        """Add two numbers."""
        return a + b

    for _ in range(200 if wait else 0):
        if await asyncio.to_thread(is_open, port):
            break
        await asyncio.sleep(0.01)
    return ctx, fiber


@contextlib.asynccontextmanager
async def connect(port, key=KEY, **options):
    """Connect like an AI program, without the proxy that this computer may have."""
    async with (
        httpx2.AsyncClient(headers={"Authorization": f"Bearer {key}"}, timeout=20, trust_env=False) as http,
        Client(streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=http), **options) as client,
    ):
        yield client


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_connection(mode):
    """Several AI programs use the same running application, which outlives them."""
    port = find_port()
    ctx, fiber = await setup(port)
    for _ in range(2):
        async with connect(port, mode=mode) as one, connect(port, mode=mode) as two:
            for client in (one, two):
                assert (await client.call_tool("demo_add", {"a": 2, "b": 3})).content[0].text == "5"
    await fiber.dispose()
    assert not await asyncio.to_thread(is_open, port)
    await ctx.fiber.dispose()


async def test_all_programs_hear_of_changes(caplog):
    """A change reaches every program, and the application stops quickly and quietly although they are connected."""
    port = find_port()
    ctx, fiber = await setup(port)
    told = [asyncio.Event(), asyncio.Event()]

    def listen(event):
        """Return a function that notices the announcement."""

        async def handle(message):
            """Set the event."""
            if type(message).__name__ == "ToolListChangedNotification":
                event.set()

        return handle

    stopped = False
    with caplog.at_level(logging.WARNING), contextlib.suppress(Exception):
        async with (
            connect(port, mode="legacy", message_handler=listen(told[0])) as one,
            connect(port, mode="legacy", message_handler=listen(told[1])) as two,
        ):
            await one.list_tools()
            await two.list_tools()
            await asyncio.sleep(0.5)

            @ctx.std.tools.tool(read_only=True)
            def demo_new():
                """Be new."""

            async with asyncio.timeout(5):
                await asyncio.gather(*(event.wait() for event in told))
            async with asyncio.timeout(1.5):
                await fiber.dispose()
            assert not await asyncio.to_thread(is_open, port)
            stopped = True
    assert stopped
    assert [record for record in caplog.records if record.name.startswith(("uvicorn", "pycordis", "asyncio"))] == []


async def test_requests_without_permission_are_refused(caplog):
    """Only a program with the key gets an answer, and no web page does."""
    port = find_port()
    ctx, _ = await setup(port)
    url, right = f"http://127.0.0.1:{port}/mcp", {"Authorization": f"Bearer {KEY}", "Accept": "application/json, text/event-stream"}
    async with httpx2.AsyncClient(trust_env=False) as http:
        for headers in (
            {}, {"Authorization": ""}, {"Authorization": "Bearer"}, {"Authorization": f"Bearer {KEY[:-1]}"},
            {"Authorization": f"Bearer {KEY}x"}, {"Authorization": f"Basic {KEY}"}, {"Authorization": KEY},
            {"Authorization": "Bearer \u00fc".encode("latin-1")}, {"X-Key": KEY},
        ):  # fmt: skip
            answer = await http.post(url, json=HELLO, headers=headers)
            assert answer.status_code == 401 and "serverInfo" not in answer.text
        assert (await http.post(f"{url}?key={KEY}", json=HELLO)).status_code == 401
        assert (await http.options(url)).status_code == 401
        assert (await http.get(f"http://127.0.0.1:{port}/")).status_code == 401
        # two different keys
        twice = [("Authorization", "Bearer x"), ("Authorization", f"Bearer {KEY}")]
        assert (await http.post(url, json=HELLO, headers=twice)).status_code == 401
        # a web page cannot use the connection even with the key
        for origin in ("https://example.com", f"http://127.0.0.1:{port}", "null"):
            assert (await http.post(url, json=HELLO, headers={**right, "Origin": origin})).status_code == 403
        assert (await http.post(url, json=HELLO, headers={**right, "Host": "example.com"})).status_code == 421
        assert (await http.get(f"http://127.0.0.1:{port}/other", headers=right)).status_code == 404
        assert (await http.post(url, content=b"x" * 5_000_000, headers={**right, "Content-Type": "application/json"})).status_code == 413
        answer = await http.post(url, json=HELLO, headers=right)
        assert answer.status_code == 200 and "serverInfo" in answer.text
    assert KEY not in caplog.text
    await ctx.fiber.dispose()


async def test_only_this_computer():
    """The port is not reachable through the other addresses of the computer."""
    port = find_port()
    ctx, _ = await setup(port)
    try:
        found = {item[4][0] for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)}
    except socket.gaierror:
        # some computers do not know their own name
        found = set()
    for address in found:
        if not address.startswith("127."):
            with socket.socket() as sock:
                sock.settimeout(1)
                assert await asyncio.to_thread(sock.connect_ex, (address, port)) != 0
    await ctx.fiber.dispose()


@pytest.mark.parametrize("key", [None, "", "tiny-key", "x" * 31, "ü" * 40, "with space " * 5])
async def test_no_connection_without_a_good_key(key, caplog):
    """The port stays closed, the message says how to create a key, and everything else works."""
    port = find_port()
    ctx, _ = await setup(port, key, wait=False)
    await asyncio.sleep(0.05)
    assert not await asyncio.to_thread(is_open, port)
    assert "secrets.token_urlsafe(32)" in caplog.text and (not key or key not in caplog.text)
    assert [tool.name for tool in ctx["std:mcp"].list()] == ["demo_add"]
    await ctx.fiber.dispose()


async def test_port_in_use(caplog):
    """The message names the port, and the service still works."""
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        port = other.getsockname()[1]
        ctx, _ = await setup(port, wait=False)
        await asyncio.sleep(0.05)
        assert str(port) in caplog.text and "Traceback" not in caplog.text
        assert ctx.get("std:mcp") is not None
        await ctx.fiber.dispose()


async def test_not_beside_the_standard_input(monkeypatch, caplog):
    """An application that an AI program has started leaves the port to the one that runs by itself."""
    monkeypatch.setattr(stdio, "is_reserved", True)
    port = find_port()
    ctx, _ = await setup(port, None, wait=False)
    assert not await asyncio.to_thread(is_open, port) and "token_urlsafe" not in caplog.text
    await ctx.fiber.dispose()


async def test_options():
    """Mistakes are refused, and no message contains the key."""
    for http in (
        5, [], {}, {"port": "8765"}, {"port": 0}, {"port": 65536}, {"port": True}, {"port": 8765, "key": 5},
        {"port": 8765, "key": KEY, "host": "0.0.0.0"},
    ):  # fmt: skip
        with pytest.raises(ValidationError) as caught:
            await Context().use(Mcp, {"http": http})
        assert KEY not in str(caught.value)


async def test_changed_key():
    """After a change of the options, the earlier key does not work any more."""
    port, other = find_port(), secrets.token_urlsafe(32)
    ctx, fiber = await setup(port)
    fiber.update({"http": {"port": port, "key": other}})
    await fiber
    async with httpx2.AsyncClient(trust_env=False) as http:
        for _ in range(100):
            if await asyncio.to_thread(is_open, port):
                break
            await asyncio.sleep(0.02)
        for key, status in ((KEY, 401), (other, 404)):
            headers = {"Authorization": f"Bearer {key}"}
            assert (await http.get(f"http://127.0.0.1:{port}/other", headers=headers)).status_code == status
    await ctx.fiber.dispose()


@pytest.mark.parametrize("daemon", [False, True])
async def test_documented_application(tmp_path, daemon):
    """The config file in the documentation works with `pycordis run`, which ends properly."""
    text = (ROOT / "docs" / "packages" / "mcp.md").read_text(encoding="utf-8")
    (block,) = [item for item in re.findall(r"```yaml\n(.*?)```", text, re.DOTALL) if "http:" in item]
    port = find_port()
    assert "port: 8765" in block and "!!py env.get('PYCORDIS_MCP_KEY')" in block
    (tmp_path / "cordis.yml").write_text(block.replace("8765", str(port)), encoding="utf-8")
    env = {
        **os.environ, "PYTHONPATH": os.pathsep.join(map(str, sorted(ROOT.glob("packages/*/src")))),
        "PYCORDIS_LANG": "en", "PYCORDIS_MCP_KEY": KEY, "PYTHONIOENCODING": "utf-8",
    }  # fmt: skip
    command = [sys.executable, "-m", "pycordis_cli_cordis", "run", *(["--daemon"] if daemon else [])]
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
    process = subprocess.Popen(
        command, cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", **flags
    )
    timer = threading.Timer(30, process.kill)
    timer.start()
    try:
        while process.poll() is None and not await asyncio.to_thread(is_open, port):
            await asyncio.sleep(0.1)
        assert process.poll() is None, process.stdout.read()
        async with connect(port) as client:
            assert "app_components" in [tool.name for tool in (await client.list_tools()).tools]
            text = (await client.call_tool("app_components", {})).content[0].text
            assert '"http"' in text and KEY not in text
            assert "skill://pycordis-plugins/SKILL.md" in [item.uri for item in (await client.list_resources()).resources]
        process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
        output = await asyncio.to_thread(process.stdout.read)
        assert process.wait() == 0, output
        assert f"http://127.0.0.1:{port}/mcp" in output and KEY not in output and "Traceback" not in output
        assert not await asyncio.to_thread(is_open, port)
    finally:
        timer.cancel()
        process.stdout.close()
