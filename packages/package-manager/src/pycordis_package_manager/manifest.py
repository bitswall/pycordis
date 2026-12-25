"""Changes of `requirements.txt`, ported from upstream `packages/package-manager/src/manifest.ts`."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import InvalidName, canonicalize_name

# Requested version of the newest release.
LATEST = "latest"
# Package names with the version to install, or `None` to remove the package.
DependencyChanges = Mapping[str, "str | None"] | Iterable[Sequence["str | None"]]


def normalize_changes(changes: DependencyChanges) -> list[tuple[str, str | None]]:
    """Validate changes, and return them with normalized names.

    Args:
        changes: map or pairs of package names and specs. A spec is a version
            specifier such as `==1.0`, `latest`, or an address such as `@ https://...`.
    """
    # Changes by package.
    result: dict[str, str | None] = {}
    for item in changes.items() if isinstance(changes, Mapping) else changes:
        if isinstance(item, str) or len(item) != 2:
            raise TypeError(f"expected a package name and a spec, received {item!r}")
        # Name as it was given, and its spec.
        name, spec = item
        try:
            # Normalized name.
            key = canonicalize_name(name, validate=True)
        except (InvalidName, TypeError):
            raise ValueError(f"invalid package name {name!r}") from None
        if key in result:
            raise ValueError(f'"{key}" is changed twice')
        result[key] = None if spec is None else _normalize_spec(key, spec)
    return list(result.items())


def _normalize_spec(name: str, spec: Any) -> str:
    """Validate a spec, and return it in its usual form.

    Args:
        name: name of the package.
        spec: requested version.
    """
    if spec == LATEST:
        return LATEST
    # Error raised for any mistake.
    error = ValueError(f'invalid spec {spec!r} for "{name}", expected a version such as "==1.0", or "{LATEST}"')
    if not isinstance(spec, str) or not spec.strip() or re.search(r"[\r\n#]", spec.replace("#egg=", "")):
        raise error
    try:
        # The spec as a complete requirement.
        requirement = Requirement(f"{name} {spec}")
    except InvalidRequirement:
        raise error from None
    if requirement.extras or requirement.marker is not None:
        raise error
    if requirement.url is not None:
        return f"@ {requirement.url}"
    if not requirement.specifier:
        raise error
    return str(requirement.specifier)


def apply_changes(text: str, changes: Iterable[tuple[str, str | None]]) -> str:
    """Return the text of `requirements.txt` after some changes.

    A package is updated on every line that declares it, and is added at the
    end otherwise. Comments, extras, markers and other lines are kept.

    Args:
        text: current text.
        changes: normalized names and specs.
    """
    # Line ending of the file.
    newline = "\r\n" if "\r\n" in text else "\n"
    # Requested changes, and the ones that were not found yet.
    changed = dict(changes)
    missing = {name: spec for name, spec in changed.items() if spec is not None}
    # Lines of the result.
    result: list[str] = []
    for line in _split(text):
        # Parts of the declaration, and the name of its package.
        requirement, options, comment = _parse(line)
        name = None if requirement is None else canonicalize_name(requirement.name)
        if requirement is None or name not in changed:
            result.append(line)
            continue
        missing.pop(name, None)
        # Requested version.
        spec = changed[name]
        if spec is None:
            continue
        if "--hash" in options:
            raise ValueError(f"{name} is pinned with hashes, which cannot be updated")
        result.append(_format(requirement, spec) + options + comment + newline)
    if missing and result and not result[-1].endswith("\n"):
        result[-1] += newline
    result += [f"{name}{' ' if spec.startswith('@') else ''}{spec}{newline}" for name, spec in missing.items()]
    return "".join(result)


def _split(text: str) -> list[str]:
    """Split the text of `requirements.txt` into declarations; a backslash joins a line with the next one.

    Args:
        text: text of the file.
    """
    return re.findall(r"(?:[^\n]*\\\r?\n)*[^\n]*\n|[^\n]+\Z", text)


def read_names(text: str) -> set[str]:
    """Return the normalized names of the packages listed in `requirements.txt`.

    Args:
        text: text of the file.
    """
    # The requirement of each declaration.
    requirements = [_parse(line)[0] for line in _split(text)]
    return {canonicalize_name(item.name) for item in requirements if item is not None}


def _parse(line: str) -> tuple[Requirement | None, str, str]:
    """Split a declaration into its requirement, its options and its comment, each with the space before it.

    Args:
        line: one declaration, which may span several lines of the file.
    """
    # Text on a single line.
    text = re.sub(r"\\\r?\n", " ", line).rstrip()
    # Position of the comment, and the comment itself.
    match = re.search(r"(^|\s+)#", text)
    # Text without the comment, and the comment.
    text, comment = (text[: match.start()], text[match.start() :]) if match else (text, "")
    # Position of the options.
    match = re.search(r"(^|\s+)-", text)
    text, options = (text[: match.start()], text[match.start() :]) if match else (text, "")
    try:
        return Requirement(text), options, comment
    except InvalidRequirement:
        # An empty line, an option of pip, or a path.
        return None, options, comment


def _format(requirement: Requirement, spec: str) -> str:
    """Write a requirement with another version.

    Args:
        requirement: current requirement.
        spec: new version.
    """
    # Optional features of the package.
    extras = f"[{','.join(sorted(requirement.extras))}]" if requirement.extras else ""
    # Condition for the requirement to apply.
    marker = f" ; {requirement.marker}" if requirement.marker is not None else ""
    return f"{requirement.name}{extras}{' ' if spec.startswith('@') else ''}{spec}{marker}"
