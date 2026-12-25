"""The service `std:skills`."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from pycordis import Context, EventEmitter, Service

from .skill import Skill, read_skills

# Receives the mistakes in skills.
logger = logging.getLogger("pycordis.skills")
# Skills of this package.
BUILTIN = Path(__file__).with_name("skills")


class Skills(Service):
    """Collects the skills of plugins, as the service `std:skills`. `pycordis mcp` offers them to AI programs.

    The event `change` is emitted when a skill was added or removed.
    """

    def __init__(self, ctx: Context, config: None = None) -> None:
        """Provide the service, with the skills of this package.

        Args:
            ctx: context of the component.
            config: not used.
        """
        super().__init__(ctx, "std:skills")
        # Skills by name.
        self._skills: dict[str, Skill] = {}
        # Listeners of `change`.
        self._events = EventEmitter(ctx, label="ctx.std.skills")
        self.add(BUILTIN, "pycordis-skills")

    def add(self, folder: str | Path, source: str | None = None) -> None:
        """Offer the skills in a directory until the calling component unloads.

        A skill with a mistake, or with a name that is already in use, is skipped and logged.

        Args:
            folder: directory that contains the directories of the skills, usually
                `Path(__file__).with_name("skills")`.
            source: name of the plugin, by default the name of the directory around `folder`.

        Raises:
            FileNotFoundError: if the directory does not exist. It may be missing in the package.
        """
        folder = Path(folder).absolute()
        # Correct skills, and mistakes in others.
        skills, problems = read_skills(folder, source or folder.parent.name)
        for problem in problems:
            logger.warning("skipped a skill: %s", problem)

        def setup() -> Callable[[], None]:
            """Add the skills, and return the inverse."""
            # Skills of this call.
            added = []
            for skill in skills:
                if skill.name in self._skills:
                    logger.warning(
                        'skipped the skill "%s" of %s, since %s has one with this name',
                        skill.name, skill.source, self._skills[skill.name].source,
                    )  # fmt: skip
                    continue
                self._skills[skill.name] = skill
                added.append(skill.name)

            def remove() -> None:
                """Remove these skills."""
                for name in added:
                    del self._skills[name]
                if added:
                    self._emit_change()

            if added:
                self._emit_change()
            return remove

        self.ctx.effect(setup, f"ctx.std.skills.add({folder})")

    def _emit_change(self) -> None:
        """Tell the listeners that the skills have changed. Their errors do not affect the owner of the skills."""
        try:
            self._events.emit("change")
        except Exception:
            logger.exception("a listener for changes of the skills failed")

    def list(self) -> list[Skill]:
        """Return all skills, sorted by name."""
        return [self._skills[name] for name in sorted(self._skills)]

    def get(self, name: str) -> Skill | None:
        """Return a skill, or `None` if there is none with this name.

        Args:
            name: name of the skill.
        """
        return self._skills.get(name)


EventEmitter.mixin(Skills, "_events", ["on"])
