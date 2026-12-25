"""Changes of config files, which keep comments and formatting."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterator
from typing import Any

from pycordis_include import Document, YamlError
from pycordis_spec import RawValue, deep_equal

# An entry of a config file.
Entry = dict[str, Any]


def _parse(text: str) -> tuple[Document, list[Entry]]:
    """Parse a config file, and return it with its entries.

    Args:
        text: text of the file.
    """
    try:
        # The file.
        document = Document(text)
    except YamlError as error:
        raise ValueError(f"{error} (line {error.line})") from error
    # Entries of the first level.
    entries = [] if document.data is None else document.data
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError("expected a list of entries")
    return document, entries


def _children(entry: Entry) -> list[Entry] | None:
    """Return the entries of a group, or `None` for any other entry.

    Args:
        entry: any entry.
    """
    # Options of the entry.
    config = entry.get("config")
    if isinstance(config, RawValue):
        config = config.value
    # Whether the component is a group.
    grouped = isinstance(entry.get("name"), str) and entry["name"].split(":")[0] == "pycordis_group"
    return config if grouped and isinstance(config, list) and all(isinstance(item, dict) for item in config) else None


def _walk(entries: list[Entry]) -> Iterator[Entry]:
    """Iterate entries and those of nested groups.

    Args:
        entries: entries of one level.
    """
    for entry in entries:
        yield entry
        yield from _walk(_children(entry) or [])


def _belongs(entry: Entry, modules: Collection[str]) -> bool:
    """Return whether the component of an entry is in one of some modules.

    Args:
        entry: any entry.
        modules: names of modules without a dot.
    """
    # Name of the component.
    name = entry.get("name")
    return isinstance(name, str) and re.split(r"[.:]", name, maxsplit=1)[0] in modules


def find_entries(text: str | None, modules: Collection[str]) -> list[str]:
    """Return the identifiers of the entries that use some modules.

    Args:
        text: text of the file, or `None` if there is no file.
        modules: names of modules without a dot.
    """
    return [str(entry.get("id")) for entry in _walk(_parse(text or "")[1]) if _belongs(entry, modules)]


def is_example(text: str, modules: Collection[str]) -> bool:
    """Return whether a text consists of complete entries that only use some modules.

    Args:
        text: example delivered with a plugin.
        modules: modules of the plugin.
    """
    try:
        # Entries of the example.
        entries = _parse(text)[1]
    except ValueError:
        return False
    return bool(entries) and all(isinstance(entry.get("id"), str) and _belongs(entry, modules) for entry in entries)


def add_entries(text: str | None, example: str) -> tuple[str, list[str]]:
    """Add entries with their comments at the end of a file.

    Args:
        text: text of the file, or `None` if there is no file.
        example: text of the new entries.

    Returns:
        the new text, and the identifiers of the new entries, which are
        changed if they are taken.
    """
    # Existing entries, and their identifiers.
    document, entries = _parse(text or "")
    taken = {entry.get("id") for entry in _walk(entries)}
    # New entries.
    source, added = _parse(example)
    # New entries with unique identifiers.
    renamed: list[Entry] = []
    for entry in added:
        # Unique identifier, and the number that makes it unique.
        identifier, number = entry["id"], 1
        while identifier in taken:
            number += 1
            identifier = f"{entry['id']}-{number}"
        taken.add(identifier)
        renamed.append({**entry, "id": identifier})
    if renamed != added:
        example = _rename(source, added, renamed)
    # Line ending of the file.
    newline = "\r\n" if text and "\r\n" in text else "\n"
    # Text before the new entries; an empty list would not allow others below it.
    head = text or ""
    if not entries:
        head = re.sub(r"(?m)^\[\s*\][ \t]*\r?\n?", "", head)
    if head.strip():
        head = head.rstrip("\r\n") + newline * 2
    else:
        head = ""
    # Text with the example as it is.
    result = head + newline.join(example.strip("\r\n").splitlines()) + newline
    # Expected content.
    expected = [*entries, *renamed]
    try:
        if deep_equal(_parse(result)[1], expected):
            return result, [entry["id"] for entry in renamed]
    except ValueError:
        pass
    # The file has another format, so the entries are added without comments.
    return document.replace(expected).text, [entry["id"] for entry in renamed]


def _rename(source: Document, old: list[Entry], new: list[Entry]) -> str:
    """Change the identifiers in an example, keeping its comments.

    Args:
        source: the example.
        old: its entries.
        new: the same entries with other identifiers.
    """
    # Text and entries with the changes so far.
    text, current = source.text, list(old)
    for index, entry in enumerate(new):
        if entry == current[index]:
            continue
        # Place of the identifier in the text.
        line, column = Document(text).locate([index, "id"])
        lines = text.splitlines(keepends=True)
        # The line up to the identifier, and from there on.
        before, after = lines[line - 1][: column - 1], lines[line - 1][column - 1 :]
        # The old identifier, possibly in quotes.
        identifier = current[index]["id"]
        lines[line - 1] = before + after.replace(identifier, entry["id"], 1)
        text, current[index] = "".join(lines), entry
    return text


def remove_entries(text: str | None, modules: Collection[str]) -> tuple[str, list[str]]:
    """Remove the entries that use some modules, also within groups.

    Args:
        text: text of the file, or `None` if there is no file.
        modules: names of modules without a dot.

    Returns:
        the new text, and the identifiers of the removed entries.
    """
    # Identifiers of the entries to remove.
    removed = find_entries(text, modules)
    if not removed:
        return text or "", []
    # The file and its entries.
    document, entries = _parse(text or "")

    def keep(items: list[Entry]) -> list[Entry]:
        """Return the entries that stay.

        Args:
            items: entries of one level.
        """
        # Entries of this level that stay.
        result: list[Entry] = []
        for entry in items:
            if _belongs(entry, modules):
                continue
            # Entries of the group.
            children = _children(entry)
            if children is not None:
                # The group without the removed entries.
                config: Any = keep(children)
                entry = {**entry, "config": RawValue(config) if isinstance(entry["config"], RawValue) else config}
            result.append(entry)
        return result

    return document.replace(keep(entries)).text, removed


# Computes a new text and the identifiers of the entries concerned.
Change = Callable[["str | None"], tuple[str, list[str]]]
