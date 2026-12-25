# pycordis-mcp

Lets AI programs use the [tools](tools.md) of an application over the
[Model Context Protocol](https://modelcontextprotocol.io). Upstream has no such package.

```
pip install "pycordis-cli-cordis[mcp]"
```

It is optional, since it needs the official MCP library with about 30 further
packages. The library supports the protocol up to version 2026-07-28, and older AI programs.

## Connecting an AI program

The AI program starts the application by itself with `pycordis mcp`. Give the
complete path of the config file, since the working directory differs between programs.

Claude Code:

```
claude mcp add my-app -- pycordis mcp C:\projects\my-app\cordis.yml
```

Programs with a config file for MCP servers, such as Claude Desktop:

```json
{
  "mcpServers": {
    "my-app": { "command": "pycordis", "args": ["mcp", "C:\\projects\\my-app\\cordis.yml"] }
  }
}
```

If `pycordis` is in a virtual environment, give the complete path of that command too.

- The [tools of pycordis itself](control.md) are added too: they show the components, errors and log, and find plugins.
- The [skills](skills.md) of the plugins are offered with the official extension for skills. Few AI programs support it yet, so copy them with `pycordis skill install` if yours does not.
- Every AI program that connects starts an application of its own. Connections to a running application will follow.
- The application ends when the AI program closes the connection.
- The log goes to the standard error. `print()` in a plugin does not disturb the connection, and a plugin cannot read from the standard input.
- `--watch` applies changes of the config file at once, including the permissions.

## Permissions

Without any configuration, an AI program may use the tools that are marked as
read-only. Allow others by name:

```yaml
# offers the tools of this application to AI programs
- id: mcp
  # the component of the service
  name: pycordis_mcp
  # options of the service
  config:
    # tools that may change something
    allow: [demo_write]
    # tools that are never offered, even if they are read-only
    deny: [demo_secret]
```

- `deny` comes before `allow`. A tool that is not allowed is not listed, and a call of it is refused.
- **The mark is a statement of the author of the plugin, and pycordis cannot check it.** Only install plugins that you trust, or list doubtful tools in `deny`.
- If this entry has a mistake, `pycordis mcp` ends with an error instead of using the defaults.
- `pycordis mcp` adds `std:tools`, `std:mcp`, `std:skills` and the tools of pycordis if the config file does not contain them. With `pycordis run`, a component that needs `std:tools` waits until the file has an entry `pycordis_tools`.

## Calls

- Every call is answered within 15 seconds. The AI program receives the step, the start, the duration, and the percentage if it is known. Whether it shows them depends on the program.
- Work that continues in the background is answered with an identifier. The tools `call_result` and `call_cancel` ask for the result or stop it. They are only offered if there is a tool that needs them.
- An answer has at most 100,000 characters. The rest is cut off, and the answer says so.
- AI programs are told when tools are added or removed.

## Free-threaded Python on Windows

`pycordis mcp` is not available there yet, since the library needs `pywin32`,
which does not support this build. The command says so. Use the normal version of
Python for this command. Everything else in pycordis works.

## In code

`create_server(ctx)` returns a server of the MCP library for one connection.
`open_stdio()` reserves the standard input and output, and `prepare(ctx)` adds the missing services.
