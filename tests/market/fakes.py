"""A marketplace and a package manager without pip, for fast tests."""

import importlib.util
import pathlib
import shutil
import zipfile

from pycordis import Service
from pycordis_market import Listing, MarketSchema
from pycordis_package_manager import InstallResult
from pycordis_package_manager.state import diff_state, read_state

# The module that writes packages for tests, which belongs to the tests of the package manager.
_spec = importlib.util.spec_from_file_location(
    "market_packages", pathlib.Path(__file__).parents[1] / "package_manager" / "packages.py"
)
packages = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(packages)


def add_plugin(index, name, version="1.0", files=None, requires=("pycordis",)):
    """Write the wheel of a plugin, with a package that contains `files`."""
    wheel = packages.add_wheel(index, name, version, requires)
    module = name.replace("-", "_")
    info = f"{module}-{version}.dist-info"
    with zipfile.ZipFile(wheel) as archive:
        content = {item: archive.read(item).decode() for item in archive.namelist()}
    del content[f"{module}.py"]
    content[f"{module}/__init__.py"] = f"VERSION = {version!r}\n"
    content.update({f"{module}/{path}": text for path, text in (files or {}).items()})
    content[f"{info}/RECORD"] = "".join(f"{path},,\n" for path in content)
    with zipfile.ZipFile(wheel, "w") as archive:
        for path, text in content.items():
            archive.writestr(path, text)


class FakeManager(Service):
    """Unpacks wheels, and records them like the real service."""

    def __init__(self, ctx, config):
        """Provide the service for the directory `config`."""
        super().__init__(ctx, "std:package_manager")
        self.base_dir = config
        self.index, self.site = config / "index", config / "site"
        self.names, self.calls, self.failure = set(), [], None

    async def installed(self):
        """Return the installed packages."""
        return read_state([str(self.site)])

    async def declared(self):
        """Return the recorded packages."""
        return set(self.names)

    async def install(self, changes, *, allow_source=None, on_step=lambda step: None):
        """Unpack or remove packages, or raise the prepared error."""
        for step in ("plan", "install"):
            on_step(step)
        self.calls.append((dict(changes), allow_source))
        if self.failure is not None:
            raise self.failure
        before = await self.installed()
        for name, spec in changes.items():
            module = name.replace("-", "_")
            for path in [*self.site.glob(f"{module}-*.dist-info"), self.site / module]:
                shutil.rmtree(path, ignore_errors=True)
            self.names.discard(name)
            if spec is not None:
                self.names.add(name)
                with zipfile.ZipFile(self.index / f"{module}-{spec[2:]}-py3-none-any.whl") as archive:
                    archive.extractall(self.site)
        result = InstallResult(None)
        for change in diff_state(before, await self.installed()):
            (result.added if not change.before else result.updated if change.after else result.removed).append(change)
        return result


class FakeMarketplace:
    """Offers fixed listings, or raises an error."""

    def __init__(self, *listings, error=None):
        """Store the listings."""
        self.listings, self.error = listings, error

    async def search(self, words):
        """Return the listings that contain all words."""
        if self.error:
            raise self.error
        return [item for item in self.listings if all(word in item.package for word in words)]

    async def get(self, package):
        """Return the listing of a package."""
        if self.error:
            raise self.error
        return next((item for item in self.listings if item.package == package), None)


def listing(package, version="1.0", **options):
    """Describe a plugin."""
    return Listing(package=package, version=version, versions=(version,) if version else (), **options)


def options(**config):
    """Return complete options of the market."""
    return MarketSchema.validate(config).value
