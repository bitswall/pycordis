"""Copies that undo a failed installation, ported from upstream `packages/package-manager/src/backup.ts`."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterable
from pathlib import Path

from .state import PackageState


class FileBackup:
    """Contents of some files, which may be missing."""

    def __init__(self, paths: Iterable[Path]) -> None:
        """Read the files.

        Args:
            paths: files that an operation may change or create.
        """
        # Contents by path, or `None` for a missing file.
        self.files = {path: path.read_bytes() if path.exists() else None for path in paths}

    def restore(self) -> None:
        """Write the files that have changed, and delete the created ones."""
        for path, content in self.files.items():
            if content is None:
                path.unlink(missing_ok=True)
            elif not path.exists() or path.read_bytes() != content:
                path.write_bytes(content)


class PackageBackup:
    """Copies of the files of installed packages, so that restoring them needs neither a network nor a build."""

    def __init__(self, folder: Path) -> None:
        """Create an empty backup.

        Args:
            folder: directory of the copies.
        """
        self.folder = folder
        # Original path and copy of each file.
        self.files: dict[Path, Path] = {}

    def add(self, package: PackageState) -> None:
        """Copy the files of a package.

        Args:
            package: an installed package.
        """
        for item in (package.distribution.files if package.distribution is not None else None) or ():
            # Installed file; bytecode is created again when it is needed.
            path = Path(os.path.normpath(package.distribution.locate_file(item)))
            if path.suffix == ".pyc" or path in self.files or not path.is_file():
                continue
            # Its copy.
            target = self.folder / str(len(self.files))
            shutil.copy2(path, target)
            self.files[path] = target

    def restore(self) -> None:
        """Copy the files back."""
        for path, copy in self.files.items():
            if path.is_file() and path.read_bytes() == copy.read_bytes():
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(copy, path)
