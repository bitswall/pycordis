"""pycordis-timer: the service `std:timer`."""

from .timer import Interval, Scheduled, TimerService

# Component provided by this module.
default = TimerService

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = ["Interval", "Scheduled", "TimerService"]
