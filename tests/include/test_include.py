"""Ported from the tests of upstream `packages/include`."""

import asyncio
import os
import pathlib
import random

import pytest
from pycordis import Component, Context, Result, ValidationError
from pycordis_include import ConfigFileError, Document, Include
from pycordis_include.journal import flatten
from pycordis_logger import Exporter, Logger, LoggerService
from pycordis_spec import PyExpr, Spec

SOURCE = """\
# the first item
- id: a
  # what to run
  name: demo:item
  # its value
  config: 1 # initial
# a group
- id: g
  name: pycordis_group
  config:
    # an inner item
    - id: b
      name: demo:item
      config: !!py 1 + 1
"""


@pytest.fixture
def seq(register):
    """Register a component `demo:item` that records its configs."""
    records = []

    def item(ctx, config):
        """Record the config and the disposal."""
        records.append(config)
        return lambda: records.append(("dispose", config))

    register("item", item)
    return records


@pytest.fixture
def path(tmp_path):
    """Create a config file."""
    file = tmp_path / "cordis.yml"
    file.write_text(SOURCE, encoding="utf-8")
    return file


async def load(path, **options):
    """Load a config file and wait for its components."""
    root = Context()
    fiber = root.use(Include, {"path": str(path), **options})
    include = await fiber
    await include.settle()
    return fiber, include


async def test_load_and_dispose(path, seq):
    """The components of nested groups run until the include is disposed."""
    fiber, include = await load(path)
    assert sorted(seq) == [1, 2]
    assert include.resolve("b").config["config"] == PyExpr("1 + 1")
    await fiber.dispose()
    assert len(seq) == 4
    assert path.read_text(encoding="utf-8") == SOURCE


async def test_refresh(path, seq):
    """Only the entries that changed in the file are affected."""
    _, include = await load(path)
    seq.clear()
    path.write_text(SOURCE.replace("1 + 1", "3"), encoding="utf-8")
    await include.refresh()
    await include.settle()
    assert seq == [("dispose", 2), 3]


async def test_missing_file(path, seq, tmp_path):
    """A missing file is an error, unless initial entries are given."""
    with pytest.raises(FileNotFoundError, match="config file not found"):
        await load(tmp_path / "none.yml")
    await load(tmp_path / "new.yml", initial=[{"id": "a", "name": "demo:item", "config": 7}])
    assert seq == [7]
    assert (tmp_path / "new.yml").read_text() == "- id: a\n  name: demo:item\n  config: 7\n"
    path.write_text("- [", encoding="utf-8")
    with pytest.raises(ConfigFileError, match="failed to parse"):
        await load(path, initial=[])
    assert path.read_text() == "- ["


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("a: 1\n", r"must be a top-level array \(at .*cordis.yml:1:1\)"),
        ("", "must be a top-level array"),
        ("- 1\n", r"spec must be an object \(at .*:1:3\)"),
        ("- id: a\n", r"name is required \(at .*:1:3\)"),
        ("- name: x\n", r"id is required \(at .*:1:3\)"),
        ("- id: a\n  name: x\n- id: a\n  name: y\n", r'duplicate id "a" \(at .*:3:7\)'),
        ("- id: a\n  name: x\n  disabled: 1\n", r"disabled must be a boolean \(at .*:3:13\)"),
        ("- id: a\n  name: pycordis_group\n  config: 1\n", r"config of a group must be an array \(at .*:3:11\)"),
        ("- id: a\n  name: pycordis_group\n  config:\n    - id: a\n      name: x\n", r"duplicate id .*:4:11\)"),
        ("- id: [\n", r"\(at .*:2:1\)"),
    ],
)
async def test_invalid_file(path, text, message):
    """Problems of a file are reported with their positions."""
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ConfigFileError, match=message):
        await load(path)


