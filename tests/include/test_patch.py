"""Ported from the tests of upstream `packages/include` that concern `patches`."""

import asyncio
import random
import threading

import pytest
from pycordis import Context, ValidationError
from pycordis_include import ConfigFileError, Document, Include, dump_yaml
from pycordis_include import include as module
from pycordis_include.journal import flatten
from pycordis_spec import PyExpr


@pytest.fixture
def running(register):
    """Register a component `demo:item`, and return the configs of its running instances."""
    configs = []

    def item(ctx, config):
        """Keep the config in the list while the instance is running."""
        configs.append(config)
        return lambda: configs.remove(config)

    register("item", item)
    return configs


def item(id, config=1, **options):
    """Declare an item."""
    return {"id": id, "name": "demo:item", "config": config, **options}


def group(id, *entries):
    """Declare a group."""
    return {"id": id, "name": "pycordis_group", "config": list(entries)}


async def load(tmp_path, data, patches):
    """Load a file with patches given by the caller."""
    path = tmp_path / "inner.yml"
    path.write_text(dump_yaml(data), encoding="utf-8")
    fiber = Context().use(Include, {"path": str(path), "patches": patches})
    include = await fiber
    await include.settle()
    return fiber, include


class Nested:
    """An outer file that includes an inner file with patches."""

    def __init__(self, tmp_path):
        """Remember the paths of the files."""
        self.outer_path = tmp_path / "outer.yml"
        self.inner_path = tmp_path / "inner.yml"

    async def start(self, inner, patches):
        """Write and load both files; `patches` is a list or the YAML text of the outer file."""
        self.inner_text = dump_yaml(inner)
        self.inner_path.write_text(self.inner_text, encoding="utf-8")
        if not isinstance(patches, str):
            entry = {"id": "inc", "name": "pycordis_include", "config": {"path": "inner.yml", "patches": patches}}
            patches = dump_yaml([entry])
        self.outer_path.write_text(patches, encoding="utf-8")
        self.fiber = Context().use(Include, {"path": str(self.outer_path)})
        self.outer = await self.fiber
        await self.settle()
        return self

    @property
    def inner(self):
        """The running inner loader."""
        return self.outer.resolve("inc").fiber.snapshot.value

    async def settle(self):
        """Wait for both loaders, which may cause changes in each other."""
        for _ in range(3):
            await self.outer.settle()
            await self.inner.settle()

    def patches(self):
        """Read the patches from the outer file."""
        return Document(self.outer_path.read_text(encoding="utf-8")).data[0]["config"]["patches"]

    def data(self):
        """Read the entries from the inner file."""
        return Document(self.inner_path.read_text(encoding="utf-8")).data


@pytest.fixture
def nested(tmp_path, running):
    """Create the pair of files."""
    return Nested(tmp_path)


@pytest.fixture
def hold(monkeypatch):
    """Return `(entered, open)`: writes signal the first event, and wait for the second one."""
    entered, gate, write = threading.Event(), threading.Event(), module._write_text

    def held(*args):
        """Signal the write, and wait until it may continue."""
        entered.set()
        assert gate.wait(5)
        write(*args)

    def start():
        """Hold the writes from now on."""
        monkeypatch.setattr(module, "_write_text", held)

    yield start, entered, gate
    gate.set()


# application


