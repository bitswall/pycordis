"""Tests of running applications, ported from upstream `packages/cli-cordis/tests/worker.spec.ts`."""

import asyncio
import logging
import os
import pathlib
import subprocess
import sys

import pytest
from pycordis import ValidationError
from pycordis_cli_cordis import RunSchema, serve, start
from pycordis_cli_cordis.main import fork
from pycordis_cli_cordis.supervisor import supervise

# Root of the repository.
ROOT = pathlib.Path(__file__).resolve().parents[2]

# Components written next to the config files.
COMPONENTS = '''
import asyncio, logging, os, sys, time

def hello(ctx, config):
    """Print a message on load and unload."""
    print("loaded", config, flush=True)
    return lambda: print("unloaded", config, flush=True)

def leave(ctx, config):
    """End the program after a while."""
    asyncio.get_running_loop().call_later(0.2, sys.exit, config)
    return lambda: print("unloaded", flush=True)

def restart(ctx, config):
    """End the program with 51 the first time."""
    first = not os.path.exists(config)
    open(config, "a").close()
    asyncio.get_running_loop().call_later(0.2, sys.exit, 51 if first else 0)
    print("first" if first else "second", flush=True)

def log(ctx, config):
    """Use the logging module."""
    logging.getLogger("library").warning("from a library")
    asyncio.get_running_loop().call_later(0.2, sys.exit)

def fail(ctx):
    """Fail to load."""
    raise ValueError("component failure")

def waiting(ctx):
    """Need a service that is missing."""

waiting.inject = ["std:database"]

def stuck(ctx):
    """Never finish unloading."""
    asyncio.get_running_loop().call_later(0.2, sys.exit)
    ctx.effect(lambda: lambda: asyncio.Event().wait())

def blocked(ctx):
    """Block the event loop while unloading."""
    asyncio.get_running_loop().call_later(0.2, sys.exit)
    ctx.effect(lambda: lambda: time.sleep(30))
'''


@pytest.fixture
def app(tmp_path):
    """Return a function that writes a config file, and returns its path."""
    (tmp_path / "components.py").write_text(COMPONENTS, encoding="utf-8")

    def write(name, config=None):
        """Declare the component `name`."""
        path = tmp_path / "cordis.yml"
        # JSON is valid YAML
        text = "null" if config is None else f'"{config}"' if isinstance(config, str) else config
        path.write_text(f"- id: main\n  name: ./components.py:{name}\n  config: {text}\n", encoding="utf-8")
        return str(path)

    return write


def options(path, **config):
    """Return complete options."""
    return RunSchema.validate({"path": path, **config}).value


def execute(*args, cwd=None, **env):
    """Run the command `pycordis`."""
    paths = os.pathsep.join(str(path) for path in ROOT.glob("packages/*/src"))
    return subprocess.run(
        [sys.executable, "-m", "pycordis_cli_cordis", *args],
        capture_output=True, text=True, timeout=60, cwd=cwd,
        env={**os.environ, "PYTHONPATH": paths, "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8", **env},
    )  # fmt: skip


# --------------------------------------------------------------------------
# Within this process
# --------------------------------------------------------------------------


async def test_start(app, capsys):
    """The application is loaded, and leaves nothing behind."""
    handlers = list(logging.getLogger().handlers)
    ctx = await start(options(app("hello", 1)))
    await asyncio.sleep(0.05)
    messages = [message.args for message in ctx["std:logger"].buffer]
    assert ("%s component %C", "apply", "./components.py:hello") in messages
    await ctx.fiber.dispose()
    assert capsys.readouterr().out.splitlines() == ["loaded 1", "unloaded 1"]
    assert logging.getLogger().handlers == handlers


async def test_start_with_a_failing_prelude(app, tmp_path):
    """An error of the prelude is raised."""
    prelude = [{"name": f"{tmp_path}/components.py:fail"}]
    with pytest.raises(ValueError, match="component failure"):
        await start(options(app("hello"), prelude=prelude))


async def test_waiting_component_is_named(app, capsys):
    """The log tells which service is missing, instead of leaving the user without a hint."""
    task = asyncio.create_task(serve(options(app("waiting"), prelude=[{"name": "pycordis_logger_console"}])))
    output = ""
    while "waits" not in output:
        await asyncio.sleep(0.02)
        output += capsys.readouterr().out
    task.cancel()
    await asyncio.wait({task})
    assert "the entry main waits for std:database" in output


async def test_serve_unloads_when_cancelled(app, capsys):
    """The application is unloaded even if the program ends in another way."""
    task = asyncio.ensure_future(serve(options(app("hello", 1))))
    while "loaded" not in capsys.readouterr().out:
        await asyncio.sleep(0.01)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert capsys.readouterr().out == "unloaded 1\n"


@pytest.mark.parametrize(
    "config",
    [
        1,
        {"path": ""},
        {"unknown": 1},
        {"prelude": 1},
        {"prelude": [{}]},
        {"daemon": 1},
        {"daemon": {"unknown": 1}},
        {"daemon": {"exit_timeout": 0}},
        {"daemon": {"heartbeat_interval": 2, "heartbeat_timeout": 2}},
        {"daemon": {"restart_delay": -1}},
        {"daemon": {"restart_delay": 5, "max_restart_delay": 2}},
    ],
)
def test_invalid_options(config):
    """Mistakes in the options are rejected."""
    result = RunSchema.validate(config)
    assert result.issues and str(ValidationError(result.issues))


# --------------------------------------------------------------------------
# As a command
# --------------------------------------------------------------------------