async def test_file_turning_invalid(path, seq, caplog):
    """An invalid change is ignored until the file is fixed."""
    _, include = await load(path)
    seq.clear()
    path.write_text(SOURCE + "- id: a\n  name: x\n", encoding="utf-8")
    await include.refresh()
    assert seq == [] and "duplicate id" in caplog.text
    path.write_text(SOURCE.replace("config: 1", "config: 5"), encoding="utf-8")
    await include.refresh()
    await include.settle()
    assert seq == [("dispose", 1), 5]


async def test_error_locations(path, seq, caplog):
    """Import, expression and component errors point into the file."""
    path.write_text("- id: a\n  name: no_such_module_x\n- id: b\n  name: demo:item\n  config:\n    x: !!py 1 / 0\n")
    root = Context()
    include = await root.use(Include, {"path": str(path)})
    with pytest.raises(ExceptionGroup) as info:
        await include.settle()
    notes = ["\n".join(error.__notes__) for error in info.value.exceptions]
    assert "cordis.yml:2:9" in notes[0]
    assert "config.x" in notes[1] and "cordis.yml:6:8" in notes[1]


async def test_create_update_remove(path, seq):
    """Changes at runtime reach both the components and the file, which keeps its comments."""
    _, include = await load(path)
    seq.clear()
    id = include.create({"name": "demo:item", "config": 3}, parent="g", position=0)
    include.update("a", {"config": 4})
    await include.settle()
    assert sorted(map(str, seq)) == ["('dispose', 1)", "3", "4"]
    expected = SOURCE.replace("config: 1 #", "config: 4 #").replace(
        "    # an inner item\n", f"    - id: {id}\n      name: demo:item\n      config: 3\n    # an inner item\n"
    )
    assert path.read_text(encoding="utf-8") == expected
    include.remove(id)
    include.update("a", {"config": 1})
    await include.settle()
    assert path.read_text(encoding="utf-8") == SOURCE
    include.update("a", {"disabled": True, "config": None})
    await include.settle()
    assert "config: 1" not in path.read_text(encoding="utf-8")


async def test_transfer(path, seq):
    """An entry moves to another group with its comments."""
    _, include = await load(path)
    include.update("b", {}, parent=None, position=0)
    await include.settle()
    text = path.read_text(encoding="utf-8")
    assert text.index("# an inner item\n- id: b\n  name: demo:item") == 0
    assert include.resolve("b").fiber is not None
    include.update("b", {}, parent="g")
    await include.settle()
    assert "    # an inner item\n    - id: b\n" in path.read_text(encoding="utf-8")


async def test_invalid_operations(path, seq):
    """An invalid operation changes nothing."""
    _, include = await load(path)
    with pytest.raises(ValidationError, match="name must be a string"):
        include.create({"name": 1})
    with pytest.raises(ValidationError, match='duplicate id "b"'):
        include.create({"id": "b", "name": "x"})
    with pytest.raises(KeyError, match="cannot resolve group a"):
        include.create({"name": "x"}, parent="a")
    with pytest.raises(KeyError, match="cannot resolve declaration none"):
        include.update("none", {})
    with pytest.raises(KeyError, match="cannot resolve declaration none"):
        include.remove("none")
    with pytest.raises(ValueError, match="cannot transfer g into itself"):
        include.update("g", {}, parent="g")
    await include.settle()
    assert path.read_text(encoding="utf-8") == SOURCE


async def test_write_back_by_components(path, seq):
    """A component can save its own config, or disable itself."""
    fiber, include = await load(path)
    await include.resolve("b").fiber.update({"x": 1})
    await include.settle()
    assert "      config:\n        x: 1\n" in path.read_text(encoding="utf-8")
    await include.resolve("a").fiber.dispose()
    await include.settle()
    assert "config: 1 # initial\n  disabled: true\n" in path.read_text(encoding="utf-8")
    assert seq.count({"x": 1}) == 1
    await fiber.dispose()


