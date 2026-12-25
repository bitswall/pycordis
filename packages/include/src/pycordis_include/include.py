"""The YAML config loader, ported from upstream `packages/include/src/index.ts`."""

from __future__ import annotations

import asyncio  # waits for declarations, and polls the file
import logging  # reports problems of the file
import os
import secrets  # generates identifiers
import shutil  # keeps the permissions of the file
import time  # delays a retry
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from pycordis import Context, Fiber, FiberOptions, Result, ValidationError
from pycordis.utils import join, spawn
from pycordis_group import Group
from pycordis_spec import RawValue, Spec, SpecHost, deep_equal, validate_spec_config
from pycordis_spec.spec import KEYS

from .journal import (
    GROUP_NAME,
    INCLUDE_NAME,
    KEEP,
    Entry,
    FlatEntry,
    Journal,
    Keep,
    Remove,
    Upsert,
    apply_journal,
    clone,
    find_entry,
    flatten,
    members,
    merge,
    reconcile,
)
from .patch import FILE, Patch, PatchIndex, apply_patches, embedded_list, route_journal
from .yaml import Document, YamlError, dump_yaml

# Receives the problems of config files.
logger = logging.getLogger("pycordis.include")

# Extensions of config files.
EXTENSIONS = (".yml", ".yaml")
# Number of times that a locked file is tried again, and the increment of the delay in seconds.
RETRIES, BACKOFF = 10, 0.02


class ConfigFileError(Exception):
    """A config file cannot be read, parsed or validated."""

    def __init__(self, stage: str, path: Path, issues: Sequence[tuple[str, str | None]]) -> None:
        """Create an error.

        Args:
            stage: `read`, `parse` or `validate`.
            path: path of the file.
            issues: message and location of each problem.
        """
        # One line for each problem.
        lines = [f"  - {message}" + (f" (at {location})" if location else "") for message, location in issues]
        super().__init__("\n".join([f"failed to {stage} config file {path}", *lines]))
        self.stage = stage
        self.issues = issues


class _StaleWriteError(Exception):
    """The file changed since it was read."""


class _ReadOnlyError(Exception):
    """The file must not be written."""


def _retry(action: Callable[[], Any]) -> Any:
    """Access a file, trying again while it is locked.

    On Windows, a program such as an antivirus or an editor may briefly lock it.

    Args:
        action: reads or replaces the file.
    """
    for attempt in range(RETRIES):
        try:
            return action()
        except PermissionError:
            time.sleep(BACKOFF * (attempt + 1))
    return action()


def _read_text(path: Path) -> str:
    """Read a file without converting its line endings.

    Args:
        path: path of the file.
    """
    return _retry(path.read_bytes).decode("utf-8")


