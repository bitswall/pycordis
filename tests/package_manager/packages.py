"""Small packages and throwaway environments for the tests of the package manager."""

import base64
import hashlib
import io
import sys
import tarfile
import venv
import zipfile


def add_wheel(folder, name, version, requires=(), text=None):
    """Write a wheel with one module `name`, whose `VERSION` is `text` or the version."""
    module = name.replace("-", "_")
    info = f"{module}-{version}.dist-info"
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
    metadata += "".join(f"Requires-Dist: {item}\n" for item in requires)
    files = {
        f"{module}.py": f"VERSION = {text or version!r}\n",
        f"{info}/METADATA": metadata,
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: tests\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = ""
    for path, content in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(content.encode()).digest()).rstrip(b"=").decode()
        record += f"{path},sha256={digest},{len(content.encode())}\n"
    files[f"{info}/RECORD"] = f"{record}{info}/RECORD,,\n"
    target = folder / f"{module}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(target, "w") as archive:
        for path, content in files.items():
            archive.writestr(path, content)
    return target


def add_source(folder, name, version):
    """Write a source package, which builds itself without other packages."""
    wheel = add_wheel(folder, name, version)
    content = wheel.read_bytes()
    wheel.unlink()
    backend = (
        "import base64, pathlib\n"
        f"DATA = {base64.b64encode(content)!r}\n"
        "def build_wheel(directory, settings=None, metadata=None):\n"
        f"    pathlib.Path(directory, {wheel.name!r}).write_bytes(base64.b64decode(DATA))\n"
        f"    return {wheel.name!r}\n"
    )
    project = '[build-system]\nrequires = []\nbuild-backend = "backend"\nbackend-path = ["."]\n'
    project += f'[project]\nname = "{name}"\nversion = "{version}"\n'
    files = {
        "pyproject.toml": project,
        "backend.py": backend,
        "PKG-INFO": f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n",
    }
    with tarfile.open(folder / f"{name}-{version}.tar.gz", "w:gz") as archive:
        for path, text in files.items():
            entry = tarfile.TarInfo(f"{name}-{version}/{path}")
            entry.size = len(text.encode())
            archive.addfile(entry, io.BytesIO(text.encode()))


def create_environment(folder):
    """Create an empty virtual environment, and return its interpreter and its package directory."""
    venv.EnvBuilder(with_pip=False).create(folder)
    if sys.platform == "win32":
        return folder / "Scripts" / "python.exe", folder / "Lib" / "site-packages"
    return folder / "bin" / "python", next(folder.glob("lib/python*/site-packages"))