async def test_merge_file_and_runtime_edits(path, seq):
    """Edits of different values are merged."""
    _, include = await load(path)
    path.write_text(SOURCE.replace("1 + 1", "5"), encoding="utf-8")
    include.update("a", {"config": 4})
    await include.settle()
    text = path.read_text(encoding="utf-8")
    assert "config: 4 # initial" in text and "config: !!py 5" in text
    assert include.resolve("b").config["config"] == PyExpr("5")


async def test_file_wins_a_conflict(path, seq, caplog):
    """If both sides change the same value, the file wins and the conflict is logged."""
    _, include = await load(path)
    path.write_text(SOURCE.replace("config: 1", "config: 9"), encoding="utf-8")
    include.update("a", {"config": 4, "disabled": False})
    await include.settle()
    text = path.read_text(encoding="utf-8")
    assert "config: 9 # initial\n  disabled: false" in text
    assert include.resolve("a").config["config"] == 9
    assert "conflict" in caplog.text


async def test_runtime_edit_of_an_entry_removed_from_the_file(path, seq, caplog):
    """The entry stays removed."""
    _, include = await load(path)
    text = SOURCE[SOURCE.index("# a group") :]
    path.write_text(text, encoding="utf-8")
    include.update("a", {"config": 4})
    await include.settle()
    assert path.read_text(encoding="utf-8") == text
    assert include.resolve("a") is None and "conflict" in caplog.text


async def test_never_writes_over_an_invalid_file(path, seq):
    """A pending change waits until the file can be parsed."""
    _, include = await load(path)
    path.write_text("- [", encoding="utf-8")
    include.update("a", {"config": 4})
    await include.flush()
    assert path.read_text() == "- ["
    path.write_text(SOURCE, encoding="utf-8")
    await include.refresh()
    await include.settle()
    assert "config: 4 # initial" in path.read_text(encoding="utf-8")


async def test_failed_write_is_retried(path, seq, monkeypatch, caplog):
    """A change that cannot be written stays in memory, and is written on disposal."""
    fiber, include = await load(path)

    def fail(*args):
        """Fail like a full disk."""
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail)
        include.update("a", {"config": 4})
        await include.settle()
    assert path.read_text(encoding="utf-8") == SOURCE and "disk full" in caplog.text
    assert include.resolve("a").config["config"] == 4
    await fiber.dispose()
    assert "config: 4" in path.read_text(encoding="utf-8")
    assert [item.name for item in path.parent.iterdir()] == ["cordis.yml"]


async def test_transient_rename_error(path, seq, monkeypatch):
    """A file that is briefly locked, e.g. by an antivirus, is retried."""
    _, include = await load(path)
    replace, calls = os.replace, []

    def flaky(source, target):
        """Fail twice like a locked file, then replace it."""
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("locked")
        replace(source, target)

    monkeypatch.setattr(os, "replace", flaky)
    include.update("a", {"config": 4})
    await include.settle()
    assert len(calls) == 3 and "config: 4" in path.read_text(encoding="utf-8")


async def test_transient_read_error(path, seq, monkeypatch):
    """A locked file is read again, since no other change may follow."""
    _, include = await load(path)
    read, calls = pathlib.Path.read_bytes, []

    def flaky(self):
        """Fail twice like a locked file, then read it."""
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("locked")
        return read(self)

    path.write_text(SOURCE.replace("config: 1 ", "config: 55 "), encoding="utf-8")
    monkeypatch.setattr(pathlib.Path, "read_bytes", flaky)
    await include.refresh()
    await include.settle()
    assert seq[-1] == 55


async def test_watch(path, seq):
    """With `watch`, changes of the file are applied automatically."""
    _, include = await load(path, watch=True, interval=0.01)
    path.write_text(SOURCE.replace("config: 1 ", "config: 55 "), encoding="utf-8")
    async with asyncio.timeout(5):
        while 55 not in seq:
            await asyncio.sleep(0.01)
    # its own writes do not trigger a reload
    include.update("a", {"config": 6})
    await include.settle()
    count = len(seq)
    await asyncio.sleep(0.05)
    assert len(seq) == count


