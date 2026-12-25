"""Tests of the YAML documents, whose edits keep comments and formatting."""

import random

import pytest
from pycordis_include import yaml as yaml_module
from pycordis_include.yaml import Document, YamlError, dump_yaml
from pycordis_spec import PyExpr, RawValue

SOURCE = """\
# application

# the web server
- id: web # identifier
  # what to run
  name: demo:web
  config: # options
    # where to listen
    port: 80 # default
    text: |
      foo
      bar
    expr: !!py 1 + 2
    hosts: [a, b]

# the tools
- id: tools
  name: pycordis_group
  config:
    # first tool
    - id: one
      name: demo:one
    # second tool
    - id: two
      name: demo:two # end
"""


def test_parse():
    """YAML 1.2 scalars, expressions and raw values are supported."""
    data = Document("- on\n- yes\n- true\n- 0o10\n- 1_000\n- 1e3\n- ~\n- 012\n- 2020-01-01\n- !!py a.b\n- !!raw {a: !!py 1}\n").data
    assert data == ["on", "yes", True, 8, "1_000", 1000.0, None, 12, "2020-01-01", PyExpr("a.b"), RawValue({"a": PyExpr("1")})]
    assert Document("").data is None
    assert Document("a: &x {b: 1}\nc: *x\n").data == {"a": {"b": 1}, "c": {"b": 1}}


@pytest.mark.parametrize(
    ("text", "message", "position"),
    [
        ("a: [1", "expected ',' or ']'", (1, 6)),
        ("a: 1\na: 2\n", 'duplicate key "a"', (2, 1)),
        ("a: !!foo 1\n", "unknown tag", (1, 4)),
        ("a: *x\n", "undefined alias", (1, 4)),
        ("? [1]\n: 2\n", "keys must be strings", (1, 3)),
        ("a: 1\n---\nb: 2\n", "single document", (2, 1)),
        ("a: &x [*x]\n", "recursive", (1, 8)),
    ],
)
def test_errors(text, message, position):
    """A malformed document is rejected with the position of the problem."""
    with pytest.raises(YamlError, match=message.replace("[", "\\[").replace("]", "\\]")) as info:
        Document(text)
    assert (info.value.line, info.value.column) == position


def test_locate():
    """A path leads to its value, or to the nearest existing parent."""
    document = Document(SOURCE)
    assert document.locate([0, "config", "port"]) == (9, 11)
    assert document.locate([1, "config", 1, "name"]) == (25, 13)
    assert document.locate([0, "config", "missing"]) == (7, 3)
    assert document.locate([0]) == (4, 3)


def edit(change, source=SOURCE):
    """Apply `change` to the data of `source` and return the new document."""
    data = Document(source).data
    result = change(data)
    data = result if result is not None else data
    document = Document(source).replace(data)
    assert document.data == data
    return document


def changed(document, source=SOURCE):
    """Return the removed and the added lines."""
    old, new = source.splitlines(), document.text.splitlines()
    return [line for line in old if line not in new], [line for line in new if line not in old]


def test_replace_scalar():
    """Only the text of the value changes."""
    document = edit(lambda data: data[0]["config"].update(port=8080))
    assert changed(document) == (["    port: 80 # default"], ["    port: 8080 # default"])
    document = edit(lambda data: data[0]["config"].update(text="x"))
    assert changed(document) == (["    text: |", "      foo", "      bar"], ["    text: x"])
    document = edit(lambda data: data[0]["config"].update(expr=PyExpr("2 * 3")))
    assert changed(document)[1] == ["    expr: !!py 2 * 3"]


def test_change_shape():
    """A scalar becomes a mapping and back, keeping the comment of its key."""
    document = edit(lambda data: data[0]["config"].update(port={"a": 1, "b": [1]}))
    assert "    port: # default\n      a: 1\n      b:\n" in document.text
    document = edit(lambda data: data[0].update(config=5))
    assert "  config: 5 # options\n" in document.text


