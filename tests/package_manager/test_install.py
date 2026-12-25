"""Tests of the service `std:package_manager`, ported from upstream `index.spec.ts`."""

import asyncio
import shutil

import pytest
from packages import add_source, add_wheel, create_environment
from pycordis import Context, ValidationError, unwrap
from pycordis_package_manager import PackageManager
from pycordis_package_manager.state import read_state

# Seconds allowed for one test, which runs pip several times.
TEST_TIMEOUT = 180


class Project:
    """A project with its own environment, whose packages come from a local folder."""

    def __init__(self, folder, monkeypatch):
        """Create the project below `folder`."""
        self.index = folder / "index"
        self.root = folder / "project"
        self.index.mkdir()
        self.root.mkdir()
        self.python, self.site = create_environment(folder / "env")
        for name in ("PIP_NO_INDEX", "UV_NO_INDEX"):
            monkeypatch.setenv(name, "1")
        monkeypatch.setenv("PIP_FIND_LINKS", str(self.index))
        monkeypatch.setenv("UV_FIND_LINKS", str(self.index))

    @property
    def manifest(self):
        """The file `requirements.txt`."""
        return self.root / "requirements.txt"

    async def service(self, **config):
        """Load the service in a new application."""
        root = Context()
        await root.use(PackageManager, {"base_dir": str(self.root), "python": str(self.python), **config})
        return root["std:package_manager"]

    def snapshot(self):
        """Return the contents of the environment, without bytecode."""
        files = [path for path in self.site.rglob("*") if path.is_file() and "__pycache__" not in path.parts]
        return {path.relative_to(self.site).as_posix(): path.read_bytes() for path in files}


@pytest.fixture
def project(tmp_path, monkeypatch):
    """Create a project with some available packages."""
    project = Project(tmp_path, monkeypatch)
    add_wheel(project.index, "alpha", "1.0", ["shared>=1"])
    add_wheel(project.index, "alpha", "2.0", ["shared>=2"])
    add_wheel(project.index, "beta", "1.0", ["shared<2"])
    add_wheel(project.index, "shared", "1.0")
    add_wheel(project.index, "shared", "2.0")
    return project


def versions(changes):
    """Return the names and the versions of some changes."""
    return {item.name: (item.before and item.before.version, item.after and item.after.version) for item in changes}


async def test_adds_updates_and_removes(project):
    """Every step changes the environment and the file, and reports what it did."""
    service = await project.service()
    assert (await service.agent()).name == "pip"
    result = await service.install({"alpha": "==1.0"})
    assert versions(result.added) == {"alpha": (None, "1.0"), "shared": (None, "2.0")}
    assert not result.updated and not result.removed
    project.manifest.write_text("# mine\n" + project.manifest.read_text())
    assert await service.declared() == {"alpha"}
    result = await service.install({"alpha": "latest"})
    assert versions(result.updated) == {"alpha": ("1.0", "2.0")} and not result.added
    assert project.manifest.read_text() == "# mine\nalpha==2.0\n"
    assert (project.site / "alpha.py").read_text() == "VERSION = '2.0'\n"
    assert {name: item.version for name, item in (await service.installed()).items()} == {"alpha": "2.0", "shared": "2.0"}
    result = await service.install({"alpha": None})
    assert versions(result.removed) == {"alpha": ("2.0", None)}
    assert project.manifest.read_text() == "# mine\n"


async def test_range_is_pinned(project):
    """The file names the exact version that was chosen."""
    service = await project.service()
    await service.install({"alpha": "<2"})
    assert project.manifest.read_text() == "alpha==1.0\n"


async def test_conflict_changes_nothing(project):
    """Packages that do not fit together leave the project as it was."""
    service = await project.service()
    await service.install({"beta": "latest"})
    before = project.snapshot()
    with pytest.raises(Exception, match="(?s)shared"):
        await service.install({"alpha": "==2.0"})
    assert project.manifest.read_text() == "beta==1.0\n" and project.snapshot() == before


async def test_unlisted_package_is_protected(project):
    """A package that is not in the file must keep working, or the old state is restored exactly."""
    service = await project.service()
    await service.install({"beta": "latest"})
    project.manifest.write_text("")
    (project.site / "shared.py").write_text("PATCHED = True\n")
    before = project.snapshot()
    with pytest.raises(RuntimeError, match="beta 1.0 requires shared<2, but 2.0 is installed"):
        await service.install({"shared": "==2.0", "alpha": "==2.0"})
    assert project.snapshot() == before and project.manifest.read_text() == ""
    with pytest.raises(RuntimeError, match="beta 1.0 requires shared<2, which is not installed"):
        await service.install({"shared": None})
    assert project.snapshot() == before


async def test_missing_version_removes_the_new_file(project):
    """A failure also removes the file if it did not exist."""
    service = await project.service()
    with pytest.raises(Exception, match="(?i)no matching distribution"):
        await service.install({"alpha": "==9"})
    assert not project.manifest.exists() and project.snapshot() == {}


async def test_source_packages(project):
    """Packages are built from source by default, which can be refused."""
    add_source(project.index, "sourced", "1.0")
    service = await project.service()
    with pytest.raises(Exception, match="(?i)no matching distribution"):
        await service.install({"sourced": "latest"}, allow_source=False)
    result = await service.install({"sourced": "latest"})
    assert versions(result.added) == {"sourced": (None, "1.0")}