@pytest.mark.parametrize(
    ("patches", "expected"),
    [
        ([], ["a", "b", "c"]),
        ([{"id": "a", "disabled": True}], ["b", "c"]),
        ([{"id": "a", "config": "A"}, {"id": "c", "config": "C"}], ["A", "C", "b"]),
        ([{"id": "a", "name": "demo:item", "config": "A"}], ["A", "b", "c"]),
        ([{"insert": [item("x", "x")]}], ["a", "b", "c", "x"]),
        ([{"id": "g", "insert": [item("x", "x")]}], ["a", "b", "c", "x"]),
        ([{"insert": [item("x", "x")]}, {"id": "x", "config": "X"}], ["X", "a", "b", "c"]),
        ([{"id": "g", "config": [item("x", "x")]}, {"id": "x", "config": "X"}], ["X", "a", "b"]),
        ([{"id": "a", "config": PyExpr("'A' + 'A'")}], ["AA", "b", "c"]),
        ([{"id": "a", "config": 1}, {"id": "a", "config": "A"}], ["A", "b", "c"]),
    ],
)
async def test_apply(tmp_path, running, patches, expected):
    """Patches change the running entries, but not the file."""
    data = [item("a", "a"), item("b", "b"), group("g", item("c", "c"))]
    fiber, _ = await load(tmp_path, data, patches)
    assert sorted(running) == expected
    await fiber.dispose()
    assert running == []
    assert (tmp_path / "inner.yml").read_text(encoding="utf-8") == dump_yaml(data)


async def test_null_removes_a_key(tmp_path, running):
    """A patch can remove a key of an entry."""
    await load(tmp_path, [item("a", 1, disabled=True)], [{"id": "a", "disabled": None}])
    assert running == [1]


@pytest.mark.parametrize(
    ("patch", "message"),
    [
        ({"id": "x", "config": 2}, "entry x not found"),
        ({"id": "a", "name": "other", "config": 2}, "name mismatch for a"),
        ({"id": "x", "insert": []}, "entry x not found"),
        ({"id": "a", "insert": []}, "entry a is not a group"),
    ],
)
async def test_skipped_patches(tmp_path, running, caplog, patch, message):
    """A patch without a matching target is skipped with a warning."""
    await load(tmp_path, [item("a")], [patch])
    assert running == [1] and message in caplog.text


@pytest.mark.parametrize(
    ("patches", "message"),
    [
        ({}, "patches must be an array"),
        ([1], "patch must be an object"),
        ([{"config": 1}], "id is required"),
        ([{"id": "a", "confg": 1}], 'unknown key "confg"'),
        ([{"insert": 1}], "insert must be an array"),
        ([{"insert": [item("x")], "disabled": True}], "insert cannot be combined with disabled"),
        ([{"insert": [{"name": "x"}]}], "id is required"),
        ([{"insert": [item("x")]}, {"insert": [item("x")]}], 'duplicate id "x"'),
        ([{"insert": [item("a")]}], 'duplicate id "a"'),
        ([{"id": "a", "disabled": 1}], "disabled must be a boolean"),
    ],
)
async def test_invalid_patches(tmp_path, running, patches, message):
    """Invalid patches prevent the start."""
    with pytest.raises((ConfigFileError, ValidationError), match=message):
        await load(tmp_path, [item("a")], patches)


# updates


async def test_update_in_place(tmp_path, running):
    """New patches only affect the entries that they change."""
    fiber, include = await load(tmp_path, [item("a", 1), item("b", 2)], [{"id": "a", "config": 10}])
    before = include.resolve("b").fiber
    await fiber.update({**fiber.config, "patches": [{"id": "a", "config": 11}]})
    await include.settle()
    assert sorted(running) == [2, 11]
    await fiber.update({**fiber.config, "patches": None})
    await include.settle()
    assert sorted(running) == [1, 2]
    assert fiber.snapshot.value is include and include.resolve("b").fiber is before


async def test_rejected_update(tmp_path, running, caplog):
    """Patches that conflict with the file are ignored, and the accepted ones remain."""
    fiber, include = await load(tmp_path, [item("a", 1)], [{"id": "a", "config": 2}])
    await fiber.update({**fiber.config, "patches": [{"insert": [item("a", 3)]}]})
    await include.settle()
    assert running == [2] and "duplicate id" in caplog.text
    include.update("a", {"config": 4})
    await include.settle()
    assert running == [4] and fiber.config["patches"] == [{"id": "a", "config": 4}]