def test_add_and_delete_key():
    """A new key is appended, and a deleted one takes its comment with it."""
    document = edit(lambda data: data[0].update(disabled=True))
    assert changed(document) == ([], ["  disabled: true"])
    assert "    hosts: [a, b]\n  disabled: true\n\n# the tools" in document.text
    document = edit(lambda data: data[0]["config"].pop("port") and None)
    assert changed(document) == (["    # where to listen", "    port: 80 # default"], [])
    document = edit(lambda data: data[1]["config"][1].update(config={"x": "multi\nline"}))
    assert document.text.endswith("name: demo:two # end\n      config:\n        x: |-\n          multi\n          line\n")


def test_edit_lists():
    """Entries are matched by id, so the others keep their comments."""
    document = edit(lambda data: data[1]["config"].insert(1, {"id": "new", "name": "x"}))
    assert changed(document) == ([], ["    - id: new", "      name: x"])
    assert "name: demo:one\n    - id: new\n      name: x\n    # second tool" in document.text
    document = edit(lambda data: data[1]["config"].pop(0) and None)
    assert changed(document) == (["    # first tool", "    - id: one", "      name: demo:one"], [])
    document = edit(lambda data: data[1]["config"].append({"id": "new", "name": "x"}))
    assert document.text.endswith("name: demo:two # end\n    - id: new\n      name: x\n")
    document = edit(lambda data: data.reverse())
    assert document.text.count("#") == SOURCE.count("#") - 1 or "# first tool" in document.text


def test_move_between_lists():
    """A moved entry keeps its comments and is indented again."""

    def move(data):
        """Move an entry out of the nested list."""
        data.append(data[1]["config"].pop(0))

    document = edit(move)
    assert document.text.endswith("# first tool\n- id: one\n  name: demo:one\n")


def test_empty_and_flow_collections():
    """Collections without block entries are handled too."""
    assert edit(lambda data: data.append({"id": "a"}), "[]\n").data == [{"id": "a"}]
    assert edit(lambda data: data.clear()).data == []
    assert edit(lambda data: data[0].update(b={"c": 2}), "- a: 1").text == "- a: 1\n  b:\n    c: 2\n"
    assert edit(lambda data: data[0]["b"].update(c=2), "- b: {a: 1} # x\n").data == [{"b": {"a": 1, "c": 2}}]
    assert edit(lambda data: data[0].update(a=1), "- a:\n  b: 1\n").text == "- a: 1\n  b: 1\n"


def test_alias_is_not_edited_through():
    """Changing a value written through an alias does not change its anchor."""
    source = "- a: &x {k: 1} # keep\n- a: *x\n"
    document = edit(lambda data: data[1].update(a={"k": 2}), source)
    assert document.data == [{"a": {"k": 1}}, {"a": {"k": 2}}]


def test_windows_line_endings():
    """The line endings of the file are kept."""
    document = Document(SOURCE.replace("\n", "\r\n"))
    data = Document(SOURCE).data
    data[0]["disabled"] = True
    text = document.replace(data).text
    assert text.count("\n") == text.count("\r\n") == SOURCE.count("\n") + 1


def test_dump_round_trip():
    """Strings that look like other types are quoted."""
    data = ["on", "true", "null", "~", "1", "1e3", "0x1", "", " a", "a: b", "- a", "#x", "!x", "012", "a\nb", "é", "=", "<<",
            PyExpr("a: b # c"), RawValue([1, PyExpr("x")]), RawValue("s"), 1.5, float("inf"), None, True, [], {}, {"on": 1, "1": 2}]  # fmt: skip
    assert Document(dump_yaml(data)).data == data


