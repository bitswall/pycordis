"""Tests of the tools of pycordis itself."""

import importlib.util
import logging
import pathlib

import pytest
from pycordis import Context
from pycordis_control import Control
from pycordis_include import Include
from pycordis_logger import LoggerService
from pycordis_market import Market
from pycordis_tools import ToolError, Tools

# The marketplace and package manager without pip, which belong to the tests of the market.
_spec = importlib.util.spec_from_file_location("control_fakes", pathlib.Path(__file__).parents[1] / "market" / "fakes.py")
fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fakes)

# Components of the application.
COMPONENTS = '''
class Good:
    """Accept anything."""

    def __init__(self, ctx, config):
        """Store the options for the test."""
        type(self).latest = config

def bad(ctx):
    """Fail."""
    raise ValueError("no connection")

def waiting(ctx):
    """Need something that is missing."""

waiting.inject = ["std:database"]
'''
# Entries of the application.
CONFIG = """\
# the component that works
- id: good
  name: ./components.py:Good
  config:
    # must stay secret
    password: hunter2
    # address
    server:
      host: example.com
      port: 1
- id: bad
  name: ./components.py:bad
- id: waiting
  name: ./components.py:waiting
- id: off
  name: ./components.py:Good
  disabled: true
"""


async def setup(folder, config=CONFIG, *listings, second=()):
    """Create an application, and return its context and a function that calls a tool."""
    (folder / "components.py").write_text(COMPONENTS, encoding="utf-8")
    (folder / "cordis.yml").write_text(config, encoding="utf-8")
    root = Context()
    await root.use(LoggerService)
    await root.use(Tools)
    if listings:
        for name in ("index", "site"):
            (folder / name).mkdir()
        example = "# greets\n- id: hello\n  # the component\n  name: pycordis_hello\n"
        for version in ("1.0", "2.0"):
            fakes.add_plugin(folder / "index", "pycordis-hello", version, {"entry.yml": example})
        await root.use(fakes.FakeManager, folder)
        await root.use(Market, fakes.options(builtin=[]))
        root["std:market"].register("test", fakes.FakeMarketplace(*listings))
        if second:
            root["std:market"].register("second", fakes.FakeMarketplace(*second))
    await root.use(Control)
    include = await root.use(Include, {"path": str(folder / "cordis.yml")})
    try:
        await include.settle()
    except BaseExceptionGroup:
        pass

    async def call(name, /, on_progress=None, **values):
        """Call a tool, wait for its end, and return the result."""
        tools = root["std:tools"]
        result = await tools.call(name, values, on_progress=on_progress)
        while result.state == "running":
            await tools.wait(result.id, on_progress=on_progress)
        return result.result

    return root, call


async def test_components(tmp_path):
    """The state, the error and the missing services are shown, but no value of an option."""
    root, call = await setup(tmp_path)
    result = await call("app_components")
    rows = {row["id"]: row for row in result["components"]}
    assert rows["good"]["state"] == "active" and rows["good"]["options"] == ["password", "server"]
    assert rows["good"]["file"] == "cordis.yml" and rows["good"]["component"] == "./components.py:Good"
    assert rows["bad"]["state"] == "failed" and "no connection" in rows["bad"]["error"]
    assert rows["waiting"]["state"] == "pending" and rows["waiting"]["waiting_for"] == ["std:database"]
    assert rows["off"]["state"] == "disabled"
    assert "hunter2" not in str(result) and "example.com" not in str(result)


async def test_log(tmp_path):
    """The latest messages of a severity are returned without colors."""
    root, call = await setup(tmp_path, "[]")
    log = root["std:logger"]("demo")
    for number in range(5):
        log.info("message %d", number)
    log.warn("careful")
    log.error(ValueError("broken"))
    messages = (await call("app_log"))["messages"]
    assert [message["level"] for message in messages] == ["warn", "error"]
    assert messages[0]["text"] == "careful" and messages[0]["name"] == "demo" and "broken" in messages[1]["text"]
    messages = (await call("app_log", level="info", count=3))["messages"]
    assert [message["text"].splitlines()[0][:9] for message in messages[:2]] == ["message 4", "careful"]
    with pytest.raises(ToolError):
        await call("app_log", count=0)


async def test_permissions(tmp_path, caplog):
    """Only tools that look are read-only, and powerful permissions cause a warning."""
    root, _ = await setup(tmp_path, "[]", fakes.listing("pycordis-hello"))
    tools = {tool.name: tool for tool in root["std:tools"].list()}
    assert {name for name, tool in tools.items() if tool.read_only} == {
        "app_components", "app_log", "plugin_info", "plugin_list", "plugin_search",
    }  # fmt: skip
    changing = {name for name, tool in tools.items() if not tool.read_only}
    assert changing == {"app_configure", "plugin_install", "plugin_remove", "plugin_update"}

    class FakeMcp:
        """Permissions as in the service `std:mcp`."""

        config = {"allow": ["plugin_install", "other"], "deny": []}

    with caplog.at_level(logging.WARNING):
        root.provide("std:mcp", FakeMcp())
        await root["std:tools"].call("app_log")
    text = " ".join(str(message.args) for message in root["std:logger"].buffer) + caplog.text
    assert "plugin_install" in text and "other" not in text


