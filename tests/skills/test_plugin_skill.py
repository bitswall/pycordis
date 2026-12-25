"""Tests that the skill `pycordis-plugins` teaches code that works."""

import os
import pathlib
import re
import subprocess
import sys
import tomllib

import pytest
import yaml
from pycordis import Context
from pycordis_include import Include
from pycordis_logger import LoggerService
from pycordis_skills import Skills
from pycordis_tools import Tools

ROOT = pathlib.Path(__file__).resolve().parents[2]
SKILL = ROOT / "packages" / "skills" / "src" / "pycordis_skills" / "skills" / "pycordis-plugins" / "SKILL.md"


@pytest.fixture
def project(tmp_path):
    """Write the example of the skill as files, and return its directory."""
    text = SKILL.read_text(encoding="utf-8")
    files = re.findall(r"^`([\w./-]+)`:\n\n```\w+\n(.*?)^```$", text, re.MULTILINE | re.DOTALL)
    assert {"pyproject.toml", "src/pycordis_weather/__init__.py", "src/pycordis_weather/entry.yml", "tests/test_weather.py"} <= {
        name for name, _ in files
    }
    for name, content in files:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return tmp_path


def test_example_tests_pass(project):
    """The tests in the example pass."""
    paths = [project / "src", *sorted(ROOT.glob("packages/*/src"))]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, paths))}
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-W", "error", "tests"]
    result = subprocess.run(command, cwd=project, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and "passed" in result.stdout, result.stdout + result.stderr


async def test_example_runs(project, monkeypatch):
    """The entry starts the component in an application, its tool answers, and its skill is offered."""
    monkeypatch.syspath_prepend(str(project / "src"))
    root = Context()
    await root.use(LoggerService)
    await root.use(Tools)
    await root.use(Skills)
    include = await root.use(Include, {"path": str(project / "src" / "pycordis_weather" / "entry.yml")})
    await include.settle()
    tools = [tool for tool in root["std:tools"].list()]
    assert [tool.name for tool in tools] == ["weather_now"] and tools[0].read_only
    assert "Bern" in str((await root["std:tools"].call("weather_now", {"city": "Bern"})).result)
    assert "weather-reports" in [skill.name for skill in root["std:skills"].list()]
    await root.fiber.dispose()


def test_example_follows_the_rules(project):
    """The files are complete: the data is packaged, and every line of YAML has a comment."""
    data = tomllib.loads((project / "pyproject.toml").read_text(encoding="utf-8"))
    packaged = data["tool"]["setuptools"]["package-data"]["pycordis_weather"]
    assert {"entry.yml", "locales/*.yml", "skills/**/*"} <= set(packaged)
    for path in project.rglob("*.yml"):
        lines = path.read_text(encoding="utf-8").splitlines()
        assert yaml.safe_load("\n".join(lines))
        for number, line in enumerate(lines):
            assert line.strip().startswith("#") or lines[number - 1].strip().startswith("#"), f"{path.name}:{number + 1}"


def test_links():
    """Every document that the skill names exists."""
    links = re.findall(r"https://github\.com/bitswall/pycordis/blob/main/([\w./-]+)", SKILL.read_text(encoding="utf-8"))
    assert links and all((ROOT / link).exists() for link in links)
