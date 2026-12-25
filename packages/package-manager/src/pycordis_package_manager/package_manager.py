"""The service `std:package_manager`, ported from upstream `packages/package-manager/src/index.ts`."""

from __future__ import annotations

import asyncio
import importlib  # makes new packages importable
import json
import logging
import shutil
import sys
import sysconfig
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pycordis import Context, Result, Service

from .agent import AgentInfo, Changes, PipAgent, UvAgent, detect_agent
from .backup import FileBackup, PackageBackup
from .manifest import DependencyChanges, normalize_changes
from .process import create_env, run, settle
from .state import InstallState, PackageChange, PackageState, diff_state, find_conflicts, read_state

# Receives the output of pip and uv, unless the application has a logging service.
logger = logging.getLogger("pycordis.package-manager")

# Prints the package directories of an interpreter.
_PATHS = "import json, sysconfig; print(json.dumps([sysconfig.get_path('purelib'), sysconfig.get_path('platlib')]))"


@dataclass(slots=True)
class InstallResult:
    """What an installation changed."""

    # Program that performed it.
    agent: AgentInfo
    # New packages, including those required by others.
    added: list[PackageChange] = field(default_factory=list)
    # Packages that are gone.
    removed: list[PackageChange] = field(default_factory=list)
    # Packages with another version or content. Modules that are already loaded stay as they are.
    updated: list[PackageChange] = field(default_factory=list)


class PackageManagerSchema:
    """Validator of the options of `PackageManager`."""

    # Defaults of the options.
    defaults = {"base_dir": None, "python": None, "timeout": 600, "allow_source": True}
    # Description and type of each option.
    fields = {
        "base_dir": ("a string", lambda value: isinstance(value, str)),
        "python": ("a string", lambda value: isinstance(value, str)),
        "timeout": ("a positive number", lambda value: type(value) in (int, float) and value > 0),
        "allow_source": ("a boolean", lambda value: isinstance(value, bool)),
    }

    @staticmethod
    def validate(value: Any) -> Result:
        """Validate the options and add the defaults.

        Args:
            value: raw options, all of which may be omitted.
        """
        if value is not None and not isinstance(value, dict):
            return Result(issues=[{"message": "expect a map of options", "path": ()}])
        # Options that are given.
        options = {key: item for key, item in (value or {}).items() if item is not None}
        # Problems found so far.
        issues = []
        for key, item in options.items():
            if key not in PackageManagerSchema.fields:
                issues.append({"message": f'unknown key "{key}"', "path": (key,)})
            elif not PackageManagerSchema.fields[key][1](item):
                issues.append({"message": f"{key} must be {PackageManagerSchema.fields[key][0]}", "path": (key,)})
        return Result(issues=issues) if issues else Result({**PackageManagerSchema.defaults, **options})


