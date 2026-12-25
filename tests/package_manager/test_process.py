"""Tests of the subprocesses, ported from upstream `process.spec.ts`."""

import asyncio
import os
import sys
import time

import pytest
from pycordis_package_manager.process import RunError, create_env, run

# Prints on both streams.
PRINT = "import sys; print('out'); sys.stdout.flush(); print('err', file=sys.stderr)"
# Starts a child that would create a file after a second.
TREE = (
    "import subprocess, sys, time\n"
    "code = 'import time, pathlib, sys; time.sleep(1); pathlib.Path(sys.argv[1]).touch()'\n"
    "subprocess.Popen([sys.executable, '-c', code, sys.argv[1]])\n"
    "print('started', flush=True); time.sleep(30)\n"
)


async def test_output(tmp_path):
    """Both streams are passed on."""
    seen = []
    output = await run([sys.executable, "-c", PRINT], cwd=tmp_path, env=dict(os.environ), on_output=seen.append)
    assert "out" in output and "err" in output
    assert "".join(seen) == output


async def test_failure(tmp_path):
    """An error contains the command, the exit code and the output."""
    with pytest.raises(RunError, match="code 3") as info:
        await run([sys.executable, "-c", f"{PRINT}; sys.exit(3)"], cwd=tmp_path, env=dict(os.environ))
    assert info.value.code == 3 and "err" in info.value.output


async def test_missing_program(tmp_path):
    """A program that does not exist raises at once."""
    with pytest.raises(FileNotFoundError):
        await run([str(tmp_path / "missing")], cwd=tmp_path, env=dict(os.environ))


async def test_silence_and_cancellation_end_the_whole_tree(tmp_path):
    """The children of the program are terminated as well."""
    silent, cancelled = tmp_path / "silent", tmp_path / "cancelled"

    def start(file, **options):
        """Start a program whose child would create `file`."""
        return run([sys.executable, "-c", TREE, str(file)], cwd=tmp_path, env=dict(os.environ), **options)

    started = asyncio.Event()
    task = asyncio.ensure_future(start(cancelled, on_output=lambda text: started.set()))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    begin = time.monotonic()
    with pytest.raises(RunError, match="no output for 0.5 seconds"):
        await start(silent, timeout=0.5)
    assert time.monotonic() - begin < 8
    await asyncio.sleep(1.5)
    assert not silent.exists() and not cancelled.exists()


def test_environment(monkeypatch):
    """Settings that would redirect an installation are dropped, and the others are kept."""
    monkeypatch.setenv("PIP_INDEX_URL", "https://example.com")
    for name in ("PYTHONPATH", "PIP_TARGET", "PIP_PREFIX"):
        monkeypatch.setenv(name, "x")
    env = create_env()
    assert env["PIP_INDEX_URL"] == "https://example.com"
    assert not {"PYTHONPATH", "PIP_TARGET", "PIP_PREFIX"} & set(env)
