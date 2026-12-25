"""Tests of the commands `pycordis plugin`."""

import pytest
from fakes import FakeManager, FakeMarketplace, add_plugin, listing, options
from pycordis import Context
from pycordis_cli import Cli, CliSyntaxError, Input
from pycordis_i18n import I18n
from pycordis_market import Market, commands


@pytest.fixture
def ask(monkeypatch):
    """Answer questions with prepared texts, and record the questions."""
    answers, questions = [], []

    def read(question):
        """Return the next answer."""
        questions.append(question)
        return answers.pop(0)

    monkeypatch.setattr(commands, "_input", read)
    return answers, questions


async def setup(folder, *listings, second=()):
    """Return a function that executes a command line."""
    (folder / "index").mkdir()
    (folder / "site").mkdir()
    for name in ("pycordis-hello", "pycordis-bye"):
        for version in ("1.0", "2.0"):
            add_plugin(folder / "index", name, version)
    root = Context()
    await root.use(FakeManager, folder)
    await root.use(Cli, {"name": "pycordis"})
    await root.use(Market, options(builtin=[]))
    await root.use(commands.MarketCommands)
    root["std:market"].register("test", FakeMarketplace(*listings))
    if second:
        root["std:market"].register("second", FakeMarketplace(*second))
    return lambda *argv: root["std:cli"].execute(Input.Argv(list(argv))), root["std:package_manager"]


async def test_search_and_info(tmp_path):
    """Results show what a plugin is and where it comes from."""
    details = {"author": "Ann", "description": {"en": "Says hello"}, "homepage": "https://example.com", "blocked": ("0.9",)}
    run, _ = await setup(tmp_path, listing("pycordis-hello", **details))
    assert "install" in await run("plugin")
    output = await run("plugin", "search", "hello")
    assert "pycordis-hello" in output and "Says hello" in output and "test" in output
    assert "no plugins" in (await run("plugin", "search", "nothing")).lower()
    output = await run("plugin", "info", "hello")
    for text in ("pycordis-hello", "1.0", "Ann", "Says hello", "https://example.com", "0.9", "test"):
        assert text in output
    with pytest.raises(CliSyntaxError, match='"nothing"'):
        await run("plugin", "info", "nothing")


async def test_install_asks_first(tmp_path, ask, capsys):
    """Nothing happens without a clear yes."""
    answers, questions = ask
    run, manager = await setup(tmp_path, listing("pycordis-hello", author="Ann"))
    for answer in ("", "n", "maybe"):
        answers.append(answer)
        assert "Nothing was changed" in await run("plugin", "install", "hello")
    assert manager.calls == [] and "[y/N]" in questions[0]
    shown = capsys.readouterr().out
    for text in ("pycordis-hello 1.0", "Ann", "test", "anything your user account can"):
        assert text in shown
    answers.append("Y")
    assert "cordis.yml" in await run("plugin", "install", "hello")
    assert manager.calls == [({"pycordis-hello": "==1.0"}, None)]


async def test_install_options(tmp_path, ask):
    """Scripts can answer in advance, choose a version, and leave the config file alone."""
    run, manager = await setup(tmp_path, listing("pycordis-hello", "2.0"))
    await run("plugin", "install", "hello", "1.0", "--yes", "--no-config", "--no-source")
    assert manager.calls == [({"pycordis-hello": "==1.0"}, False)] and ask[1] == []
    assert not (tmp_path / "cordis.yml").exists()


async def test_same_plugin_in_two_marketplaces(tmp_path, ask):
    """The user chooses, on the command line or when asked."""
    answers, questions = ask
    run, manager = await setup(tmp_path, listing("pycordis-hello"), second=[listing("pycordis-hello", "2.0")])
    answers += ["2", "y"]
    await run("plugin", "install", "hello")
    assert manager.calls[-1][0] == {"pycordis-hello": "==2.0"} and len(questions) == 2
    await run("plugin", "install", "hello", "--market", "test", "--yes")
    assert manager.calls[-1][0] == {"pycordis-hello": "==1.0"}
    with pytest.raises(CliSyntaxError, match="--market"):
        await run("plugin", "install", "hello", "--yes")


async def test_no_terminal(tmp_path, monkeypatch):
    """Without a terminal, `--yes` is required."""
    run, manager = await setup(tmp_path, listing("pycordis-hello"))
    monkeypatch.setattr("sys.stdin", None)
    with pytest.raises(CliSyntaxError, match="--yes"):
        await run("plugin", "install", "hello")
    assert manager.calls == []


async def test_list_update_and_remove(tmp_path, ask):
    """The state of the installed plugins is shown, updated and cleaned up."""
    answers, _ = ask
    run, manager = await setup(tmp_path, listing("pycordis-hello", "2.0", blocked=("1.0",)), listing("pycordis-bye"))
    assert "No plugins" in await run("plugin", "list")
    await manager.install({"pycordis-hello": "==1.0", "pycordis-bye": "==1.0"})
    output = await run("plugin", "list")
    assert "pycordis-hello" in output and "2.0" in output and "BLOCKED" in output
    answers.append("y")
    output = await run("plugin", "update")
    assert manager.calls[-1][0] == {"pycordis-hello": "==2.0"} and "2.0" in output
    assert "up to date" in await run("plugin", "update", "hello")
    with pytest.raises(CliSyntaxError, match="not installed"):
        await run("plugin", "update", "other")
    answers.append("n")
    await run("plugin", "remove", "hello")
    await run("plugin", "remove", "hello", "--yes")
    assert manager.names == {"pycordis-bye"}


async def test_chinese(tmp_path, ask, capsys):
    """Questions, results and descriptions follow the language, and columns stay aligned."""
    answers, questions = ask
    offered = listing("pycordis-hello", author="安", description={"en": "Says hello", "zh": "打招呼"}, homepage="x")
    run, manager = await setup(tmp_path, offered, listing("pycordis-bye", author="Bob", description={"en": "Leaves"}))
    root = manager.ctx[Context.root]
    await root.use(I18n)
    root["std:i18n"].use("zh-CN")
    assert (await run("plugin", "search")).splitlines() == [
        "pycordis-hello  test  安   打招呼", "pycordis-bye    test  Bob  Leaves",
    ]  # fmt: skip
    output = await run("plugin", "info", "hello")
    assert "作者：      安" in output and "名称：      pycordis-hello" in output
    answers.append("是")
    assert "cordis.yml" in await run("plugin", "install", "hello")
    assert "安装" in questions[0] and "用户账户" in capsys.readouterr().out
    with pytest.raises(CliSyntaxError, match="未安装"):
        await run("plugin", "remove", "other")
