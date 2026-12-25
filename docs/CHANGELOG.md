# Changelog

Versions follow `major.minor.micro`. The newest version comes first. `major` is only changed by a person.

## 0.1.0 (unreleased)

- Publisher: not published
- Date: in development since 2026-12-21

### Changed

- Faster service calls, faster events, and faster parsing of YAML files where PyYAML includes LibYAML. No behaviour changes.
- Documents moved to `docs`, tests to `tests`, and runnable scripts to `scripts`.

### Fixed

- Hot reload no longer fails when a library such as `cryptography`, which comes with the MCP library, is loaded.
- An interrupted installation no longer leaves a half-written package behind.

### Added

- AI programs can connect to an application that is already running, with the option `http` of `pycordis_mcp`. It needs a key, and accepts only programs on the same computer.
- `pycordis run` logs which entries wait for a missing service.
- Skills: plugins can teach AI programs how to do a task. `pycordis skill list|install|remove` copies them into a project, and `pycordis mcp` offers them (`pycordis-skills`). The first one, `pycordis-plugins`, teaches how to write a plugin.
- Tools with which AI programs see the components, errors and log of an application, find plugins, and with permission manage them and the config file (`pycordis-control`).
- `pycordis plugin install`, `update` and `remove` show the current step, its start and the duration.
- `Include.entries()`, and `on_step` for `PackageManager.install()` and the methods of `Market`.
- Command `pycordis mcp`, with which an AI program starts an application and uses its tools over MCP (`pycordis-mcp`, optional). Tools that may change something need permission in the config file.
- Tools: the service `std:tools`, with which plugins offer functions to AI programs and others. Every call is answered within 15 seconds, and longer work continues in the background with visible progress (`pycordis-tools`).
- MIT licence for the whole repository, information for PyPI in all packages, and a workflow that builds and, after an approval, publishes them (`docs/releasing.md`).
- Workflow for GitHub that runs all tests on Linux, macOS and Windows with Python 3.12, 3.13, 3.14 and free-threaded 3.14, and installs all packages together. `tests/requirements.txt` lists what the tests need.
- Languages: the service `std:i18n` with language packs for each plugin (`pycordis-i18n`). The help and messages of all commands are in English and Chinese, selected by the system, `PYCORDIS_LANG`, an option or `--lang`.
- Template of the list repository `pycordis-market`, with guides in English and Chinese and an automatic check (`templates/pycordis-market`).
- Plugin marketplaces: the commands `pycordis plugin search|info|install|update|remove|list` (`pycordis-market`), and the built-in marketplace (`pycordis-market-official`).
- `pycordis run --watch`, which applies changes of the config file at once.
- `edit_file()` in `pycordis-include`, and `PackageManager.declared()`.
- Package manager, which installs, updates and removes packages with pip or uv, and undoes a failed operation (`pycordis-package-manager`).
- Hot reload of changed components (`pycordis-hmr`).
- Command `pycordis run`, with optional supervision and delayed restart (`pycordis-cli-cordis`), and `scripts/run_cli.py`.
- Framework for command lines (`pycordis-cli`).
- Timers (`pycordis-timer`).
- Logging service and console output (`pycordis-logger`, `pycordis-logger-console`), with a bridge from the `logging` module.
- `logger` option of the config loader, which logs the lifecycle of the components.
- YAML config loader (`pycordis-spec`, `pycordis-group`, `pycordis-include`): expressions, groups, nested files, patches, file watching, and write-back that keeps comments.
- `FiberOptions.get_stack`, which describes where a component is declared.
- Core library ported from upstream `4.0.0-rc.16` (`8dece7f`): contexts, components, fibers, effects, services, isolation, interception and events.
- `Portal` for synchronous code and other threads.
- Tests ported from the upstream core, a randomized lifecycle test, and a check of the comment rules.
