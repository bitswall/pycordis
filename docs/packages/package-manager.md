# pycordis-package-manager

The service `std:package_manager`. It installs, updates and removes packages,
and restores the previous state if anything fails. Ported from upstream
`packages/package-manager`. It is the base of the plugin marketplace.

```python
async def component(ctx):                  # inject = ["std:package_manager"]
    manager = ctx.std.package_manager
    result = await manager.install({
        "example": "latest",               # the newest version that fits
        "other": "==1.2.0",                # a version, or a range such as ">=1,<2"
        "old": None,                       # removes the package
    })
    result.added, result.updated, result.removed
    await manager.installed()              # all installed packages by name
    await manager.declared()               # names of those that the project itself lists
```

| Option | Meaning |
| --- | --- |
| `base_dir` | directory of the project, by default the working directory |
| `python` | interpreter whose packages are managed, by default the running one |
| `timeout` | seconds without output after which pip or uv is terminated, 600 by default |
| `allow_source` | whether packages may be built from source, `true` by default |

- **pip** is used by default. The packages are recorded in `requirements.txt` with their exact version. Comments and other lines of the file are kept.
- **uv** is used if the directory or one above it has a `uv.lock`. The packages are recorded in `pyproject.toml` and `uv.lock`. It needs a virtual environment.
- Settings of pip and uv, such as a mirror, apply as usual.
- An operation fails if installed packages do not fit together afterwards, also if they are not listed in the file.
- After a failure or a cancellation, the files and packages are copied back. This needs no network.
- Operations run one at a time. Packages that were only needed by a removed one stay installed.
- A module that is already loaded stays in its old version until the application restarts or reloads it.

> **Building a package from source runs its code**, already while its version is looked up. Pass `allow_source=False` to refuse such packages.

## Differences from upstream

| Upstream | pycordis |
| --- | --- |
| npm, pnpm and yarn | pip and uv |
| requires a lockfile | creates `requirements.txt` if it is missing |
| `null` removes a package | `None` |
| an abort signal | cancel the task |
| milliseconds | seconds |
| recovers by installing again | copies the old files back |
