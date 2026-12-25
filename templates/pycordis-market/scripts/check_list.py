"""Checks `plugins.yml`: `python scripts/check_list.py plugins.yml [--previous old.yml]`."""

from __future__ import annotations

import argparse
import json
import sys
import unicodedata  # recognizes invisible characters
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import yaml
from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

# Keys of an entry, and whether they are required.
KEYS = {"package": True, "author": True, "description": True, "blocked": False}
# Languages in which every plugin is described.
LANGUAGES = ("en", "zh")
# Longest author or description.
MAX_LENGTH = 200
# Address of the description of a package.
PYPI = "https://pypi.org/pypi/{}/json"


class _Loader(yaml.SafeLoader):
    """Loader that rejects a key that is given twice."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        """Convert a map.

        Args:
            node: the map.
            deep: whether nested values are converted at once.
        """
        # Keys so far.
        seen: set[str] = set()
        for key, _ in node.value:
            if key.value in seen:
                raise yaml.MarkedYAMLError(problem=f'key "{key.value}" is given twice', problem_mark=key.start_mark)
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def _parse(text: str) -> tuple[list[Any], list[int]]:
    """Return the entries of a list and their lines, or raise `ValueError`.

    Args:
        text: text of the list.
    """
    try:
        for event in yaml.parse(text, _Loader):
            if getattr(event, "anchor", None):
                raise ValueError(f"line {event.start_mark.line + 1}: anchors and aliases are not allowed")
        # The list with the places of its entries, and its values.
        node, entries = yaml.compose(text, _Loader), yaml.load(text, _Loader)
    except yaml.YAMLError as error:
        # Place of the mistake.
        mark = getattr(error, "problem_mark", None)
        place = f"line {mark.line + 1}: " if mark else ""
        raise ValueError(f"{place}the list is malformed: {getattr(error, 'problem', None) or error}") from None
    if entries is None:
        return [], []
    if not isinstance(entries, list):
        raise ValueError("line 1: expected a list of entries")
    return entries, [item.start_mark.line + 1 for item in node.value]


def _check_string(name: str, value: Any) -> list[str]:
    """Return the mistakes in a text that users will see.

    Args:
        name: name of the key.
        value: value of the key.
    """
    if not isinstance(value, str) or not value.strip():
        return [f"{name} must be a text; write numbers in quotes"]
    if "\n" in value:
        return [f"{name} must be on one line"]
    if any(unicodedata.category(char) in ("Cc", "Cf", "Zl", "Zp") for char in value):
        return [f"{name} contains invisible characters"]
    return [f"{name} is longer than {MAX_LENGTH} characters"] if len(value) > MAX_LENGTH else []


def _is_range(text: str) -> bool:
    """Return whether a text describes versions: one of them, a range, or `*`.

    Args:
        text: value from the list.
    """
    if text == "*":
        return True
    try:
        Version(text)
        return True
    except InvalidVersion:
        pass
    try:
        return bool(list(SpecifierSet(text)))
    except InvalidSpecifier:
        return False


def _check_entry(entry: Any) -> list[str]:
    """Return the mistakes in one entry.

    Args:
        entry: value from the list.
    """
    if not isinstance(entry, dict):
        return ["expected a map with the key package"]
    # Mistakes in the keys.
    problems = [f'unknown key "{key}"' for key in entry if key not in KEYS]
    problems += [f"{key} is missing" for key, required in KEYS.items() if required and key not in entry]
    if "package" in entry:
        # Name of the package.
        package = entry["package"]
        mistakes = _check_string("package", package)
        if not mistakes:
            try:
                # The usual way to write the name.
                name = canonicalize_name(package, validate=True)
                mistakes = [] if name == package else [f"package must be written {name}"]
            except ValueError:
                mistakes = [f"{package!r} is not the name of a package"]
        problems += mistakes
    if "author" in entry:
        problems += _check_string("author", entry["author"])
    if "description" in entry:
        # Texts by language.
        description = entry["description"]
        if isinstance(description, dict):
            problems += [f"description: {key} is missing" for key in LANGUAGES if key not in description]
            for key, value in description.items():
                problems += _check_string(f"description: {key}", value)
        else:
            problems.append("description must be a map of languages")
    if "blocked" in entry:
        # Versions that must not be installed.
        blocked = entry["blocked"]
        if not isinstance(blocked, list):
            problems.append("blocked must be a list")
        elif not all(isinstance(item, str) for item in blocked):
            problems.append("blocked: write versions in quotes, since 1.10 would be read as 1.1")
        else:
            problems += [f"blocked: invalid version {item!r}" for item in blocked if not _is_range(item)]
    return problems


def _check_comments(text: str) -> list[str]:
    """Return the lines without a comment, on the line itself or above it.

    Args:
        text: text of the list.
    """
    # Lines that lack a comment, and whether the previous line is one.
    problems: list[str] = []
    explained = False
    for number, line in enumerate(text.splitlines(), 1):
        # Whether this line is only a comment.
        comment = line.lstrip().startswith("#")
        if line.strip() and not comment and not explained and " #" not in line:
            problems.append(f"line {number}: needs a comment above it")
        explained = comment
    return problems


def check_text(text: str) -> list[str]:
    """Return the mistakes in a list, each with its line.

    Args:
        text: text of the list.
    """
    try:
        # Entries and their lines.
        entries, lines = _parse(text)
    except ValueError as error:
        return [str(error)]
    # Mistakes so far, and the name before the current entry.
    problems: list[str] = []
    previous = ""
    for entry, line in zip(entries, lines, strict=True):
        # Mistakes in this entry.
        mistakes = _check_entry(entry)
        if not mistakes:
            if entry["package"] == previous:
                mistakes = [f"{previous} is listed twice"]
            elif entry["package"] < previous:
                mistakes = [f"{entry['package']} must be above {previous}, in alphabetical order"]
            previous = entry["package"]
        problems += [f"line {line}: {item}" for item in mistakes]
    return problems + _check_comments(text)


def fetch_project(name: str) -> dict[str, Any] | None:
    """Return the description of a package on PyPI, or `None` if it does not exist.

    Args:
        name: name of the package.
    """
    try:
        with urllib.request.urlopen(PYPI.format(name), timeout=30) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise


def check_project(name: str, project: dict[str, Any] | None) -> list[str]:
    """Return the reasons why a package cannot be used as a plugin.

    Args:
        name: name of the package.
        project: its description on PyPI, or `None` if it does not exist.
    """
    if project is None:
        return [f"{name} is not on PyPI"]
    # Required packages.
    required = set()
    for line in project["info"].get("requires_dist") or ():
        try:
            required.add(canonicalize_name(Requirement(line).name))
        except InvalidRequirement:
            continue
    # Reasons so far.
    problems = []
    if not any(f"{item}-".startswith("pycordis-") for item in required):
        problems.append(f"{name} does not require pycordis, so it is not a plugin")
    if not any(_is_final(version, files) for version, files in project["releases"].items()):
        problems.append(f"{name} has no final version on PyPI")
    return problems


def _is_final(version: str, files: list[dict[str, Any]]) -> bool:
    """Return whether a release is neither preliminary, nor withdrawn, nor empty.

    Args:
        version: version of the release.
        files: files of the release.
    """
    try:
        return not Version(version).is_prerelease and any(not file.get("yanked") for file in files)
    except InvalidVersion:
        return False


def main(argv: list[str] | None = None) -> int:
    """Check a list, print the mistakes, and return the exit code.

    Args:
        argv: arguments, by default those of the process.
    """
    # Declaration of the arguments, and their values.
    parser = argparse.ArgumentParser(description="Check the list of plugins.")
    parser.add_argument("path", type=Path, help="the list")
    parser.add_argument("--previous", type=Path, help="the approved list; packages that are not in it are looked up on PyPI")
    options = parser.parse_args(argv)
    # Text of the list, and its mistakes.
    text = options.path.read_text(encoding="utf-8")
    problems = check_text(text)
    if not problems and options.previous:
        # Names in both lists.
        new = {entry["package"] for entry in _parse(text)[0]}
        old = {entry["package"] for entry in _parse(options.previous.read_text(encoding="utf-8"))[0]}
        for name in sorted(new - old):
            print(f"New: {name}, see https://pypi.org/project/{name}/")
            problems += check_project(name, fetch_project(name))
        for name in sorted(old - new):
            print(f"Removed: {name}")
    for problem in problems:
        print(f"{options.path.name}: {problem}")
    print(f"{len(problems)} problem(s) found." if problems else "The list is correct.")
    return 1 if problems else 0


if __name__ == "__main__":
    # The list contains Chinese texts, whatever the language of the terminal is.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main())
