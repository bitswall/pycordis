"""pycordis-spec: realizes the declaration of a component."""

from .expression import Locate, PyExpr, RawValue, deep_equal, evaluate, interpolate
from .importer import ComponentNotFoundError, import_component
from .spec import Spec, SpecHost, validate_spec_config

# Component provided by this module.
default = Spec

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = [
    "ComponentNotFoundError", "Locate", "PyExpr", "RawValue", "Spec", "SpecHost", "deep_equal", "evaluate",
    "import_component", "interpolate", "validate_spec_config",
]  # fmt: skip
