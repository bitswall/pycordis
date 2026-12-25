# pycordis-logger

The service `std:logger`. Ported from upstream `packages/logger`.

```python
def component(ctx):                       # inject = ["std:logger"]
    ctx.std.logger.info("listening on %d", 8080)   # named after the component
    ctx.std.logger("http").error(error)            # with another name
```

- Methods: `error()`, `warn()`, `info()` and `debug()`. The levels are `LoggerLevel.ERROR` (0) to `DEBUG` (3); `INFO` and below are sent by default.
- A single argument may be an error. Causes, exception groups and `SuppressedError` are split into one message per error, the earliest first.
- Placeholders: `%s` text, `%d` and `%i` integer, `%f` number, `%o` `repr()`, `%C` in the color of the logger, `%c` nothing, `%%` a percent sign. Remaining arguments are appended.
- `ctx.intercept("std:logger", {"name": ..., "level": ...})`, or `intercept` in a config file, changes the defaults for a part of the application.
- Errors that a component cannot raise to a caller are logged automatically.
- `buffer` holds the latest 1000 messages.

## Exporters

`ctx.std.logger.exporter(Exporter(function, levels={"default": 3}))` receives each
`Message` until the component unloads. The function may be asynchronous. A failing
exporter does not affect the others; its failure is logged once. See
[`pycordis-logger-console`](logger-console.md) for the console.

## The `logging` module

`LoggingHandler(service)` passes the records of `logging` on, from any thread.
[`pycordis run`](cli-cordis.md) installs it on the root logger.

## Differences from upstream

| Upstream | pycordis |
| --- | --- |
| `%o` prints JSON | `repr()`, which supports every object |
| `ts` in milliseconds | seconds, like `time.time()` |
| an error without members (empty `AggregateError`) is dropped | Python has no empty groups |
| | `LoggingHandler` |
