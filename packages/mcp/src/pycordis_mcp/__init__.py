"""pycordis-mcp: the service `std:mcp`, which offers the tools of an application to AI programs."""

from .mcp import Answer, Mcp, McpError, McpSchema, prepare

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

from .server import create_server  # noqa: E402 - shows the version
from .stdio import open_stdio  # noqa: E402

# Component provided by this module.
default = Mcp

# Public names of the package.
__all__ = ["Answer", "Mcp", "McpError", "McpSchema", "create_server", "open_stdio", "prepare"]
