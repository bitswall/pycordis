# pycordis-cli-cordis

The command `pycordis`. Ported from upstream `packages/cli-cordis`.

```
pycordis run [path]             run an application, cordis.yml by default
pycordis run --daemon [path]    supervise it, and restart it after a failure
pycordis run --watch [path]     apply changes of the config file at once
pycordis mcp [path]             run an application for an AI program, see mcp.md
pycordis plugin                 find, install and manage plugins
pycordis skill                  copy skills for AI programs into the project
pycordis --lang zh …            use this language, with any command
pycordis --version
pycordis --help
```

From the working tree: `python scripts/run_cli.py run examples/config/cordis.yml`.

An application runs until Ctrl+C, `SIGTERM`, Ctrl+Break on Windows, or `sys.exit(code)`
called by a component. It is unloaded first, within `exit_timeout` seconds. The log
is printed to the standard output, including records of the `logging` module.
An error of a single component is logged, and the others keep running.

The commands `pycordis plugin …` are described in [`market.md`](market.md), and
`pycordis skill …` in [`skills.md`](skills.md).

## Language

The help and the messages are in English or Chinese. The first of these that is set decides:

1. the option `--lang`, anywhere in the command line;
2. the environment variable `PYCORDIS_LANG`;
3. the option `language` of the entry `i18n` in `cli.yml`;
4. the language of the system.

`run` passes the language on to the application. The log and errors of pip, uv and the operating system are not translated.

## Supervision

With `--daemon`, a second process watches the application:

- It is killed after `heartbeat_timeout` seconds without a sign of life, which means that its event loop is blocked.
- With `auto_restart`, it is started again after a failure or such a kill, but not if it failed before it had loaded.
- The first restart after a failure waits `restart_delay` seconds (1), and each further one twice as long, up to `max_restart_delay` (60). The delay starts over once the application has run for longer than that.
- Exit code 51 always restarts it, without delay, and 52 never does.
- Ctrl+C or a signal to the supervisor stops the application; a second one kills it.
- If the supervisor ends, the application unloads and exits.

The process stays attached to the terminal, as upstream; use a service manager to start it in the background.
The application cannot read the standard input in this mode.

## Options

The command is itself an application, described by
[`cli.yml`](../../packages/cli-cordis/src/pycordis_cli_cordis/cli.yml), which documents all options. To change
them, or to add commands of your own, copy the file and set the environment
variable `PYCORDIS_CLI_CONFIG` to its path. To print the log yourself, remove
`logger-console` from the `prelude` there, and declare it in the application.

## Differences from upstream

| Upstream | pycordis |
| --- | --- |
| the binary loads `./cordis.yml`, which declares the commands | it loads its own `cli.yml`, and `run` loads `cordis.yml` |
| durations in milliseconds | seconds |
| an application is started again immediately | after a growing delay |
| no log output without a console exporter in the file | printed by default |
| a signal to the supervisor ends it | passed on to the application |
| `execArgv`, `baseUrl` | not supported |
