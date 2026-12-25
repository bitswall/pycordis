"""The commands `pycordis skill`."""

from __future__ import annotations

import functools
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pycordis import Component, Context, Result
from pycordis_cli import Argv, CliSyntaxError, Input, measure, pad
from pycordis_i18n import Pack, Text, Translator
from pycordis_market import MarketError
from pycordis_market.listing import clean
from pycordis_package_manager import RunError

from . import __version__, copies
from .skill import MAIN, Skill, SkillError, find_folders, read_skills
from .skills import BUILTIN

# Texts of this package.
TEXTS = Pack(__file__)
# Answers that count as consent.
_YES = ("y", "yes", "是")


class CommandsSchema:
    """Validator of the options of `SkillCommands`."""

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options.

        Args:
            value: raw options.
        """
        # Directories in which AI programs look for skills.
        directories = value.get("directories") if isinstance(value, dict) else None
        if not isinstance(directories, list) or not directories or not all(isinstance(item, str) and item for item in directories):
            return Result(issues=[{"message": "directories must be a list of paths", "path": ("directories",)}])
        # Unknown options.
        unknown = [key for key in value if key != "directories"]
        if unknown:
            return Result(issues=[{"message": f'unknown key "{key}"', "path": (key,)} for key in unknown])
        return Result(value)


def _input(question: str) -> str:
    """Read an answer from the terminal.

    Args:
        question: text shown before the answer.
    """
    return input(question)


def _confirm(t: Translator, question: str) -> bool:
    """Ask for consent.

    Args:
        t: returns the texts of this package.
        question: a question to answer with yes or no.
    """
    try:
        return _input(t("answer", question=question)).strip().lower() in _YES
    except (EOFError, RuntimeError):
        raise CliSyntaxError(t("no_terminal")) from None


def _describe_source(source: str, version: str) -> str:
    """Return the name and the version of a plugin.

    Args:
        source: name of the plugin.
        version: its version, which may be unknown.
    """
    return clean(f"{source} {version}".strip())


def _apply(ctx: Context, config: dict[str, Any]) -> None:
    """Register the commands.

    Args:
        ctx: context of the component.
        config: `directories`, a list of paths in the project. Skills are copied to the first one.
    """
    # Returns the texts of this package.
    t = TEXTS.bind(ctx)

    async def collect() -> dict[str, Skill]:
        """Return the skills of pycordis and of the installed plugins by name, and print the problems."""
        # Skills and mistakes; pycordis comes first, so that no plugin can replace its skills.
        skills, problems = read_skills(BUILTIN, "pycordis-skills", __version__)
        for package in await ctx.std.market.plugins():
            for folder in find_folders(package):
                # Skills of this plugin.
                more, mistakes = read_skills(folder, package.name, package.version)
                skills += more
                problems += mistakes
        # The result.
        found: dict[str, Skill] = {}
        for skill in skills:
            if found.setdefault(skill.name, skill) is not skill:
                problems.append(t("duplicate", name=skill.name, source=skill.source, other=found[skill.name].source))
        for problem in problems:
            print(t("skipped", problem=clean(problem)), file=sys.stderr)
        return found

    def get_directory(argv: Argv) -> str:
        """Return the directory for the copies.

        Args:
            argv: parsed input.
        """
        return argv.options.get("to") or config["directories"][0]

    def name_state(state: str) -> str:
        """Return the text for the state of a copy.

        Args:
            state: state, see `Copy`.
        """
        return {
            "current": t("state.current"), "outdated": t("state.outdated"), "changed": t("state.changed"),
            "unknown": t("state.unknown"), "foreign": t("state.foreign"),
        }[state]  # fmt: skip

    async def show(argv: Argv) -> str:
        """Print all skills, and where they are installed.

        Args:
            argv: parsed input.
        """
        # Skills that can be installed.
        skills = await collect()
        # Names of these skills, and of copies whose plugin is gone.
        names = sorted({*skills, *(name for directory in config["directories"] for name in copies.find(Path(directory)))})
        # Name, plugin, places, and description of each skill.
        rows = []
        for name in names:
            # The skill, unless it is only a copy.
            skill = skills.get(name)
            # Origin, which the copy knows if the plugin is gone.
            source = _describe_source(skill.source, skill.version) if skill else ""
            # Where it is installed.
            places = []
            for directory in config["directories"]:
                # Copy in this directory.
                copy = copies.inspect(Path(directory), name, skill)
                if copy.state != "missing":
                    places.append(f"{directory} ({name_state(copy.state)})")
                    source = source or _describe_source(copy.source, copy.version)
            rows.append((clean(name), source, ", ".join(places) or t("state.missing"), clean(skill.description) if skill else ""))
        # Widths of the first two columns.
        widths = [max(measure(row[column]) for row in rows) for column in (0, 1)]
        return "\n".join(
            f"{pad(name, widths[0])}  {pad(source, widths[1])}  {places}" + (f"\n    {description}" if description else "")
            for name, source, places, description in rows
        )

    async def install(argv: Argv, name: str | None = None) -> str | None:
        """Copy skills into the project after asking.

        Args:
            argv: parsed input.
            name: name of the only skill to copy.
        """
        # Skills that can be installed.
        skills = await collect()
        if name is not None and name not in skills:
            raise CliSyntaxError(t("no_skill", name=name))
        # Skills to copy.
        chosen = list(skills.values()) if name is None else [skills[name]]
        # Directory as it was entered, and its path.
        shown = get_directory(argv)
        directory = Path(shown)
        # Skills to copy at once, those whose copy was changed, and names of those that cannot be copied.
        ready, changed, foreign = [], [], []
        for skill in chosen:
            # Copy that is already there.
            state = copies.inspect(directory, skill.name, skill).state
            if state == "current":
                print(t("install.current", name=skill.name, directory=shown))
            elif state == "foreign":
                foreign.append(skill.name)
            else:
                (changed if state == "changed" else ready).append(skill)
        for skill in [*ready, *changed]:
            print(f"{skill.name} ({_describe_source(skill.source, skill.version)})\n    {clean(skill.description)}")
            # Files besides the instructions, among which there may be scripts.
            files = [clean(path) for path in skill.files if path != MAIN]
            if files:
                print(f"    {t("install.files", files=", ".join(files))}")
        # Whether something may be copied without a further question.
        yes = bool(argv.options.get("yes"))
        if ready:
            print(t("install.warning"))
            if not yes and not _confirm(t, t("install.confirm", directory=shown)):
                return t("unchanged")
        for skill in ready:
            copies.install(directory, skill)
            print(t("install.done", name=skill.name, directory=shown))
        # Messages about skills that were left alone.
        problems = [t("foreign", name=item, directory=shown) for item in foreign]
        for skill in changed:
            if yes:
                problems.append(t("changed", name=skill.name, directory=shown))
            elif _confirm(t, t("install.replace", name=skill.name, directory=shown)):
                copies.install(directory, skill)
                print(t("install.done", name=skill.name, directory=shown))
        if problems:
            raise CliSyntaxError("\n".join(problems))
        return None

    async def remove(argv: Argv, name: str) -> str:
        """Remove a copy after asking.

        Args:
            argv: parsed input.
            name: name of the skill.
        """
        # Directory as it was entered, and its path.
        shown = get_directory(argv)
        directory = Path(shown)
        # State of the copy; only names of directories inside the given one are accepted.
        state = copies.inspect(directory, name, None).state if name in copies.find(directory) else "missing"
        if state == "missing":
            # A skill from elsewhere has another message.
            exists = Path(name).name == name and (directory / name).is_dir()
            raise CliSyntaxError(t("foreign", name=name, directory=shown) if exists else t("no_copy", name=name, directory=shown))
        # Whether the option `--yes` was given.
        yes = bool(argv.options.get("yes"))
        if state == "changed" and yes:
            raise CliSyntaxError(t("changed", name=name, directory=shown))
        # What the user has to agree to.
        question = t("remove.changed", name=name, directory=shown) if state == "changed" else t("remove.confirm", name=name, directory=shown)
        if not yes and not _confirm(t, question):
            return t("unchanged")
        copies.remove(directory, name)
        return t("remove.done", name=name, directory=shown)

    def action(function: Callable[..., Awaitable[str | None]]) -> Callable[..., Awaitable[str | None]]:
        """Show expected errors without a traceback.

        Args:
            function: the action of a command.
        """

        @functools.wraps(function)
        async def run(*args: Any) -> str | None:
            """Run the action.

            Args:
                args: parsed input and arguments.
            """
            try:
                return await function(*args)
            except (MarketError, RunError, SkillError, OSError) as error:
                raise CliSyntaxError(str(error)) from error

        return run

    # Command without a name of its own, which shows the others.
    parent = ctx.std.cli.command("skill", t.lazy("skill.description"))
    parent.action(lambda argv: ctx.std.cli.execute(Input.Argv(["help", "skill"])))
    # Declaration, description and action of each command.
    commands: list[tuple[str, Text, Callable[..., Awaitable[str | None]]]] = [
        ("list", t.lazy("list.description"), show),
        ("install [name]", t.lazy("install.description"), install),
        ("remove <name>", t.lazy("remove.description"), remove),
    ]
    for declaration, description, function in commands:
        # The command.
        command = ctx.std.cli.command(f"skill.{declaration}", description)
        if function is not show:
            command.option("-t, --to <directory>", t.lazy("option.to"), default=None)
            command.option("-y, --yes", t.lazy("option.yes"))
        command.action(action(function))


# The component.
SkillCommands = Component.define(_apply, name="skill-commands", inject=["std:cli", "std:market"], Config=CommandsSchema)