def test_version_and_help():
    """The command describes itself."""
    from pycordis_cli_cordis import __version__

    assert execute("--version").stdout == f"pycordis {__version__}\n"
    result = execute()
    assert result.returncode == 0 and "Usage: pycordis [OPTIONS] [COMMAND]" in result.stdout and "run" in result.stdout


def test_mistakes():
    """A mistake is explained without a traceback."""
    for args in (("rnu",), ("run", "missing.yml")):
        result = execute(*args)
        assert result.returncode == 1 and result.stderr.startswith("Error:") and "Traceback" not in result.stderr


def test_run(app):
    """The application runs until it ends the program, and is unloaded first."""
    path = app("leave", 7)
    result = execute("run", cwd=os.path.dirname(path))
    lines = result.stdout.splitlines()
    assert result.returncode == 7 and result.stderr == ""
    assert "[I] spec apply component ./components.py:leave" in lines[0]
    assert "[I] spec unload component" in lines[1] and lines[2:] == ["unloaded"]


def test_run_logs_the_logging_module_and_failures(app):
    """Records of libraries, and errors of components, reach the console."""
    path = app("log")
    with open(path, "a", encoding="utf-8") as file:
        file.write("- id: other\n  name: ./components.py:fail\n")
    result = execute("run", path)
    assert result.returncode == 0 and result.stderr == ""
    assert "[W] library from a library" in result.stdout
    # once, with the place in the config file
    assert result.stdout.count("ValueError: component failure") == 1 and "cordis.yml:4" in result.stdout


@pytest.mark.parametrize("name", ["stuck", "blocked"])
def test_exit_timeout(app, tmp_path, name):
    """An application that does not unload is ended."""
    config = tmp_path / "cli.yml"
    config.write_text(
        "- {id: cli, name: pycordis_cli}\n"
        "- {id: run, name: pycordis_cli_cordis, config: {daemon: {exit_timeout: 0.5}}}\n",
        encoding="utf-8",
    )
    result = execute("run", app(name), PYCORDIS_CLI_CONFIG=str(config))
    assert result.returncode == 1 and "did not unload within 0.5 seconds" in result.stderr


def test_daemon_restart(app, tmp_path):
    """A supervised application may ask to be started again."""
    marker = (tmp_path / "marker").as_posix()
    result = execute("run", "--daemon", app("restart", marker))
    assert result.returncode == 0
    assert [line for line in result.stdout.splitlines() if line in ("first", "second")] == ["first", "second"]


def test_supervisor_disconnect(app):
    """An application unloads by itself when its supervisor is gone."""
    process, connection = fork(options(app("hello", 1), daemon={"heartbeat_interval": 0.1}))
    assert connection.recv() == {"type": "start"}
    connection.close()
    process.join(20)
    assert process.exitcode == 0


def test_failing_start_is_not_announced(app):
    """The supervisor does not start an application again that failed to load."""
    config = options("missing.yml", daemon={"auto_restart": True})
    forks = []

    def start_once():
        """Start the process."""
        forks.append(1)
        return fork(config)

    assert supervise(config["daemon"], start_once) == 1
    assert len(forks) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot send this signal to one process")
def test_signal(app):
    """The application is unloaded on a signal."""
    import signal

    paths = os.pathsep.join(str(path) for path in ROOT.glob("packages/*/src"))
    command = [sys.executable, "-m", "pycordis_cli_cordis", "run", app("hello", 1)]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": paths})
    while "loaded" not in process.stdout.readline():
        pass
    process.send_signal(signal.SIGTERM)
    assert "unloaded 1" in process.communicate(timeout=20)[0] and process.returncode == 0


@pytest.mark.skipif(sys.platform != "win32", reason="uses the events of the Windows console")
def test_console_event(app):
    """The application is unloaded on Ctrl+Break, which is handled like Ctrl+C."""
    paths = os.pathsep.join(str(path) for path in ROOT.glob("packages/*/src"))
    # a console of its own, so that the event does not reach this process
    script = (
        "import signal, subprocess, sys\n"
        "signal.signal(signal.SIGBREAK, lambda *args: None)\n"
        "p = subprocess.Popen(sys.argv[1:], stdout=subprocess.PIPE, text=True)\n"
        "while 'loaded' not in (line := p.stdout.readline()): print(line, end='')\n"
        "import ctypes; ctypes.windll.kernel32.GenerateConsoleCtrlEvent(1, 0)\n"
        "out = p.communicate(timeout=20)[0]\n"
        "print(out); sys.exit(p.returncode)\n"
    )
    command = [sys.executable, "-c", script, sys.executable, "-m", "pycordis_cli_cordis", "run", app("hello", 1)]
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=60, env={**os.environ, "PYTHONPATH": paths},
        creationflags=subprocess.CREATE_NEW_CONSOLE,
        startupinfo=subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESHOWWINDOW, wShowWindow=0),
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    assert "terminated by SIGBREAK" in result.stdout and "unloaded 1" in result.stdout


async def test_watch(app, capsys):
    """An entry added to the config file starts at once if the file is watched."""
    path = pathlib.Path(app("hello", 1))
    ctx = await start({**options(str(path), watch=True)})
    text = path.read_text(encoding="utf-8")
    path.write_text(f"{text}- id: second\n  name: ./components.py:hello\n  config: 2\n", encoding="utf-8")
    async with asyncio.timeout(8):
        while "loaded 2" not in capsys.readouterr().out:
            await asyncio.sleep(0.1)
    await ctx.fiber.dispose()
