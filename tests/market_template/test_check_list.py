"""Tests of the check in the template of the repository `pycordis-market`."""

import importlib.util
import pathlib

import pytest
from pycordis_market_official.listing import parse_list

# The template, and its check, which is a script and not a package.
TEMPLATE = pathlib.Path(__file__).parents[2] / "templates" / "pycordis-market"
_spec = importlib.util.spec_from_file_location("check_list", TEMPLATE / "scripts" / "check_list.py")
check_list = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check_list)

GOOD = """\
# name of the package on PyPI
- package: pycordis-example
  # who answers for the plugin
  author: Example Author
  # short description in each language
  description:
    # English text
    en: Says hello
    # Chinese text
    zh: 打招呼
  # versions that must not be installed
  blocked: ["0.1.3", "<0.1", "*"]
"""
PROJECT = {"info": {"requires_dist": ["pycordis>=0.1"]}, "releases": {"1.0": [{"yanked": False}]}}


def test_accepts_a_correct_entry():
    """The example of the documents is correct, and pycordis reads the same."""
    assert check_list.check_text(GOOD) == []
    assert [item.package for item in parse_list(GOOD)] == ["pycordis-example"]
    assert check_list.check_text("# nothing yet\n") == []


@pytest.mark.parametrize(("old", "new", "message"), [
    ("pycordis-example", "Pycordis_Example", "must be written pycordis-example"),
    ("pycordis-example", "../x", "name of a package"),
    ("pycordis-example", "1.0", "package must be a text"),
    ("  # who answers for the plugin\n  author: Example Author\n", "", "author is missing"),
    ("    # Chinese text\n    zh: 打招呼\n", "", "zh is missing"),
    ("Says hello", "x" * 201, "200"),
    ("Says hello", '"a\\nb"', "one line"),
    ("Says hello", '"a\\u202eb"', "invisible"),
    ('"0.1.3"', "1.10", "in quotes"),
    ('"0.1.3"', '"new"', "invalid version"),
    ('"0.1.3"', '""', "invalid version"),
    ("  author:", "  # x\n  url: x\n  # y\n  author:", 'unknown key "url"'),
    ("    # English text\n", "", "line 7: needs a comment"),
    ("  # who answers for the plugin\n", "  # x\n  author: a\n  # y\n", "twice"),
    ("Example Author", "&a x", "anchors"),
    ("description:", "description: [", "malformed"),
])  # fmt: skip
def test_reports_mistakes(old, new, message):
    """Each mistake is explained with its place."""
    assert old in GOOD
    assert message in "\n".join(check_list.check_text(GOOD.replace(old, new)))


def test_order():
    """Entries are sorted, so that each appears once and requests seldom conflict."""
    other = GOOD.replace("pycordis-example", "pycordis-another")
    assert check_list.check_text(other + GOOD) == []
    assert "alphabetical" in check_list.check_text(GOOD + other)[0]
    assert "listed twice" in check_list.check_text(GOOD + GOOD)[0]
    assert "list of entries" in check_list.check_text("# x\na: 1\n")[0]


@pytest.mark.parametrize(("project", "message"), [
    (PROJECT, None),
    (None, "not on PyPI"),
    ({**PROJECT, "info": {"requires_dist": None}}, "does not require pycordis"),
    ({**PROJECT, "info": {"requires_dist": ["pycordisx"]}}, "does not require pycordis"),
    ({**PROJECT, "releases": {"1.0": [{"yanked": True}], "2.0rc1": [{}], "3.0": []}}, "no final version"),
])  # fmt: skip
def test_package(project, message):
    """A new package must exist and be a plugin."""
    problems = check_list.check_project("a", project)
    assert problems == [] if message is None else message in problems[0]


def test_command(tmp_path, monkeypatch, capsys):
    """Only new packages are looked up, so that blocking a version needs no other server."""
    asked = []
    monkeypatch.setattr(check_list, "fetch_project", lambda name: asked.append(name) or PROJECT)
    new, old = tmp_path / "new.yml", tmp_path / "old.yml"
    new.write_text(GOOD, encoding="utf-8")
    old.write_text("# nothing yet\n", encoding="utf-8")
    assert check_list.main([str(new), "--previous", str(old)]) == 0 and asked == ["pycordis-example"]
    assert "New: pycordis-example" in capsys.readouterr().out
    assert check_list.main([str(new), "--previous", str(new)]) == 0 and len(asked) == 1
    assert check_list.main([str(new)]) == 0 and len(asked) == 1
    old.write_text(GOOD, encoding="utf-8")
    new.write_text("# nothing yet\n", encoding="utf-8")
    assert check_list.main([str(new), "--previous", str(old)]) == 0
    assert "Removed: pycordis-example" in capsys.readouterr().out
    new.write_text("- 1\n", encoding="utf-8")
    assert check_list.main([str(new)]) == 1


def test_template_is_complete():
    """The delivered list is correct, and the examples of both guides can be copied."""
    assert check_list.check_text((TEMPLATE / "plugins.yml").read_text(encoding="utf-8")) == []
    for name in ("README.md", "README.zh.md"):
        example = (TEMPLATE / name).read_text(encoding="utf-8").split("```yaml\n")[1].split("```")[0]
        assert check_list.check_text(example) == [] and len(parse_list(example)) == 1
