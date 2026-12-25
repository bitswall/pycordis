# pycordis-market

Finds plugins in all marketplaces, and manages the installed ones: the service
`std:market` and the commands `pycordis plugin …`. Not part of upstream.

```
pycordis plugin search [words]              find plugins, or list all of them
pycordis plugin info <name>                 show the details of a plugin
pycordis plugin install <name> [version]    install it, and add it to cordis.yml
pycordis plugin update [name]               update one plugin, or all of them
pycordis plugin remove <name>               remove its entries, then the package
pycordis plugin list                        list the installed plugins
```

| Option | Meaning |
| --- | --- |
| `-y`, `--yes` | do not ask; required where there is no terminal |
| `-m`, `--market <name>` | use only this marketplace |
| `--no-config` | leave the config file alone |
| `--no-source` | refuse packages that must be built, which runs their code |

> **A plugin can do anything that the user who runs it can.** Being listed in a marketplace is no guarantee. `install` shows the author and the source, and asks first.

- The commands work on the project in the current directory, and install into the environment of the `pycordis` command.
- `pycordis-` may be omitted at the start of a name.
- The exact version is recorded in `requirements.txt`, or in `pyproject.toml` with uv.
- A version that any active marketplace blocks is not installed. `list` warns if it already is.
- An application started with `pycordis run --watch` loads a new plugin at once, and unloads a removed one. After an update, restart it.
- If several marketplaces offer a plugin, `install` asks which one to use. All of them only describe plugins; the package itself comes from the index of pip or uv, such as PyPI.

## Making a plugin

A plugin is a package that requires `pycordis`, or another package whose name starts
with `pycordis-`. It should contain the file `entry.yml` next to its `__init__.py`,
which `install` adds to `cordis.yml` as it is:

```yaml
# says hello
- id: hello
  # the component of the plugin
  name: pycordis_hello
```

The entries may only use modules of the plugin. Otherwise, or without the file,
an entry is generated.

Texts in several languages are described in [`i18n.md`](i18n.md).

## Making a marketplace

A marketplace is a plugin that registers an object with two methods:

```python
class Marketplace:
    inject = ["std:market"]

    def __init__(self, ctx, config):
        ctx.std.market.register("example", self)

    async def search(self, words):         # all plugins that match every word
        return [Listing(package="pycordis-hello", description={"en": "Says hello"})]

    async def get(self, package):          # one plugin with its version, or None
        return Listing(package="pycordis-hello", version="1.0", versions=("1.0",))
```

Its example is called `market.yml` instead of `entry.yml`, and `install` adds it to
the file `market.yml` of the project. That file can also turn off the built-in marketplace:

```yaml
# the built-in marketplace
- id: market-official
  # its component
  name: pycordis_market_official
  # not used in this project
  disabled: true
```

## Service

`search()`, `find()`, `install()`, `update()`, `remove()`, `plugins()` and `status()`
do the same as the commands, but never ask. The caller must obtain the consent of
the user. Call `load()` first to use the marketplaces of `market.yml`. The options are described in
[`cli.yml`](../../packages/cli-cordis/src/pycordis_cli_cordis/cli.yml).
