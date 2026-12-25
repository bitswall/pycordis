"""YAML documents that can be edited without losing comments.

It takes the place of the `yaml` package used by upstream `packages/include/src/yaml.ts`.
Scalars follow the core schema of YAML 1.2, so `on` and `012` are not special.
"""

from __future__ import annotations

import bisect  # finds the line of an offset
import logging  # reports that comments are lost
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import yaml
from pycordis_spec import PyExpr, RawValue, deep_equal
from yaml.composer import Composer
from yaml.events import AliasEvent
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode
from yaml.parser import Parser
from yaml.reader import Reader, ReaderError
from yaml.resolver import Resolver
from yaml.scanner import Scanner

try:
    from yaml.cyaml import CParser
except ImportError:
    # PyYAML was built without LibYAML.
    CParser = None

# Receives the problems of documents.
logger = logging.getLogger("pycordis.include")

# Prefix of the standard tags, written `!!`.
_TAG = "tag:yaml.org,2002:"
# Plain scalars of the core schema that are not strings.
_PLAIN = {
    "null": re.compile(r"~|null|Null|NULL|"),
    "bool": re.compile(r"true|True|TRUE|false|False|FALSE"),
    "int": re.compile(r"[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+"),
    "float": re.compile(
        r"[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?|[-+]?\.(inf|Inf|INF)|\.(nan|NaN|NAN)"
    ),
}
# Characters that are written without escapes in a quoted scalar.
_PRINTABLE = re.compile(r"[\x20-\x7e\xa0-\u2027\u202a-\ud7ff\ue000-\ufefe\uff00-\ufffd\U00010000-\U0010ffff]")
# Resolver of YAML 1.1, whose special words are quoted for the sake of other tools.
_LEGACY = Resolver()


class YamlError(ValueError):
    """A document is malformed."""

    def __init__(self, message: str, line: int, column: int) -> None:
        """Create an error.

        Args:
            message: description of the problem.
            line: line of the problem, starting at 1.
            column: column of the problem, starting at 1.
        """
        super().__init__(message)
        self.line = line
        self.column = column


def _plain_type(text: str) -> str:
    """Return the type of a plain scalar in the core schema.

    Args:
        text: source of the scalar.
    """
    for name, pattern in _PLAIN.items():
        if pattern.fullmatch(text):
            return name
    return "str"


class _AliasNode(Node):
    """An alias, which PyYAML would replace with its target."""

    # Kind of the node, as in the other node classes.
    id = "alias"


class _NodeBuilder(Composer, Resolver):
    """Builds the nodes of a document from the events of a parser."""

    def compose_node(self, parent: Any, index: Any) -> Any:
        """Build a node, keeping aliases.

        Args:
            parent: containing node.
            index: position within the parent.
        """
        # Whether the node is an alias, and where it is written.
        event = self.peek_event() if self.check_event(AliasEvent) else None
        # The node, or the target of the alias.
        node = super().compose_node(parent, index)
        return node if event is None else _AliasNode(None, node, event.start_mark, event.end_mark)

    def resolve(self, kind: Any, value: Any, implicit: Any) -> str:
        """Return the tag of a node without explicit tag.

        Args:
            kind: class of the node.
            value: source of a scalar.
            implicit: whether a scalar is plain, and whether it is quoted.
        """
        if kind is ScalarNode:
            return _TAG + (_plain_type(value) if implicit[0] else "str")
        return _TAG + ("seq" if kind is SequenceNode else "map")


class _Loader(_NodeBuilder, Reader, Scanner, Parser):
    """Parses a document in Python, with detailed errors."""

    def __init__(self, text: str) -> None:
        """Create a loader.

        Args:
            text: source of the document.
        """
        Reader.__init__(self, text)
        Scanner.__init__(self)
        Parser.__init__(self)
        Composer.__init__(self)
        Resolver.__init__(self)


if CParser is not None:

    class _FastLoader(_NodeBuilder, CParser):
        """Parses a document with LibYAML."""

        def __init__(self, text: str) -> None:
            """Create a loader.

            Args:
                text: source of the document.
            """
            CParser.__init__(self, text)
            Composer.__init__(self)
            Resolver.__init__(self)

        def compose_scalar_node(self, anchor: Any) -> Any:
            """Build a scalar.

            Args:
                anchor: name of its anchor, or `None`.
            """
            # The scalar, whose plain style is an empty string in LibYAML.
            node = super().compose_scalar_node(anchor)
            node.style = node.style or None
            return node


