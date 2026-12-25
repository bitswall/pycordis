"""Checks what is published: the information, licences and dependencies of the packages."""

import ast
import importlib.util
import pathlib
import sys
import tomllib

import pytest
from packaging.requirements import Requirement

# Root of the repository, and the packages.
ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGES = sorted(path.parent for path in ROOT.glob("packages/*/pyproject.toml"))
# Packages whose modules have another name.
MODULES = {"PyYAML": "yaml"}

_spec = importlib.util.spec_from_file_location("build_packages", ROOT / "scripts" / "build_packages.py")
build_packages = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build_packages)


def read_project(folder):
    """Return the table `project` of a package."""
    return tomllib.loads((folder / "pyproject.toml").read_text(encoding="utf-8"))["project"]


@pytest.mark.parametrize("folder", PACKAGES, ids=lambda folder: folder.name)
def test_information(folder):
    """The page on PyPI has a licence, addresses, and a description with complete links."""
    project = read_project(folder)
    assert project["name"] == ("pycordis" if folder.name == "core" else f"pycordis-{folder.name}")
    assert project["license"] == "MIT" and project["license-files"] == ["LICENSE"]
    assert (folder / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()
    assert {"Homepage", "Documentation", "Changelog", "Issues"} <= project["urls"].keys()
    assert project["urls"]["Documentation"].endswith(f"docs/packages/{folder.name}.md")
    assert (ROOT / "docs" / "packages" / f"{folder.name}.md").exists()
    assert not [item for item in project["classifiers"] if item.startswith("License")]
    readme = (folder / "README.md").read_text(encoding="utf-8")
    assert project["urls"]["Documentation"] in readme and f"pip install {project['name']}\n" in readme


@pytest.mark.parametrize("folder", PACKAGES, ids=lambda folder: folder.name)
def test_dependencies(folder):
    """A package requires exactly what its code imports, or its config file names."""
    source = next((folder / "src").iterdir())
    used = set()
    for path in source.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                used.update(item.name.partition(".")[0] for item in node.names)
            elif isinstance(node, ast.ImportFrom) and not node.level:
                used.add(node.module.partition(".")[0])
    config = "".join(path.read_text(encoding="utf-8") for path in source.glob("*.yml"))
    project = read_project(folder)
    # optional packages are imported too, but only when they are needed
    lines = [*project["dependencies"], *(line for extra in project.get("optional-dependencies", {}).values() for line in extra)]
    declared = {MODULES.get(name, name.replace("-", "_")) for name in (Requirement(line).name for line in lines)}
    used -= {source.name, *sys.stdlib_module_names}
    assert used <= declared
    assert {name for name in declared - used if name not in config} == set()


def test_versions(tmp_path):
    """All packages have the version of the changelog, and a release needs a date and a publisher."""
    version = build_packages.check_versions(ROOT)
    assert version.count(".") == 2
    changelog = "# Changelog\n\n## 1.2.3 (unreleased)\n\n- Publisher: not published\n- Date: in development\n"
    problems = build_packages.check_release(changelog, "1.2.3")
    assert len(problems) == 3
    changelog = "# Changelog\n\n## 1.2.3\n\n- Publisher: someone\n- Date: 2027-01-31\n\n## 1.2.2 (unreleased)\n"
    assert build_packages.check_release(changelog, "1.2.3") == []
    assert "1.2.4" in build_packages.check_release(changelog, "1.2.4")[0]
    for name, text in (("a", "1.0.0"), ("b", "1.0.1")):
        module = tmp_path / "packages" / name / "src" / name
        module.mkdir(parents=True)
        (module / "__init__.py").write_text(f'__version__ = "{text}"\n')
    with pytest.raises(SystemExit, match="1.0.1"):
        build_packages.check_versions(tmp_path)
