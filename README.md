# pycordis

[中文](README.zh.md)

A Python implementation of [Cordis](https://github.com/cordiverse/cordis), a
meta-framework for applications whose parts can be added, replaced and removed
while running.

| Package | Status |
| --- | --- |
| [`packages/core`](docs/packages/core.md): contexts, components, services, effects and events | in development |
| [`packages/spec`](docs/packages/spec.md): one declared component | in development |
| [`packages/group`](docs/packages/group.md): a list of declarations | in development |
| [`packages/include`](docs/packages/include.md): YAML config loader | in development |
| [`packages/i18n`](docs/packages/i18n.md): texts of plugins in several languages | in development |
| [`packages/logger`](docs/packages/logger.md): logging service | in development |
| [`packages/logger-console`](docs/packages/logger-console.md): console output of the log | in development |
| [`packages/tools`](docs/packages/tools.md): functions of plugins that AI programs and others may call | in development |
| [`packages/mcp`](docs/packages/mcp.md): connects AI programs, `pycordis mcp` | in development |
| [`packages/skills`](docs/packages/skills.md): skills of plugins for AI programs, `pycordis skill` | in development |
| [`packages/control`](docs/packages/control.md): tools with which AI programs look into an application and manage plugins | in development |
| [`packages/timer`](docs/packages/timer.md): timers that stop with their component | in development |
| [`packages/hmr`](docs/packages/hmr.md): hot reload of changed components | in development |
| [`packages/package-manager`](docs/packages/package-manager.md): installs, updates and removes packages | in development |
| [`packages/market`](docs/packages/market.md): finds and manages plugins, `pycordis plugin` | in development |
| [`packages/market-official`](docs/packages/market-official.md): the built-in marketplace | in development |
| [`packages/cli`](docs/packages/cli.md): framework for command lines | in development |
| [`packages/cli-cordis`](docs/packages/cli-cordis.md): the command `pycordis` | in development |
| [`templates/pycordis-market`](docs/packages/market-official.md#publishing-the-list): the list repository, ready to be published | not published |

Frozen mode, a web console, and connections of AI programs to an application that is
already running ([design](docs/design/skills-and-mcp.md)) are planned and not implemented yet.

| Directory | Content |
| --- | --- |
| `packages` | source code, one installable package per directory |
| `docs` | documentation |
| `tests` | tests of all packages, run with `python -m pytest` |
| `scripts` | runnable scripts, such as `python scripts/run_example.py` and `python scripts/run_cli.py --help` |
| `examples` | config files and components used by the scripts |

See [docs/GLOSSARY.md](docs/GLOSSARY.md) for the terms, [docs/adr](docs/adr) for design
decisions, [docs/CHANGELOG.md](docs/CHANGELOG.md) for the history, and
[docs/releasing.md](docs/releasing.md) for publishing a version.

## Licence

[MIT](LICENSE), like Cordis, which is made by Shigma and its contributors.
