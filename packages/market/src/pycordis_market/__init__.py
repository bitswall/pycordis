"""pycordis-market: the service `std:market`, which finds plugins in all marketplaces and manages them."""

from .commands import MarketCommands
from .listing import Listing
from .market import Found, Installation, Market, MarketError, Marketplace, MarketSchema, Offer, PluginStatus, Status

# Component provided by this module.
default = Market

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = [
    "Found", "Installation", "Listing", "Market", "MarketCommands", "MarketError", "MarketSchema", "Marketplace",
    "Offer", "PluginStatus", "Status",
]  # fmt: skip
