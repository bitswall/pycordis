"""Overlays on the entries of a file, ported from upstream `packages/include/src/patch.ts`."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, NamedTuple

from pycordis_spec import RawValue

from .journal import Entry, FlatEntry, Journal, Keep, Remove, clone, flatten, members

# A patch, as a mapping. With `insert`, its entries are added to the group `id`,
# or to the root list without `id`. Otherwise, its keys override those of the
# entry `id`, provided that the entry has the same `name` if one is given.
Patch = dict[str, Any]


class Owner(NamedTuple):
    """Source of an entry, or of one of its keys."""

    # `file`, `patch` for an overridden key, or `embedded` for an entry written in a patch.
    type: str
    # Index of the patch.
    index: int = -1
    # Key of the patch that contains the entry: `insert` or `config`.
    key: str = ""


# Owner of everything that is written in the file.
FILE = Owner("file")


def embedded_list(patches: list[Patch], owner: Owner) -> list[Entry]:
    """Return the entries written in a patch.

    Args:
        patches: all patches.
        owner: position of the entries.
    """
    # Value of the key, for which `!!raw` is optional.
    value = patches[owner.index].get(owner.key)
    if isinstance(value, RawValue):
        value = value.value
    return value if isinstance(value, list) else []


class PatchIndex:
    """Tells where each entry and key of a patched tree comes from."""

    def __init__(self) -> None:
        """Create an empty index."""
        # Owner of each entry.
        self.owners: dict[str, Owner] = {}
        # Index of the patch that overrides a key, by entry and key.
        self.keys: dict[str, dict[str, int]] = {}

    def entry(self, id: str) -> Owner:
        """Return the owner of an entry as a whole.

        Args:
            id: identifier of the entry.
        """
        return self.owners.get(id, FILE)

    def key(self, id: str, key: str) -> Owner:
        """Return the owner of a key.

        Args:
            id: identifier of the entry.
            key: name of the key.
        """
        # Patch that overrides the key.
        index = self.keys.get(id, {}).get(key)
        return self.entry(id) if index is None else Owner("patch", index)


def apply_patches(
    data: list[Entry], patches: list[Patch], warn: Callable[..., Any] = lambda *args: None
) -> tuple[list[Entry], PatchIndex]:
    """Return the patched tree, which shares nothing with its sources, and the index of its owners.

    Args:
        data: entries of the file.
        patches: patches in order.
        warn: receives a message and its arguments for each patch that does not apply.
    """
    data = clone(data)
    # Entries by identifier, and their owners.
    entries: dict[str, Entry] = {}
    index = PatchIndex()

    def mount(tree: list[Entry], owner: Owner) -> None:
        """Register entries with their members.

        Args:
            tree: list of entries.
            owner: source of the entries.
        """
        for id, flat in flatten(tree).items():
            entries[id] = flat.options
            index.owners[id] = owner
            # Earlier overrides concerned the entry that this one replaces.
            index.keys.pop(id, None)

    mount(data, FILE)
    for position, patch in enumerate(patches):
        # Identifier of the target, and the target itself.
        id = patch.get("id")
        target = entries.get(id) if id is not None else None
        if id is not None and target is None:
            warn("patch skipped: entry %s not found", id)
            continue
        if patch.get("insert") is not None:
            # List that receives the entries.
            tree = data if target is None else members(target)
            if tree is None:
                warn("patch skipped: entry %s is not a group", id)
                continue
            # Own copy of the entries.
            added = clone(patch["insert"])
            tree += added
            mount(added, Owner("embedded", position, "insert"))
            continue
        if target is None:
            continue
        if patch.get("name") is not None and patch["name"] != target["name"]:
            warn("patch skipped: name mismatch for %s (expected %s, got %s)", id, target["name"], patch["name"])
            continue
        # Keys to override.
        overrides = {key: value for key, value in patch.items() if key not in ("id", "name", "insert")}
        if "config" in overrides:
            # The members that are replaced go away.
            for member in flatten(members(target) or []):
                entries.pop(member, None)
                index.owners.pop(member, None)
                index.keys.pop(member, None)
        for key, value in overrides.items():
            if value is None:
                target.pop(key, None)
            else:
                target[key] = clone(value)
            index.keys.setdefault(id, {})[key] = position
        if "config" in overrides:
            mount(members(target) or [], Owner("embedded", position, "config"))
    return data, index


def route_journal(journal: Journal, data: list[Entry], patches: list[Patch], warn: Callable[..., Any]) -> bool:
    """Apply each change of a journal where the current value is written.

    Args:
        journal: changes to apply.
        data: entries of the file, changed in place.
        patches: patches of the file, changed in place.
        warn: receives a message and its arguments if an entry cannot be placed.

    Returns:
        whether a patch changed.
    """
    # Whether a patch changed.
    patched = False
    # Tree resulting from both sources, computed again whenever an entry moves.
    tree, index = apply_patches(data, patches)

    def container(owner: Owner) -> tuple[list[Entry], str | None]:
        """Return the list in which an entry is written, and the group to which the list belongs.

        Args:
            owner: source of the entry.
        """
        if owner is FILE:
            return data, None
        return embedded_list(patches, owner), patches[owner.index].get("id")

    def destination(parent: str | None) -> tuple[list[Entry], bool] | None:
        """Return the list for a new member of a group, and whether it is written in a patch.

        Args:
            parent: identifier of the group, or `None` for the root list.
        """
        if parent is None:
            return data, False
        # The group must exist in the patched tree.
        group = flatten(tree).get(parent)
        if group is None or members(group.options) is None:
            return None
        # Source of the members.
        owner = index.key(parent, "config")
        if owner.type == "patch":
            return embedded_list(patches, Owner("embedded", owner.index, "config")), True
        # The group where it is written.
        source = flatten(container(owner)[0]).get(parent)
        children = members(source.options) if source is not None else None
        return None if children is None else (children, owner is not FILE)

    def insert(target: tuple[list[Entry], bool], options: Entry, position: int | None) -> None:
        """Insert an entry into a list.

        Args:
            target: result of `destination()`.
            options: the entry.
            position: index in the list, or `None` for its end.
        """
        nonlocal patched
        target[0].insert(len(target[0]) if position is None else position, options)
        patched = patched or target[1]

    for id, record in journal.items():
        # Source of the entry.
        owner = index.entry(id)
        # List in which it is written, and its group.
        written, base = container(owner)
        current: FlatEntry | None = flatten(written).get(id)
        # Whether the entry is written in a patch.
        embedded = owner is not FILE
        if isinstance(record, Remove):
            if current is not None:
                current.list.remove(current.options)
                patched = patched or embedded
                tree, index = apply_patches(data, patches)
            continue
        if current is None:
            # Group of the new entry.
            parent = None if isinstance(record.parent, Keep) else record.parent
            target = destination(parent)
            if target is None:
                warn("cannot place entry %s: group %s not found", id, parent)
                continue
            # Keys of the new entry.
            changes = {key: clone(value) for key, value in record.changes.items() if value is not None}
            insert(target, {"id": id, **changes}, record.position)
            tree, index = apply_patches(data, patches)
            continue
        for key, value in record.changes.items():
            # Source of the key.
            source = index.key(id, key)
            if source.type == "patch":
                # A deleted key stays in the patch as `null`, which hides the value of the entry.
                patches[source.index][key] = clone(value)
                patched = True
                continue
            if value is None:
                current.options.pop(key, None)
            else:
                current.options[key] = clone(value)
            patched = patched or embedded
        # Current group, where the top level of a patch belongs to the target of the patch.
        parent = current.parent if current.parent is not None else base
        if not isinstance(record.parent, Keep) and record.parent != parent:
            target = destination(record.parent)
            if target is None:
                warn("cannot transfer entry %s: group %s not found", id, record.parent)
            else:
                current.list.remove(current.options)
                patched = patched or embedded
                insert(target, current.options, record.position)
        # A change of a group may change the owners of its members.
        tree, index = apply_patches(data, patches)
    return patched
