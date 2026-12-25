"""Tests of `pycordis mcp` without the package or the library that it needs."""

import sys

import pytest
from pycordis_cli import CliSyntaxError
from pycordis_cli_cordis import command


@pytest.mark.parametrize("name", ["pycordis_mcp", "mcp"])
def test_missing(monkeypatch, name):
    """The message says how to install it."""
    monkeypatch.setattr(command, "_is_supported", lambda: True)
    for module in [item for item in sys.modules if item.partition(".")[0] == "pycordis_mcp"]:
        monkeypatch.delitem(sys.modules, module)
    # an entry without a module makes the import fail
    monkeypatch.setitem(sys.modules, name, None)
    with pytest.raises(CliSyntaxError, match=r"pip install .*pycordis-cli-cordis\[mcp\]"):
        command.load_mcp(command.TEXTS.bind())


def test_unsupported(monkeypatch):
    """Free-threaded Python on Windows lacks a package that the library needs."""
    monkeypatch.setattr(command, "_is_supported", lambda: False)
    with pytest.raises(CliSyntaxError, match="free-threaded"):
        command.load_mcp(command.TEXTS.bind())