def _load(text: str) -> Node | None:
    """Return the root node of a document, or `None` if it is empty.

    Args:
        text: source of the document.
    """
    # LibYAML treats tabs and byte order marks differently, which must not depend on the installation.
    if CParser is not None and "\t" not in text and "\ufeff" not in text:
        try:
            return _FastLoader(text).get_single_node()
        except (yaml.YAMLError, UnicodeEncodeError):
            # The other parser describes the problem.
            pass
    return _Loader(text).get_single_node()


# --------------------------------------------------------------------------
# Writing
# --------------------------------------------------------------------------


def _quote(text: str) -> str:
    """Write a string on one line with quotes.

    Args:
        text: the string.
    """
    if all(map(_PRINTABLE.match, text)):
        return "'" + text.replace("'", "''") + "'"
    # Characters with a short escape.
    short = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\t": "\\t", "\r": "\\r"}

    def escape(char: str) -> str:
        """Write one character."""
        if char in short:
            return short[char]
        if _PRINTABLE.match(char):
            return char
        # Code point of the character.
        code = ord(char)
        return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"

    return '"' + "".join(map(escape, text)) + '"'


def _is_plain(text: str) -> bool:
    """Return whether a text can be written without quotes.

    Args:
        text: text on a single line.
    """
    return bool(
        text
        and text == text.strip()
        and text[0] not in "-?:,[]{}#&*!|>'\"%@`"
        and not text.startswith("...")
        and ": " not in text
        and " #" not in text
        and not text.endswith(":")
        and all(map(_PRINTABLE.match, text))
    )


def _write_text(text: str, indent: int, typed: bool) -> tuple[str, list[str]]:
    """Write a string as `(head, lines)`, see `_Writer.value()`.

    Args:
        text: the string.
        indent: column of the lines.
        typed: whether an explicit tag makes the type clear.
    """
    # Lines of a block scalar.
    lines = (text[:-1] if text.endswith("\n") else text).split("\n")
    if "\n" in text and lines[0].strip() and lines[-1] and not lines[0][0].isspace():
        if all((not line or line.strip()) and all(map(_PRINTABLE.match, line)) for line in lines):
            return "|" if text.endswith("\n") else "|-", [" " * indent + line if line else "" for line in lines]
    if _is_plain(text) and (
        typed or (_plain_type(text) == "str" and _LEGACY.resolve(ScalarNode, text, (True, False)) == f"{_TAG}str")
    ):
        return text, []
    return _quote(text), []


class _Writer:
    """Writes values in block style."""

    def __init__(self, move: Callable[[Any, int], list[str] | None] = lambda value, indent: None) -> None:
        """Create a writer.

        Args:
            move: returns the lines of a list entry that already exists elsewhere, or `None`.
        """
        self.move = move

    def value(self, value: Any, indent: int) -> tuple[str, list[str]]:
        """Write a value as the text following its key, and the lines below it.

        Args:
            value: value to write.
            indent: column of the lines.
        """
        if isinstance(value, (PyExpr, RawValue)):
            if isinstance(value, PyExpr):
                # Text on the first line, and the lines below it.
                head, lines = _write_text(value.source, indent, typed=True)
                return f"!!py {head}", lines
            if isinstance(value.value, (PyExpr, RawValue)):
                raise TypeError("a raw value cannot directly contain an expression or a raw value in YAML")
            head, lines = self.value(value.value, indent)
            return f"!!raw {head}".rstrip(), lines
        if value is None:
            return "null", []
        if isinstance(value, bool):
            return "true" if value else "false", []
        if isinstance(value, int):
            return int.__repr__(value), []
        if isinstance(value, float):
            # Python spells the special values differently.
            text = float.__repr__(value)
            return {"inf": ".inf", "-inf": "-.inf", "nan": ".nan"}.get(text, text), []
        if isinstance(value, str):
            return _write_text(str(value), indent, typed=False)
        if isinstance(value, dict):
            return ("", self.keys(value, indent)) if value else ("{}", [])
        if isinstance(value, (list, tuple)):
            return ("", [line for item in value for line in self.item(item, indent)]) if value else ("[]", [])
        raise TypeError(f"cannot write {type(value).__name__} in YAML")

    def follow(self, value: Any, column: int, comment: str, compact: bool) -> str:
        """Write a value after a key or a dash, starting with a space or a line break.

        Args:
            value: value to write.
            column: column of the key or the dash.
            comment: comment written on the first line, or an empty string.
            compact: whether a collection may start on the first line.
        """
        # Text on the first line, and the lines below it.
        head, lines = self.value(value, column + 2)
        if compact and lines and not head and not comment:
            return " " + "\n".join([lines[0][column + 2 :], *lines[1:]])
        return "".join([*(f" {part}" for part in (head, comment) if part), *(f"\n{line}" for line in lines)])

    def keys(self, value: dict[str, Any], indent: int) -> list[str]:
        """Write the entries of a mapping.

        Args:
            value: the mapping.
            indent: column of the keys.
        """
        # Lines written so far.
        lines: list[str] = []
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"keys must be strings, received {key!r}")
            # A key is always written on one line.
            text = _quote(key) if "\n" in key else _write_text(key, 0, typed=False)[0]
            lines += (" " * indent + text + ":" + self.follow(item, indent, "", False)).split("\n")
        return lines

    def item(self, value: Any, indent: int) -> list[str]:
        """Write an entry of a sequence.

        Args:
            value: the entry.
            indent: column of the dash.
        """
        # Lines of an entry that is moved with its comments.
        moved = self.move(value, indent)
        if moved is not None:
            return moved
        return (" " * indent + "-" + self.follow(value, indent, "", True)).split("\n")


