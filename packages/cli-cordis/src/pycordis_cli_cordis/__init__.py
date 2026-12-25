"""pycordis-cli-cordis: the command `pycordis`, which runs applications."""

from .config import RunSchema
from .supervisor import RESTART, STOP, supervise
from .worker import serve, start

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

from .command import CliCordis  # noqa: E402 - shows the version

# Component provided by this module.
default = CliCordis

# Public names of the package.
__all__ = ["RESTART", "STOP", "CliCordis", "RunSchema", "serve", "start", "supervise"]
