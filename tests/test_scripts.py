"""Runs the scripts as a user would."""

import pathlib
import shutil
import subprocess
import sys

# Root of the repository.
ROOT = pathlib.Path(__file__).resolve().parent.parent


def test_run_production_example():
    """The patched example runs without changing its files."""
    command = [sys.executable, str(ROOT / "scripts" / "run_example.py"), str(ROOT / "examples/config/production.yml")]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and result.stderr == ""
    assert result.stdout.splitlines() == ["Welcome, world!", "consumer unloaded"]


def test_run_example(tmp_path):
    """The example runs, and restores its config file with all comments."""
    copy = tmp_path / "config"
    shutil.copytree(ROOT / "examples" / "config", copy)
    command = [sys.executable, str(ROOT / "scripts" / "run_example.py"), str(copy / "cordis.yml")]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and result.stderr == ""
    assert result.stdout.splitlines()[::2] == ["Hello, world!", "Bye, world!", "Hello, world!"]
    assert (copy / "cordis.yml").read_bytes() == (ROOT / "examples" / "config" / "cordis.yml").read_bytes()


def test_run_cli():
    """The command line runs from the working tree."""
    command = [sys.executable, str(ROOT / "scripts" / "run_cli.py"), "--version"]
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and result.stdout.startswith("pycordis ")
