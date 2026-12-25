"""The whole way of a plugin: the real command, the built-in marketplace, pip, and a running application."""

import http.server
import json
import os
import pathlib
import subprocess
import sys
import threading

import pytest
from fakes import add_plugin, packages

# Seconds for the coroutine test, which runs pip several times.
TEST_TIMEOUT = 100

ENTRY = "# says hello\n- id: hello\n  # the component\n  name: pycordis_hello\n"
# A plugin that greets, and ends the application.
CODE = (
    "import asyncio, sys\n\n"
    "def default(ctx):\n"
    "    print('hello from the plugin', flush=True)\n"
    "    asyncio.get_running_loop().call_later(0.2, sys.exit)\n"
)
# A plugin that offers a tool to AI programs.
TOOL = (
    "def default(ctx):\n"
    "    @ctx.std.tools.tool(read_only=True)\n"
    "    def hello_say(name: str) -> str:\n"
    "        'Greet someone.'\n"
    "        return 'hello ' + name\n\n"
    "default.inject = ['std:tools']\n"
)


@pytest.fixture
def shop(tmp_path):
    """Prepare a marketplace, a package index and an environment, and return the directories and the variables."""
    root = pathlib.Path(__file__).resolve().parents[2]
    index, project = tmp_path / "index", tmp_path / "project"
    index.mkdir()
    project.mkdir()
    python, site = packages.create_environment(tmp_path / "env")
    packages.add_wheel(index, "pycordis", "0.1.0")

    class Handler(http.server.BaseHTTPRequestHandler):
        """Imitates PyPI."""

        def do_GET(self):  # noqa: N802 - the name is fixed by the library
            """Send the description of any package."""
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps({"releases": {"1.0": [{}]}}).encode())

        def log_message(self, *args):
            """Keep the output of the tests clean."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    (tmp_path / "plugins.yml").write_text("- package: pycordis-hello\n  author: Ann\n  description: {en: Says hello}\n")
    source = root / "packages" / "cli-cordis" / "src" / "pycordis_cli_cordis" / "cli.yml"
    config = source.read_text(encoding="utf-8")
    # the delivered file, with the packages of this test instead of PyPI
    official = {"url": str(tmp_path / "plugins.yml"), "index": f"http://127.0.0.1:{server.server_port}"}
    config = config.replace("    timeout: 600\n", f"    timeout: 600\n    python: {json.dumps(str(python))}\n")
    config = config.replace("name: pycordis_market_official\n", f"name: pycordis_market_official\n        config: {json.dumps(official)}\n")
    (tmp_path / "cli.yml").write_text(config, encoding="utf-8")
    env = {
        **os.environ, "PYCORDIS_CLI_CONFIG": str(tmp_path / "cli.yml"), "PIP_NO_INDEX": "1", "PIP_FIND_LINKS": str(index),
        "PYTHONPATH": os.pathsep.join([*map(str, sorted(root.glob("packages/*/src"))), str(site)]), "PYTHONIOENCODING": "utf-8",
    }  # fmt: skip

    yield index, project, site, env
    server.shutdown()
    server.server_close()


def test_install_run_and_remove(shop):
    """A plugin is installed, runs with the application, and is removed again."""
    index, project, site, env = shop
    add_plugin(index, "pycordis-hello", files={"entry.yml": ENTRY, "__init__.py": CODE})

    def execute(*args, answer=""):
        """Run the command in the project, and return its output."""
        result = subprocess.run(
            [sys.executable, "-m", "pycordis_cli_cordis", *args],
            cwd=project, env=env, input=answer, capture_output=True, text=True, encoding="utf-8", timeout=120,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout + result.stderr

    assert "Says hello" in execute("plugin", "search", "hello")
    output = execute("plugin", "install", "hello", answer="y\n")
    assert "pycordis-hello 1.0 by Ann" in output and "Added to cordis.yml: hello" in output
    assert (project / "cordis.yml").read_text(encoding="utf-8") == ENTRY
    assert "hello from the plugin" in execute("run")
    assert "pycordis-hello  1.0" in execute("plugin", "list")
    assert "Removed from cordis.yml: hello" in execute("plugin", "remove", "hello", "--yes")
    assert not (site / "pycordis_hello" / "__init__.py").exists()
    assert "pycordis-hello" not in (project / "requirements.txt").read_text()


async def test_over_mcp(shop, tmp_path):
    """An AI program installs a plugin with real pip, uses its tool in the running application, and removes it."""
    pytest.importorskip("mcp.server.lowlevel", reason="the MCP library is not installed")
    from mcp import StdioServerParameters
    from mcp.client.client import Client

    index, project, site, env = shop
    add_plugin(index, "pycordis-hello", files={"entry.yml": ENTRY, "__init__.py": TOOL})
    config = project / "cordis.yml"
    config.write_text("- id: mcp\n  name: pycordis_mcp\n  config:\n    allow: [plugin_install, plugin_remove]\n", encoding="utf-8")
    # the AI program starts the command in some other directory
    server = StdioServerParameters(
        command=sys.executable, args=["-m", "pycordis_cli_cordis", "mcp", str(config)], env={**env, "PYCORDIS_LANG": "en"}, cwd=tmp_path
    )
    messages = []

    async def listen(progress, total, message):
        """Record the progress."""
        messages.append(message)

    async with Client(server) as client:

        async def call(tool, /, **values):
            """Call a tool, and ask for the result until it is there."""
            text = (await client.call_tool(tool, values, progress_callback=listen)).content[0].text
            while "call_result" in text:
                id = text.rpartition('id "')[2].partition('"')[0]
                text = (await client.call_tool("call_result", {"id": id}, progress_callback=listen)).content[0].text
            return json.loads(text) if text.startswith("{") else text

        result = await call("plugin_install", name="hello")
        assert result["components"][0]["state"] == "active", result
        assert {"name": "pycordis-hello", "before": None, "after": "1.0"} in result["packages"]
        steps = "\n".join(messages)
        assert "Downloading and installing" in steps and "started" in steps and "%" not in steps
        assert "hello_say" in [tool.name for tool in (await client.list_tools(cache_mode="bypass")).tools]
        assert await call("hello_say", name="Ann") == "hello Ann"
        assert (await call("plugin_remove", name="hello"))["packages"][0]["after"] is None
        assert "hello_say" not in [tool.name for tool in (await client.list_tools(cache_mode="bypass")).tools]
    assert not (site / "pycordis_hello" / "__init__.py").exists()
    assert not (tmp_path / "requirements.txt").exists() and (project / "requirements.txt").exists()
