"""pycordis-cli: the service `std:cli`."""

from .cli import Cli
from .command import Argv, CliSyntaxError, Command, CommandConfig, Option, Param, Type
from .parser import Input, Token
from .style import measure, pad

# Component provided by this module.
default = Cli

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = ["Argv", "Cli", "CliSyntaxError", "Command", "CommandConfig", "Input", "Option", "Param", "Token", "Type", "measure", "pad"]
