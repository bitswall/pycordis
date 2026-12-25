"""The programs that install packages, in place of upstream `packages/package-manager/src/agent.ts`."""

from __future__ import annotations

import importlib.metadata
import importlib.util  # checks for pip
import json
import re
import shutil
import sys
import tomllib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from .manifest import LATEST, apply_changes, read_names

# Normalized names and specs.
Changes = Sequence[tuple[str, "str | None"]]
# Runs a command in the project: `(command, env)`.
Run = Callable[..., Awaitable[str]]


@dataclass(frozen=True, slots=True)
class AgentInfo:
    """The program that installs the packages of a project."""

    # `pip` or `uv`.
    name: str
    # Version of the program.
    version: str
    # Command that starts it.
    command: tuple[str, ...]


def _is_exact(spec: str) -> bool:
    """Return whether a spec allows a single version, or is an address.

    Args:
        spec: normalized spec.
    """
    return spec.startswith("@") or (spec.startswith("==") and "*" not in spec and "," not in spec)


class PipAgent:
    """Installs the packages of `requirements.txt` with pip."""

    def __init__(self, root: Path, python: str, run: Run) -> None:
        """Create the agent of a project.

        Args:
            root: directory of the project.
            python: interpreter whose packages are managed.
            run: runs a command in the project.
        """
        if importlib.util.find_spec("pip") is None:
            raise RuntimeError(f"pip is not installed for {sys.executable}, run: {sys.executable} -m ensurepip")
        # Command shared by all operations.
        command = (sys.executable, "-m", "pip")
        if python != sys.executable:
            command += ("--python", python)
        # Description of pip.
        self.info = AgentInfo("pip", importlib.metadata.version("pip"), command)
        # File that lists the packages.
        self.manifest = root / "requirements.txt"
        # Files that are restored after a failure.
        self.files = [self.manifest]
        self._run = run

    def declared(self) -> set[str]:
        """Return the normalized names of the packages in `requirements.txt`."""
        return read_names(self.manifest.read_text(encoding="utf-8")) if self.manifest.exists() else set()

    async def _plan(self, folder: Path, args: Sequence[str]) -> list[dict[str, Any]]:
        """Return the metadata of the packages that an installation would add or replace.

        Args:
            folder: directory for temporary files.
            args: arguments of `pip install`.
        """
        # File that receives the plan.
        report = folder / "report.json"
        await self._run([*self.info.command, "install", "--dry-run", "--report", str(report), *args])
        return [item["metadata"] for item in json.loads(report.read_text(encoding="utf-8"))["install"]]

    async def resolve(self, changes: Changes, folder: Path, options: Sequence[str]) -> Changes:
        """Replace the versions that are not exact with the newest suitable ones.

        Args:
            changes: requested changes.
            folder: directory for temporary files.
            options: options of the installation.
        """
        # Requirements to look up.
        requests = [f"{name}{'' if spec == LATEST else spec}" for name, spec in changes if spec and not _is_exact(spec)]
        if not requests:
            return changes
        # Metadata of the chosen versions.
        found = await self._plan(folder, ["--no-deps", "--ignore-installed", *options, *requests])
        # Chosen version by name.
        chosen = {canonicalize_name(item["name"]): f"=={item['version']}" for item in found}
        return [(name, chosen.get(name, spec) if spec else spec) for name, spec in changes]

    async def plan(self, changes: Changes, folder: Path, options: Sequence[str]) -> set[str]:
        """Write the changes to `requirements.txt`, and return the packages that will be added or replaced.

        Args:
            changes: changes with exact versions.
            folder: directory for temporary files.
            options: options of the installation.
        """
        # Current text, whose line endings are kept.
        text = self.manifest.read_bytes().decode("utf-8") if self.manifest.exists() else ""
        # Text after the changes.
        result = apply_changes(text, changes)
        if result != text:
            self.manifest.write_bytes(result.encode("utf-8"))
        if not self._has_requirements():
            return set()
        # Packages that do not match the file yet.
        found = await self._plan(folder, [*options, "-r", str(self.manifest)])
        return {canonicalize_name(item["name"]) for item in found}

    def _has_requirements(self) -> bool:
        """Return whether `requirements.txt` lists anything, since pip rejects an empty list."""
        return self.manifest.exists() and bool(re.search(r"(?m)^\s*[^\s#]", self.manifest.read_text(encoding="utf-8")))

    async def install(self, removed: Sequence[str], touched: set[str], options: Sequence[str]) -> None:
        """Bring the environment in line with `requirements.txt`.

        Args:
            removed: installed packages that are not listed anymore.
            touched: packages to add or replace, see `plan()`.
            options: options of the installation.
        """
        if removed:
            await self.uninstall(removed)
        # A removed package may still be required by a listed one.
        if touched or (removed and self._has_requirements()):
            await self._run([*self.info.command, "install", *options, "-r", str(self.manifest)])

    async def uninstall(self, names: Sequence[str]) -> None:
        """Remove packages from the environment.

        Args:
            names: installed packages.
        """
        await self._run([*self.info.command, "uninstall", "-y", *names])

    @staticmethod
    def options(allow_source: bool) -> list[str]:
        """Return the options of an installation.

        Args:
            allow_source: whether packages may be built from source.
        """
        return [] if allow_source else ["--only-binary", ":all:"]


