"""Runs the example config file, changes it at runtime, and restores it.

Usage: python scripts/run_example.py [path of another config file]

`examples/config/production.yml` shows how patches adapt `cordis.yml`.
"""

import asyncio
import pathlib
import sys

# Root of the repository.
ROOT = pathlib.Path(__file__).resolve().parent.parent
# The working tree is used, whether or not the packages are installed.
for source in sorted(ROOT.glob("packages/*/src")):
    sys.path.insert(0, str(source))

from pycordis import Context  # noqa: E402 - needs the path above
from pycordis_include import Include  # noqa: E402


async def main(path):
    """Run the config file at `path`."""
    # The loader, once the file is read.
    include = await Context().use(Include, {"path": str(path)})
    await include.settle()
    if include.resolve("greeter") is None:
        # The entries belong to a nested file.
        await include.resolve("base").fiber.snapshot.value.settle()
        await include.ctx.fiber.dispose()
        return
    # The provider changes, so the consumer reloads; the file keeps its comments.
    include.update("greeter", {"config": {"prefix": "Bye"}})
    await include.settle()
    include.update("greeter", {"config": {"prefix": "Hello"}})
    await include.settle()
    await include.ctx.fiber.dispose()


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1] if len(sys.argv) > 1 else ROOT / "examples" / "config" / "cordis.yml"))