async def test_reload_applies_patches(tmp_path, running, caplog):
    """The patches are applied to every state of the file, which must not conflict with them."""
    _, include = await load(tmp_path, [item("a", 1)], [{"id": "a", "config": 2}, {"insert": [item("x", 9)]}])
    path = tmp_path / "inner.yml"
    path.write_text(dump_yaml([item("a", 5), item("b", 6)]), encoding="utf-8")
    await include.refresh()
    await include.settle()
    assert sorted(running) == [2, 6, 9]
    path.write_text(dump_yaml([item("x", 5)]), encoding="utf-8")
    await include.refresh()
    await include.settle()
    assert sorted(running) == [2, 6, 9] and 'duplicate id "x"' in caplog.text


# write-back


async def test_write_to_the_patch(nested, running, caplog):
    """A change of a patched key goes to the outer file, which keeps its comments."""
    text = """\
# the inner file
- id: inc
  name: pycordis_include
  config:
    path: inner.yml
    patches:
      # start it here
      - id: a # target
        # its state
        disabled: true # off
      # another one
      - insert:
          # new entry
          - id: x
            name: demo:item
            config: !!py 1 + 1
"""
    await nested.start([item("a", 1)], text)
    assert running == [2]
    loader = nested.inner
    nested.inner.update("a", {"disabled": False})
    await nested.settle()
    assert sorted(running) == [1, 2]
    assert nested.inner_path.read_text(encoding="utf-8") == nested.inner_text
    assert nested.outer_path.read_text(encoding="utf-8") == text.replace("disabled: true", "disabled: false")
    assert nested.inner is loader and not caplog.records


@pytest.mark.parametrize(
    ("patches", "initial", "expected"),
    [
        (
            [{"insert": [item("x", 1)]}, {"id": "x", "config": 2}],
            2,
            [{"insert": [item("x", 1, disabled=False)]}, {"id": "x", "config": 3}],
        ),
        (
            [{"insert": [item("x", 1)]}, {"id": "x", "config": 0}, {"id": "x", "config": 2}],
            2,
            [{"insert": [item("x", 1, disabled=False)]}, {"id": "x", "config": 0}, {"id": "x", "config": 3}],
        ),
        ([{"insert": [item("x", 1)]}], 1, [{"insert": [item("x", 3, disabled=False)]}]),
        (
            [{"id": "x", "config": 2}, {"insert": [item("x", 1)]}],
            1,
            [{"id": "x", "config": 2}, {"insert": [item("x", 3, disabled=False)]}],
        ),
        (
            [{"insert": [item("x", 1)]}, {"id": "x", "config": 2}, {"id": "x", "name": "wrong", "config": 9}],
            2,
            [{"insert": [item("x", 1, disabled=False)]}, {"id": "x", "config": 3}, {"id": "x", "name": "wrong", "config": 9}],
        ),
    ],
)
async def test_owner_of_each_key(nested, running, patches, initial, expected):
    """Each key is written where its current value comes from."""
    await nested.start([], patches)
    assert running == [initial]
    nested.inner.update("x", {"config": 3, "disabled": False})
    await nested.settle()
    assert running == [3] and nested.patches() == expected
    assert nested.inner_path.read_text(encoding="utf-8") == nested.inner_text


async def test_skipped_patch_owns_nothing(nested, running):
    """A change is written to the file if the patch does not apply."""
    patches = [{"id": "x", "name": "wrong", "config": 2}]
    await nested.start([item("x", 1)], patches)
    nested.inner.update("x", {"config": 3})
    await nested.settle()
    assert running == [3] and nested.patches() == patches and nested.data() == [item("x", 3)]


async def test_members_of_a_patched_group(nested, running):
    """Entries are changed, created and removed in the patch that supplies their group."""
    await nested.start([group("g", item("hidden", 0))], [{"id": "g", "config": [item("a", 1)]}])
    assert running == [1]
    nested.inner.update("a", {"config": 2})
    nested.inner.create(item("b", 5), "g")
    await nested.settle()
    assert sorted(running) == [2, 5]
    assert nested.patches() == [{"id": "g", "config": [item("a", 2), item("b", 5)]}]
    nested.inner.remove("a")
    nested.inner.remove("b")
    await nested.settle()
    assert running == [] and nested.patches() == [{"id": "g", "config": []}]
    assert nested.inner_path.read_text(encoding="utf-8") == nested.inner_text


