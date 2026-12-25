# pycordis-tools

The service `std:tools`. A plugin offers functions, which programs outside the
application may call by name. AI programs will reach them over MCP, see the
[design](../design/skills-and-mcp.md). Upstream has no such package.

```python
from pycordis_tools import report_progress

def component(ctx):                                    # inject = ["std:tools"]
    @ctx.std.tools.tool(read_only=True)
    async def weather_today(city: str, days: int = 1) -> str:
        """Return the weather forecast of a city.

        Args:
            city: name of the city.
            days: number of days.
        """
        report_progress("asking the weather service")
        ...
```

A tool is removed, and its calls are stopped, when its component unloads.

## Offering a tool

| Option of `tool()` | Meaning |
| --- | --- |
| `name` | unique name, by default that of the function: at most 64 lower case letters, digits and `_`. Start it with the name of the plugin. |
| `description` | what the tool does, by default the docstring. It may be a text of [`pycordis-i18n`](i18n.md), `t.lazy("key")`. |
| `read_only` | states that the tool changes nothing. Without it, an AI will need permission. |
| `timeout` | shorter time limit in seconds |
| `thread` | runs a normal function in a thread. Without it, a slow function blocks the whole application. |
| `background` | lets the work continue after the time limit |

- **Parameters** need a type: `str`, `int`, `float`, `bool`, `None`, `Any`, `Literal`, enumerations, `list[...]`, `dict[str, ...]`, unions, and data classes. Other types are refused when the tool is registered.
- They are described in the section `Args:` of the docstring, or with `Annotated[int, "number of days"]`. Other contents of `Annotated` are ignored.
- **Values** are checked before the function runs, and are not converted silently: `"1"` is not a number.
- **The result** may consist of texts, numbers, booleans, `None`, lists, tuples, maps, enumerations and data classes.
- **Errors** are logged with their traceback, while the caller only sees the message. Raise `ToolError` for an error that is meant for the caller, which is not logged.

## Duration and progress

Every call is answered within 15 seconds. No option can raise this limit.

- A normal tool is then stopped, and the caller gets an error.
- A tool with `background=True` continues. The caller gets a `Call` with the state `"running"`, and uses its `id` to ask again or to cancel.
- Python cannot interrupt a thread. The caller gets its answer in time, but the thread only stops at its next `report_progress()`.
- A normal function without `thread=True` cannot be stopped either, and delays the answer.

`report_progress("downloading", 0.4)` tells the caller the step, and the finished
share if it is known. Leave the share out rather than guessing it.

## Calling a tool

```python
call = await ctx.std.tools.call("weather_today", {"city": "Bern"}, on_progress=show)
call.result                                # if call.state is "done"

def show(call):                            # at each report, and once per second
    print(ctx.std.tools.describe(call))    # weather_today: 40% downloading (started 10:15:00, 3 s)
```

| Method | Effect |
| --- | --- |
| `list()`, `get(name)` | the tools, with `name`, `description`, `schema` and `read_only` |
| `call(name, values, on_progress=...)` | calls a tool, and raises `ToolError` if it is refused, fails or takes too long |
| `calls()`, `get_call(id)` | the running calls, and the finished background calls |
| `wait(id, timeout)` | waits for a background call, at most as long as a call may take |
| `cancel(id)` | stops a call |
| `on("change", callback)` | is told when a tool is added or removed |

The service does not check permissions. This is the task of the part that
connects it to the outside.

## Options

| Option | Default | Meaning |
| --- | --- | --- |
| `timeout` | 15 | seconds within which a call is answered, at most 15 |
| `interval` | 1 | seconds between two messages about the progress |
| `history` | 20 | number of finished background calls whose results are kept |