class PackageManager(Service):
    """Installs, updates and removes packages, as the service `std:package_manager`.

    Options:

    - `base_dir`: directory of the project, by default the working directory;
    - `python`: interpreter whose packages are managed, by default the running one;
    - `timeout`: seconds without output after which pip or uv is terminated, 600 by default;
    - `allow_source`: whether packages may be built from source, which runs their code; `True` by default.
    """

    # Validator of the options.
    Config = PackageManagerSchema

    def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
        """Provide the service.

        Args:
            ctx: context of the component.
            config: options, see the class.
        """
        super().__init__(ctx, "std:package_manager")
        self.config = config
        # Directory of the project.
        self.base_dir = Path(config["base_dir"] or ".").absolute()
        # Interpreter whose packages are managed.
        self.python: str = config["python"] or sys.executable
        # Lets operations run one at a time.
        self._lock = asyncio.Lock()
        # Package directories of the interpreter, once known.
        self._paths: list[str] | None = None

    def __cordis_init__(self) -> Any:
        """Let the application wait for a running operation before it ends."""

        async def finish() -> None:
            """Wait for the operations that have started."""
            async with self._lock:
                pass

        return finish

    def _log(self, text: str) -> None:
        """Log a part of the output of pip or uv.

        Args:
            text: the output.
        """
        # Logging service of the application, if there is one.
        service = self.ctx[Context.root].get("std:logger")
        (logger if service is None else service("package-manager")).debug("%s", text.rstrip())

    async def _run(self, command: Sequence[str], env: Mapping[str, str] | None = None) -> str:
        """Run a command in the project, and return its output.

        Args:
            command: program and its arguments.
            env: additional environment variables.
        """
        return await run(
            command, cwd=self.base_dir, env={**create_env(), **(env or {})},
            timeout=self.config["timeout"], on_output=self._log,
        )  # fmt: skip

    async def _read(self) -> dict[str, PackageState]:
        """Read the installed packages."""
        if self._paths is None:
            if self.python == sys.executable:
                self._paths = [sysconfig.get_path("purelib"), sysconfig.get_path("platlib")]
            else:
                self._paths = json.loads(await self._run([self.python, "-I", "-c", _PATHS]))
        # Python remembers the contents of directories.
        importlib.invalidate_caches()
        return await asyncio.to_thread(read_state, self._paths)

    def _leftovers(self) -> set[Path]:
        """Return the directories that remain if pip is interrupted: moved old packages, and new ones without metadata."""
        # Package directories.
        folders = [Path(folder) for folder in self._paths or ()]
        moved = {path for folder in folders for path in folder.glob("~*") if path.is_dir()}
        return moved | {
            path for folder in folders for path in folder.glob("*.dist-info")
            if path.is_dir() and not (path / "METADATA").is_file()
        }  # fmt: skip

    async def agent(self) -> AgentInfo:
        """Return the program that manages the packages of the project."""
        return (await detect_agent(self.base_dir, self.python, self._run)).info

    async def installed(self) -> dict[str, PackageState]:
        """Return the installed packages by normalized name."""
        return await self._read()

    async def declared(self) -> set[str]:
        """Return the normalized names of the packages that the project itself lists."""
        return (await detect_agent(self.base_dir, self.python, self._run)).declared()

    async def install(
        self,
        changes: DependencyChanges,
        *,
        allow_source: bool | None = None,
        on_step: Callable[[str], Any] = lambda step: None,
    ) -> InstallResult:
        """Change packages, and record them in `requirements.txt` with their exact versions.

        Concurrent calls run one after another. If the installation fails, if
        installed packages do not fit together afterwards, or if the call is
        cancelled, the previous files and packages are restored.

        Args:
            changes: names with a version such as `==1.0`, `latest`, an address
                such as `@ https://...`, or `None` to remove the package.
            allow_source: replaces the option `allow_source` for this call.
            on_step: called with the name of each step: `wait` for other operations, `plan`,
                `save`, `install`, `check`, and `restore` after a failure.
        """
        # Validated changes.
        entries = normalize_changes(changes)
        if self._lock.locked():
            on_step("wait")
        async with self._lock:
            return await self._install(entries, self.config["allow_source"] if allow_source is None else allow_source, on_step)

    async def _install(self, changes: Changes, allow_source: bool, on_step: Callable[[str], Any]) -> InstallResult:
        """Perform one operation, see `install()`.

        Args:
            changes: normalized changes.
            allow_source: whether packages may be built from source.
            on_step: called with the name of each step.
        """
        on_step("plan")
        # Program that installs the packages, and its options.
        agent = await detect_agent(self.base_dir, self.python, self._run)
        options = agent.options(allow_source)
        # State to compare with, and to return to, and the remains of earlier failures.
        before = await self._read()
        files = FileBackup(agent.files)
        leftovers = self._leftovers()
        with tempfile.TemporaryDirectory(prefix="pycordis-", ignore_cleanup_errors=True) as directory:
            # Directory of the temporary files, and the one of the copied packages.
            folder = Path(directory)
            (folder / "packages").mkdir()
            # Copies of the affected packages.
            packages = PackageBackup(folder / "packages")
            try:
                # Changes with exact versions.
                exact = await agent.resolve(changes, folder, options)
                touched = await agent.plan(exact, folder, options)
                # Installed packages that are not needed anymore.
                removed = [name for name, spec in exact if spec is None and name in before]
                on_step("save")
                for name in {*touched, *removed} & set(before):
                    await settle(asyncio.to_thread(packages.add, before[name]))
                on_step("install")
                await agent.install(removed, touched, options)
                on_step("check")
                # State after the operation.
                after = await self._read()
                # Requirements that were met before.
                broken = {**find_conflicts(after)}
                for key in find_conflicts(before):
                    broken.pop(key, None)
                if broken:
                    raise RuntimeError("the packages do not fit together:\n" + "\n".join(broken.values()))
            except BaseException as error:
                on_step("restore")
                await self._recover(agent, before, files, packages, leftovers, error)
                raise
        return self._describe(agent.info, before, after, touched)

    async def _recover(
        self,
        agent: PipAgent | UvAgent,
        before: InstallState,
        files: FileBackup,
        packages: PackageBackup,
        leftovers: set[Path],
        reason: BaseException,
    ) -> None:
        """Return to the state before a failed operation, which cannot be cancelled.

        Args:
            agent: program that performed the operation.
            before: installed packages before the operation.
            files: previous contents of the project files.
            packages: previous contents of the affected packages.
            leftovers: directories left by earlier operations, which are not touched.
            reason: error of the operation.
        """

        async def restore() -> None:
            """Restore the files, then the packages."""
            files.restore()
            # Packages in another state than before.
            changes = diff_state(before, await self._read())
            # New packages, and new versions of old ones.
            wrong = [change.name for change in changes if change.after is not None]
            if wrong:
                await agent.uninstall(wrong)
            await asyncio.to_thread(packages.restore)
            for path in self._leftovers() - leftovers:
                await asyncio.to_thread(shutil.rmtree, path, ignore_errors=True)
            # Packages that could not be restored.
            left = diff_state(before, await self._read())
            if left:
                raise RuntimeError(f"could not restore {', '.join(change.name for change in left)}")

        try:
            await settle(restore())
        except Exception as error:
            raise ExceptionGroup(
                "the installation failed, and the previous packages could not be restored",
                [reason if isinstance(reason, Exception) else RuntimeError("the installation was cancelled"), error],
            ) from None

    @staticmethod
    def _describe(agent: AgentInfo, before: InstallState, after: InstallState, touched: set[str]) -> InstallResult:
        """Return the difference of two states.

        Args:
            agent: program that performed the operation.
            before: installed packages before the operation.
            after: installed packages after the operation.
            touched: packages that were installed again.
        """
        # The resulting lists.
        result = InstallResult(agent)
        for change in diff_state(before, after, touched):
            if change.before is None:
                result.added.append(change)
            elif change.after is None:
                result.removed.append(change)
            else:
                result.updated.append(change)
        return result
