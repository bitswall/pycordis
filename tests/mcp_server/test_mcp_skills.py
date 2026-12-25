"""Tests of the skills that are offered over MCP, with the client of the official library."""

import asyncio
import logging

import pytest

pytest.importorskip("mcp.server.lowlevel", reason="the MCP library is not installed")

from mcp.client.client import Client  # noqa: E402
from mcp.extensions.skills.client import SkillsClientExtension  # noqa: E402
from pycordis import Context  # noqa: E402
from pycordis_mcp import Mcp, create_server  # noqa: E402
from pycordis_skills import Skills  # noqa: E402
from pycordis_tools import Tools  # noqa: E402

# Both generations of the protocol.
MODES = ["legacy", "auto"]


def write_skill(folder, name, header=""):
    """Write a skill with a script."""
    (folder / name / "scripts").mkdir(parents=True)
    text = f"---\nname: {name}\ndescription: Use when testing 技能.\n{header}---\n# {name}\n"
    (folder / name / "SKILL.md").write_text(text, encoding="utf-8")
    (folder / name / "scripts" / "run.py").write_text("print()\n", encoding="utf-8", newline="\n")


async def setup():
    """Create an application without skills."""
    ctx = Context()
    await ctx.use(Tools)
    await ctx.use(Mcp)
    return ctx


@pytest.mark.parametrize("mode", MODES)
async def test_list_and_read(tmp_path, mode, caplog):
    """An AI program finds the skills and reads their files. One that the library refuses does not affect the others."""
    ctx = await setup()
    await ctx.use(Skills)
    write_skill(tmp_path, "demo-skill")
    write_skill(tmp_path, "strict-skill", "metadata:\n  number: 5\n")
    ctx["std:skills"].add(tmp_path, "demo")
    with caplog.at_level(logging.WARNING):
        async with Client(create_server(ctx), mode=mode, extensions=[SkillsClientExtension()]) as client:
            skills = client.extension(SkillsClientExtension)
            found = {skill.name: skill for skill in (await skills.list_skills()).skills}
            assert set(found) == {"demo-skill", "pycordis-plugins"}
            assert found["demo-skill"].description == "Use when testing 技能."
            resources = {resource.uri for resource in found["demo-skill"].resources}
            assert resources == {"skill://demo-skill/SKILL.md", "skill://demo-skill/scripts/run.py"}
            # also for AI programs that only know resources
            assert "skill://demo-skill/SKILL.md" in {item.uri for item in (await client.list_resources()).resources}
            (content,) = (await client.read_resource("skill://demo-skill/scripts/run.py")).contents
            assert content.text == "print()\n"
            assert (await client.list_tools()).tools == []
    assert caplog.text.count("skipped the skill") == 1


@pytest.mark.parametrize("mode", MODES)
async def test_skills_come_and_go(tmp_path, mode):
    """The connection works without the service, and follows its changes."""
    ctx = await setup()
    write_skill(tmp_path, "demo-skill")

    async with Client(create_server(ctx), mode=mode, extensions=[SkillsClientExtension()]) as client:

        async def names():
            """Return the names of the offered skills."""
            result = await client.extension(SkillsClientExtension).list_skills()
            return [skill.name for skill in result.skills]

        assert await names() == []
        fiber = ctx.use(Skills)
        await fiber
        assert await names() == ["pycordis-plugins"]
        ctx["std:skills"].add(tmp_path, "demo")
        assert await names() == ["demo-skill", "pycordis-plugins"]
        await fiber.dispose()
        assert await names() == []


async def test_changes_are_announced(tmp_path):
    """An AI program is told that the resources have changed."""
    ctx = await setup()
    await ctx.use(Skills)
    write_skill(tmp_path, "demo-skill")
    told = asyncio.Event()

    async def listen(message):
        """Wait for the announcement."""
        if "ResourceListChanged" in type(getattr(message, "root", message)).__name__:
            told.set()

    async with Client(create_server(ctx), mode="legacy", message_handler=listen) as client:
        await client.list_tools()
        await asyncio.sleep(0.3)
        told.clear()
        ctx["std:skills"].add(tmp_path, "demo")
        await asyncio.wait_for(told.wait(), 5)