def dump_yaml(data: Any) -> str:
    """Write a value as a YAML document.

    Args:
        data: value made of mappings, lists, scalars, `PyExpr` and `RawValue`.
    """
    return _Writer().follow(data, -2 if isinstance(data, (dict, list)) else 0, "", True).lstrip(" \n") + "\n"


# --------------------------------------------------------------------------
# Reading and editing
# --------------------------------------------------------------------------


@dataclass(slots=True, eq=False)
class _Item:
    """An entry of a block collection in the source."""

    # Key of a mapping entry, or `None`.
    key: str | None
    # Offset of the key or the dash.
    start: int
    # Offset after the colon or the dash.
    after: int
    # Column of the key or the dash.
    column: int
    # The value.
    node: Node


# A replacement of the text between two offsets.
_Edit = tuple[int, int, str]


class _Unsupported(Exception):
    """An edit cannot preserve the formatting."""


class Document:
    """A parsed YAML document."""

    def __init__(self, text: str) -> None:
        """Parse a document.

        Args:
            text: source of the document.
        """
        self.text = text
        # Offset of each line.
        self._lines = [0, *(match.end() for match in re.finditer(r"\r\n|\r|\n", text))]
        try:
            # Root node, or `None` for an empty document.
            self._root = _load(text)
        except yaml.MarkedYAMLError as error:
            # Description with the enclosing construct, and position of the problem.
            message = ", ".join(part for part in (error.context, error.problem) if part)
            mark = error.problem_mark or error.context_mark
            raise YamlError(message, mark.line + 1, mark.column + 1) from None
        except ReaderError as error:
            raise YamlError(str(error).splitlines()[0], *self._position(error.position)) from None
        # Value of the document, which must not be changed.
        self.data = None if self._root is None else self._construct(self._root, set())

    # ----------------------------------------------------------------------
    # Reading
    # ----------------------------------------------------------------------

    def _position(self, offset: int) -> tuple[int, int]:
        """Return the line and the column of an offset, starting at 1.

        Args:
            offset: offset in the text.
        """
        # Number of lines that start at or before the offset.
        line = bisect.bisect_right(self._lines, offset)
        return line, offset - self._lines[line - 1] + 1

    def _error(self, message: str, node: Node) -> YamlError:
        """Create an error located at a node.

        Args:
            message: description of the problem.
            node: node with the problem.
        """
        return YamlError(message, *self._position(node.start_mark.index))

    def _construct(self, node: Node, active: set[int]) -> Any:
        """Convert a node into a value.

        Args:
            node: node to convert.
            active: identities of the collections that contain the node.
        """
        if isinstance(node, _AliasNode):
            if id(node.value) in active:
                raise self._error("recursive aliases are not supported", node)
            return self._construct(node.value, active)
        # Tag without its standard prefix.
        tag = node.tag.removeprefix(_TAG)
        if tag == "raw":
            if isinstance(node, ScalarNode):
                tag = _plain_type(node.value) if node.style is None else "str"
                return RawValue(self._construct_scalar(node, tag))
            return RawValue(self._construct_collection(node, active))
        if isinstance(node, ScalarNode) and tag in ("null", "bool", "int", "float", "str", "py"):
            return self._construct_scalar(node, tag)
        if (isinstance(node, SequenceNode) and tag == "seq") or (isinstance(node, MappingNode) and tag == "map"):
            return self._construct_collection(node, active)
        raise self._error(f"unknown tag {node.tag!r}", node)

    def _construct_scalar(self, node: ScalarNode, tag: str) -> Any:
        """Convert a scalar.

        Args:
            node: the scalar.
            tag: type of the scalar.
        """
        # Source of the scalar.
        text = node.value
        if tag == "str":
            return text
        if tag == "py":
            return PyExpr(text)
        if not _PLAIN[tag].fullmatch(text):
            raise self._error(f"invalid {tag} {text!r}", node)
        if tag == "null":
            return None
        if tag == "bool":
            return text.lower() == "true"
        try:
            if tag == "float":
                return float(text.replace(".inf", "inf").replace(".Inf", "inf").replace(".INF", "inf").lstrip(".")
                             if text.lower().endswith(("inf", "nan")) else text)  # fmt: skip
            return int(text, {"0o": 8, "0x": 16}.get(text[:2], 10))
        except ValueError as error:
            raise self._error(str(error), node) from None

    def _construct_collection(self, node: Node, active: set[int]) -> Any:
        """Convert a sequence or a mapping.

        Args:
            node: the collection.
            active: identities of the collections that contain the node.
        """
        # The collection is active while its entries are converted.
        active = active | {id(node)}
        if isinstance(node, SequenceNode):
            return [self._construct(item, active) for item in node.value]
        # The resulting mapping.
        result: dict[str, Any] = {}
        for key, value in node.value:
            # Scalar of the key, which may be written as an alias.
            scalar = key.value if isinstance(key, _AliasNode) else key
            if not isinstance(scalar, ScalarNode):
                raise self._error("keys must be strings", key)
            if scalar.value in result:
                raise self._error(f'duplicate key "{scalar.value}"', key)
            result[scalar.value] = self._construct(value, active)
        return result

    def locate(self, path: Sequence[Any]) -> tuple[int, int]:
        """Return the line and the column of a value, or of its nearest existing parent.

        A collection is located at its key. A value written through an alias is
        located at its anchor.

        Args:
            path: keys and indices leading to the value.
        """
        if self._root is None:
            return 1, 1
        # Node being visited, and the node at which it is located.
        node = anchor = self._root
        for key in path:
            if isinstance(node, _AliasNode):
                node = node.value
            # Entry of the collection, as its node and the node at which it is located.
            found: tuple[Node, Node] | None = None
            if isinstance(node, MappingNode):
                found = next(((v, k) for k, v in node.value if k.value == str(key)), None)
            elif isinstance(node, SequenceNode) and isinstance(key, int) and 0 <= key < len(node.value):
                found = (node.value[key], node.value[key])
            if found is None:
                break
            node, anchor = found
        if isinstance(node, _AliasNode):
            node = node.value
        if isinstance(node, ScalarNode):
            anchor = node
        return self._position(anchor.start_mark.index)

    # ----------------------------------------------------------------------
    # Editing
    # ----------------------------------------------------------------------

    def replace(self, data: Any) -> Document:
        """Return a document with other data, changing as little of the text as possible.

        Comments and formatting are kept, except within the values that are
        replaced as a whole. The entries of a list are matched by their `id`,
        and an entry that moves to another list takes its comments along. If an
        edit is not possible, such as a change of a value shared through an
        anchor, the whole document is written again without comments.

        Args:
            data: new value of the document.
        """
        # Line ending of the file.
        newline = "\r\n" if "\r\n" in self.text else "\n"
        # Source with uniform line endings, which ends with one.
        text = self.text.replace("\r\n", "\n")
        if text and not text.endswith("\n"):
            text += "\n"
        try:
            # Text after the edits.
            result = _Editor(Document(text)).run(data)
            if deep_equal(Document(result).data, data):
                return Document(result.replace("\n", newline))
        except (YamlError, _Unsupported):
            pass
        # The document written from scratch.
        document = Document(dump_yaml(data).replace("\n", newline))
        if "#" in text:
            logger.warning("a YAML document cannot be edited in place, its comments are lost")
        return document


