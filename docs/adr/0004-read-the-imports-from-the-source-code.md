# Read the imports from the source code

Hot reload must know which modules import a changed one, which Python does not record. We parse the source of the loaded modules, except the standard library, and remember the result for the version that was loaded. Replacing `builtins.__import__` would be exact, but slows down every import, misses the modules loaded before, and conflicts with other tools that do the same.

## Consequences

Starting hot reload takes about a second in a large application, in a background thread. Imports that are not statements, such as `importlib.import_module()`, are not followed.
