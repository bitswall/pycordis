"""The list of approved plugins, and their versions on PyPI."""

from __future__ import annotations

import logging
import platform  # version of Python
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version
from pycordis_include import Document
from pycordis_market import Listing

# Receives the mistakes in the list.
logger = logging.getLogger("pycordis.market-official")


def parse_list(text: str) -> list[Listing]:
    """Read the list of approved plugins. An entry with a mistake is skipped, and logged.

    Unknown keys are ignored, so that a later version of the list can still be read.

    Args:
        text: YAML text of the list.
    """
    # Entries of the list.
    entries = Document(text).data
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise ValueError("the list of plugins is malformed")
    # Plugins by name.
    result: dict[str, Listing] = {}
    for number, entry in enumerate(entries, 1):
        try:
            # The plugin.
            item = _read_entry(entry)
            if item.package in result:
                raise ValueError(f"{item.package} is listed twice")
            result[item.package] = item
        except (TypeError, ValueError) as error:
            logger.warning("entry %d of the list of plugins is skipped: %s", number, error)
    return list(result.values())


def _read_entry(entry: Any) -> Listing:
    """Convert one entry of the list.

    Args:
        entry: a map with `package`, and optionally `author`, `description` and `blocked`.
    """
    if not isinstance(entry, dict) or not isinstance(entry.get("package"), str):
        raise ValueError("expected a map with the name of a package")
    # Optional keys.
    description, blocked = entry.get("description") or {}, entry.get("blocked") or []
    if not isinstance(description, dict):
        raise ValueError("description must be a map of languages")
    if not isinstance(blocked, list):
        raise ValueError("blocked must be a list of versions")
    return Listing(
        package=entry["package"], author=entry.get("author") or "", description=description, blocked=tuple(map(str, blocked))
    )


def add_versions(listing: Listing, project: Mapping[str, Any]) -> Listing:
    """Complete a plugin with the data of PyPI.

    Args:
        listing: entry of the list.
        project: answer of the JSON interface of PyPI.
    """
    # Suitable versions.
    versions = [
        text for text, files in (project.get("releases") or {}).items()
        if _is_suitable(text, files) and not listing.is_blocked(text)
    ]  # fmt: skip
    versions.sort(key=Version, reverse=True)
    # Metadata of the newest release.
    info = project.get("info") or {}
    # Addresses by title.
    links = {str(title).lower(): address for title, address in (info.get("project_urls") or {}).items()}
    # Requirements that always apply.
    requires = [line for line in info.get("requires_dist") or () if _is_required(line)]
    return replace(
        listing, version=versions[0] if versions else None, versions=tuple(versions), requires=tuple(requires),
        homepage=links.get("homepage") or info.get("home_page") or links.get("repository") or links.get("source") or "",
    )  # fmt: skip


def _is_suitable(text: str, files: Any) -> bool:
    """Return whether a release is final, available, and works with this version of Python.

    Args:
        text: version of the release.
        files: files of the release.
    """
    try:
        if Version(text).is_prerelease:
            return False
    except InvalidVersion:
        return False
    for file in files or ():
        if file.get("yanked"):
            continue
        try:
            if SpecifierSet(file.get("requires_python") or "").contains(platform.python_version(), prereleases=True):
                return True
        except InvalidSpecifier:
            continue
    return False


def _is_required(line: str) -> bool:
    """Return whether a requirement applies here, and does not belong to an optional feature.

    Args:
        line: requirement of a package.
    """
    try:
        # The requirement.
        requirement = Requirement(line)
    except InvalidRequirement:
        return False
    return requirement.marker is None or requirement.marker.evaluate({"extra": ""})