class _Editor:
    """Computes the edits that turn a document into another one."""

    def __init__(self, document: Document) -> None:
        """Create an editor.

        Args:
            document: document whose line endings are uniform.
        """
        self.document = document
        # Source of the document.
        self.text = document.text
        # Entries of block sequences by `id`, with their data.
        self.entries: dict[str, tuple[_Item, Any, int]] = {}
        # Writer that moves existing entries.
        self.writer = _Writer(self._move)
        if document._root is not None:
            self._index(document._root)

    def run(self, data: Any) -> str:
        """Return the new text.

        Args:
            data: new value of the document.
        """
        # Root node of the document.
        root = self.document._root
        if root is None:
            return self.text + dump_yaml(data)
        # Edits of the text.
        edits: list[_Edit] = []
        if not self._diff_collection(root, self.document.data, data, edits):
            # The comments before the root are kept.
            start = root.start_mark.index
            # The new root, written from the first column.
            value = self.writer.follow(data, -2 if isinstance(data, (dict, list)) else 0, "", True).lstrip(" \n")
            edits = [(start, self._line_end(self._end(root)), value)]
        return self._apply(0, len(self.text), edits)

    def _apply(self, start: int, end: int, edits: list[_Edit]) -> str:
        """Return a part of the text after some edits.

        Args:
            start: offset of the part.
            end: offset after the part.
            edits: replacements within the part.
        """
        # Pieces of the result, and the offset up to which the text is processed.
        parts, position = [], start
        for left, right, value in sorted(edits, key=lambda edit: edit[:2]):
            if left < position:
                raise _Unsupported
            parts += [self.text[position:left], value]
            position = right
        return "".join([*parts, self.text[position:end]])

    # ----------------------------------------------------------------------
    # Positions
    # ----------------------------------------------------------------------

    def _line_start(self, offset: int) -> int:
        """Return the start of the line containing an offset.

        Args:
            offset: offset in the text.
        """
        return self.text.rfind("\n", 0, offset) + 1

    def _line_end(self, offset: int) -> int:
        """Return the end of the line containing an offset, before the line break.

        Args:
            offset: offset in the text.
        """
        # Offset of the line break.
        end = self.text.find("\n", offset)
        return len(self.text) if end < 0 else end

    def _end(self, node: Node) -> int:
        """Return the end of the content of a node, without the comments and blank lines after it.

        Args:
            node: any node.
        """
        # Range reported by the parser.
        start, end = node.start_mark.index, node.end_mark.index
        if isinstance(node, (MappingNode, SequenceNode)) and not node.flow_style and node.value:
            # Last value of the collection.
            last = node.value[-1]
            return self._end(last[1] if isinstance(node, MappingNode) else last)
        if isinstance(node, ScalarNode) and node.style in ("|", ">"):
            # A block scalar ends with its last line, unless it keeps the blank lines after it.
            source = self.text[start:end]
            if "+" in source.split("\n", 1)[0].split("#")[0]:
                return end - 1
            return start + len(source.rstrip())
        return end

    def _items(self, node: Node) -> Iterator[_Item]:
        """Iterate the entries of a block collection.

        Args:
            node: the collection.
        """
        if isinstance(node, MappingNode):
            for key, value in node.value:
                # Offsets of the key and of the colon.
                start, colon = key.start_mark.index, self.text.find(":", key.end_mark.index)
                if self.text[key.end_mark.index : colon].strip():
                    raise _Unsupported
                yield _Item(key.value, start, colon + 1, start - self._line_start(start), value)
            return
        # Offset after the previous entry.
        position = node.start_mark.index
        if node.tag == _TAG + "raw":
            # The entries follow the tag.
            position = self._line_end(position)
        for value in node.value:
            # Only blank space and comments precede the dash.
            match = re.compile(r"(?:\s|#[^\n]*)*-").match(self.text, position)
            if match is None:
                raise _Unsupported
            # Offset of the dash.
            start = match.end() - 1
            yield _Item(None, start, start + 1, start - self._line_start(start), value)
            position = self._end(value)

    def _is_inline(self, item: _Item) -> bool:
        """Return whether an entry follows a dash on the same line.

        Args:
            item: entry of a collection.
        """
        return bool(self.text[item.start - item.column : item.start].strip())

    def _bounds(self, item: _Item) -> tuple[int, int]:
        """Return the range of the lines of an entry, including the comments directly above it.

        Args:
            item: entry that starts on its own line.
        """
        # Start of the first line.
        start = item.start - item.column
        while start > 0:
            # Line above the range.
            above = self._line_start(start - 1)
            line = self.text[above : start - 1]
            if not line.startswith(" " * item.column + "#"):
                break
            start = above
        return start, self._line_end(max(self._end(item.node), item.after)) + 1

    # ----------------------------------------------------------------------
    # Moved entries
    # ----------------------------------------------------------------------

    def _index(self, node: Node) -> None:
        """Collect the entries of all block sequences by `id`.

        Args:
            node: root of the nodes to search.
        """
        if not isinstance(node, (MappingNode, SequenceNode)) or node.flow_style:
            return
        for item in self._items(node):
            # Identifier of the entry, if it has one.
            identifier = next(
                (v.value for k, v in item.node.value if k.value == "id" and isinstance(v, ScalarNode)), None
            ) if item.key is None and isinstance(item.node, MappingNode) else None  # fmt: skip
            if identifier is not None and not self._is_inline(item):
                self.entries.setdefault(identifier, (item, self.document._construct(item.node, set()), item.column))
            self._index(item.node)

    def _move(self, value: Any, indent: int) -> list[str] | None:
        """Return the lines of an existing entry at another position, or `None` if it is new.

        Args:
            value: entry to write.
            indent: column of its dash.
        """
        # Existing entry with the same `id`.
        found = self.entries.get(value["id"]) if isinstance(value, dict) and isinstance(value.get("id"), str) else None
        if found is None:
            return None
        # The entry, its data, and the column of its dash.
        item, data, column = found
        # Changes of the entry itself.
        edits: list[_Edit] = []
        self._diff(item, data, value, edits)
        # Range of the entry.
        start, end = self._bounds(item)
        # Lines at the old position.
        lines = self._apply(start, end, edits).removesuffix("\n").split("\n")
        if indent >= column:
            return [" " * (indent - column) + line if line.strip() else line for line in lines]
        # Number of columns to remove, as far as they are blank.
        shift = column - indent
        return [line[min(shift, len(line) - len(line.lstrip(" "))) :] for line in lines]

    # ----------------------------------------------------------------------
    # Comparison
    # ----------------------------------------------------------------------

    def _diff(self, item: _Item, old: Any, new: Any, edits: list[_Edit]) -> None:
        """Compute the edits of the value of an entry.

        Args:
            item: the entry.
            old: current value.
            new: requested value.
            edits: receives the edits.
        """
        if deep_equal(old, new) or self._diff_collection(item.node, old, new, edits):
            return
        # Range of the current value.
        start, end = item.node.start_mark.index, max(self._end(item.node), item.after)
        # Comment after the value, or after the key if the value starts below it.
        after = item.after if "\n" in self.text[item.after : start] else end
        comment = self.text[after : self._line_end(after)]
        # Text of the new value, whose first line ends with the comment.
        value = self.writer.follow(new, item.column, comment.strip(), item.key is None)
        if comment.strip():
            # The distance between the value and the comment is kept.
            value = value.replace(" " + comment.strip(), comment.rstrip(), 1)
        edits.append((item.after, self._line_end(end), value))

    def _diff_collection(self, node: Node, old: Any, new: Any, edits: list[_Edit]) -> bool:
        """Compute the edits of the entries of a collection.

        Args:
            node: node of the current value.
            old: current value.
            new: requested value.
            edits: receives the edits.

        Returns:
            whether it is possible; otherwise the value must be replaced as a whole.
        """
        if isinstance(old, RawValue) and isinstance(new, RawValue):
            old, new = old.value, new.value
        if not isinstance(node, (MappingNode, SequenceNode)) or node.flow_style or type(old) is not type(new):
            return False
        # Current entries.
        items = list(self._items(node))
        if isinstance(new, dict):
            return self._diff_keys(items, old, new, edits)
        return self._diff_entries(items, old, new, edits)

    def _diff_keys(self, items: list[_Item], old: dict[str, Any], new: dict[str, Any], edits: list[_Edit]) -> bool:
        """Compute the edits of a mapping, see `_diff_collection()`.

        Args:
            items: current entries.
            old: current value.
            new: requested value.
            edits: receives the edits.
        """
        # Entries that remain.
        kept = [item for item in items if item.key in new]
        if not kept:
            return False
        # Offset before which the deleted entries have been handled.
        position = 0
        if items[0] is not kept[0] and self._is_inline(items[0]):
            # The first remaining key moves next to the dash.
            position = kept[0].start
            edits.append((items[0].start, position, ""))
        for item in items:
            if item.key in new:
                self._diff(item, old[item.key], new[item.key], edits)
            elif item.start >= position:
                edits.append((*self._bounds(item), ""))
        # New keys follow the last existing one.
        added = {key: value for key, value in new.items() if key not in old}
        if added:
            # Offset after the last entry.
            end = self._bounds(items[-1])[1]
            edits.append((end, end, "".join(f"{line}\n" for line in self.writer.keys(added, items[0].column))))
        return True

    def _diff_entries(self, items: list[_Item], old: list[Any], new: list[Any], edits: list[_Edit]) -> bool:
        """Compute the edits of a sequence, see `_diff_collection()`.

        Args:
            items: current entries.
            old: current value.
            new: requested value.
            edits: receives the edits.
        """
        # Indices of the corresponding entries.
        pairs = _align(old, new)
        if not pairs or (self._is_inline(items[0]) and pairs[0] != (0, 0)):
            return False
        # Current entries that remain.
        kept = {i for i, _ in pairs}
        for index, item in enumerate(items):
            if index not in kept:
                edits.append((*self._bounds(item), ""))
        for i, j in pairs:
            self._diff(items[i], old[i], new[j], edits)
        # Previous indices in both lists.
        last_i, last_j = -1, -1
        for i, j in [*pairs, (len(old), len(new))]:
            # Lines of the entries added before this pair.
            lines = [line for value in new[last_j + 1 : j] for line in self.writer.item(value, items[0].column)]
            if lines:
                # They follow the previous entry, or precede the first one.
                offset = self._bounds(items[last_i])[1] if last_i >= 0 else self._bounds(items[0])[0]
                edits.append((offset, offset, "".join(f"{line}\n" for line in lines)))
            last_i, last_j = i, j
        return True


