"""Detection of changed files, which takes the place of the service `std:fs` of upstream."""

from __future__ import annotations

import os
from collections.abc import Sequence
from fnmatch import fnmatchcase  # matches the excluded files
from importlib.machinery import EXTENSION_SUFFIXES, SOURCE_SUFFIXES
from pathlib import Path

# State of each file: time of the last change in nanoseconds, and size.
States = dict[str, tuple[int, int]]
# Extensions of the files that contain modules.
_SUFFIXES = (*SOURCE_SUFFIXES, *EXTENSION_SUFFIXES)


def _is_excluded(path: str, patterns: Sequence[str]) -> bool:
    """Return whether a file or directory matches a pattern.

    Args:
        path: relative path with slashes.
        patterns: patterns, in which a leading `**/` stands for any directory or none.
    """
    return any(
        fnmatchcase(path, pattern) or (pattern.startswith("**/") and fnmatchcase(path, pattern[3:])) for pattern in patterns
    )


def scan(base_dir: str | os.PathLike[str], files: Sequence[str]) -> States:
    """Return the state of the watched files by real path.

    Args:
        base_dir: directory to which `files` are relative.
        files: files and directories, and patterns of excluded ones, which start with `!`.
    """
    # Patterns of the files to leave out.
    excluded = [item[1:] for item in files if item.startswith("!")]
    # State of the files found so far.
    states: States = {}
    # Directories that were visited, since links may form a cycle.
    visited: set[str] = set()

    def add(path: str, status: os.stat_result) -> None:
        """Record a file.

        Args:
            path: path of the file.
            status: status of the file.
        """
        states[os.path.realpath(path) if os.path.islink(path) else path] = (status.st_mtime_ns, status.st_size)

    def walk(directory: str, prefix: str) -> None:
        """Record the files below a directory.

        Args:
            directory: real path of the directory.
            prefix: path relative to the watched directory, which is empty or ends with a slash.
        """
        if directory in visited:
            return
        visited.add(directory)
        try:
            # Files and directories in this one.
            with os.scandir(directory) as iterator:
                # Read at once, so that the directory is closed soon.
                entries = list(iterator)
        except OSError:
            return
        for entry in entries:
            # Path to compare with the patterns.
            relative = prefix + entry.name
            try:
                if _is_excluded(relative, excluded):
                    continue
                if entry.is_dir():
                    walk(os.path.realpath(entry.path) if entry.is_symlink() else entry.path, relative + "/")
                elif entry.name.endswith(_SUFFIXES):
                    add(entry.path, entry.stat())
            except OSError:
                # Removed meanwhile, or not accessible.
                continue

    for item in files:
        if item.startswith("!"):
            continue
        # Watched file or directory.
        path = os.path.realpath(Path(base_dir, item))
        if os.path.isdir(path):
            walk(path, "")
        elif os.path.isfile(path):
            add(path, os.stat(path))
    return states