async def test_relative_component_and_nested_include(path, seq, tmp_path):
    """Names and paths are relative to the file that contains them."""
    folder = tmp_path / "sub"
    folder.mkdir()
    (folder / "local.py").write_text("def apply(ctx, config):\n    config.append('local')\n")
    (folder / "inner.yml").write_text("- id: x\n  name: ./local.py\n  config: !!py ctx['records']\n  inject: [records]\n")
    path.write_text("- id: i\n  name: pycordis_include\n  config:\n    path: sub/inner.yml\n")
    root = Context()
    records = []
    root.provide("records", records)
    include = await root.use(Include, {"path": str(path)})
    await include.settle()
    await include.resolve("i").fiber._instance.settle()
    assert records == ["local"]


async def test_service_wiring_across_entries(tmp_path, register):
    """The order of the entries does not matter."""
    seen = []
    register("db", lambda ctx, config: ctx.provide("db", config))
    register("app", lambda ctx, config: seen.append(config))
    file = tmp_path / "app.yml"
    file.write_text("- id: app\n  name: demo:app\n  inject: [db]\n  config: !!py f'use {db}'\n- id: db\n  name: demo:db\n  config: main\n")
    _, include = await load(file)
    assert seen == ["use main"]
    include.update("db", {"config": "other"})
    await include.settle()
    assert seen == ["use main", "use other"]


async def test_invalid_include_config():
    """The options of an include are validated."""
    for config, message in [(None, "path is required"), ({"path": 1}, "path is required"), ({"path": "x", "wach": 1}, "wach")]:
        with pytest.raises(ValidationError, match=message):
            await Context().use(Include, config)


async def test_unsupported_extension(tmp_path):
    """Only YAML files are supported."""
    with pytest.raises(ValueError, match="is not supported"):
        await load(tmp_path / "app.json")


async def test_validation_location(path, register):
    """An invalid value of a component is located in the file."""

    class Schema:
        """Reject every config."""

        @staticmethod
        def validate(value):
            """Report a problem of the port."""
            return Result(issues=[{"message": "must be positive", "path": ("port",)}])

    register("strict", Component.define(lambda ctx, config: None, Config=Schema))
    path.write_text("- id: a\n  name: demo:strict\n  config:\n    port: -1\n")
    include = await Context().use(Include, {"path": str(path)})
    with pytest.raises(ExceptionGroup) as info:
        await include.settle()
    assert any("config.port" in note and "cordis.yml:4:11" in note for note in info.value.exceptions[0].__notes__)


async def test_read_only_file(path, seq, monkeypatch, caplog):
    """Changes of a read-only file stay in memory."""
    _, include = await load(path)
    monkeypatch.setattr(os, "access", lambda *args: False)
    include.update("a", {"config": 4})
    await include.settle()
    assert path.read_text(encoding="utf-8") == SOURCE and "read-only" in caplog.text
    assert include.resolve("a").config["config"] == 4


async def test_deleted_file(path, seq, caplog):
    """The components keep running, and a change does not create the file again."""
    _, include = await load(path)
    path.unlink()
    await include.refresh()
    include.update("a", {"config": 4})
    await include.settle()
    assert not path.exists() and seq[-1] == 4


async def test_declarations_of_components_are_not_saved(path, register):
    """A component may create declarations of its own, which are not part of the file."""
    register("child", lambda ctx, config: None)
    register("item", lambda ctx, config: ctx.use(Spec, {"id": "inner", "name": "demo:child"}) and None)
    _, include = await load(path)
    assert include.resolve("inner") is None and include.resolve("a") is not None


async def unlocked(action):
    """Access the file like an editor, which waits while the loader replaces it."""
    while True:
        try:
            return action()
        except PermissionError:
            await asyncio.sleep(0.001)


