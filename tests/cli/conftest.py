"""Helpers of the command line tests."""

import pytest
from pycordis import Context
from pycordis_cli import Cli


@pytest.fixture
def app(monkeypatch):
    """Return a coroutine function that creates an application with a command line."""
    monkeypatch.setenv("NO_COLOR", "1")

    async def create(**config):
        """Create the application with the `config` of the command line, and return the context and the service."""
        ctx = Context()
        await ctx.use(Cli, config)
        return ctx, ctx.std.cli

    return create
