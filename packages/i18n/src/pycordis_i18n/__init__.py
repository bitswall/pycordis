"""pycordis-i18n: the service `std:i18n`, and the texts of plugins in several languages."""

from .language import VARIABLE, detect_language, get_fallbacks, parse_language
from .pack import Pack, Text, Translator
from .service import I18n

# Component provided by this module.
default = I18n

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

# Public names of the package.
__all__ = ["VARIABLE", "I18n", "Pack", "Text", "Translator", "detect_language", "get_fallbacks", "parse_language"]
