"""Tests of the changes of config files."""

import pytest
from pycordis_include import Document
from pycordis_market.config_file import add_entries, find_entries, remove_entries

CONFIG = """\
# application
# the server
- id: server
  # its component
  name: demo_server

# grouped entries
- id: tools
  # a group
  name: pycordis_group
  # its entries
  config:
    # says hello
    - id: hello
      # its component
      name: pycordis_hello:Hello
    # something else
    - id: other
      # its component
      name: demo_other
"""
EXAMPLE = """\
# says hello
- id: hello
  # the component of the plugin
  name: pycordis_hello
"""


def ids(text):
    """Return the identifiers of the first level."""
    return [entry["id"] for entry in Document(text).data or []]


def test_add_keeps_the_text():
    """The example follows the existing text, with its comments."""
    text, added = add_entries("# mine\n- id: a\n  name: a", EXAMPLE)
    assert text == "# mine\n- id: a\n  name: a\n\n" + EXAMPLE and added == ["hello"]


@pytest.mark.parametrize("text", [None, "", "# only a comment\n", "[]\n", "# note\n[]\n"])
def test_add_to_an_empty_file(text):
    """A file without entries keeps its comments."""
    result, _ = add_entries(text, EXAMPLE)
    assert ids(result) == ["hello"] and EXAMPLE in result
    if text and "#" in text:
        assert result.startswith(text.splitlines()[0])


@pytest.mark.parametrize("text", ["  - id: a\n    name: a\n", "[{id: a, name: a}]\n", "- id: a\n  name: a\n...\n"])
def test_add_to_unusual_formats(text):
    """The entry is also added where text cannot simply be appended."""
    result, _ = add_entries(text, EXAMPLE)
    assert ids(result) == ["a", "hello"]


def test_add_renames_a_taken_identifier():
    """Identifiers are unique in the whole file, also within groups."""
    result, added = add_entries(CONFIG, EXAMPLE)
    assert added == ["hello-2"] and ids(result) == ["server", "tools", "hello-2"]
    assert "# the component of the plugin" in result


def test_add_keeps_windows_line_endings():
    """The added lines end like the others."""
    result, _ = add_entries("- id: a\r\n  name: a\r\n", EXAMPLE)
    assert result.count("\n") == result.count("\r\n")


@pytest.mark.parametrize("text", ["a: 1\n", "- 1\n", "- id: [\n"])
def test_rejects_other_files(text):
    """A file that is not a list of entries is not changed."""
    with pytest.raises(ValueError):
        add_entries(text, EXAMPLE)


def test_find_and_remove():
    """Entries are found by the module of their component, at any depth."""
    assert find_entries(CONFIG, {"pycordis_hello"}) == ["hello"]
    result, removed = remove_entries(CONFIG, {"pycordis_hello"})
    assert removed == ["hello"] and "hello" not in result
    assert "# something else" in result and "# the server" in result
    assert remove_entries(CONFIG, {"pycordis_hell"}) == (CONFIG, [])
    result, _ = remove_entries(EXAMPLE, {"pycordis_hello"})
    assert not Document(result).data
