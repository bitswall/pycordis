"""Tests of the changes of `requirements.txt`, ported from upstream `manifest.spec.ts`."""

import pytest
from pycordis_package_manager.manifest import apply_changes, normalize_changes, read_names

SOURCE = """\
# plugins
alpha==1.0  # the first one
Beta_Two[fast]>=1 ; python_version > "3"

--index-url https://example.com
-r other.txt
./local
"""


def test_updates_a_requirement_in_place():
    """Comments, extras, markers and the other lines are kept."""
    result = apply_changes(SOURCE, [("alpha", "==2.0"), ("beta-two", "==3.0")])
    assert result == SOURCE.replace("alpha==1.0", "alpha==2.0").replace(
        'Beta_Two[fast]>=1 ; python_version > "3"', 'Beta_Two[fast]==3.0 ; python_version > "3"'
    )


def test_adds_and_removes_requirements():
    """A new requirement follows the others, and a removed one takes its line along."""
    assert apply_changes("a==1\nb==1\n", [("a", None), ("c", "==2")]) == "b==1\nc==2\n"
    assert apply_changes("", [("a", "==1")]) == "a==1\n"
    assert apply_changes("a==1", [("b", "==1")]) == "a==1\nb==1\n"
    assert apply_changes("a==1\n", [("missing", None)]) == "a==1\n"


def test_every_line_of_a_package_is_changed():
    """A package may be declared once for each platform."""
    source = 'a==1 ; sys_platform == "win32"\na==2 ; sys_platform != "win32"\n'
    assert apply_changes(source, [("a", None)]) == ""
    assert apply_changes(source, [("a", "==3")]).count("a==3 ;") == 2


def test_keeps_line_endings():
    """A file with Windows line endings stays one."""
    assert apply_changes("a==1\r\nb==1\r\n", [("a", "==2"), ("c", "==1")]) == "a==2\r\nb==1\r\nc==1\r\n"


def test_continued_lines_and_hashes():
    """A requirement may span lines, but its hashes cannot be updated."""
    assert apply_changes("a>=1,\\\n  <2\nb==1\n", [("a", "==1.5")]) == "a==1.5\nb==1\n"
    source = "a==1 \\\n  --hash=sha256:00\nb==1\n"
    assert apply_changes(source, [("a", None)]) == "b==1\n"
    with pytest.raises(ValueError, match="a is pinned with hashes"):
        apply_changes(source, [("a", "==2")])


def test_addresses():
    """A package can be installed from an address."""
    assert apply_changes("a==1\n", [("a", "@ https://example.com/a.zip")]) == "a @ https://example.com/a.zip\n"


@pytest.mark.parametrize("changes", [
    {"../a": "==1"}, {"-r": "==1"}, {"a b": "==1"}, {"a": ""}, {"a": "1.0"}, {"a": 1}, {"": "==1"},
    {"a": "==1\n-r evil.txt"}, {"a": "==1 --index-url x"}, {"a": "==1 # x"}, {"a": "==1; sys_platform"}, {"a==1": None},
    {"a": "==1", "A": None}, [("a",)], "a",
])  # fmt: skip
def test_rejects_invalid_input(changes):
    """A name or a version cannot smuggle options into the file."""
    with pytest.raises((TypeError, ValueError)):
        normalize_changes(changes)


def test_normalizes_changes():
    """Changes are given as a map or as pairs."""
    expected = [("a", "==1"), ("b-c", None), ("d", "latest")]
    assert normalize_changes({"a": "==1", "B_c": None, "d": "latest"}) == expected
    assert normalize_changes([("a", "== 1"), ("b.c", None), ("d", "latest")])[1:] == expected[1:]


def test_reads_names():
    """Only packages are listed, not options, paths or comments."""
    assert read_names(SOURCE) == {"alpha", "beta-two"} and read_names("") == set()