class UvAgent:
    """Installs the packages of `pyproject.toml` and `uv.lock` with uv."""

    def __init__(self, root: Path, python: str, run: Run, version: str, executable: str) -> None:
        """Create the agent of a project.

        Args:
            root: directory of the project.
            python: interpreter whose packages are managed.
            run: runs a command in the project.
            version: version of uv.
            executable: path of uv.
        """
        # Description of uv.
        self.info = AgentInfo("uv", version, (executable,))
        # Files that are restored after a failure.
        self.files = [root / "pyproject.toml", root / "uv.lock"]
        self._python = python
        self._run = run

    def declared(self) -> set[str]:
        """Return the normalized names of the packages in `pyproject.toml`."""
        # Metadata of the project.
        project = tomllib.loads(self.files[0].read_text(encoding="utf-8")).get("project", {})
        return {canonicalize_name(Requirement(line).name) for line in project.get("dependencies", ())}

    async def _project(self, *args: str) -> None:
        """Run a command of uv that concerns the project.

        Args:
            args: arguments of uv.
        """
        # uv would create a new environment without these settings.
        env = {"UV_PROJECT_ENVIRONMENT": str(Path(self._python).parent.parent)}
        await self._run([*self.info.command, *args, "--python", self._python], env=env)

    async def resolve(self, changes: Changes, folder: Path, options: Sequence[str]) -> Changes:
        """Replace the versions that are not exact with the newest suitable ones.

        Args:
            changes: requested changes.
            folder: directory for temporary files.
            options: options of the installation.
        """
        # Requirements to look up.
        requests = [f"{name}{'' if spec == LATEST else spec}\n" for name, spec in changes if spec and not _is_exact(spec)]
        if not requests:
            return changes
        # Files with the question and the answer.
        source, target = folder / "requests.in", folder / "versions.txt"
        source.write_text("".join(requests), encoding="utf-8")
        await self._run([
            *self.info.command, "pip", "compile", str(source), "-o", str(target), "--no-deps", "--no-header",
            "--no-annotate", "--python", self._python, *options,
        ])  # fmt: skip
        # Chosen versions.
        found = [Requirement(line) for line in target.read_text(encoding="utf-8").splitlines() if line.strip()]
        chosen = {canonicalize_name(item.name): str(item.specifier) for item in found}
        return [(name, chosen.get(name, spec) if spec else spec) for name, spec in changes]

    async def plan(self, changes: Changes, folder: Path, options: Sequence[str]) -> set[str]:
        """Write the changes to the project, and return the packages that will be added or replaced.

        Args:
            changes: changes with exact versions.
            folder: directory for temporary files.
            options: options of the installation.
        """
        # Packages to remove and to add.
        removed = [name for name, spec in changes if spec is None]
        added = [f"{name}{' ' if spec.startswith('@') else ''}{spec}" for name, spec in changes if spec is not None]
        if removed:
            await self._project("remove", "--no-sync", *removed)
        if added:
            await self._project("add", "--no-sync", *options, *added)
        # Exact versions of all packages of the project.
        target = folder / "locked.txt"
        await self._project("export", "--frozen", "--no-hashes", "--no-emit-project", "--no-header", "-o", str(target))
        # Names of these packages.
        names = re.findall(r"(?m)^([A-Za-z0-9][\w.-]*)", target.read_text(encoding="utf-8"))
        return {canonicalize_name(name) for name in names}

    async def install(self, removed: Sequence[str], touched: set[str], options: Sequence[str]) -> None:
        """Bring the environment in line with `uv.lock`.

        Args:
            removed: installed packages that are not listed anymore.
            touched: packages to add or replace, see `plan()`.
            options: options of the installation.
        """
        if removed:
            await self.uninstall(removed)
        # Packages that uv does not know are kept.
        await self._project("sync", "--inexact", "--frozen", *options)

    async def uninstall(self, names: Sequence[str]) -> None:
        """Remove packages from the environment.

        Args:
            names: installed packages.
        """
        await self._run([*self.info.command, "pip", "uninstall", "--python", self._python, *names])

    @staticmethod
    def options(allow_source: bool) -> list[str]:
        """Return the options of an installation.

        Args:
            allow_source: whether packages may be built from source.
        """
        return [] if allow_source else ["--no-build"]


async def detect_agent(base_dir: Path, python: str, run: Run) -> PipAgent | UvAgent:
    """Return the program that manages a project: uv if the project has a `uv.lock`, and pip otherwise.

    Args:
        base_dir: directory of the config file.
        python: interpreter whose packages are managed.
        run: runs a command in the project.
    """
    # Nearest directory of a project of uv.
    root = next((path for path in (base_dir, *base_dir.parents) if (path / "uv.lock").exists()), None)
    if root is None:
        return PipAgent(base_dir, python, run)
    # Path of uv.
    executable = shutil.which("uv")
    if executable is None:
        raise RuntimeError(f"{root} is managed by uv, which is not found in PATH")
    if not (Path(python).parent.parent / "pyvenv.cfg").exists():
        raise RuntimeError(f"{root} is managed by uv, but {python} does not belong to a virtual environment")
    # Version in the form `uv 1.2.3 (...)`.
    version = (await run([executable, "--version"])).split()[1]
    return UvAgent(root, python, run, version, executable)
