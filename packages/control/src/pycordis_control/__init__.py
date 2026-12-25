"""pycordis-control: tools with which AI programs look into an application, and manage its plugins."""

from .control import Control

# Component provided by this module.
default = Control

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = ["Control"]
