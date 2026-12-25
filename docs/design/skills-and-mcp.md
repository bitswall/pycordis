# Design: tools, skills and MCP

Status: approved on 2026-12-24, with a limit of 15 seconds and a display of the progress.

## Goal

An AI program such as Claude can use what the plugins of an application offer,
and learns how to do so. Plugin authors write ordinary Python functions and do
not need to know MCP.

## Decided

- pycordis offers tools to AI programs. Using the tools of other MCP servers follows later, as a separate plugin.
- A plugin registers its tools with the service `std:tools`. MCP is one plugin that shows them to the outside; a web page or an agent can use the same tools.
- An AI may use tools marked as read-only. Every other tool must be allowed by its name in `cordis.yml`.
- pycordis has tools of its own to look into an application, to find plugins and to manage them.
- A plugin can contain skills. They are offered over MCP, and `pycordis skill install` copies them into a project.
- An AI program starts pycordis with `pycordis mcp`, or connects to a running application on the same computer with a key. Access from other computers waits for the web page.
- A call answers within 15 seconds. Longer work continues in the background, and its start, duration and progress are shown.
- The official MCP library is used, in a package of its own that is installed only on request. On free-threaded Python on Windows, it is unavailable until `pywin32` supports that build.

## Packages

| Package | Task | Needs |
| --- | --- | --- |
| `pycordis-tools` | service `std:tools`: registers, describes and calls tools | nothing new |
| `pycordis-skills` | service `std:skills`, and the commands `pycordis skill …` | nothing new |
| `pycordis-control` | the tools of pycordis itself | nothing new |
| `pycordis-mcp` | service `std:mcp`: offers tools and skills over MCP | `mcp`, version 2.4 or later, below 3 |

`pip install "pycordis-cli-cordis[mcp]"` installs all of them. Without `pycordis-mcp`,
the command `pycordis mcp` explains how to install it.

## Tools

```python
def component(ctx):                                    # inject = ["std:tools"]
    @ctx.std.tools.tool(read_only=True)
    async def weather_today(city: str, days: int = 1) -> str:
        """Return the weather forecast of a city.

        Args:
            city: name of the city.
            days: number of days.
        """
```

- The name, the description and the expected values come from the function, its types and its docstring. A description may also be a text of `pycordis-i18n`.
- Supported types: `str`, `int`, `float`, `bool`, `None`, `Literal`, enumerations, lists, maps and unions of them, and data classes. Anything else is refused when the tool is registered, not when it is called.
- Values are checked before the function runs. The result may be a text or anything that can be written as JSON.
- Names are unique, in lower case with underscores, and at most 64 characters long, since some AI programs accept nothing else. They start with the name of the plugin.
- A tool leaves with its component. AI programs that support it are told about the change.
- An `async` function is cancelled with its call. A normal function runs on the event loop like all code of an application; with `thread=True` it runs in a thread.
- `ctx.std.tools.call(name, values)` is the same for every user of the service. An error is logged with its traceback, but the caller only sees its message.

## Duration and progress

- A call answers within 15 seconds. This is the upper limit: the option `timeout` and a single tool can only shorten it.
- A tool that takes longer is stopped, and the caller is told so. A tool with `background=True` continues instead: the caller receives an identifier, with which it can ask for the state or the result, or cancel the work.
- A tool reports its progress with `report_progress("downloading", 0.4)`. The share is optional, and is only given when it is known.
- The caller is informed at each report, and once per second. It receives the start, the duration, the step, and the percentage if there is one. Over MCP, these are progress messages; whether they are shown depends on the AI program.
- The commands `pycordis plugin install`, `update` and `remove` show the step and the duration in the terminal.

## Permissions

```yaml
# offers the tools of this application to AI programs
- id: mcp
  # the component of the server
  name: pycordis_mcp
  # options of the server
  config:
    # tools that may change something, by name
    allow: [plugin_install]
    # tools that are never offered, even if they are read-only
    deny: []
```

- The default is that a tool changes something. A plugin that forgets the mark is therefore blocked, not allowed.
- A tool that is not allowed is not listed. Calling it anyway is refused.
- Whether a tool is really read-only depends on its author. The documentation says so clearly.
- Without this entry, `pycordis mcp` uses the defaults, so read-only tools work without any change.

## Tools of pycordis

| Tool | Effect | Read-only |
| --- | --- | --- |
| `app_components` | lists the entries of the application with their state and error | yes |
| `app_log` | returns the latest warnings and errors | yes |
| `plugin_search`, `plugin_info`, `plugin_list` | same as the commands | yes |
| `plugin_install`, `plugin_update`, `plugin_remove` | same as the commands, but without a question; they run in the background | no |
| `app_configure` | adds, changes or removes an entry of `cordis.yml`, keeping its comments | no |

- `app_components` never returns options, since they may contain passwords. It names the options that are set.
- Allowing `plugin_install` or `app_configure` lets the AI run any code with your rights, since a plugin can do anything. The documentation and a warning at the start say so.

## Skills

A skill follows the open format of [agentskills.io](https://agentskills.io/specification): a directory with a `SKILL.md`.

- A plugin keeps its skills in the directory `skills` next to its code, and offers them with `ctx.std.skills.add(Path(__file__).with_name("skills"))`.
- A skill with a mistake is skipped, and logged.
- Over MCP, they are offered with the official extension for skills. It is final in the standard, but few AI programs support it so far, and the library calls its own support beta.

| Command | Effect |
| --- | --- |
| `skill list` | lists the skills of the installed plugins and of pycordis, and where they are installed |
| `skill install [name]` | shows what will be copied, asks, and copies one skill or all of them |
| `skill remove <name>` | removes a copy |

- They are copied to `.agents/skills`, which many AI programs share. `--to .claude/skills` selects another directory.
- A skill is a set of instructions that an AI follows, and may contain scripts. The command shows its description, its plugin and its scripts, and asks first unless `--yes` is given.
- A copy that you have changed is never overwritten or removed without asking.
- The first skill, `pycordis-plugins`, teaches an AI to write a plugin: components, services, effects, config files, tools and tests.

## Connections

- **`pycordis mcp [path]`** starts the application like `run`, and talks to the AI program over the standard input and output. The log goes to the standard error, and output of a plugin with `print()` does not disturb the connection. The application ends with the connection.
- **A running application** accepts connections if `http` is set, on `127.0.0.1` only. It needs a key, which may come from an environment variable. Without a key, or with another address, it refuses to start. Requests from web pages are refused.

```yaml
    # connections to the running application
    http:
      # port on this computer
      port: 8765
      # key that an AI program must send
      key: !!py env.get('PYCORDIS_MCP_KEY')
```

The key is read from the environment, so that it is not written in the file. See the expressions in [`include.md`](../packages/include.md).

## Calls made by the builder

- At most 100,000 characters of a result are sent. The rest is cut off, and the result says so.
- Texts of marketplaces and logs were written by others. They are marked as such, but an AI may still follow instructions in them. This is another reason why changing tools are off by default.
- The help and messages are translated to Chinese like those of the other commands.

## Not included

Tools of other MCP servers, access from other computers, user accounts, an AI model or agent in pycordis, and MCP prompts.

## Order of work

Each step has tests and documentation. No test uses the internet.

1. `pycordis-tools`.
2. `pycordis-mcp` with `pycordis mcp`, tested with the client of the official library.
3. `pycordis-control`.
4. `pycordis-skills`, its commands, and the first skill.
5. Connections to a running application.
