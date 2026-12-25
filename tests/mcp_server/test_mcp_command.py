"""Tests of the command `pycordis mcp` as a separate process."""

import json
import os
import pathlib
import signal
import subprocess
import sys
import threading

import pytest

pytest.importorskip("mcp.server.lowlevel", reason="the MCP library is not installed")

from mcp import StdioServerParameters  # noqa: E402
from mcp.client.client import Client  # noqa: E402

# Root of the repository.
ROOT = pathlib.Path(__file__).resolve().parents[2]
# Seconds for one test, which starts a process.
TEST_TIMEOUT = 40
# Components of the application.
COMPONENTS = '''
import os, subprocess, sys

inject = ["std:tools"]
print("noise while loading", flush=True)

def apply(ctx, config):
    """Offer tools, and write to the output, which must not disturb the connection."""
    print("noise", flush=True)
    os.write(1, b"raw noise\\n")

    @ctx.std.tools.tool(read_only=True, thread=True)
    def demo_noise(text: str) -> str:
        """Print a text, also from another program."""
        print(text, flush=True)
        subprocess.run([sys.executable, "-c", "print('noise of a program'); input()"], stderr=subprocess.DEVNULL, timeout=20)
        return text + "!"

    @ctx.std.tools.tool
    def demo_write():
        """Write something."""
        return "written"

    return lambda: print("unloaded", flush=True)
'''
# First message of an older AI program.
HELLO = {
    "jsonrpc": "2.0", "id": 1, "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
}  # fmt: skip


@pytest.fixture
def app(tmp_path):
    """Return a function that writes an application with an optional second entry."""
    (tmp_path / "noisy.py").write_text(COMPONENTS, encoding="utf-8")

    def write(entry=""):
        """Write the config file, and one that replaces the marketplace in the internet with nothing."""
        (tmp_path / "market.yml").write_text("- id: market-official\n  name: ./elsewhere.py\n", encoding="utf-8")
        (tmp_path / "cordis.yml").write_text(f"- id: noisy\n  name: noisy\n{entry}", encoding="utf-8")
        return tmp_path

    return write


def environment(folder):
    """Return the environment of the process, which finds the packages without installing them."""
    sources = [str(path) for path in sorted(ROOT.glob("packages/*/src"))]
    return {**os.environ, "PYTHONPATH": os.pathsep.join([str(folder), *sources]), "PYCORDIS_LANG": "en"}


def start(folder, *arguments, **options):
    """Start the command with pipes."""
    command = [sys.executable, "-m", "pycordis_cli_cordis", "mcp", *arguments]
    pipes = {"stdin": subprocess.PIPE, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE}
    return subprocess.Popen(command, cwd=folder, env=environment(folder), text=True, encoding="utf-8", **pipes, **options)


@pytest.mark.parametrize("mode", ["legacy", "auto"])
async def test_connection(app, mode):
    """An AI program starts the application, whose own output does not disturb it."""
    folder = app("- id: mcp\n  name: pycordis_mcp\n  config:\n    allow: [demo_write]\n")
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "pycordis_cli_cordis", "mcp", str(folder / "cordis.yml")], env=environment(folder)
    )
    async with Client(server, mode=mode) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
        assert names == ["app_components", "app_log", "demo_noise", "demo_write", "plugin_info", "plugin_list", "plugin_search"]
        text = (await client.call_tool("app_components", {})).content[0].text
        assert '"noisy"' in text and '"options": ["allow"]' in text
        assert "skill://pycordis-plugins/SKILL.md" in [item.uri for item in (await client.list_resources()).resources]
        # the project is the directory of the config file, wherever the AI program was started
        assert "elsewhere" in (await client.call_tool("plugin_search", {"words": "x"})).content[0].text
        assert (await client.call_tool("demo_noise", {"text": "你好"})).content[0].text == "你好!"
        assert (await client.call_tool("demo_write", {})).content[0].text == "written"


def test_end_of_the_connection(app):
    """The application unloads when the AI program leaves, and only messages reach the output."""
    process = start(app())
    process.stdin.write(json.dumps(HELLO) + "\n")
    process.stdin.flush()
    first = json.loads(process.stdout.readline())
    assert first["id"] == 1 and first["result"]["serverInfo"]["name"] == "pycordis"
    output, errors = process.communicate(timeout=30)
    assert process.returncode == 0, errors
    assert output == "" and "raw noise" in errors and errors.count("unloaded") == 1 and "Traceback" not in errors


def test_signal(app):
    """A signal ends the application, although the connection is still open."""
    flags = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
    process = start(app(), **flags)
    timer = threading.Timer(30, process.kill)
    timer.start()
    try:
        process.stdin.write(json.dumps(HELLO) + "\n")
        process.stdin.flush()
        assert process.stdout.readline()
        process.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGTERM)
        # read without closing the input
        assert process.wait() == 0
        assert "unloaded" in process.stderr.read()
    finally:
        timer.cancel()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()


def test_mistakes(app, tmp_path):
    """A missing file or a wrong entry ends the command at once, although the connection is open."""
    folder = app("- id: mcp\n  name: pycordis_mcp\n  config:\n    dney: [demo_noise]\n")
    cases = [(start(folder), "the entry pycordis_mcp in the config file does not work"), (start(folder, "missing.yml"), "missing.yml")]
    for process, message in cases:
        timer = threading.Timer(30, process.kill)
        timer.start()
        errors, output = process.stderr.read(), process.stdout.read()
        code = process.wait()
        timer.cancel()
        for stream in (process.stdin, process.stdout, process.stderr):
            stream.close()
        assert code == 1 and output == "" and message in errors, errors
        # neither ends with a traceback, although the log explains the wrong entry with one
        assert message in errors.rpartition("Error: ")[2], errors
