"""Enforces the comment rules of `AGENTS.md` on the source code."""

import ast
import pathlib

import pytest

# Root of the repository.
ROOT = pathlib.Path(__file__).resolve().parents[1]
# Source files of all packages, scripts, examples and templates.
SOURCES = [path for part in ("packages/*/src", "scripts", "examples", "templates") for path in sorted(ROOT.glob(f"{part}/**/*.py"))]
# Files of the tests, including this one.
TESTS = sorted(ROOT.glob("tests/**/*.py"))
# Parameters whose meaning is fixed by the language.
IMPLIED = {"self", "cls"}


def bound_names(node):
    """Return the names assigned by a statement."""
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    nodes = [item for target in targets for item in ast.walk(target)]
    return [item for item in nodes if isinstance(item, (ast.Name, ast.Attribute)) and isinstance(item.ctx, ast.Store)]


@pytest.mark.parametrize("path", SOURCES, ids=lambda path: f"{path.parent.name}/{path.name}")
def test_comments(path):
    """Functions, classes, parameters and variables are explained where they first appear."""
    text = path.read_text(encoding="utf-8")
    lines = text.splitlines()
    problems = []

    def commented(line):
        """Return whether a line has a comment, or follows one within its paragraph."""
        if "#" in lines[line - 1]:
            return True
        previous = line - 2
        # consecutive assignments may share the comment above them
        while previous >= 0 and lines[previous].strip() and "=" in lines[previous] and "#" not in lines[previous]:
            previous -= 1
        return previous >= 0 and lines[previous].strip().startswith("#")

    def visit(scope, known):
        """Check one function, class or module, given the names of the enclosing scopes."""
        known = set(known)
        doc = "" if isinstance(scope, ast.Lambda) else ast.get_docstring(scope) or ""
        if not doc:
            problems.append(f"{getattr(scope, 'lineno', 1)}: missing docstring")
        if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            arguments = scope.args
            names = [a.arg for a in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]]
            special = scope.name.startswith("__") and scope.name != "__init__" and "cordis" not in scope.name
            for name in names:
                if name not in IMPLIED and not special and name not in doc:
                    problems.append(f"{scope.lineno}: parameter {name} of {scope.name}")
            # an attribute that stores a parameter is explained by the parameter
            known.update(names)
        inner = []
        stack = list(ast.iter_child_nodes(scope))[::-1]
        while stack:
            node = stack.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                inner.append(node)
                continue
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                for item in bound_names(node):
                    own = isinstance(item, ast.Attribute)
                    name = item.attr if own else item.id
                    if own and not (isinstance(item.value, ast.Name) and item.value.id == "self"):
                        continue
                    if name.lstrip("_") in known or name in known or (own and scope.name != "__init__"):
                        continue
                    known.add(name)
                    if not commented(node.lineno):
                        problems.append(f"{node.lineno}: variable {name}")
            stack.extend(list(ast.iter_child_nodes(node))[::-1])
        for node in inner:
            visit(node, known if not isinstance(scope, ast.ClassDef) else ())

    visit(ast.parse(text), ())
    assert not problems, "\n" + "\n".join(problems)


@pytest.mark.parametrize("path", TESTS, ids=lambda path: f"{path.parent.name}/{path.name}")
def test_docstrings_of_tests(path):
    """Tests and their helpers, including nested functions and classes, say what they are for."""
    kinds = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    nodes = [node for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(node, kinds)]
    missing = [node for node in nodes if not ast.get_docstring(node)]
    assert not missing, "\n".join(f"{getattr(node, 'lineno', 1)}: {getattr(node, 'name', 'module')}" for node in missing)


# YAML files of the workflows, the packages, the examples and the templates.
YAML_PATTERNS = (
    ".github/workflows/*.yml", "packages/*/src/*/*.yml", "packages/*/src/*/locales/*.yml", "examples/*/*.yml",
    "templates/*/*.yml", "templates/*/.github/workflows/*.yml",
)  # fmt: skip
YAML = [path for pattern in YAML_PATTERNS for path in sorted(ROOT.glob(pattern))]


@pytest.mark.parametrize("path", YAML, ids=lambda path: f"{path.parent.parent.name}/{path.name}")
def test_yaml_comments(path):
    """Every line of YAML has a comment, on the line itself or above it."""
    lines = path.read_text(encoding="utf-8").splitlines()
    problems = []
    for number, line in enumerate(lines, 1):
        above = lines[number - 2].strip() if number > 1 else ""
        if line.strip() and "#" not in line and not above.startswith("#"):
            problems.append(f"{number}: {line}")
    assert YAML and not problems, "\n".join(problems)