def _write_text(path: Path, text: str, expected: str | None) -> None:
    """Replace a file at once, so that no reader ever sees a part of it.

    Args:
        path: path of the file.
        text: new content.
        expected: content that is replaced, or `None` to create the file.
    """
    # The file itself, if the path is a symbolic link.
    target = Path(os.path.realpath(path))
    # New file in the same directory, which then takes the place of the old one.
    temporary = target.with_name(f".{target.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        temporary.write_bytes(text.encode("utf-8"))
        if expected is not None:
            shutil.copymode(target, temporary)
        # State of the file when its content is compared.
        signature = _signature(target)
        if expected is not None and (signature is None or _read_text(target) != expected):
            raise _StaleWriteError

        def replace() -> None:
            """Replace the file, unless it changed while it was locked.

            Only the metadata is checked, since some network shares lock a file
            for a while when it is read.
            """
            if _signature(target) != signature:
                raise _StaleWriteError
            os.replace(temporary, target)

        _retry(replace)
    finally:
        temporary.unlink(missing_ok=True)


def edit_file(path: Path, edit: Callable[[str | None], str]) -> tuple[str | None, str]:
    """Change a config file at once, starting over if someone else changes it meanwhile.

    Args:
        path: path of the file.
        edit: returns the new text from the current one, which is `None` if there is no file.

    Returns:
        the previous and the new text.
    """
    while True:
        # Text before and after the change.
        old = _read_text(path) if path.exists() else None
        new = edit(old)
        if new == old:
            return old, new
        try:
            _write_text(path, new, old)
            return old, new
        except _StaleWriteError:
            continue


def _signature(path: Path) -> tuple[int, int] | None:
    """Return a value that changes with the content of a file, or `None` if it does not exist.

    Args:
        path: path of the file.
    """
    try:
        # Metadata of the file.
        stat = path.stat()
    except OSError:
        return None
    return stat.st_mtime_ns, stat.st_size


def _validate_tree(
    tree: Sequence[Any], prefix: tuple[Any, ...] = (), seen: set[str] | None = None
) -> list[tuple[str, tuple[Any, ...]]]:
    """Return the message and the path of each problem in a list of entries, including the members of groups.

    Args:
        tree: list of entries.
        prefix: path of the list.
        seen: identifiers that occurred before, to which the new ones are added.
    """
    # Problems found so far.
    issues: list[tuple[str, tuple[Any, ...]]] = []
    if seen is None:
        seen = set()

    def walk(entries: Sequence[Any], prefix: tuple[Any, ...]) -> None:
        """Check a list.

        Args:
            entries: list of entries.
            prefix: path of the list.
        """
        for index, entry in enumerate(entries):
            # Path of the entry.
            path = (*prefix, index)
            issues.extend((issue["message"], (*path, *issue["path"])) for issue in validate_spec_config(entry))
            if not isinstance(entry, dict):
                continue
            # Identifier, whose type is checked above.
            id = entry.get("id")
            if id is None:
                issues.append(("id is required", (*path, "id")))
            elif isinstance(id, str):
                if id in seen:
                    issues.append((f'duplicate id "{id}"', (*path, "id")))
                seen.add(id)
            if entry.get("name") == GROUP_NAME:
                # Members of the group.
                children = members(entry)
                if children is None:
                    issues.append(("config of a group must be an array", (*path, "config")))
                else:
                    walk(children, (*path, "config"))

    walk(tree, prefix)
    return issues


def _validate_patches(patches: Sequence[Any]) -> list[tuple[str, tuple[Any, ...]]]:
    """Return the message and the path of each problem in a list of patches.

    Args:
        patches: list of patches.
    """
    # Problems found so far.
    issues: list[tuple[str, tuple[Any, ...]]] = []
    # Identifiers of the inserted entries.
    seen: set[str] = set()
    for index, patch in enumerate(patches):
        if not isinstance(patch, dict):
            issues.append(("patch must be an object", (index,)))
            continue
        issues += [(f'unknown key "{key}"', (index, key)) for key in patch if key not in (*KEYS, "insert")]
        if patch.get("id") is not None and not isinstance(patch["id"], str):
            issues.append(("id must be a string", (index, "id")))
        # Entries to insert.
        added = patch.get("insert")
        if added is None:
            if patch.get("id") is None:
                issues.append(("id is required", (index,)))
            continue
        issues += [
            (f"insert cannot be combined with {key}", (index, key)) for key in patch if key in KEYS and key != "id"
        ]
        if isinstance(added, list):
            issues += _validate_tree(added, (index, "insert"), seen)
        else:
            issues.append(("insert must be an array", (index, "insert")))
    return issues


def _entries_on(tree: list[Entry], path: Sequence[Any]) -> list[tuple[Entry, int]]:
    """Return the entries on a path, from the outermost one, each with the length of its own path.

    Args:
        tree: list of entries.
        path: path of a value in the tree.
    """
    # Entries found so far, and the list being visited.
    result: list[tuple[Entry, int]] = []
    entries: list[Entry] | None = tree
    for position in range(0, len(path), 2):
        if entries is None or not isinstance(path[position], int) or not isinstance(entries[path[position]], dict):
            break
        # Entry at this level.
        entry = entries[path[position]]
        result.append((entry, position + 1))
        entries = members(entry)
    return result


def _mount(tree: list[Entry]) -> list[Entry]:
    """Return the declarations of a tree.

    Groups do not evaluate their members, and nested files do not evaluate their
    patches, since the expressions belong to the entries.

    Args:
        tree: list of entries.
    """
    # Declarations of the root group.
    result = []
    for entry in tree:
        # Members of the entry, if it is a group.
        children = members(entry)
        # Configuration of the entry.
        config = entry.get("config")
        if children is not None:
            config = RawValue(_mount(children))
        elif entry["name"] == INCLUDE_NAME and isinstance(config, dict) and isinstance(config.get("patches"), list):
            config = {**config, "patches": RawValue(config["patches"])}
        result.append(entry if config is entry.get("config") else {**entry, "config": config})
    return result


class IncludeSchema:
    """Validator of the options of `Include`."""

    # Description and type of each option.
    fields = {
        "path": ("a non-empty string", lambda value: isinstance(value, str) and value),
        "initial": ("an array", lambda value: isinstance(value, list)),
        "patches": ("an array", lambda value: isinstance(value, list)),
        "logger": ("a boolean", lambda value: isinstance(value, bool)),
        "watch": ("a boolean", lambda value: isinstance(value, bool)),
        "interval": ("a positive number", lambda value: type(value) in (int, float) and value > 0),
    }

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options.

        Args:
            value: raw options.
        """
        # The options, which are required.
        options = dict(value) if isinstance(value, dict) else {}
        if isinstance(options.get("patches"), RawValue):
            options["patches"] = options["patches"].value
        # Problems found so far.
        issues = [{"message": f'unknown key "{key}"', "path": (key,)} for key in options if key not in IncludeSchema.fields]
        if not isinstance(options.get("path"), str):
            issues.append({"message": "path is required", "path": ("path",)})
        for key, (expected, valid) in IncludeSchema.fields.items():
            if options.get(key) is not None and not valid(options[key]):
                issues.append({"message": f"{key} must be {expected}", "path": (key,)})
        return Result(issues=issues) if issues else Result(options)


class Include(SpecHost):
    """Runs the declarations of a YAML file, and writes the changes made at runtime back to it.

    Its options are:

    - `path`: path of the file, relative to the file that contains this declaration;
    - `initial`: entries of a new file, if it does not exist;
    - `patches`: changes applied on top of the entries without changing the file, see `Patch`;
    - `logger`: whether to log to `std:logger` when a component is applied, reloaded or unloaded;
    - `watch`: whether to follow the changes of the file, `False` by default;
    - `interval`: number of seconds between two checks of the file, 1 by default.
    """

    # Validator of the options.
    Config = IncludeSchema

    def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
        """Create a loader.

        Args:
            ctx: context of the loader.
            config: options, see the class.
        """
        # Container of this declaration, if it is itself written in a file.
        outer = ctx[Spec.host_key]
        # Path of the config file.
        self.path = Path(os.path.abspath((outer.base_dir if outer is not None else Path.cwd()) / config["path"]))
        super().__init__(ctx, self.path.parent)
        if self.path.suffix.lower() not in EXTENSIONS:
            raise ValueError(f'extension "{self.path.suffix}" is not supported, expect .yml or .yaml')
        self.config = config
        # Last state of the file that was read or written.
        self._document: Document | None = None
        # Accepted patches, which are never changed in place, and the owners of the running entries.
        self._patches: list[Patch] = []
        self._index = PatchIndex()
        # Changes that have not reached the file yet.
        self._journal: Journal = {}
        # Changes that are being written.
        self._writing: Journal | None = None
        # Entries that are running, which include the changes above.
        self._tree: list[Entry] = []
        # Whether the file must be read, and whether the journal must be written.
        self._dirty_read = self._dirty_write = False
        # Running loop that reads and writes the file.
        self._draining: asyncio.Task[None] | None = None
        # Whether the loader is stopping.
        self._stopped = False
        # Fiber of the root group.
        self._root_fiber: Fiber | None = None
        # Changes whenever the root group is updated.
        self._revision = 0
        # Running declarations by identifier.
        self._specs: dict[str, Spec] = {}
        # Unloading of the removed declarations.
        self._dying: set[asyncio.Task[Any]] = set()
        ctx[Spec.host_key] = self
        ctx.fiber.on("update", self._on_update)

    async def __cordis_init__(self) -> AsyncIterator[Any]:
        """Load the file and run its declarations."""
        # Patches of the options.
        patches = self.config.get("patches") or []
        self._raise(self._check_patches(patches))
        self._patches = patches
        # State of the file before it is read, so that no change is missed.
        signature = await asyncio.to_thread(_signature, self.path)
        if signature is None:
            if self.config.get("initial") is None:
                raise FileNotFoundError(f"config file not found: {self.path}")
            await asyncio.to_thread(_write_text, self.path, dump_yaml(self.config["initial"]), None)
        await self._read()
        # Fiber of the root group, which is disposed by `_stop()` once the changes are written.
        self._root_fiber = self.ctx.use(Group, [], FiberOptions(get_stack=self.ctx.fiber.options.get_stack))
        self.ctx.fiber.leak(self._root_fiber.dispose)
        yield self._stop
        self._apply()
        if self.config.get("watch"):
            # Task that polls the file.
            task = asyncio.get_running_loop().create_task(self._watch(signature))
            yield lambda: task.cancel() and None

    def _on_update(self, config: dict[str, Any], next: Callable[[], Any]) -> Any:
        """Apply new patches in place, and restart for any other change of the options.

        Args:
            config: new options.
            next: restarts the loader.
        """
        if any(config.get(key) != self.config.get(key) for key in ("path", "watch", "interval")):
            return next()
        self.config = config
        # New patches.
        patches = config.get("patches") or []
        if not deep_equal(patches, self._patches):
            self._apply(patches)
        return None

    async def _watch(self, signature: tuple[int, int] | None) -> None:
        """Read the file again whenever it changes.

        Args:
            signature: state of the file when it was read.
        """
        while True:
            await asyncio.sleep(self.config.get("interval") or 1)
            # Current state of the file.
            current = await asyncio.to_thread(_signature, self.path)
            if current != signature:
                signature = current
                await self.refresh()

    async def _stop(self) -> None:
        """Write the pending changes, and dispose the declarations."""
        self._stopped = True
        if self._journal:
            self._dirty_write = True
            self._drain()
        await self.flush()
        if self._root_fiber is not None:
            await self._root_fiber.dispose()

    # ----------------------------------------------------------------------
    # Public operations
    # ----------------------------------------------------------------------

    def resolve(self, id: str) -> Spec | None:
        """Return the running declaration with an identifier.

        Args:
            id: identifier of the entry.
        """
        return self._specs.get(id)

    def entries(self) -> dict[str, FlatEntry]:
        """Return the running entries by identifier, including the members of groups. They must not be changed in place."""
        return flatten(self._tree)

    def create(self, config: Entry, parent: str | None = None, position: int | None = None) -> str:
        """Add an entry, and schedule a write of the file.

        Args:
            config: the entry, whose `id` is generated if it is missing.
            parent: identifier of the group, or `None` for the root list.
            position: index in the group, or `None` for its end.

        Returns:
            the identifier of the entry.
        """
        # Current entries.
        flat = flatten(self._tree)
        # Identifier of the entry.
        id = config.get("id")
        while id is None or (config.get("id") is None and (id in flat or id in self._journal)):
            # It starts with a letter, since an identifier such as `20453437` needs quotes in YAML.
            id = secrets.choice("abcdef") + secrets.token_hex(4)[1:]
        self._validate({**config, "id": id}, parent, flat, created=True)
        # Keys of the entry apart from its identifier.
        changes = {key: clone(value) for key, value in config.items() if key != "id"}
        merge(self._journal, id, Upsert(changes, parent, position, created=True))
        self._commit()
        return id

    def update(
        self, id: str, patch: Entry, parent: str | None | Keep = KEEP, position: int | None = None
    ) -> None:
        """Change an entry, and schedule a write of the file.

        Args:
            id: identifier of the entry.
            patch: changed keys; `None` deletes a key.
            parent: identifier of the new group, `None` for the root list, or `KEEP`.
            position: index in the new group, or `None` for its end.
        """
        # Current entries.
        flat = flatten(self._tree)
        if id not in flat:
            raise KeyError(f"cannot resolve declaration {id}")
        if "id" in patch:
            raise ValueError("cannot change the id of a declaration")
        # Current keys of the entry.
        options = flat[id].options
        # Keys of the entry after the change.
        result = {key: value for key, value in {**options, **patch}.items() if value is not None}
        self._validate(result, flat[id].parent if isinstance(parent, Keep) else parent, flat, created=False)
        # Keys that differ.
        changes = {key: clone(value) for key, value in patch.items() if not deep_equal(options.get(key), value)}
        merge(self._journal, id, Upsert(changes, parent, position))
        self._commit()

    def remove(self, id: str) -> None:
        """Remove an entry with its members, and schedule a write of the file.

        Args:
            id: identifier of the entry.
        """
        if id not in flatten(self._tree):
            raise KeyError(f"cannot resolve declaration {id}")
        merge(self._journal, id, Remove())
        self._commit()

    async def refresh(self) -> None:
        """Read the file again, and wait until its changes are applied."""
        self._dirty_read = True
        self._drain()
        await self.flush()

    async def flush(self) -> None:
        """Wait until the file is neither read nor written.

        A change that could not be written is kept, and is written with the next
        change or on disposal.
        """
        while self._draining is not None:
            await join(self._draining)

    async def settle(self) -> None:
        """Wait until the file is written and every declaration has settled.

        The errors of the declarations are raised as an `ExceptionGroup`.
        """
        while True:
            await self.flush()
            # Fiber of the root group.
            root = self._root_fiber
            if root is not None and root.inertia is not None:
                await root.inertia
                continue
            if self._dying:
                await asyncio.wait(self._dying)
                continue
            # State before waiting.
            revision, specs = self._revision, list(self._specs.values())
            # Outcome of each declaration.
            results = await asyncio.gather(*specs, return_exceptions=True)
            if self._draining or self._dying or self._revision != revision or list(self._specs.values()) != specs:
                continue
            if (root is not None and root.inertia is not None) or any(spec.inertia is not None for spec in specs):
                continue
            # Errors of the declarations.
            errors = [result for result in results if isinstance(result, BaseException)]
            if errors:
                raise BaseExceptionGroup(f"{len(errors)} of {len(specs)} specs failed", errors)
            return

    def _validate(self, entry: Entry, parent: str | None, flat: dict[str, FlatEntry], created: bool) -> None:
        """Raise if an entry is invalid at its position.

        Args:
            entry: the entry after the change.
            parent: identifier of its group.
            flat: current entries.
            created: whether the entry is new.
        """
        # Problems of the entry, whose paths start within it.
        issues = [{"message": message, "path": path[1:]} for message, path in _validate_tree([entry])]
        if not issues:
            # Entries that may keep their identifiers.
            own = set() if created else {entry["id"], *flatten(members(flat[entry["id"]].options) or [])}
            for id in flatten([entry]):
                if id in flat and id not in own:
                    # Position within the entry.
                    path = find_entry([entry], id) or ()
                    issues.append({"message": f'duplicate id "{id}"', "path": (*path[1:], "id")})
        if issues:
            raise ValidationError(issues, "invalid declaration")
        if parent is None:
            return
        if parent not in flat or members(flat[parent].options) is None:
            raise KeyError(f"cannot resolve group {parent}")
        # Groups that contain the position.
        ancestor: str | None = parent
        while ancestor is not None:
            if ancestor == entry["id"]:
                raise ValueError(f"cannot transfer {ancestor} into itself")
            ancestor = flat[ancestor].parent

    # ----------------------------------------------------------------------
    # Host of the declarations
    # ----------------------------------------------------------------------

    def _owns(self, spec: Spec) -> bool:
        """Return whether a declaration is written in the file, rather than created by a component.

        Args:
            spec: any declaration hosted by this loader.
        """
        # Fiber of the group that created the declaration.
        parent = spec.ctx.fiber.parent.fiber
        if parent is self._root_fiber:
            return True
        # Declaration of that group.
        group = parent.ctx[Spec.key]
        return group is not None and group.config["name"] == GROUP_NAME and self._specs.get(group.id) is group

    def attach(self, spec: Spec) -> None:
        """Register a new declaration.

        Args:
            spec: the declaration.
        """
        if spec.id is not None and self._owns(spec):
            self._specs[spec.id] = spec

    def detach(self, spec: Spec, task: Awaitable[Any]) -> None:
        """Track the unloading of a declaration.

        Args:
            spec: the declaration.
            task: settles once the component has unloaded.
        """
        if spec.id is not None and self._specs.get(spec.id) is spec:
            del self._specs[spec.id]
        if isinstance(task, asyncio.Task) and not task.done():
            self._dying.add(task)
            task.add_done_callback(self._dying.discard)

    def report(self, type: str, fiber: Fiber, spec: Spec) -> None:
        """Log a lifecycle step of a component, if requested.

        Args:
            type: `apply`, `reload` or `unload`.
            fiber: fiber of the component.
            spec: declaration of the component.
        """
        if not self.config.get("logger") or spec.config["name"] == GROUP_NAME:
            return
        # Logging service of the application, if there is one.
        service = self.ctx[Context.root].get("std:logger")
        if service is not None:
            service("spec").info("%s component %C", type, spec.config["name"])

    def commit(self, spec: Spec, patch: Entry) -> None:
        """Save a change that a component made to its own declaration.

        Args:
            spec: the declaration.
            patch: changed keys.
        """
        # Running entry of the declaration.
        flat = flatten(self._tree).get(spec.id) if spec.id is not None else None
        if flat is None or self._specs.get(spec.id) is not spec:
            return
        patch = clone(patch)
        # Old and new configuration.
        old, new = flat.options.get("config"), patch.get("config")
        if flat.options["name"] == INCLUDE_NAME and isinstance(old, dict) and isinstance(new, dict):
            if isinstance(new.get("patches"), RawValue) and not isinstance(old.get("patches"), RawValue):
                # The wrapper was added by `_mount()`.
                new["patches"] = new["patches"].value
        merge(self._journal, spec.id, Upsert(patch))
        self._commit()

    def locate(self, spec: Spec, path: Sequence[Any]) -> str | None:
        """Return where a value is written, unless it was changed at runtime.

        Args:
            spec: declaration containing the value.
            path: keys leading to the value.
        """
        if spec.id is None or self._specs.get(spec.id) is not spec or self._document is None:
            return None
        for journal in (self._writing or {}, self._journal):
            # Pending change of the declaration.
            record = journal.get(spec.id)
            if isinstance(record, Remove) or (record is not None and path and path[0] in record.changes):
                return None
        return self._where(spec.id, path, self._document, self._patches, self._index)

    def _where(
        self, id: str, path: Sequence[Any], document: Document, patches: list[Patch], index: PatchIndex
    ) -> str | None:
        """Return where a value of the patched tree is written.

        Args:
            id: identifier of the entry containing the value.
            path: keys leading to the value within the entry.
            document: content of the file.
            patches: patches applied to the file.
            index: owners of the entries.
        """
        # Source of the value.
        owner = index.key(id, str(path[0])) if path else index.entry(id)
        if owner.type == "patch":
            return self._at_patch((owner.index, *path))
        # Path of the entry in the list that contains it.
        prefix = find_entry(document.data if owner is FILE else embedded_list(patches, owner), id)
        if prefix is None:
            return None
        if owner is FILE:
            return self._at(document, (*prefix, *path))
        return self._at_patch((owner.index, owner.key, *prefix, *path))

    def _at_patch(self, path: Sequence[Any]) -> str | None:
        """Return where a value of the patches is written, if they are part of an outer file.

        Args:
            path: keys leading to the value within the patches.
        """
        # Declaration of this loader, rather than of a component that uses it.
        spec = self.ctx[Spec.key]
        if spec is None or spec.fiber is not self.ctx.fiber:
            return None
        return spec._locate(("config", "patches", *path))

    def _at(self, document: Document, path: Sequence[Any]) -> str:
        """Format the position of a value.

        Args:
            document: document containing the value.
            path: keys leading to the value.
        """
        # Position of the value.
        line, column = document.locate(path)
        return f"{self.path}:{line}:{column}"

    # ----------------------------------------------------------------------
    # Synchronization with the file
    # ----------------------------------------------------------------------

    def _check_patches(self, patches: list[Patch]) -> list[tuple[str, str | None]]:
        """Return the message and the location of each problem within the patches.

        Args:
            patches: patches to check.
        """
        return [(message, self._at_patch(path)) for message, path in _validate_patches(patches)]

    def _check_tree(
        self, tree: list[Entry], index: PatchIndex, document: Document, patches: list[Patch], newcomer: str
    ) -> list[tuple[str, str | None]]:
        """Return the message and the location of each problem that arises from the combination with patches.

        Args:
            tree: the patched tree.
            index: owners of its entries.
            document: content of the file.
            patches: patches applied to the file.
            newcomer: source that changed, `file` or `patches`, where a duplicate is located.
        """
        # Problems found so far.
        issues: list[tuple[str, str | None]] = []
        for message, path in _validate_tree(tree):
            # Entries on the path that have an identifier.
            chain = [(entry, end) for entry, end in _entries_on(tree, path) if isinstance(entry.get("id"), str)]
            # Where the problem is, if known.
            location: str | None = None
            if chain:
                # The nearest entry, and the length of its path.
                entry, end = chain[-1]
                if message.startswith("duplicate") and newcomer == "file":
                    location = self._at(document, (*(find_entry(document.data, entry["id"]) or ()), "id"))
                else:
                    location = self._where(entry["id"], path[end:], document, patches, index)
            issues.append((message, location))
        return issues

    def _raise(self, issues: Sequence[tuple[str, str | None]]) -> None:
        """Raise an error if there is any problem.

        Args:
            issues: message and location of each problem.
        """
        if issues:
            raise ConfigFileError("validate", self.path, issues)

    def _apply(self, patches: list[Patch] | None = None) -> bool:
        """Update the root group to the file, the patches and the pending changes.

        Args:
            patches: new patches, which are ignored with an error if they are invalid.

        Returns:
            whether the root group was updated.
        """
        if self._stopped or self._document is None or self._root_fiber is None:
            return False
        # Patches to use.
        source = self._patches if patches is None else patches
        try:
            if patches is not None:
                self._raise(self._check_patches(patches))
            # The running entries, and their owners.
            tree, index = apply_patches(self._document.data, source, logger.warning)
            self._overlay(tree)
            if patches is not None:
                self._raise(self._check_tree(tree, index, self._document, source, "patches"))
        except ConfigFileError as error:
            logger.error("%s", error)
            return False
        self._tree, self._index, self._patches = tree, index, source
        self._revision += 1
        self._root_fiber.update(_mount(tree))
        return True

    def _overlay(self, tree: list[Entry]) -> None:
        """Apply the changes that are not in the file yet.

        Args:
            tree: list of entries, changed in place.
        """
        for journal in (self._writing or {}, self._journal):
            apply_journal(tree, journal, logger.warning)

    def _commit(self) -> None:
        """Apply the journal, and schedule a write of the file."""
        self._apply()
        self._dirty_write = True
        self._drain()

    def _drain(self) -> None:
        """Start the loop that reads and writes the file, unless it is running."""
        if self._draining is None:
            self._draining = spawn(self._run())

    async def _run(self) -> None:
        """Read and write the file until nothing is left to do."""
        # `_draining` is assigned, and later changes of the same turn are collected.
        await asyncio.sleep(0)
        try:
            while self._dirty_read or self._dirty_write:
                if self._dirty_read:
                    self._dirty_read = False
                    try:
                        await self._read()
                    except Exception as error:
                        # Common while the user is editing. It is not safe to write
                        # now, so the pending changes wait for the next trigger.
                        logger.warning("%s", error)
                        if self._dirty_read:
                            continue
                        return
                if self._dirty_write:
                    self._dirty_write = False
                    try:
                        await self._write()
                    except Exception as error:
                        logger.error(
                            "failed to write config file %s, %d pending change(s) kept in memory",
                            self.path, len(self._journal), exc_info=error,
                        )  # fmt: skip
        finally:
            self._draining = None

    def _parse(self, text: str) -> Document:
        """Parse and validate the content of the file.

        Args:
            text: content of the file.
        """
        try:
            # The parsed content.
            document = Document(text)
        except YamlError as error:
            # Position of the error.
            location = f"{self.path}:{error.line}:{error.column}"
            raise ConfigFileError("parse", self.path, [(str(error), location)]) from None
        # Problems of the content.
        issues: list[tuple[str, tuple[Any, ...]]] = [("config file must be a top-level array", ())]
        if isinstance(document.data, list):
            issues = _validate_tree(document.data)
        if issues:
            raise ConfigFileError(
                "validate", self.path, [(message, self._at(document, path)) for message, path in issues]
            )
        return document

    async def _read(self) -> None:
        """Read the file, and reconcile the declarations with it."""
        try:
            # Content of the file.
            text = await asyncio.to_thread(_read_text, self.path)
        except (OSError, UnicodeDecodeError) as error:
            raise ConfigFileError("read", self.path, [(str(error), None)]) from error
        # Last known state of the file.
        previous = self._document
        if previous is not None and text == previous.text:
            return
        # New state of the file.
        document = self._parse(text)
        # Entries after the patches, and their owners.
        tree, index = apply_patches(document.data, self._patches)
        # The patches are at fault if they never matched the file.
        newcomer = "patches" if previous is None else "file"
        self._raise(self._check_tree(tree, index, document, self._patches, newcomer))

        def owned(id: str, key: str | None) -> bool:
            """Return whether the file, rather than a patch, contains a value.

            Args:
                id: identifier of the entry.
                key: name of the key, or `None` for the entry as a whole.
            """
            return (index.entry(id) if key is None else index.key(id, key)) is FILE

        if previous is not None:
            for id, reason in reconcile(self._journal, flatten(previous.data), flatten(document.data), owned):
                logger.error("conflict in %s: entry %s %s; the file wins", self.path, id, reason)
        self._document = document
        self._apply()
        if self._journal:
            # The remaining changes are merged into the new file.
            self._dirty_write = True

    async def _write(self) -> None:
        """Write the journal to the file, and to the patches in the outer file."""
        if self._document is None or not self._journal:
            return
        try:
            # Current content of the file.
            text = await asyncio.to_thread(_read_text, self.path)
        except FileNotFoundError:
            logger.warning("config file %s is missing, %d pending change(s) kept in memory", self.path, len(self._journal))
            return
        # State to which the journal applies.
        document = self._document
        if text != document.text:
            # Merge the changes of the file first.
            self._dirty_read = self._dirty_write = True
            return
        # Changes to write; later ones go into a new journal.
        batch, self._journal = self._journal, {}
        self._writing = batch
        # Patches before the changes; new ones may be accepted during the write.
        base = self._patches
        try:
            # Entries and patches after the changes.
            data, patches = clone(document.data), clone(base)
            # Whether a patch changed.
            patched = route_journal(batch, data, patches, logger.warning)
            if not deep_equal(data, document.data):
                if not os.access(self.path, os.W_OK):
                    raise _ReadOnlyError
                # New state of the file.
                result = document.replace(data)
                await asyncio.to_thread(_write_text, self.path, result.text, document.text)
                self._document = result
        except BaseException as error:
            # Put the changes back, followed by the later ones.
            for id, record in self._journal.items():
                merge(batch, id, record)
            self._journal = batch
            if isinstance(error, _ReadOnlyError):
                logger.warning("config file %s is read-only, %d pending change(s) kept in memory", self.path, len(batch))
            elif isinstance(error, _StaleWriteError):
                self._dirty_read = self._dirty_write = True
            else:
                raise
            return
        finally:
            self._writing = None
        if not patched:
            if self._patches:
                # A patch that was skipped may apply to a new entry.
                self._apply()
            return
        if self._patches is not base:
            # Apply the changes to the newer patches instead.
            data, patches = clone(document.data), clone(self._patches)
            route_journal(batch, data, patches, logger.warning)
            if not deep_equal(data, self._document.data):
                # The newer patches leave a change to the file, which is written once more.
                later, self._journal = self._journal, dict(batch)
                for id, record in later.items():
                    merge(self._journal, id, record)
                self._dirty_write = True
        if self._apply(patches):
            self._save_patches(patches)
        elif self._stopped:
            logger.warning("changes to the patches of %s are lost, since the loader is stopping", self.path)

    def _save_patches(self, patches: list[Patch]) -> None:
        """Change the patches in the options of this loader, which are written to the outer file.

        Args:
            patches: accepted patches.
        """
        # Fiber of this loader.
        fiber = self.ctx.fiber
        # Options before their evaluation, as far as they are not an expression as a whole.
        options = fiber.config if isinstance(fiber.config, dict) else self.config
        # Whether the patches are written as a raw value.
        raw = isinstance(options.get("patches"), RawValue)
        fiber.update({**options, "patches": RawValue(patches) if raw else patches})