def _align(old: list[Any], new: list[Any]) -> list[tuple[int, int]]:
    """Return the indices of the corresponding entries of two lists, in order.

    Entries with an `id` correspond if it is the same. The others correspond if
    they are equal, or if they are at the same place between two such pairs.

    Args:
        old: current list.
        new: requested list.
    """

    def identify(value: Any) -> str | None:
        """Return the `id` of an entry, if any.

        Args:
            value: the entry.
        """
        # Candidate, which may be anything.
        identifier = value.get("id") if isinstance(value, dict) else None
        return identifier if isinstance(identifier, str) else None

    # Identifiers of the entries.
    old_ids, new_ids = [*map(identify, old)], [*map(identify, new)]

    def matches(i: int, j: int) -> bool:
        """Return whether two entries correspond.

        Args:
            i: index in the current list.
            j: index in the requested list.
        """
        if old_ids[i] is not None or new_ids[j] is not None:
            return old_ids[i] == new_ids[j]
        return deep_equal(old[i], new[j])

    # Length of the longest common subsequence of the lists from `i` and `j` on.
    table = [[0] * (len(new) + 1) for _ in range(len(old) + 1)]
    # Whether each pair of entries corresponds.
    same = [[matches(i, j) for j in range(len(new))] for i in range(len(old))]
    for i in reversed(range(len(old))):
        for j in reversed(range(len(new))):
            table[i][j] = table[i + 1][j + 1] + 1 if same[i][j] else max(table[i + 1][j], table[i][j + 1])
    # Corresponding entries, and the current position in both lists.
    pairs: list[tuple[int, int]] = []
    i = j = 0
    while i < len(old) and j < len(new):
        if same[i][j]:
            pairs.append((i, j))
            i, j = i + 1, j + 1
        elif table[i + 1][j] >= table[i][j + 1]:
            i += 1
        else:
            j += 1
    # Pairs including the entries that were changed in place.
    result: list[tuple[int, int]] = []
    last_i, last_j = -1, -1
    for i, j in [*pairs, (len(old), len(new))]:
        # Entries without `id` between two pairs.
        left = [index for index in range(last_i + 1, i) if old_ids[index] is None]
        right = [index for index in range(last_j + 1, j) if new_ids[index] is None]
        result += [*zip(left, right, strict=False), (i, j)]
        last_i, last_j = i, j
    return result[:-1]
