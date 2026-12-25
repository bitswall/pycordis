# pycordis-include

Runs the components declared in a YAML file, and writes changes made at runtime
back to it without losing comments. Ported from upstream `packages/include`.
Depends on PyYAML. See [`examples/config`](../../examples/config) for a complete example, run by `scripts/run_example.py`.

```python
include = await ctx.use(Include, {"path": "cordis.yml", "watch": True})
await include.settle()
```

| Option | Meaning |
| --- | --- |
| `path` | the file (`.yml` or `.yaml`), relative to the file that contains the declaration |
| `initial` | entries of a new file, if it does not exist |
| `patches` | changes applied on top of the entries, without changing the file; see below |
| `logger` | log to `std:logger` when a component is applied, reloaded or unloaded |
| `watch` | follow the changes of the file, off by default |
| `interval` | seconds between two checks of the file, 1 by default |

## Entries

The file is a list. Their order does not matter: components wait for their services.

| Key | Meaning |
| --- | --- |
| `id` | unique identifier, required |
| `name` | `package.module`, `package.module:Component`, or a file such as `./component.py:Component` |
| `config` | configuration passed to the component |
| `disabled` | `true`, or an expression; the component is not even imported |
| `inject` | services that must be available first, and that the expressions may use |
| `isolate` | `service: true` for a private realm, or `service: label` for a shared one |
| `intercept` | metadata for the services used by the component |

- `!!py expression` is evaluated in `config`, `disabled`, `inject` and `intercept`. It can use the injected services, `ctx`, `env` and the Python builtins.
- `!!raw` passes a value on without evaluating the expressions in it.
- `name: pycordis_group` with a list as `config` groups entries, and `name: pycordis_include` loads another file.

> **Expressions are code.** Only load config files that you trust.

## Patches

Patches adapt a shared file, for example to one environment. They usually belong
to an entry that includes it:

```yaml
# the shared entries, adapted to this machine
- id: base
  # loads another file
  name: pycordis_include
  # options of the loader
  config:
    # the shared file, which stays as it is
    path: base.yml
    # changes, applied in order
    patches:
      # override keys of the entry `server`
      - id: server
        # replaces the whole configuration
        config: { port: 8080 }
      # add entries to the group `tools`; without `id`, to the end of the file
      - id: tools
        # the new entries
        insert:
          # an entry like in any file
          - id: debugger
            # its component
            name: my_tools:Debugger
```

- With `insert`, the entries are added. Otherwise, each key replaces that of the entry, and `null` removes it.
- With `name`, a patch only applies if the entry has this name.
- A patch whose target does not exist is skipped with a warning.
- Changing `patches` affects only the entries concerned; the loader is not restarted.
- A runtime change is saved where the current value comes from: an overridden key in the patch, anything else in the shared file.
  Patches given in code, rather than in an outer file, are only changed in memory.

A complete example is [`examples/config/production.yml`](../../examples/config/production.yml).

## Changes at runtime

`include.create()`, `update()` and `remove()` change the entries. A component that
calls `ctx.fiber.update(config)` or `ctx.fiber.dispose()` changes its own entry. Each change
applies at once and is then written to the file. If the file was edited
meanwhile, both are merged, and the file wins a conflict. A change that cannot be
written stays in memory until the next change or the shutdown.

Errors point at the line and column in the file. They are logged to `pycordis.spec` and
`pycordis.include`, and raised by `await include.settle()`.

## Differences from upstream

| Upstream | pycordis |
| --- | --- |
| `!!js` | `!!py` |
| A write formats the whole file again, without comments | only the changed values are edited |
| `config` of a group and `patches` need `!!raw` | `!!raw` is optional |
| Deleting an overridden key at runtime reveals the value of the file | the key is deleted |
| Unknown keys of a patch, or keys beside `insert`, are ignored | rejected, to catch typos |
| Unknown keys of an entry are ignored | rejected, to catch typos |
| `watch` uses the file system service | checks the file at an `interval` |
| problems go to `std:logger` | to the `logging` module, which `pycordis run` passes on to `std:logger` |

Not ported yet: JSON files,
`Spec.evaluate()`, `Spec.path()` and `Config.simplify()`.
