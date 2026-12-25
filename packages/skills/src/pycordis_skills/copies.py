"""Copies of skills in a project, where AI programs find them."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .skill import Skill, SkillError, is_link, read_files

# File in each copy that tells where it comes from, and what it contained.
RECORD = ".pycordis.json"


@dataclass(frozen=True)
class Copy:
    """What is known about a copy."""

    # `missing`; `current`; `outdated`, if the plugin has other files; `changed`, by the user;
    # `unknown`, if no plugin has the skill any more; or `foreign`, if pycordis has not made the copy.
    state: str
    # Plugin that the copy comes from.
    source: str = ""
    # Version of that plugin.
    version: str = ""


def _digest(files: Mapping[str, bytes]) -> dict[str, str]:
    """Return a checksum for each file, which does not depend on the line ends, since git may change them.

    Args:
        files: contents by path.
    """
    return {path: hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest() for path, content in files.items()}


def inspect(directory: Path, name: str, skill: Skill | None) -> Copy:
    """Compare a copy with the skill of the plugin, and with its own state after the installation.

    Args:
        directory: directory with the copies.
        name: name of the skill.
        skill: the skill as the plugin has it now, or `None` if it does not exist any more.
    """
    # Directory of the copy.
    folder = Path(directory) / name
    if not os.path.lexists(folder):
        return Copy("missing")
    if is_link(folder) or not folder.is_dir():
        return Copy("foreign")
    try:
        # What was installed.
        record = json.loads((folder / RECORD).read_text(encoding="utf-8"))
        source, version, installed = str(record["source"]), str(record["version"]), dict(record["files"])
    except (OSError, ValueError, TypeError, KeyError):
        return Copy("foreign")
    try:
        # What is there now.
        present = _digest(read_files(folder))
    except (SkillError, OSError):
        return Copy("changed", source, version)
    if present != installed:
        return Copy("changed", source, version)
    if skill is None:
        return Copy("unknown", source, version)
    return Copy("current" if present == _digest(skill.files) else "outdated", source, version)


def find(directory: Path) -> list[str]:
    """Return the names of the copies that pycordis has made.

    Args:
        directory: directory with the copies.
    """
    directory = Path(directory)
    if not directory.is_dir():
        return []
    return sorted(item.name for item in directory.iterdir() if inspect(directory, item.name, None).state != "foreign")


def _refuse_foreign(directory: Path, name: str) -> None:
    """Raise an error if pycordis has not made a copy.

    Args:
        directory: directory with the copies.
        name: name of the skill.
    """
    if inspect(directory, name, None).state == "foreign":
        raise SkillError(f"{Path(directory) / name} was not installed by pycordis")


def install(directory: Path, skill: Skill) -> None:
    """Copy a skill into a directory. An earlier copy is replaced completely, or stays as it is after an error.

    Args:
        directory: directory for the copies, which is created if it is missing.
        skill: the skill.

    Raises:
        SkillError: if there is a skill with this name that pycordis has not installed.
    """
    directory = Path(directory)
    _refuse_foreign(directory, skill.name)
    # The final place, and hidden names next to it for the new and the earlier copy.
    folder = directory / skill.name
    new, old = (directory / f".{skill.name}-{uuid.uuid4().hex}" for _ in range(2))
    try:
        for path, content in skill.files.items():
            # Place of this file.
            target = new / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        # Origin of the copy.
        record = {"source": skill.source, "version": skill.version, "files": _digest(skill.files)}
        (new / RECORD).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
        # Whether there is an earlier copy.
        exists = folder.exists()
        if exists:
            os.replace(folder, old)
        try:
            os.replace(new, folder)
        except BaseException:
            if exists:
                os.rename(old, folder)
            raise
        if exists:
            shutil.rmtree(old)
    finally:
        shutil.rmtree(new, ignore_errors=True)


def remove(directory: Path, name: str) -> None:
    """Remove a copy.

    Args:
        directory: directory with the copies.
        name: name of the skill.

    Raises:
        SkillError: if pycordis has not installed it.
    """
    _refuse_foreign(directory, name)
    shutil.rmtree(Path(directory) / name)
