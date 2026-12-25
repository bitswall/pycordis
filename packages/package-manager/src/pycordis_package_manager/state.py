"""Installed packages, ported from upstream `packages/package-manager/src/state.ts`."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from importlib.metadata import Distribution, distributions

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name


@dataclass(frozen=True, slots=True)
class PackageState:
    """An installed package."""

    # Normalized name.
    name: str
    # Installed version.
    version: str
    # Address from which it was installed, or an empty string if it comes from an index.
    resolution: str = ""
    # Whether it was installed from a directory, whose content may change under the same version.
    local: bool = False
    # The installed files and metadata.
    distribution: Distribution | None = field(default=None, compare=False, repr=False)


# Installed packages by normalized name.
InstallState = Mapping[str, PackageState]


@dataclass(frozen=True, slots=True)
class PackageChange:
    """A package that was added, removed or updated."""

    # Normalized name.
    name: str
    # State before the operation, or `None` if the package was added.
    before: PackageState | None
    # State after the operation, or `None` if the package was removed.
    after: PackageState | None


def read_state(paths: Iterable[str]) -> dict[str, PackageState]:
    """Read the packages installed in some directories.

    Args:
        paths: package directories, of which the first one takes precedence.
    """
    # Packages found so far.
    state: dict[str, PackageState] = {}
    for distribution in distributions(path=list(dict.fromkeys(paths))):
        # Metadata, of which any part may be missing if an installation was interrupted.
        metadata = distribution.metadata
        name, version = (metadata.get("Name"), metadata.get("Version")) if metadata is not None else (None, None)
        if not name or not version or canonicalize_name(name) in state:
            continue
        # Origin of a package that does not come from an index.
        origin = json.loads(distribution.read_text("direct_url.json") or "{}")
        key = canonicalize_name(name)
        state[key] = PackageState(
            key, version, json.dumps(origin, sort_keys=True) if origin else "", "dir_info" in origin, distribution
        )
    return state


def diff_state(before: InstallState, after: InstallState, touched: Iterable[str] = ()) -> list[PackageChange]:
    """Compare two states.

    Args:
        before: earlier state.
        after: later state.
        touched: packages that were installed again. Only for these, a local package counts as updated.
    """
    # Names of the installed packages.
    again = set(touched)
    # Result by name.
    changes: list[PackageChange] = []
    for name in sorted({*before, *after}):
        # State on both sides.
        old, new = before.get(name), after.get(name)
        if old != new or (new is not None and new.local and name in again):
            changes.append(PackageChange(name, old, new))
    return changes


def find_conflicts(state: InstallState) -> dict[str, str]:
    """Return the unmet requirements of the installed packages, as unique keys and descriptions.

    Args:
        state: installed packages.
    """
    # Descriptions by package and requirement.
    conflicts: dict[str, str] = {}
    for item in state.values():
        for line in (item.distribution.requires if item.distribution is not None else None) or ():
            try:
                # Requirement of the package.
                requirement = Requirement(line)
            except InvalidRequirement:
                continue
            if requirement.marker is not None and not requirement.marker.evaluate({"extra": ""}):
                continue
            # The required package.
            found = state.get(canonicalize_name(requirement.name))
            if found is None:
                # Reason why the requirement is not met.
                problem = "which is not installed"
            elif not requirement.specifier.contains(found.version, prereleases=True):
                problem = f"but {found.version} is installed"
            else:
                continue
            conflicts[f"{item.name}:{line}"] = (
                f"{item.name} {item.version} requires {requirement.name}{requirement.specifier}, {problem}"
            )
    return conflicts
