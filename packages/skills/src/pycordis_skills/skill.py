"""Reads skills in the open format of https://agentskills.io/specification."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pycordis_package_manager import PackageState

# File with the instructions.
MAIN = "SKILL.md"
# Names that the format allows.
_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
# The part of the file that describes the skill.
_HEADER = re.compile(r"---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", re.DOTALL | re.MULTILINE)
# Limits of the format, and those of the protocol for the number of files and their size in bytes.
_MAX_NAME, _MAX_DESCRIPTION, _MAX_FILES, _MAX_SIZE = 64, 1024, 512, 16 * 1024 * 1024


class SkillError(ValueError):
    """A skill with a mistake, or a copy that must not be touched."""


@dataclass(frozen=True)
class Skill:
    """Instructions for a task, with all their files."""

    # Name, which is also that of the directory.
    name: str
    # What the skill does, and when an AI should use it.
    description: str
    # Content of each file by its path in the skill, with `/` between the parts.
    files: Mapping[str, bytes] = field(repr=False)
    # Plugin that offers the skill.
    source: str
    # Version of the plugin, if it is known.
    version: str = ""


def is_link(path: Path) -> bool:
    """Return whether a path leads to another place.

    Args:
        path: path of a file or directory.
    """
    return path.is_symlink() or path.is_junction()


def read_files(folder: Path) -> dict[str, bytes]:
    """Read all files of a directory by their relative path, except for hidden ones and compiled Python code.

    Args:
        folder: directory to read.

    Raises:
        SkillError: if there is a link, which could point to any file of the computer, or too much data.
    """
    # Contents by path.
    files: dict[str, bytes] = {}
    # Number of bytes that may still be read.
    rest = _MAX_SIZE

    def visit(path: Path) -> None:
        """Read one directory.

        Args:
            path: the directory.
        """
        nonlocal rest
        for item in sorted(path.iterdir()):
            if item.name.startswith(".") or item.name == "__pycache__":
                continue
            if is_link(item):
                raise SkillError(f"{item} is a link")
            if item.is_dir():
                visit(item)
                continue
            rest -= item.stat().st_size
            if rest < 0 or len(files) == _MAX_FILES:
                raise SkillError(f"{folder} has more than {_MAX_FILES} files or 16 MiB")
            files[item.relative_to(folder).as_posix()] = item.read_bytes()

    visit(folder)
    return files


def _read_header(content: bytes) -> dict[str, Any]:
    """Return the description at the start of `SKILL.md`.

    Args:
        content: content of the file.
    """
    # Text between the lines with three hyphens.
    match = _HEADER.match(content.decode("utf-8-sig"))
    if match is None:
        raise ValueError("the file must start with a description between two lines with ---")
    # Values by name.
    header = yaml.safe_load(match[1])
    if not isinstance(header, dict):
        raise ValueError("the description must be a map")
    return header


def read_skill(folder: Path, source: str, version: str = "") -> Skill:
    """Read a skill.

    Args:
        folder: directory with the file `SKILL.md`.
        source: name of the plugin.
        version: version of the plugin.

    Raises:
        SkillError: if the skill has a mistake, so that AI programs would refuse it.
    """
    folder = Path(folder).absolute()
    try:
        # Everything in the directory.
        files = read_files(folder)
        # Values at the start of the main file.
        header = _read_header(files[MAIN])
        # Name and description of the skill.
        name, description = header.get("name"), header.get("description")
        if name != folder.name:
            raise ValueError(f'name must be "{folder.name}", like the directory')
        if len(name) > _MAX_NAME or not _NAME.fullmatch(name):
            raise ValueError(f"name must have at most {_MAX_NAME} lower case letters and digits, with single hyphens in between")
        if not isinstance(description, str) or not 1 <= len(description.strip()) <= _MAX_DESCRIPTION:
            raise ValueError(f"description must be a text with 1 to {_MAX_DESCRIPTION} characters")
    except KeyError:
        raise SkillError(f"{folder}: {MAIN} is missing") from None
    except (OSError, ValueError, yaml.YAMLError) as error:
        raise SkillError(f"{folder}: {error}") from error
    return Skill(name, description.strip(), files, source, version)


def read_skills(folder: Path, source: str, version: str = "") -> tuple[list[Skill], list[str]]:
    """Read all skills of a plugin, and return them with the descriptions of the mistakes in others.

    Args:
        folder: directory that contains the directories of the skills, or a single skill.
        source: name of the plugin.
        version: version of the plugin.

    Raises:
        FileNotFoundError: if the directory does not exist.
    """
    folder = Path(folder).absolute()
    # Directories with a skill.
    folders = [folder] if (folder / MAIN).is_file() else sorted(item for item in folder.iterdir() if (item / MAIN).is_file())
    # Correct skills, and mistakes.
    skills, problems = [], []
    for item in folders:
        try:
            skills.append(read_skill(item, source, version))
        except SkillError as error:
            problems.append(str(error))
    return skills, problems


def find_folders(package: PackageState) -> Iterator[Path]:
    """Return the directories with the skills of an installed plugin, without running its code.

    Args:
        package: installed package.
    """
    if package.distribution is None:
        return
    # Modules that contain a skill.
    modules = {
        item.parts[0]
        for item in package.distribution.files or ()
        if len(item.parts) == 4 and item.parts[1] == "skills" and item.name == MAIN and ".." not in item.parts
    }
    for module in sorted(modules):
        yield Path(str(package.distribution.locate_file(f"{module}/skills")))
