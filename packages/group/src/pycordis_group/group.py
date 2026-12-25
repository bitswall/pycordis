"""Lists of declarations, ported from upstream `packages/group/src/index.ts`."""

from __future__ import annotations

import asyncio  # waits for several children
from typing import Any

from pycordis import Context, Fiber, FiberOptions, Result
from pycordis.utils import spawn
from pycordis_spec import RawValue, Spec, deep_equal, validate_spec_config


class GroupSchema:
    """Validator of a list of declarations."""

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the declarations, and copy the list since a write-back changes it.

        Args:
            value: raw list, possibly wrapped in a `RawValue`.
        """
        # The list itself.
        entries = value.value if isinstance(value, RawValue) else value
        if not isinstance(entries, list):
            return Result(issues=[{"message": "group config must be an array", "path": ()}])
        # Identifiers of all declarations.
        ids = [entry.get("id") for entry in entries if isinstance(entry, dict)]
        # Problems found so far.
        issues: list[dict[str, Any]] = []
        for index, entry in enumerate(entries):
            for issue in validate_spec_config(entry):
                issues.append({"message": issue["message"], "path": (index, *issue["path"])})
            if not isinstance(entry, dict):
                continue
            if entry.get("id") is None:
                issues.append({"message": "id is required", "path": (index, "id")})
            elif ids.count(entry["id"]) > 1:
                issues.append({"message": f"duplicate id {entry['id']}", "path": (index, "id")})
        return Result(issues=issues) if issues else Result(list(entries))


class Group:
    """Realizes a list of declarations, each by a child spec identified by its `id`."""

    # Validator of the declarations.
    Config = GroupSchema

    def __init__(self, ctx: Context, config: list[dict[str, Any]]) -> None:
        """Realize the declarations.

        Args:
            ctx: context of the group.
            config: the declarations.
        """
        if ctx[Spec.host_key] is None:
            raise TypeError("spec host is not available on the context")
        self.ctx = ctx
        # Declarations realized so far.
        self.config: list[dict[str, Any]] = []
        # Spec fiber of each child, by identifier.
        self._children: dict[str, Fiber] = {}
        # Removed children that are still unloading.
        self._dying: set[asyncio.Task[Any]] = set()
        # Changes whenever a declaration changes.
        self._revision = 0

        async def dispose() -> None:
            """Wait for the removed children, which no longer belong to the fiber."""
            if self._dying:
                await asyncio.wait(self._dying)

        ctx.effect(lambda: dispose, "group")
        ctx.fiber.on("update", lambda config, next: self._update(config))
        self._update(config)

    def _update(self, next: list[dict[str, Any]]) -> None:
        """Reconcile the children with a new list.

        Args:
            next: the new declarations.
        """
        # Previous declarations by identifier.
        prev = {entry["id"]: entry for entry in self.config}
        self.config = next
        self._revision += 1
        for entry in next:
            # Existing child.
            fiber = self._children.get(entry["id"])
            if fiber is None:
                self._children[entry["id"]] = self._create(entry)
            elif not deep_equal(prev.get(entry["id"]), entry):
                fiber.update(entry)
        # Identifiers that remain.
        ids = {entry["id"] for entry in next}
        for id in [id for id in self._children if id not in ids]:
            # Child to remove.
            fiber = self._children.pop(id)
            fiber.dispose()
            # Settles once the child has unloaded.
            task = spawn(fiber.settle())
            if not task.done():
                self._dying.add(task)
                task.add_done_callback(self._dying.discard)

    def _create(self, entry: dict[str, Any]) -> Fiber:
        """Create a child.

        Args:
            entry: declaration of the child.
        """
        # Identifier of the child.
        id = entry["id"]

        def commit(fiber: Fiber, config: dict[str, Any]) -> None:
            """Record a declaration that the child changed by itself.

            Args:
                fiber: fiber of the child.
                config: its new declaration.
            """
            # A child that has been removed or replaced is not written back.
            if self._children.get(id) is not fiber:
                return
            # Position of the child.
            index = next((index for index, item in enumerate(self.config) if item["id"] == id), None)
            if index is None or self.config[index] is config:
                return
            self.config[index] = config
            self._revision += 1
            # Fiber of the group, whose raw configuration follows the change.
            owner = self.ctx.fiber
            # Unevaluated declarations of the other children are kept.
            raw = owner.config
            if isinstance(raw, list):
                owner.config = [*raw[:index], config, *raw[index + 1 :]]
            elif isinstance(raw, RawValue):
                owner.config = RawValue(list(self.config))
            else:
                owner.config = list(self.config)

        return self.ctx.use(Spec, entry, FiberOptions(commit=commit, get_stack=self.ctx.fiber.options.get_stack))

    def resolve(self, id: str) -> Spec | None:
        """Return the running declaration with an identifier.

        Args:
            id: identifier of the child.
        """
        # Spec fiber of the child.
        fiber = self._children.get(id)
        return None if fiber is None else fiber.snapshot.value

    async def settle(self) -> None:
        """Wait until every child has settled, and raise their errors as an `ExceptionGroup`."""

        async def settle_child(child: Fiber) -> None:
            """Wait for a child and its component.

            Args:
                child: spec fiber of the child.
            """
            await (await child)

        # Fiber of the group.
        fiber = self.ctx.fiber
        while True:
            if fiber.inertia is not None:
                await fiber.inertia
                continue
            if self._dying:
                await asyncio.wait(self._dying)
                continue
            # State before waiting.
            revision = self._revision
            children = list(self._children.values())
            # Outcome of each child.
            results = await asyncio.gather(*map(settle_child, children), return_exceptions=True)
            if fiber.inertia is not None or self._revision != revision:
                continue
            # Errors of the children.
            errors = [result for result in results if isinstance(result, BaseException)]
            if errors:
                raise BaseExceptionGroup(f"{len(errors)} of {len(children)} specs failed", errors)
            return
