"""Tests of `examples/assistant`, the application for trying out an AI program."""

import asyncio
import json
import os
import pathlib
import re
import shutil
import sys

import pytest

pytest.importorskip("mcp.server.lowlevel", reason="the MCP library is not installed")

from mcp import StdioServerParameters  # noqa: E402
from mcp.client.client import Client  # noqa: E402

# Root of the repository.
ROOT = pathlib.Path(__file__).resolve().parents[2]
# Seconds for one test, which starts a process.
TEST_TIMEOUT = 40
# The solution of the exercise in the guide: the missing service.
POST = '''
from pycordis import Service

class Mail(Service):
    """Writes the messages to the log."""

    inject = ["std:logger"]

    def __init__(self, ctx, config):
        """Provide `ctx.mail`."""
        super().__init__(ctx, "mail")
        self.ctx = ctx

    def send(self, text):
        """Send a message."""
        self.ctx.std.logger.warn("mail: %s", text)
'''


@pytest.fixture
def project(tmp_path):
    """Return a copy of the example."""
    return shutil.copytree(ROOT / "examples" / "assistant", tmp_path / "app", ignore=shutil.ignore_patterns("__pycache__", "tasks.json"))


def connect(project):
    """Start the application like an AI program does, from another directory."""
    sources = [str(path) for path in sorted(ROOT.glob("packages/*/src"))]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sources), "PYCORDIS_LANG": "en"}
    args = ["-m", "pycordis_cli_cordis", "mcp", "--watch", str(project / "cordis.yml")]
    return Client(StdioServerParameters(command=sys.executable, args=args, env=env, cwd=project.parent))


async def ask(client, tool, **values):
    """Call a tool, and return whether it failed and its text."""
    result = await client.call_tool(tool, values)
    return bool(result.is_error), "\n".join(item.text for item in result.content)


async def test_tasks(project):
    """Tasks can be read and added, are kept in a file, and deleting them needs a permission."""
    async with connect(project) as client:
        names = [tool.name for tool in (await client.list_tools()).tools]
        assert {"tasks_list", "tasks_add", "tasks_finish", "tasks_report", "app_components"} <= set(names)
        assert "tasks_clear" not in names
        failed, text = await ask(client, "tasks_add", title="buy milk")
        assert not failed and "buy milk" in text
        assert "buy milk" in (await ask(client, "tasks_list"))[1]
        assert not (await ask(client, "tasks_finish", number=1))[0]
        failed, text = await ask(client, "tasks_finish", number=99)
        assert failed and "99" in text
        assert (await ask(client, "tasks_add", title="  "))[0]
    assert json.loads((project / "tasks.json").read_text(encoding="utf-8")) == [{"title": "buy milk", "done": True}]
    # the next connection starts the application again
    async with connect(project) as client:
        assert "buy milk" in (await ask(client, "tasks_list"))[1]


async def test_missing_service_can_be_added(project):
    """The reminder waits for a service, and starts when the running application gets it."""

    async def wait_for(client, tool, pattern, **values):
        """Ask until the answer matches, and return it."""
        async with asyncio.timeout(15):
            while not re.search(pattern, text := (await ask(client, tool, **values))[1], re.DOTALL):
                await asyncio.sleep(0.2)
        return text

    async with connect(project) as client:
        await wait_for(client, "app_components", r'"reminder".*?"mail"')
        (project / "post.py").write_text(POST, encoding="utf-8")
        with (project / "cordis.yml").open("a", encoding="utf-8") as file:
            file.write("- id: post\n  name: ./post.py:Mail\n")
        await wait_for(client, "app_components", '"post"')
        await wait_for(client, "app_log", "reminders are on", level="info")
        await ask(client, "tasks_add", title="call Anna")
        await wait_for(client, "app_log", "mail: .*call Anna")
