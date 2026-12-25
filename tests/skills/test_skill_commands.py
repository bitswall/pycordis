"""Tests of the commands `pycordis skill`."""

import importlib.util
import pathlib

import pytest
from pycordis import Context
from pycordis_cli import Cli, CliSyntaxError, Input
from pycordis_market import Market
from pycordis_skills import commands

# The marketplace and package manager without pip, which belong to the tests of the market.
_spec = importlib.util.spec_from_file_location("skills_fakes", pathlib.Path(__file__).parents[1] / "market" / "fakes.py")
fakes = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fakes)

SKILL = '---\nname: {name}\ndescription: "Use when {text}."\n---\n# Text\n'


@pytest.fixture
def ask(monkeypatch):
    """Answer questions with prepared texts, and record the questions."""
    answers, questions = [], []

    def read(question):
        """Return the next answer, or fail like an input without a terminal."""
        questions.append(question)
        if not answers:
            raise EOFError
        return answers.pop(0)

    monkeypatch.setattr(commands, "_input", read)
    return answers, questions


@pytest.fixture
def run(tmp_path, monkeypatch):
    """Create a project with a plugin that has two skills, and return a function that executes a command line."""
    monkeypatch.chdir(tmp_path)
    for name in ("index", "site"):
        (tmp_path / name).mkdir()
    for version in ("1.0", "2.0"):
        files = {
            "skills/hello-one/SKILL.md": SKILL.format(name="hello-one", text=f"version {version}\\x1b[31m"),
            "skills/hello-one/scripts/go.py": "print()\n",
            "skills/hello-two/SKILL.md": SKILL.format(name="hello-two", text="greeting"),
            "skills/broken/SKILL.md": "nothing",
        }
        if version == "1.0":
            files["skills/hello-one/SKILL.md"] = SKILL.format(name="hello-one", text="greeting")
        fakes.add_plugin(tmp_path / "index", "pycordis-hello", version, files)
    root = Context()

    async def execute(*argv):
        """Execute a command line, after preparing the application the first time."""
        if execute.manager is None:
            await root.use(fakes.FakeManager, tmp_path)
            await root.use(Cli, {"name": "pycordis"})
            await root.use(Market, fakes.options(builtin=[]))
            await root.use(commands.SkillCommands, {"directories": [".agents/skills", ".claude/skills"]})
            execute.manager = root["std:package_manager"]
            await execute.manager.install({"pycordis-hello": "==1.0"})
        return await root["std:cli"].execute(Input.Argv(["skill", *argv]))

    execute.manager = None
    return execute


async def test_list(run, capsys):
    """The list shows the origin of each skill, and problems without stopping."""
    output = await run("list")
    for text in ("pycordis-plugins", "hello-one", "hello-two", "pycordis-hello 1.0", "not installed", "Use when greeting."):
        assert text in output
    assert "broken" in capsys.readouterr().err
    assert "install" in await run()


async def test_install_and_remove(run, ask, tmp_path, capsys):
    """The user sees what will be copied, and decides."""
    answers, questions = ask
    answers.append("n")
    await run("install", "hello-one")
    shown = capsys.readouterr().out
    for text in ("hello-one", "pycordis-hello 1.0", "Use when greeting.", "scripts/go.py"):
        assert text in shown
    folder = tmp_path / ".agents" / "skills" / "hello-one"
    assert len(questions) == 1 and not folder.exists()
    answers.append("y")
    await run("install", "hello-one")
    assert (folder / "scripts" / "go.py").exists()
    assert ".agents/skills" in await run("list")
    # nothing to do, so there is nothing to ask
    capsys.readouterr()
    await run("install", "hello-one")
    assert "up to date" in capsys.readouterr().out and len(questions) == 2
    answers.append("n")
    await run("remove", "hello-one")
    assert folder.exists()
    await run("remove", "hello-one", "--yes")
    assert not folder.exists()
    with pytest.raises(CliSyntaxError, match="hello-one"):
        await run("remove", "hello-one")
    with pytest.raises(CliSyntaxError, match="nothing"):
        await run("install", "nothing")


async def test_all_and_other_directory(run, tmp_path):
    """Without a name, all skills are copied, and `--to` selects the directory."""
    await run("install", "--yes", "--to", ".claude/skills")
    names = {path.name for path in (tmp_path / ".claude" / "skills").iterdir()}
    assert names == {"pycordis-plugins", "hello-one", "hello-two"} and not (tmp_path / ".agents").exists()
    assert ".claude/skills" in await run("list")
    await run("remove", "hello-two", "--yes", "--to", ".claude/skills")
    assert not (tmp_path / ".claude" / "skills" / "hello-two").exists()


async def test_changed_copy_needs_an_answer(run, ask, tmp_path, capsys):
    """`--yes` does not cover a copy that the user has changed, and the other skills are still installed."""
    answers, _ = ask
    await run("install", "hello-one", "--yes")
    path = tmp_path / ".agents" / "skills" / "hello-one" / "SKILL.md"
    path.write_text("mine")
    assert "changed" in await run("list")
    with pytest.raises(CliSyntaxError, match="hello-one"):
        await run("install", "--yes")
    assert path.read_text() == "mine" and (tmp_path / ".agents" / "skills" / "hello-two").exists()
    with pytest.raises(CliSyntaxError, match="hello-one"):
        await run("remove", "hello-one", "--yes")
    answers.append("n")
    await run("install", "hello-one")
    assert path.read_text() == "mine"
    answers.append("y")
    await run("install", "hello-one")
    assert path.read_text(encoding="utf-8") != "mine"
    path.write_text("mine")
    answers.append("y")
    await run("remove", "hello-one")
    assert not path.exists()


async def test_update_and_missing_plugin(run, tmp_path, capsys):
    """A newer plugin makes the copy outdated, and a copy can be removed after its plugin."""
    await run("install", "hello-one", "--yes")
    await run.manager.install({"pycordis-hello": "==2.0"})
    assert "outdated" in await run("list")
    capsys.readouterr()
    await run("install", "hello-one", "--yes")
    # texts of others cannot control the terminal
    assert "version 2.0" in (shown := capsys.readouterr().out) and "\x1b" not in shown
    await run.manager.install({"pycordis-hello": None})
    output = await run("list")
    assert "hello-one" in output and "hello-two" not in output
    await run("remove", "hello-one", "--yes")
    assert "hello-one" not in await run("list")


async def test_foreign_copy(run, tmp_path):
    """A skill from elsewhere with the same name stays."""
    path = tmp_path / ".agents" / "skills" / "hello-one" / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text("from elsewhere")
    for command in ("install", "remove"):
        with pytest.raises(CliSyntaxError, match="hello-one"):
            await run(command, "hello-one", "--yes")
    assert path.read_text() == "from elsewhere"


async def test_no_terminal(run, ask, tmp_path):
    """Without a terminal, the message names the option."""
    with pytest.raises(CliSyntaxError, match="--yes"):
        await run("install", "hello-one")
    assert not (tmp_path / ".agents").exists()