@pytest.mark.parametrize("seed", range(40))
def test_random_edits(seed):
    """Any sequence of edits gives exactly the requested data."""
    rng = random.Random(seed)
    values = [1, "x", None, True, "a\nb\n", "# no", [], {}, [1, [2]], {"k": {"l": 1}}, PyExpr("1 + 1"), RawValue({"r": 1}), "on"]
    document = Document(SOURCE)
    for step in range(12):
        data = Document(document.text).data

        def containers(node):
            """Iterate the collections of a value, from the outside in."""
            if isinstance(node, RawValue):
                node = node.value
            if isinstance(node, (list, dict)):
                yield node
                for child in node.values() if isinstance(node, dict) else node:
                    yield from containers(child)

        target = rng.choice(list(containers(data)))
        value = Document(dump_yaml(rng.choice(values))).data
        if isinstance(target, dict):
            key = rng.choice([*target, f"new{step}"])
            if key in target and rng.random() < 0.4:
                del target[key]
            else:
                target[key] = value
        elif target and rng.random() < 0.4:
            del target[rng.randrange(len(target))]
        else:
            target.insert(rng.randint(0, len(target)), rng.choice([value, {"id": f"n{step}", "v": value}]))
        document = document.replace(data)
        assert document.data == data
        assert Document(document.text).data == data


def test_warns_when_comments_are_lost(caplog):
    """A document that cannot be edited in place is written again, which is reported."""
    document = Document("# note\n- a: &x {k: 1}\n- b: *x\n")
    result = document.replace([{"a": 1}, {"b": {"k": 1}}])
    assert result.data == [{"a": 1}, {"b": {"k": 1}}]
    assert "#" not in result.text and "comments" in caplog.text


def describe(node):
    """Return the kind, tag, style, positions and content of a node."""
    if node is None:
        return None
    marks = [(mark.index, mark.line, mark.column) for mark in (node.start_mark, node.end_mark)]
    value = node.value
    if isinstance(value, list):
        value = [tuple(map(describe, item)) if isinstance(item, tuple) else describe(item) for item in value]
    elif not isinstance(value, str):
        value = "alias"
    return type(node).__name__, node.tag, getattr(node, "style", None), getattr(node, "flow_style", None), marks, value


@pytest.mark.parametrize("text", [
    "",
    "# only a comment\n",
    "a: 1\nb:\n  - x # note\n  -\n  - [1, {c: 'd'}]\n\n# end\n",
    "a: |\n  text\n\n  more\n\n# after\nb: >-\n  folded\n  text\nc: |+\n  keep\n\n",
    "名: 值 # 注释\n键:\n  - \U0001f600: x\n    y: é\n",
    "a: &x {b: 1}\nc: *x\nd: !!raw\n  - 1\ne: !!py a + b\n",
    'a: "one\n  two\\n"\nb: \'it\'\'s\'\n? c\n: d\n',
    "a: 1\r\nb:\r\n  - 2\r\n",
    "\ufeffa: 1\nb: 2\n",
    "---\na: 1\n...\n",
])  # fmt: skip
def test_fast_loader_matches(text):
    """The parser written in C reports the same nodes at the same positions."""
    assert describe(yaml_module._load(text)) == describe(yaml_module._Loader(text).get_single_node())


def test_fast_loader_is_used(monkeypatch):
    """A valid document does not need the parser written in Python."""
    pytest.importorskip("yaml._yaml")
    monkeypatch.setattr(yaml_module, "_Loader", None)
    assert Document("a: [1, x]\n").data == {"a": [1, "x"]}


@pytest.mark.parametrize("text", ["a: 1\t\n", "\n\ufeff", "a: b: c\n", "a: [1\n", "a: \x07\n", "a: \ud800\n"])
def test_result_does_not_depend_on_the_parser(monkeypatch, text):
    """A document is accepted or rejected alike with and without the parser written in C."""

    def read():
        """Return the data of the document, or the description of its error."""
        try:
            return Document(text).data
        except YamlError as error:
            return str(error), error.line, error.column

    fast = read()
    monkeypatch.setattr(yaml_module, "CParser", None)
    assert read() == fast
