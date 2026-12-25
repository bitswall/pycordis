"""Tests of the file watcher, ported from upstream `packages/hmr/tests/watch.spec.ts`."""

import asyncio
import logging
import os

import pycordis
import pytest
from pycordis import ValidationError
from pycordis_hmr import Hmr
from pycordis_hmr.watch import scan
from pycordis_include import Include
from pycordis_logger import LoggerService

# Options with short waits.
FAST = {"enabled": True, "interval": 0.02, "debounce": 0.03}


async def until(condition):
    """Wait until `condition()` holds."""
    while not condition():
        await asyncio.sleep(0.01)


async def test_reloads_on_change(app, monkeypatch, caplog):
    """A change on disk is applied, a mistake is not, and a new file may repair it."""
    caplog.set_level(logging.INFO)
    monkeypatch.chdir(app.path)
    app.component("comp.py", 1)
    await app.start(watch=FAST)
    await app.root.use(app.load("comp"))
    await asyncio.sleep(0.1)
    app.take()
    app.component("comp.py", 22)
    await until(lambda: ("load", 22, None) in app.log)
    app.take()
    app.component("comp.py", 333, "import repaired")
    await until(lambda: "No module named 'repaired'" in caplog.text)
    assert app.take() == []
    # the log starts at the import statement
    assert "importlib" not in caplog.text.partition("import repaired")[0]
    # only this file changes, and the failed one is tried again
    app.write("repaired.py", "")
    await until(lambda: ("load", 333, None) in app.log)
    await app.root.fiber.dispose()
    app.take()
    app.component("comp.py", 4444)
    await asyncio.sleep(0.15)
    assert app.take() == []


async def test_directory_of_the_config_file(app):
    """The watched files are relative to the config file."""
    app.component("sub/comp.py", 1)
    config = app.write("sub/cordis.yml", """
        - {id: hmr, name: pycordis_hmr, config: {watch: {enabled: true, interval: 0.02, debounce: 0.03}}}
        - {id: comp, name: ./comp.py}
    """)  # fmt: skip
    service = await app.root.use(LoggerService)
    include = await app.root.use(Include, {"path": config})
    await include.settle()
    await asyncio.sleep(0.1)
    app.component("sub/comp.py", 22)
    await until(lambda: ("load", 22, None) in app.log)
    # the message reaches the log of the application, and names the file
    assert ("reload component at %s", "comp.py") in [message.args for message in service.buffer]
    await app.root.fiber.dispose()


async def test_reports_changes_that_need_a_restart(app, caplog):
    """A change of the framework is reported."""
    # a file whose state differs, without changing it
    from pycordis_hmr import watch

    path = os.path.realpath(pycordis.__file__)
    states = iter([{}, {path: (1, 1)}])
    original, watch.scan = watch.scan, lambda *args: next(states, {path: (1, 1)})
    try:
        await app.start(watch=FAST)
        await until(lambda: "restart" in caplog.text)
    finally:
        watch.scan = original
    assert "pycordis" in caplog.text
    await app.root.fiber.dispose()


def test_scan(tmp_path):
    """Python files are found, except in the excluded directories."""
    names = ["a.py", "a.txt", "lib/b.py", "lib/.git/c.py", "node_modules/d.py", "lib/skip.py", "deep/er/x.py", "__pycache__/a.py"]
    for name in names:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("")

    def found(base, files):
        """Return the relative paths."""
        root = os.path.realpath(tmp_path)
        return sorted(os.path.relpath(path, root).replace("\\", "/") for path in scan(base, files))

    default = Hmr.Config.validate(None).value["watch"]["files"]
    assert found(tmp_path, default) == ["a.py", "deep/er/x.py", "lib/b.py", "lib/skip.py"]
    assert found(tmp_path, [*default, "!lib/skip.py", "!deep"]) == ["a.py", "lib/b.py"]
    assert found(tmp_path / "deep", ["../lib", "!**/.*", "../a.py", "missing"]) == ["a.py", "lib/b.py", "lib/skip.py"]
    assert found(tmp_path, []) == []


@pytest.mark.parametrize(
    "config",
    [1, {"x": 1}, {"watch": 1}, {"watch": {"x": 1}}, {"watch": {"enabled": 1}}, {"watch": {"files": "."}},
     {"watch": {"files": [1]}}, {"watch": {"interval": 0}}, {"watch": {"debounce": -1}}],
)  # fmt: skip
def test_invalid_options(config):
    """Mistakes in the options are rejected."""
    assert str(ValidationError(Hmr.Config.validate(config).issues))
