"""pycordis-skills: instructions of plugins that teach AI programs how to do a task."""

# Version of the distribution, in the form major.minor.micro.
__version__ = "0.1.0"

from .commands import SkillCommands
from .skill import Skill, SkillError
from .skills import Skills

# Component provided by this module.
default = Skills

# Public names of the package.
__all__ = ["Skill", "SkillCommands", "SkillError", "Skills"]
