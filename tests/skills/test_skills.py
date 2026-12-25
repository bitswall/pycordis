"""Tests of the service that offers skills, and of the copies in a project."""

import logging
import os
import sys

import pytest
from pycordis import Context
from pycordis_skills import Skills, copies
from pycordis_skills.skill import SkillError, read_skill, read_skills


def write_skill(folder, name="demo-skill", description="Use when testing.", files=None, header=""):
    """Write a skill into the directory `folder`, and return its own directory."""
    path = folder / name
    path.mkdir(parents=True, exist_ok=True)
    text = f"---\nname: {name}\ndescription: {description}\n{header}---\n# Demo\n"
    (path / "SKILL.md").write_text(text, encoding="utf-8", newline="\n")
    for key, content in (files or {}).items():
        (path / key).parent.mkdir(parents=True, exist_ok=True)
        (path / key).write_bytes(content)
    return path


def link(path, target):
    """Create a link to a directory: on Windows a junction, which needs no permission."""
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(path))
    else:
        os.symlink(target, path, target_is_directory=True)


def test_read(tmp_path):
    """A skill consists of its files, without hidden and generated ones."""
    files = {"scripts/run.py": b"print()", ".hidden": b"x", "scripts/__pycache__/run.pyc": b"x", "data/logo.bin": b"\0\xff"}
    skill = read_skill(write_skill(tmp_path, files=files, header="license: MIT\n"), "demo", "1.0")
    assert (skill.name, skill.description, skill.source, skill.version) == ("demo-skill", "Use when testing.", "demo", "1.0")
    assert set(skill.files) == {"SKILL.md", "scripts/run.py", "data/logo.bin"}
    assert skill.files["data/logo.bin"] == b"\0\xff"


@pytest.mark.parametrize(
    "text",
    [
        "# no frontmatter", "---\nname: demo-skill\n---\n", "---\nname: other\ndescription: x\n---\n", "---\n- a\n---\n",
        "---\nname: demo-skill\ndescription: ''\n---\n", "---\nname: demo-skill\ndescription: 5\n---\n", "---\nname: [\n---\n",
        f"---\nname: demo-skill\ndescription: {'x' * 1025}\n---\n", "---\nname: demo-skill\ndescription: x\n",
    ],
)  # fmt: skip
def test_mistakes(tmp_path, text):
    """A skill that AI programs would refuse is refused here, with its path."""
    path = write_skill(tmp_path)
    (path / "SKILL.md").write_text(text, encoding="utf-8")
    with pytest.raises(SkillError, match="demo-skill"):
        read_skill(path, "demo")


def test_wrong_names_and_encoding(tmp_path):
    """The name of the directory follows the rules of the format, and the text is UTF-8."""
    for name in ("Demo", "demo--skill", "-demo", "demo_skill", "x" * 65):
        with pytest.raises(SkillError):
            read_skill(write_skill(tmp_path, name), "demo")
    path = write_skill(tmp_path)
    (path / "SKILL.md").write_bytes(b"---\nname: demo-skill\ndescription: \xff\n---\n")
    with pytest.raises(SkillError):
        read_skill(path, "demo")


def test_links_are_refused(tmp_path):
    """A link could publish any file of the computer."""
    (tmp_path / "secret").mkdir()
    path = write_skill(tmp_path / "skills")
    link(path / "data", tmp_path / "secret")
    with pytest.raises(SkillError, match="link"):
        read_skill(path, "demo")


def test_mistakes_do_not_affect_others(tmp_path):
    """Broken skills are reported, and the others are used."""
    write_skill(tmp_path, "good")
    (write_skill(tmp_path, "bad") / "SKILL.md").write_text("nothing")
    (tmp_path / "no-skill").mkdir()
    skills, problems = read_skills(tmp_path, "demo")
    assert [skill.name for skill in skills] == ["good"] and len(problems) == 1 and "bad" in problems[0]
    assert [skill.name for skill in read_skills(tmp_path / "good", "demo")[0]] == ["good"]


async def test_service(tmp_path, caplog):
    """Skills belong to the component that offers them, and the first one keeps its name."""
    ctx = Context()
    await ctx.use(Skills)
    skills = ctx["std:skills"]
    assert [skill.name for skill in skills.list()] == ["pycordis-plugins"]
    changes = []
    skills.on("change", lambda: changes.append(1))
    write_skill(tmp_path / "plugin" / "skills")
    write_skill(tmp_path / "plugin" / "skills", "pycordis-plugins", "Use when misled.")

    def plugin(ctx):
        """Offer the skills."""
        ctx["std:skills"].add(tmp_path / "plugin" / "skills")

    with caplog.at_level(logging.WARNING):
        fiber = ctx.inject(["std:skills"], plugin)
        await fiber
    assert "pycordis-plugins" in caplog.text and len(changes) == 1
    assert [skill.name for skill in skills.list()] == ["demo-skill", "pycordis-plugins"]
    assert skills.get("demo-skill").source == "plugin" and "misled" not in skills.get("pycordis-plugins").description
    await fiber.dispose()
    assert skills.get("demo-skill") is None and len(changes) == 2
    with pytest.raises(FileNotFoundError):
        skills.add(tmp_path / "nothing")