async def test_transfers(nested, running):
    """An entry moves between the file and a patch, while the overrides of its keys stay."""
    patches = [{"insert": [group("p", item("x", 1))]}, {"id": "a", "config": 2}]
    await nested.start([item("a", 1), group("f")], patches)
    nested.inner.update("a", {}, parent="p")
    nested.inner.update("x", {"config": 7}, parent="f")
    await nested.settle()
    assert sorted(running) == [2, 7]
    assert nested.data() == [group("f", item("x", 7))]
    assert nested.patches() == [{"insert": [group("p", item("a", 1))]}, {"id": "a", "config": 2}]


async def test_transfer_with_members(nested, running):
    """A change of a member follows its group, which moves in the same write."""
    await nested.start([group("h")], [{"insert": [group("g", item("x", 1))]}])
    nested.inner.update("g", {}, parent="h")
    nested.inner.update("x", {"config": 2})
    await nested.settle()
    assert running == [2] and nested.data() == [group("h", group("g", item("x", 2)))]
    assert nested.patches() == [{"insert": []}]


async def test_removed_override_does_not_expose_the_file(nested, running):
    """Deleting a patched key deletes it from the running entry, not only from the patch."""
    await nested.start([item("a", 1)], [{"id": "a", "config": 2}])
    nested.inner.update("a", {"config": None})
    await nested.settle()
    assert running == [None] and nested.patches() == [{"id": "a", "config": None}]


async def test_write_back_by_a_component(nested, running):
    """A component saves its own config into the patch."""
    await nested.start([item("a", 1)], [{"id": "a", "config": 2}])
    await nested.inner.resolve("a").fiber.update(3)
    await nested.settle()
    assert running == [3] and nested.patches() == [{"id": "a", "config": 3}]
    assert nested.data() == [item("a", 1)]


async def test_late_target(tmp_path, running):
    """A patch applies to an entry once it is written."""
    _, include = await load(tmp_path, [], [{"id": "x", "config": 2}])
    include.create(item("x", 1))
    await include.settle()
    assert running == [2]


async def test_read_only_file_with_patches(nested, running, monkeypatch):
    """A change of a patch does not need access to the inner file."""
    await nested.start([item("a", 1)], [{"id": "a", "config": 2}])
    access = module.os.access
    monkeypatch.setattr(module.os, "access", lambda path, mode: "inner" not in str(path) and access(path, mode))
    nested.inner.update("a", {"config": 3})
    await nested.settle()
    assert nested.patches() == [{"id": "a", "config": 3}]


@pytest.mark.parametrize(
    ("patches", "newer", "final", "file"),
    [
        (
            [{"id": "a", "config": 1}],
            [{"id": "a", "config": 1}, {"id": "b", "disabled": True}],
            [{"id": "a", "config": 2}, {"id": "b", "disabled": True}],
            [item("a", 0, disabled=False), item("b", 0)],
        ),
        ([{"id": "a", "config": 1}], [], [], [item("a", 2, disabled=False), item("b", 0)]),
    ],
)
async def test_patches_accepted_during_a_write(nested, running, hold, patches, newer, final, file):
    """Newer patches are kept, and the change is written to its new owner."""
    start, entered, gate = hold
    await nested.start([item("a", 0), item("b", 0)], patches)
    start()
    # `config` goes to the patch and `disabled` to the file, whose write is held
    nested.inner.update("a", {"config": 2, "disabled": False})
    assert await asyncio.to_thread(entered.wait, 5)
    nested.outer.update("inc", {"config": {"path": "inner.yml", "patches": newer}})
    for _ in range(50):
        await asyncio.sleep(0)
    assert nested.inner._patches == newer
    gate.set()
    await nested.settle()
    assert nested.inner.resolve("a").config["config"] == 2
    assert nested.patches() == final and nested.data() == file


