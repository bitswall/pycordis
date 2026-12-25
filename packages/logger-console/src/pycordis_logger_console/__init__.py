"""pycordis-logger-console: prints the messages of `std:logger`."""

from .console import ConsoleExporter

# Component provided by this module.
default = ConsoleExporter

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = ["ConsoleExporter"]