async def test_calls_are_serialized_and_cancelled(project):
    """Concurrent calls wait for each other, and a cancelled one leaves no trace."""
    service = await project.service()
    first = asyncio.ensure_future(service.install({"shared": "==1.0"}))
    second = asyncio.ensure_future(service.install({"alpha": "==2.0", "shared": None}))
    third = asyncio.ensure_future(service.install({"beta": "latest"}))
    await first
    await asyncio.sleep(0.5)
    third.cancel()
    await second
    with pytest.raises(asyncio.CancelledError):
        await third
    assert project.manifest.read_text() == "alpha==2.0\n"
    assert {name: item.version for name, item in (await service.installed()).items()} == {"alpha": "2.0", "shared": "2.0"}


async def test_options(project):
    """Mistakes in the options are reported when the component loads."""
    for config in ({"timeout": 0}, {"unknown": 1}, {"allow_source": "yes"}, {"base_dir": 1}):
        with pytest.raises(ValidationError):
            await project.service(**config)


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is not installed")
async def test_uv_project(project):
    """A project with `uv.lock` is managed by uv, and restored in the same way."""
    manifest, lock = project.root / "pyproject.toml", project.root / "uv.lock"
    manifest.write_text('# mine\n[project]\nname = "app"\nversion = "0"\nrequires-python = ">=3.12"\ndependencies = []\n')
    lock.write_text('version = 1\nrequires-python = ">=3.12"\n')
    service = await project.service()
    assert (await service.agent()).name == "uv" and await service.declared() == set()
    result = await service.install({"beta": "latest"})
    assert await service.declared() == {"beta"}
    assert versions(result.added) == {"beta": (None, "1.0"), "shared": (None, "1.0")}
    assert "beta==1.0" in manifest.read_text() and "# mine" in manifest.read_text()
    before = project.snapshot(), manifest.read_bytes(), lock.read_bytes()
    with pytest.raises(Exception, match="(?s)shared"):
        await service.install({"alpha": "==2.0"})
    assert (project.snapshot(), manifest.read_bytes(), lock.read_bytes()) == before
    result = await service.install({"beta": None, "alpha": "latest"})
    assert versions(result.updated) == {"shared": ("1.0", "2.0")}
    assert versions(result.removed) == {"beta": ("1.0", None)}
    assert not project.manifest.exists()


async def test_interrupted_installation_is_undone(project):
    """A cancellation while pip replaces files brings the old files back, before the call ends."""
    service = await project.service()
    await service.install({"alpha": "==1.0", "shared": "==1.0"})
    (project.site / "alpha.py").write_text("PATCHED = True\n")
    before = project.snapshot()
    task = asyncio.ensure_future(service.install({"alpha": "==2.0", "shared": "==2.0"}))
    log = service._log

    def interrupt(text):
        """Cancel the call as soon as files are replaced."""
        log(text)
        if "Installing collected packages" in text:
            task.cancel()

    unwrap(service)._log = interrupt
    with pytest.raises(asyncio.CancelledError):
        await task
    assert project.snapshot() == before
    assert project.manifest.read_text() == "alpha==1.0\nshared==1.0\n"


async def test_half_written_package_is_removed(project):
    """An interrupted pip may leave a package without metadata, which is removed unless it was there before."""
    service = await project.service()
    await service.install({"alpha": "==1.0"})
    old, new = project.site / "old-1.0.dist-info", project.site / "alpha-2.0.dist-info"
    old.mkdir()
    before = project.snapshot()
    run = service._run

    async def interrupt(command, env=None):
        """Create the directory of the new version, as pip does first, and fail."""
        if "install" in command and "--dry-run" not in command:
            new.mkdir()
            (new / "INSTALLER").write_text("pip")
            raise RuntimeError("interrupted")
        return await run(command, env)

    unwrap(service)._run = interrupt
    with pytest.raises(RuntimeError, match="interrupted"):
        await service.install({"alpha": "==2.0"})
    assert project.snapshot() == before
    assert old.exists() and not new.exists()


@pytest.mark.parametrize("metadata", [None, "", "Metadata-Version: 2.1\nName: broken\n", "Metadata-Version: 2.1\nVersion: 1\n"])
def test_incomplete_metadata_is_ignored(tmp_path, metadata):
    """A package without name or version does not count as installed."""
    folder = tmp_path / "broken-1.0.dist-info"
    folder.mkdir()
    if metadata is not None:
        (folder / "METADATA").write_text(metadata)
    assert read_state([str(tmp_path)]) == {}


async def test_unchanged_package_needs_no_installation(project):
    """Nothing is installed if the requested version is already there."""
    service = await project.service()
    await service.install({"shared": "==1.0"})
    commands = []
    run = service._run

    async def record(command, env=None):
        """Record the command, then run it."""
        commands.append(command)
        return await run(command, env)

    unwrap(service)._run = record
    result = await service.install({"shared": "==1.0"})
    assert not (result.added or result.updated or result.removed)
    assert all("--dry-run" in command for command in commands) and commands
