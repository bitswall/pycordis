"""Changes that have not reached the file yet, ported from upstream `packages/include/src/journal.ts`."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any, NamedTuple

from pycordis_spec import RawValue, deep_equal

# Name of the component by which an entry is a group.
GROUP_NAME = "pycordis_group"
# Name of the component by which an entry includes another file.
INCLUDE_NAME = "pycordis_include"

# A declaration, as a mapping.
Entry = dict[str, Any]


class Keep:
    """Type of `KEEP`."""

    def __repr__(self) -> str:
        """Identify the marker."""
        return "KEEP"


# Marks an entry that stays in its group, since `None` is the root list.
KEEP = Keep()


@dataclass(slots=True, frozen=True)
class Remove:
    """The entry was removed."""


@dataclass(slots=True, frozen=True)
class Upsert:
    """The entry was created or changed."""

    # Changed keys; a key whose value is `None` is deleted.
    changes: dict[str, Any]
    # Group to place the entry in, `None` for the root list, or `KEEP`.
    parent: str | None | Keep = KEEP
    # Index within the new parent, or `None` for its end.
    position: int | None = None
    # Whether the entry is not in the file yet.
    created: bool = False


# Changes by the identifier of the entry, in order.
Journal = dict[str, Remove | Upsert]


class FlatEntry(NamedTuple):
    """An entry of a tree with its position."""

    # Identifier of its group, or `None` for the root list.
    parent: str | None
    # List that holds the entry.
    list: list[Entry]
    # The entry itself.
    options: Entry


def clone(value: Any) -> Any:
    """Copy the lists and mappings of a configuration, sharing everything else.

    Args:
        value: any configuration.
    """
    if isinstance(value, list):
        return [clone(item) for item in value]
    if isinstance(value, dict):
        return {key: clone(item) for key, item in value.items()}
    return RawValue(clone(value.value)) if isinstance(value, RawValue) else value


def members(entry: Any) -> list[Entry] | None:
    """Return the members of a group entry, or `None` for any other entry.

    Args:
        entry: entry of a tree.
    """
    if not isinstance(entry, dict) or entry.get("name") != GROUP_NAME:
        return None
    # List of the members, for which `!!raw` is optional.
    config = entry.get("config")
    if isinstance(config, RawValue):
        config = config.value
    return config if isinstance(config, list) else None


def flatten(tree: list[Entry], parent: str | None = None) -> dict[str, FlatEntry]:
    """Index every entry of a tree by its identifier, including the members of groups.

    Malformed entries are ignored.

    Args:
        tree: list of entries.
        parent: identifier of the group that holds the list.
    """
    # Entries found so far.
    result: dict[str, FlatEntry] = {}
    for entry in tree:
        # Identifier of the entry.
        id = entry.get("id") if isinstance(entry, dict) else None
        if isinstance(id, str):
            result[id] = FlatEntry(parent, tree, entry)
            result.update(flatten(members(entry) or [], id))
    return result


def find_entry(tree: list[Entry], id: str) -> tuple[Any, ...] | None:
    """Return the path of an entry in a tree.

    Args:
        tree: list of entries.
        id: identifier of the entry.
    """
    for index, entry in enumerate(tree):
        if isinstance(entry, dict) and entry.get("id") == id:
            return (index,)
        # Path within the group.
        path = find_entry(members(entry) or [], id)
        if path is not None:
            return (index, "config", *path)
    return None


def merge(journal: Journal, id: str, record: Remove | Upsert) -> None:
    """Add a change to a journal, combining it with the earlier change of the same entry.

    Args:
        journal: journal to change.
        id: identifier of the entry.
        record: the later change.
    """
    # The earlier change.
    older = journal.get(id)
    if older is None:
        journal[id] = record
    elif isinstance(record, Remove):
        if isinstance(older, Upsert) and older.created:
            # An entry that was never written leaves no trace.
            del journal[id]
        else:
            journal[id] = record
    elif isinstance(older, Remove):
        journal[id] = replace(record, created=False)
    else:
        # The change that determines the position.
        placed = older if record.parent is KEEP else record
        journal[id] = Upsert({**older.changes, **record.changes}, placed.parent, placed.position, older.created)


def _place(tree: list[Entry], entry: Entry, parent: str | None, position: int | None) -> bool:
    """Insert an entry, and return whether its group exists.

    Args:
        tree: list of entries, changed in place.
        entry: entry to insert.
        parent: identifier of the group, or `None` for the root list.
        position: index in the group, or `None` for its end.
    """
    # Group that receives the entry.
    group = flatten(tree).get(parent) if parent is not None else None
    # List that receives the entry.
    target = tree if parent is None else members(group.options) if group is not None else None
    if target is None:
        return False
    target.insert(len(target) if position is None else position, entry)
    return True


def apply_journal(tree: list[Entry], journal: Journal, warn: Callable[..., Any]) -> list[Entry]:
    """Apply the changes of a journal to a tree in place, and return the tree.

    Args:
        tree: list of entries.
        journal: changes to apply.
        warn: receives a message and its arguments if an entry cannot be placed.
    """
    for id, record in journal.items():
        # Current entry.
        flat = flatten(tree).get(id)
        if isinstance(record, Remove):
            if flat is not None:
                flat.list.remove(flat.options)
            continue
        # Entry to change.
        options = flat.options if flat is not None else {"id": id}
        for key, value in record.changes.items():
            if value is None:
                options.pop(key, None)
            else:
                # The journal keeps its own copy.
                options[key] = clone(value)
        # Requested group.
        parent = record.parent
        if flat is None:
            parent = None if isinstance(parent, Keep) else parent
            if not _place(tree, options, parent, record.position):
                warn("cannot place entry %s: group %s not found", id, parent)
        elif not isinstance(parent, Keep) and parent != flat.parent:
            # Position to return to if the group is gone.
            index = flat.list.index(options)
            del flat.list[index]
            if not _place(tree, options, parent, record.position):
                warn("cannot transfer entry %s: group %s not found", id, parent)
                flat.list.insert(index, options)
    return tree


def reconcile(
    journal: Journal,
    base: dict[str, FlatEntry],
    theirs: dict[str, FlatEntry],
    owned: Callable[[str, str | None], bool],
) -> list[tuple[str, str]]:
    """Adapt a journal to a new state of the file, which wins every conflict.

    Args:
        journal: pending changes, from which the conflicting ones are removed.
        base: entries of the file to which the journal applied.
        theirs: entries of the new file.
        owned: returns whether an entry, or one of its keys, is written in the file rather than in a patch.

    Returns:
        the identifier and the description of each conflict.
    """
    # Conflicts found so far.
    conflicts: list[tuple[str, str]] = []
    for id, record in list(journal.items()):
        if not owned(id, None):
            continue
        # Entry in the old and in the new file.
        old, new = base.get(id), theirs.get(id)
        if isinstance(record, Remove):
            if new is None:
                del journal[id]
            elif old is None or not deep_equal(new.options, old.options):
                conflicts.append((id, f"{'added' if old is None else 'modified'} in the file, removed at runtime"))
                del journal[id]
            continue
        if new is None:
            if old is not None:
                conflicts.append((id, "removed in the file, modified at runtime"))
                del journal[id]
            continue
        # Changes that do not conflict.
        changes: dict[str, Any] = {}
        for key, value in record.changes.items():
            # Value in the new file.
            current = new.options.get(key)
            # Value in the old file.
            before = old.options.get(key) if old is not None else None
            if not owned(id, key) or deep_equal(before, current) or deep_equal(current, value):
                changes[key] = value
            else:
                conflicts.append((id, f'key "{key}" modified both in the file and at runtime'))
        # Requested group.
        parent = record.parent
        if parent is not KEEP and old is not None and new.parent not in (old.parent, parent):
            conflicts.append((id, "transferred both in the file and at runtime"))
            parent = KEEP
        if changes or (parent is not KEEP and parent != new.parent):
            journal[id] = Upsert(changes, parent, record.position)
        else:
            del journal[id]
    return conflicts
