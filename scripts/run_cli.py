"""Runs the command `pycordis` from the working tree, without installing the packages.

Usage: python scripts/run_cli.py [arguments], for example `run examples/config/cordis.yml`
"""

import pathlib
import sys

# The working tree is used, whether or not the packages are installed.
for source in sorted(pathlib.Path(__file__).resolve().parent.parent.glob("packages/*/src")):
    sys.path.insert(0, str(source))

from pycordis_cli_cordis.main import main  # noqa: E402 - needs the path above

if __name__ == "__main__":
    sys.exit(main())
