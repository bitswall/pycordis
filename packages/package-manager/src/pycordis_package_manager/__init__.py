"""pycordis-package-manager: the service `std:package_manager`, which installs packages or changes nothing."""

from .agent import AgentInfo
from .package_manager import InstallResult, PackageManager
from .process import RunError
from .state import PackageChange, PackageState

# Component provided by this module.
default = PackageManager

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = ["AgentInfo", "InstallResult", "PackageChange", "PackageManager", "PackageState", "RunError"]