# locations


async def test_locations(nested, running):
    """A value is located in the file that contains it."""
    text = """\
- id: inc
  name: pycordis_include
  config:
    path: inner.yml
    patches:
      - id: a
        config: !!py 1 / 0
      - insert:
          - id: x
            name: no_such_module_x
"""
    nested.settle = lambda: asyncio.sleep(0.05)
    await nested.start([item("a", 1), item("b", PyExpr("1 / 0"))], text)
    with pytest.raises(ExceptionGroup) as info:
        await nested.inner.settle()
    notes = ["\n".join(error.__notes__) for error in info.value.exceptions]
    assert len(notes) == 3
    assert "outer.yml:7:17" in notes[0] and "inner.yml:1:3" in notes[0]
    assert "inner.yml:6:11" in notes[1]
    assert "outer.yml:10:19" in notes[2]


@pytest.mark.parametrize(
    ("patches", "message", "position"),
    [
        ("      - id: a\n        disabled: 5\n", "disabled must be a boolean", "7:19"),
        ("      - insert:\n          - id: a\n            name: demo:item\n", 'duplicate id "a"', "7:17"),
        ("      - confg: 5\n        id: a\n", 'unknown key "confg"', "6:16"),
    ],
)
async def test_location_of_invalid_patches(nested, running, patches, message, position):
    """Problems of patches are located in the outer file."""
    text = f"""\
- id: inc
  name: pycordis_include
  config:
    path: inner.yml
    patches:
{patches}"""
    nested.settle = lambda: asyncio.sleep(0.05)
    await nested.start([item("a", 1)], text)
    with pytest.raises(ConfigFileError) as info:
        await nested.outer.resolve("inc")
    assert f"{message} (at {nested.outer_path}:{position})" in str(info.value)


# consistency


@pytest.mark.parametrize("seed", range(20))
async def test_random_changes(nested, running, seed):
    """Both files always describe exactly what is running."""
    rng = random.Random(seed)
    patches = [
        {"id": "a", "config": 100},
        {"insert": [item("x", 1), group("p", item("y", 2))]},
        {"id": "y", "config": 200},
        {"id": "h", "config": [item("z", 3)]},
    ]
    await nested.start([item("a", 0), item("b", 0), group("g", item("c", 0)), group("h", item("d", 0))], patches)
    for step in range(20):
        inner = nested.inner
        flat = flatten(inner._tree)
        groups = [None, *(id for id, entry in flat.items() if entry.options["name"] == "pycordis_group")]
        items = [id for id in flat if id not in groups]
        action = rng.randrange(6)
        try:
            if action == 0:
                inner.create({"name": "demo:item", "config": step}, rng.choice(groups), rng.choice([0, None]))
            elif action == 1 and len(items) > 2:
                inner.remove(rng.choice(items))
            elif action == 2:
                inner.update(rng.choice(items), {"config": step})
            elif action == 3:
                inner.update(rng.choice([*items, *groups[1:]]), {}, rng.choice(groups))
            elif action == 4:
                inner.update(rng.choice(items), {"disabled": rng.choice([True, None])})
            else:
                await asyncio.sleep(rng.choice([0, 0.001, 0.01]))
        except ValueError as error:
            assert "into itself" in str(error)
    await nested.settle()
    inner = nested.inner
    enabled = [e.options["config"] for e in flatten(inner._tree).values()
               if e.options["name"] == "demo:item" and not e.options.get("disabled")]  # fmt: skip
    assert sorted(running) == sorted(enabled)
    assert not inner._journal and not nested.outer._journal
    # a fresh start from the files gives the same entries
    tree = inner._tree
    await nested.fiber.dispose()
    assert running == []
    nested.fiber = Context().use(Include, {"path": str(nested.outer_path)})
    nested.outer = await nested.fiber
    await nested.settle()
    assert nested.inner._tree == tree
    assert sorted(running) == sorted(enabled)
