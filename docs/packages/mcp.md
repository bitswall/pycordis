# pycordis-mcp

Lets AI programs use the [tools](tools.md) of an application over the
[Model Context Protocol](https://modelcontextprotocol.io). Upstream has no such package.

```
pip install "pycordis-cli-cordis[mcp]"
```

It is optional, since it needs the official MCP library with about 30 further
packages. The library supports the protocol up to version 2026-07-28, and older AI programs.

## Connecting an AI program

A [guide with an example application](../try-with-claude-code.md) shows this step by step.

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
- Every AI program that connects starts an application of its own. The next section describes the connection to a running one.
- The application ends when the AI program closes the connection.
- The log goes to the standard error. `print()` in a plugin does not disturb the connection, and a plugin cannot read from the standard input.
- `--watch` applies changes of the config file at once, including the permissions.

## Connecting to a running application

An application that was started with `pycordis run` can accept connections too.
All AI programs then share this application, and it does not end with them.
They need a key, a password that you create yourself:

1. Create a key:

   ```
   python -c "import secrets; print(secrets.token_urlsafe(32))"
   ```

2. Store it in an environment variable, so that it is not in the config file. On Windows, with `setx`, and then open a new terminal:

   ```
   setx PYCORDIS_MCP_KEY "your-key"
   ```

   On Linux and macOS, add `export PYCORDIS_MCP_KEY="your-key"` to the file that your shell reads at the start.

3. Add these entries to `cordis.yml`:

   <!-- the tests run this example -->

```yaml
# collects the functions that AI programs may call
- id: tools
  # the component of the service
  name: pycordis_tools
# collects the skills of the plugins
- id: skills
  # the component of the service
  name: pycordis_skills
# tools that show the components, errors and log
- id: control
  # the component that offers them
  name: pycordis_control
# offers the tools and skills to AI programs
- id: mcp
  # the component of the service
  name: pycordis_mcp
  # options of the service
  config:
    # connections to the running application
    http:
      # port on this computer
      port: 8765
      # key that an AI program must send, read from the environment
      key: !!py env.get('PYCORDIS_MCP_KEY')
```

4. Start the application with `pycordis run`, and connect the AI program. For Claude Code in PowerShell:

   ```
   claude mcp add --transport http my-app http://127.0.0.1:8765/mcp --header "Authorization: Bearer $env:PYCORDIS_MCP_KEY"
   ```

- Only programs on this computer can connect, and there is no option to change this. Requests from web pages are refused, even with the key.
- Without a key of at least 32 characters, the port stays closed, and the log says so. The rest of the application works.
- **Everyone with the key may use all tools that you allow.** Windows and Claude Code store it as readable text in your user account, so it does not protect you from a harmful program that runs under this account.
- If the AI program reports `502` or cannot connect although the log shows the address, it may send the request to a proxy. Exclude this computer with the environment variable `NO_PROXY=127.0.0.1,localhost`.
- To change the key, set the variable again, open a new terminal, restart the application, and update the AI program.
- The tools for plugins need the entries `pycordis_package_manager` and `pycordis_market` too, with the options in [`cli.yml`](../../packages/cli-cordis/src/pycordis_cli_cordis/cli.yml). `pycordis mcp` adds them by itself.
- `pycordis mcp` does not open the port, so both can be used with the same config file.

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

MCP is not available there yet, neither with `pycordis mcp` nor with `http`, since the library needs `pywin32`,
which does not support this build. The command says so. Use the normal version of
Python for it. Everything else in pycordis works.

## In code

`create_server(ctx)` returns a server of the MCP library for one connection.
`open_stdio()` reserves the standard input and output, and `prepare(ctx)` adds the missing services.
