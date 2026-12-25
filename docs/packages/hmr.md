# pycordis-hmr

The service `std:hmr`, which replaces the components of changed modules while the
application is running. Ported from upstream `packages/hmr`. Meant for development.

```yaml
# reloads the components whose files change
- id: hmr
  # the component of the service
  name: pycordis_hmr
  # options of the service
  config:
    # follow the changes of files
    watch: { enabled: true }
```

| Option of `watch` | Meaning |
| --- | --- |
| `enabled` | follow the changes of files, off by default |
| `files` | files and directories, relative to the config file, and patterns of excluded ones, which start with `!`. By default the directory of the config file, except hidden directories, `node_modules` and `site-packages` |
| `interval` | seconds between two checks, 1 by default |
| `debounce` | seconds without another change before reloading, 0.1 by default |

Without `watch`, tell the service what has changed, for example after installing a package:

```python
result = await ctx.std.hmr.reconcile(install)   # `install` returns the changed paths
```

## What happens

1. The changed modules, and all modules that import them, are imported again.
2. The components that they provide are replaced. Each one keeps its configuration, and starts after the old one has unloaded.
3. If a new module fails, the components that share changed modules with it keep running as before. Fixing the file is enough to try again.
4. A declaration whose component could not be imported before is tried again as well.

The import and the replacement are one step, so other code never sees a mixture of
versions. It blocks the event loop for as long as the imports take.

`result` lists the fibers that were replaced (`settled`), the changes with errors
(`aborted`), and those that need a restart (`skipped`), with a `SkipReason`:

- `HOST_MODULE`: a module of the program itself, which includes pycordis and everything that the main module imports;
- `NATIVE_ADDON`: an extension module;
- `AMBIGUOUS_EXPORT`: a component that was split into several ones.

## Limitations

- State in the variables of a module is lost when the module is imported again. Keep it in a service of a module that does not change.
- Code that is not replaced keeps the objects that it already got from a changed module.
- Only `import` statements are followed, not `importlib.import_module()` or the reading of other files.
- A new file that hides a module found elsewhere on the search path has no effect until that module changes.

## Differences from upstream

| Upstream | pycordis |
| --- | --- |
| the module graph comes from Node.js | read from the source code, see [ADR 4](../adr/0004-read-the-imports-from-the-source-code.md) |
| dynamic imports are not followed | an `import` within a function is, since it is common in Python |
| other modules may run during the import | the import and the replacement are one step |
| any module that exports a component provides it | only the module that defines it, so changing one of its users does not reload it |
| failed declarations are not tried again | they are |
| the watcher uses `std:fs` | checks the files at an `interval` |
| `ambiguous-import` | does not occur, since a module name leads to one module |
