# pycordis-cli

The service `std:cli`, a framework for command lines whose commands come from
components. Ported from upstream `packages/cli`. See [`pycordis-cli-cordis`](cli-cordis.md) for the command `pycordis`.

```python
def component(ctx):                       # inject = ["std:cli"]
    command = ctx.std.cli.command("greet <name> [...others]", "Greet someone")
    command.option("-c, --count <n:posint>", "Repetitions", default=1)

    @command.action
    async def greet(argv, name, *others):
        return f"Hello, {name}! " * argv.options["count"]   # printed
```

- `<name>` is required and `[name]` optional; `...` accepts several values; `:type` converts the value.
- Types: `string`, `text` (the rest of the line), `number`, `integer`, `posint`, `natural`, `boolean`, `date`, and those added with `define()`. The `type` of an option may also be a pattern, a list of values or a function.
- Options are available under all their names, in snake case: `--dry-run` is `argv.options["dry_run"]`. An option that is not given is missing. `--no-name` drops an option and its default.
- An option with `<value>` must be given unless it has a default; `default=None` makes it optional.
- A dot declares a subcommand: `command("remote.add <url>")` is entered as `remote add URL`. An empty name declares the root command.
- `command.alias("g", args=[...], options={...})` adds a name, with optional presets.
- `help`, `-h` and `--help` are built in.
- A description may be a text of [`pycordis-i18n`](i18n.md), such as `t.lazy("key")`, which follows the language.

In a config file, the service executes the arguments of the process once all
components have loaded. Otherwise, call `await ctx.std.cli.execute_argv()`. A mistake
of the user is a `CliSyntaxError`, printed without a traceback; the exit code is 1.

## Differences from upstream

| Upstream | pycordis |
| --- | --- |
| option names in camel case | snake case |
| an invalid value prints an internal error | a message that names the argument and what is expected |
| presets of an alias are stored only | applied |
| a value given to a flag (`--flag=no`) is ignored | rejected |
| `--name=` takes the next token | an empty value |
| a quoted value starting with `-` is an option | a value |
| `help` accepts one name | also subcommands: `help remote add` |
| aliases starting with a dot | not supported |