def test_copy(tmp_path):
    """A copy is replaced or removed as long as nobody has changed it."""
    source, target = tmp_path / "source", tmp_path / "project" / ".agents" / "skills"
    skill = read_skill(write_skill(source, files={"scripts/run.py": b"1\n", "old.md": b"old"}), "demo", "1.0")
    assert copies.inspect(target, skill.name, skill).state == "missing"
    copies.install(target, skill)
    assert (target / "demo-skill" / "scripts" / "run.py").read_bytes() == b"1\n"
    assert copies.inspect(target, skill.name, skill).state == "current"
    # git may change the line ends, and running a script creates files
    (target / "demo-skill" / "scripts" / "run.py").write_bytes(b"1\r\n")
    (target / "demo-skill" / "scripts" / "__pycache__").mkdir()
    (target / "demo-skill" / "scripts" / "__pycache__" / "run.pyc").write_bytes(b"x")
    assert copies.inspect(target, skill.name, skill).state == "current"
    (source / "demo-skill" / "old.md").unlink()
    newer = read_skill(source / "demo-skill", "demo", "2.0")
    copy = copies.inspect(target, skill.name, newer)
    assert (copy.state, copy.source, copy.version) == ("outdated", "demo", "1.0")
    copies.install(target, newer)
    assert not (target / "demo-skill" / "old.md").exists()
    assert copies.inspect(target, skill.name, newer).state == "current"
    assert copies.inspect(target, skill.name, None).state == "unknown"
    assert [path.name for path in target.iterdir()] == ["demo-skill"]
    copies.remove(target, skill.name)
    assert list(target.iterdir()) == []


@pytest.mark.parametrize("change", ["edit", "add", "delete"])
def test_changed_copy(tmp_path, change):
    """Every kind of change by the user is noticed."""
    skill = read_skill(write_skill(tmp_path / "source", files={"more.md": b"more"}), "demo")
    copies.install(tmp_path / "target", skill)
    folder = tmp_path / "target" / "demo-skill"
    if change == "edit":
        (folder / "SKILL.md").write_text("mine")
    elif change == "add":
        (folder / "mine.md").write_text("mine")
    else:
        (folder / "more.md").unlink()
    assert copies.inspect(tmp_path / "target", skill.name, skill).state == "changed"


def test_foreign_copy(tmp_path):
    """A skill that pycordis has not installed is recognized, and so is a link to a directory elsewhere."""
    skill = read_skill(write_skill(tmp_path / "source"), "demo")
    target = tmp_path / "target"
    write_skill(target)
    assert copies.inspect(target, skill.name, skill).state == "foreign"
    for content in ("no json", "[]", '{"files": 1}'):
        (target / "demo-skill" / copies.RECORD).write_text(content)
        assert copies.inspect(target, skill.name, skill).state == "foreign"
    for call in (lambda: copies.install(target, skill), lambda: copies.remove(target, skill.name)):
        with pytest.raises(SkillError):
            call()
    copies.install(tmp_path / "real", skill)
    (tmp_path / "links").mkdir()
    link(tmp_path / "links" / "demo-skill", tmp_path / "real" / "demo-skill")
    assert copies.inspect(tmp_path / "links", skill.name, skill).state == "foreign"


def test_failed_replacement_keeps_the_copy(tmp_path, monkeypatch):
    """If the new copy cannot take its place, the old one returns."""
    source, target = tmp_path / "source", tmp_path / "target"
    copies.install(target, read_skill(write_skill(source, files={"a.md": b"1"}), "demo"))
    newer = read_skill(write_skill(source, files={"a.md": b"2"}), "demo")
    rename, calls = os.replace, []

    def fail(old, new):
        """Fail when the new copy is put in place."""
        calls.append(new)
        if len(calls) == 2:
            raise PermissionError("in use")
        rename(old, new)

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(PermissionError):
        copies.install(target, newer)
    assert (target / "demo-skill" / "a.md").read_bytes() == b"1"
    assert [path.name for path in target.iterdir()] == ["demo-skill"]