@pytest.mark.parametrize("seed", range(20))
async def test_random_races(path, seq, seed):
    """Whatever the order of the edits, the file, the tree and the components agree at the end."""
    rng = random.Random(seed)
    fiber, include = await load(path)
    for step in range(25):
        ids = [id for id in flatten(include._tree) if id != "g"]
        action = rng.randrange(6)
        if action == 0:
            include.create({"name": "demo:item", "config": step}, parent=rng.choice([None, "g"]), position=0)
        elif action == 1 and len(ids) > 1:
            include.remove(rng.choice(ids))
        elif action == 2 and ids:
            include.update(rng.choice(ids), {"config": step}, parent=rng.choice([None, "g"]))
        elif action == 3 and ids:
            spec = include.resolve(rng.choice(ids))
            component = spec.fiber if spec is not None else None
            if component is not None and component.is_live:
                component.update(-step)
        elif action == 4:
            text = await unlocked(lambda: path.read_text(encoding="utf-8"))
            text += f"- id: f{step}\n  name: demo:item\n  config: {step}\n"
            await unlocked(lambda text=text: path.write_text(text, encoding="utf-8"))
            await include.refresh()
        else:
            await asyncio.sleep(rng.choice([0, 0.001]))
    await include.settle()
    data = Document(path.read_text(encoding="utf-8")).data
    assert data == include._tree == include._document.data
    assert not include._journal
    running = {id: spec.config.get("config") for id, spec in include._specs.items() if id != "g"}
    entries = [entry for item in data for entry in (item["config"] if item["id"] == "g" else [item])]
    assert running == {entry["id"]: entry.get("config") for entry in entries}
    assert "# a group" in path.read_text(encoding="utf-8")
    await fiber.dispose()
    started = [item for item in seq if not isinstance(item, tuple)]
    assert len(started) * 2 == len(seq)


async def test_file_locked_by_reading(path, seq, monkeypatch, caplog):
    """On some network shares, a file that was just read cannot be replaced until its metadata is requested."""
    _, include = await load(path)
    read, stat, replace = pathlib.Path.read_bytes, pathlib.Path.stat, os.replace
    locked = set()

    def read_bytes(self):
        """Lock the file by reading it."""
        locked.add(str(self))
        return read(self)

    def get_stat(self, **options):
        """Unlock the file by requesting its metadata."""
        locked.discard(str(self))
        return stat(self, **options)

    def replace_unlocked(source, target):
        """Replace the file unless it is locked."""
        if str(target) in locked:
            raise PermissionError("locked")
        replace(source, target)

    monkeypatch.setattr(pathlib.Path, "read_bytes", read_bytes)
    monkeypatch.setattr(pathlib.Path, "stat", get_stat)
    monkeypatch.setattr(os, "replace", replace_unlocked)
    include.update("a", {"config": 4})
    await include.settle()
    assert "config: 4" in read(path).decode() and not caplog.records


async def test_generated_id_is_not_a_number(path, seq, monkeypatch):
    """A generated identifier is written without quotes."""
    _, include = await load(path)
    monkeypatch.setattr("secrets.token_hex", lambda size: "20453437")
    id = include.create({"name": "demo:item"})
    await include.settle()
    assert f"- id: {id}\n" in path.read_text(encoding="utf-8")


async def test_logger_option(seq, path):
    """The lifecycle of the components is logged on request, except for groups."""
    root = Context()
    service = await root.use(LoggerService)
    fiber = root.use(Include, {"path": str(path), "logger": True})
    include = await fiber
    await include.settle()
    include.update("a", {"config": 3})
    await include.settle()
    include.remove("b")
    await include.settle()
    texts = [Logger.format(Exporter(), message) for message in service.buffer]
    names = {message.name for message in service.buffer}
    assert names == {"spec"}
    assert texts == [f"{step} component demo:item" for step in ("apply", "apply", "reload", "unload")]
    await fiber.dispose()
