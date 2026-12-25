# pycordis-control

[Tools](tools.md) with which AI programs look into an application and manage
its plugins. Upstream has no such package.

`pycordis mcp` adds them by itself, and a [running application](mcp.md#connecting-to-a-running-application) needs an entry. It is part of
`pip install "pycordis-cli-cordis[mcp]"`.

## Tools

| Tool | Effect | Allowed by default |
| --- | --- | --- |
| `app_components` | lists the entries of the config files: state, error, missing services, names of the options | yes |
| `app_log` | returns the latest messages of the log, by default warnings and errors | yes |
| `plugin_search`, `plugin_info` | ask the marketplaces | yes |
| `plugin_list` | lists the installed plugins, with newer versions | yes |
| `plugin_install`, `plugin_update`, `plugin_remove` | change the installed plugins, in the background | no |
| `app_configure` | adds, changes or removes an entry of the config file, and applies it at once | no |

Allow the others by name in the entry `pycordis_mcp`:

```yaml
# offers the tools of this application to AI programs
- id: mcp
  # the component of the service
  name: pycordis_mcp
  # options of the service
  config:
    # tools that may change something
    allow: [plugin_install, plugin_remove]
```

**`plugin_install`, `plugin_update` and `app_configure` let an AI run any code
with your rights**, since a plugin can do anything. There is no further question
by pycordis; whether the AI program asks you depends on that program. The log
has a warning at the start if one of them is allowed.

## What an AI can see

- `app_components` shows the names of options, but never their values, since they may be passwords.
- Error messages and the log are shown as they are. A plugin that writes a password there reveals it. Add `app_components` and `app_log` to `deny` if this is a risk.
- Texts from the log and the marketplaces are marked as written by others. An AI may still follow instructions in them, which is a reason to keep the changing tools blocked.

## Changes

- `plugin_install` starts the plugin at once, and `plugin_remove` stops it. After `plugin_update`, the application must be restarted, since Python keeps the old code.
- `app_configure` merges options: those that are not mentioned keep their values. Comments in the file stay. New entries have no comments.
- It refuses to change the entry `pycordis_mcp` and the groups around it. This prevents mistakes, but it is no protection against an AI that may already run any code.
- The tools for plugins manage the project in the directory of the config file, with the options and marketplaces of the command `pycordis plugin`. An application with its own `std:market` uses that one.
- An installation is undone if the AI program cancels it. It gets up to two minutes for this when the connection ends, but the AI program may kill the process earlier. Do not close the AI program during an installation.
