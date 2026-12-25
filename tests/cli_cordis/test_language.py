"""Tests of the language of the command `pycordis`."""

import os
import pathlib
import subprocess
import sys

import pytest

# Root of the repository.
ROOT = pathlib.Path(__file__).resolve().parents[2]


def execute(*args, folder, **env):
    """Run the command, and return its exit code, output and errors."""
    # the encoding of a redirected output on Windows, which has no Chinese characters
    env = {**os.environ, "PYTHONIOENCODING": "cp1252", "NO_COLOR": "1", **env}
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_cli.py"), *args], cwd=folder, env=env, capture_output=True, timeout=60,
    )  # fmt: skip
    return result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")


@pytest.mark.parametrize("args", [("--lang", "zh", "--help"), ("--help", "--lang=zh"), ("--lang", "zh")])
def test_option(tmp_path, args):
    """The language can be forced anywhere in the command line, also for a redirected output."""
    code, output, _ = execute(*args, folder=tmp_path)
    assert code == 0 and "用法" in output and "启动" in output and "--lang" in output


def test_variable_and_mistakes(tmp_path):
    """Mistakes are explained in the language of the user."""
    code, _, errors = execute("run", "a", "b", folder=tmp_path, PYCORDIS_LANG="zh_CN.UTF-8")
    assert code == 1 and "错误" in errors and "参数过多" in errors
    code, _, errors = execute("--lang", folder=tmp_path)
    assert code == 1 and '"lang" requires' in errors and "requires" in errors
    code, _, errors = execute("--lang", "../x", "run", folder=tmp_path)
    assert code == 1 and "../x" in errors
    code, output, _ = execute("--lang", "xx", "--help", folder=tmp_path)
    assert code == 0 and "Usage" in output


def test_application_inherits_the_language(tmp_path):
    """An application that is started has the language of the command."""
    (tmp_path / "part.py").write_text(
        "import os, sys, asyncio\n\ndef default(ctx):\n    print('language', os.environ['PYCORDIS_LANG'], flush=True)\n"
        "    asyncio.get_running_loop().call_later(0.1, sys.exit)\n"
    )
    (tmp_path / "cordis.yml").write_text("- {id: a, name: ./part.py}\n")
    assert "language zh" in execute("run", "--lang", "zh", folder=tmp_path)[1]


def test_without_the_service(tmp_path):
    """A changed `cli.yml` without the language service still has all commands and languages."""
    (tmp_path / "cli.yml").write_text("- {id: cli, name: pycordis_cli}\n- {id: run, name: pycordis_cli_cordis}\n")
    code, output, _ = execute("run", "--help", "--lang", "zh", folder=tmp_path, PYCORDIS_CLI_CONFIG="cli.yml")
    assert code == 0 and "从配置文件启动应用" in output
