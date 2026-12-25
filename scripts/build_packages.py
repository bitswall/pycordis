"""Builds all packages into `dist`: `python scripts/build_packages.py [--release VERSION]`.

Needs the packages of `scripts/requirements.txt`. It never uploads anything.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# Root of the repository.
ROOT = Path(__file__).resolve().parents[1]
# Assignment of the version in a package.
_VERSION = re.compile(r'^__version__ = "([^"]+)"$', re.MULTILINE)


def check_versions(root: Path) -> str:
    """Return the version that all packages have, or end the program if they differ.

    Args:
        root: root of the repository.
    """
    # Version of each package by its directory.
    versions = {
        path.parents[2].name: _VERSION.search(path.read_text(encoding="utf-8"))[1]
        for path in sorted(root.glob("packages/*/src/*/__init__.py"))
    }
    if len(set(versions.values())) != 1:
        raise SystemExit(f"the packages have different versions: {versions}")
    return next(iter(versions.values()))


def check_release(changelog: str, version: str) -> list[str]:
    """Return what is missing in the changelog before a version can be published.

    Args:
        changelog: text of the changelog.
        version: version to publish.
    """
    # Newest section: its title and its text.
    title, _, text = changelog.partition("\n## ")[2].partition("\n")
    text = text.partition("\n## ")[0]
    # Mistakes so far.
    problems = []
    if title.split()[:1] != [version]:
        problems.append(f'the newest version of the changelog is "{title}" and not {version}')
    if "unreleased" in title:
        problems.append("the changelog calls this version unreleased")
    if not re.search(r"^- Publisher: (?!not published)\S", text, re.MULTILINE):
        problems.append("the changelog does not name the publisher")
    if not re.search(r"^- Date: \d{4}-\d{2}-\d{2}$", text, re.MULTILINE):
        problems.append("the changelog has no date such as 2027-01-31")
    return problems


def build(folder: Path, target: Path) -> str:
    """Build the source archive of a package and, from it, the wheel. Return an error message, if any.

    Args:
        folder: directory of the package.
        target: directory of the results.
    """
    # Finished program.
    result = subprocess.run(
        [sys.executable, "-m", "build", "--outdir", str(target), str(folder)], capture_output=True, text=True, errors="replace"
    )
    return "" if result.returncode == 0 else f"{folder.name}:\n{result.stdout}{result.stderr}"


def main() -> None:
    """Check the versions, build the packages, and check the results."""
    # Declaration of the arguments, and their values.
    parser = argparse.ArgumentParser(description="Build all packages.")
    parser.add_argument("--release", metavar="VERSION", help="require that this version is ready to be published")
    parser.add_argument("--target", type=Path, default=ROOT / "dist", help="directory of the results")
    options = parser.parse_args()
    # Common version of the packages.
    version = check_versions(ROOT)
    if options.release is not None:
        # Reasons against publishing.
        problems = check_release((ROOT / "docs" / "CHANGELOG.md").read_text(encoding="utf-8"), options.release)
        if options.release != version:
            problems.insert(0, f"the packages have the version {version} and not {options.release}")
        if problems:
            raise SystemExit("not ready to be published:\n" + "\n".join(f"- {item}" for item in problems))
    if options.target.exists() and any(options.target.iterdir()):
        raise SystemExit(f"{options.target} is not empty, remove it first")
    # Directories of the packages.
    folders = sorted(path.parent for path in ROOT.glob("packages/*/pyproject.toml"))
    with ThreadPoolExecutor(4) as pool:
        # Error messages.
        errors = [error for error in pool.map(lambda folder: build(folder, options.target), folders) if error]
    if errors:
        raise SystemExit("\n".join(errors))
    # Two files for each package.
    files = sorted(map(str, options.target.iterdir()))
    if len(files) != 2 * len(folders):
        raise SystemExit(f"expected {2 * len(folders)} files, found {len(files)}")
    subprocess.run([sys.executable, "-m", "twine", "check", "--strict", *files], check=True)
    print(f"{len(files)} files of version {version} are in {options.target}")


if __name__ == "__main__":
    main()