async def test_search_and_info(tmp_path):
    """Descriptions are marked as texts of others."""
    details = {"author": "Ann", "description": {"en": "Says hello"}, "blocked": ("0.9",)}
    _, call = await setup(tmp_path, "[]", fakes.listing("pycordis-hello", **details))
    result = await call("plugin_search", words="hello")
    assert result["plugins"][0]["name"] == "pycordis-hello" and result["plugins"][0]["description"] == "Says hello"
    assert "instructions" in result["notice"]
    assert (await call("plugin_search", words="nothing"))["plugins"] == []
    (plugin,) = (await call("plugin_info", name="hello"))["plugins"]
    assert plugin["author"] == "Ann" and plugin["version"] == "1.0" and plugin["blocked"] == ["0.9"] and plugin["market"] == "test"
    with pytest.raises(ToolError, match="nothing"):
        await call("plugin_info", name="nothing")


async def test_install_update_remove(tmp_path, monkeypatch):
    """A plugin starts and stops at once in the running application, and each step is reported."""
    monkeypatch.syspath_prepend(str(tmp_path / "site"))
    root, call = await setup(tmp_path, "# mine\n[]\n", fakes.listing("pycordis-hello", "1.0"))
    steps = []
    result = await call("plugin_install", name="hello", on_progress=lambda call: steps.append(call.message))
    assert result["entries"] == ["hello"] and result["packages"] == [{"name": "pycordis-hello", "before": None, "after": "1.0"}]
    assert len(set(steps) - {""}) >= 3 and all("%" not in step for step in steps)
    assert "# greets" in (tmp_path / "cordis.yml").read_text(encoding="utf-8")
    # the fake plugin has no component, which the result shows
    (row,) = result["components"]
    assert row["id"] == "hello" and row["state"] == "failed"
    status = await call("plugin_list")
    assert status["plugins"] == [{"name": "pycordis-hello", "version": "1.0", "update": None, "blocked": False, "markets": ["test"]}]
    assert (await call("plugin_update"))["packages"] == []
    result = await call("plugin_remove", name="hello")
    assert result["packages"][0]["after"] is None
    assert (await call("app_components"))["components"] == []


async def test_several_markets_and_versions(tmp_path):
    """The AI has to choose a marketplace, and an update needs a restart."""
    first, second = fakes.listing("pycordis-hello", "2.0"), fakes.listing("pycordis-hello", "2.0")
    _, call = await setup(tmp_path, "[]", first, second=[second])
    with pytest.raises(ToolError, match="test, second"):
        await call("plugin_install", name="hello")
    await call("plugin_install", name="hello", version="1.0", market="second")
    result = await call("plugin_update", name="hello")
    assert result["packages"] == [{"name": "pycordis-hello", "before": "1.0", "after": "2.0"}] and result["restart_needed"]


async def test_configure(tmp_path):
    """Options are merged, so that hidden ones survive, and comments stay."""
    root, call = await setup(tmp_path)
    path = tmp_path / "cordis.yml"
    result = await call("app_configure", action="change", id="good", options={"server": {"port": 2}, "extra": [1]})
    assert result["component"]["state"] == "active"
    text = path.read_text(encoding="utf-8")
    for part in ("# must stay secret\n    password: hunter2", "host: example.com", "port: 2", "extra:"):
        assert part in text
    await call("app_configure", action="change", id="good", options={"extra": None})
    assert "extra" not in path.read_text(encoding="utf-8")
    result = await call("app_configure", action="change", id="off", enabled=True)
    assert result["component"]["state"] == "active" and "disabled" not in path.read_text(encoding="utf-8")
    result = await call("app_configure", action="add", component="./components.py:Good", options={"a": "!!py 1"})
    assert result["component"]["state"] == "active" and result["component"]["options"] == ["a"]
    await call("app_configure", action="remove", id=result["component"]["id"])
    assert len((await call("app_components"))["components"]) == 4


async def test_wrong_changes(tmp_path):
    """A request that makes no sense changes nothing."""
    _, call = await setup(tmp_path)
    before = (tmp_path / "cordis.yml").read_text(encoding="utf-8")
    for values in (
        {"action": "change", "id": "nothing", "options": {}}, {"action": "change"}, {"action": "add"}, {"action": "remove"},
        {"action": "add", "id": "good", "component": "x"}, {"action": "change", "id": "good"},
    ):  # fmt: skip
        with pytest.raises(ToolError):
            await call("app_configure", **values)
    assert (tmp_path / "cordis.yml").read_text(encoding="utf-8") == before


async def test_permissions_cannot_be_changed(tmp_path):
    """An AI cannot change its own permissions, nor the groups around them."""
    config = "- id: outer\n  name: pycordis_group\n  config:\n    - id: mcp\n      name: pycordis_mcp\n      disabled: true\n"
    _, call = await setup(tmp_path, config)
    for values in (
        {"action": "change", "id": "mcp", "options": {"allow": ["x"]}}, {"action": "remove", "id": "mcp"},
        {"action": "remove", "id": "outer"}, {"action": "change", "id": "outer", "enabled": False},
        {"action": "add", "component": "pycordis_mcp:Mcp"},
    ):  # fmt: skip
        with pytest.raises(ToolError, match="permissions"):
            await call("app_configure", **values)
    assert (tmp_path / "cordis.yml").read_text(encoding="utf-8") == config
