"""pycordis-market-official: the built-in marketplace, which reads a list of approved plugins."""

from .official import OfficialMarket

# Component provided by this module.
default = OfficialMarket

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = ["OfficialMarket"]
