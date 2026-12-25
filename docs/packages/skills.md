# pycordis-skills

Skills are instructions that teach an AI program how to do a task. This package
collects those of the plugins, and copies them into a project. Upstream has no such package.

A skill is a directory with a `SKILL.md`, in the open format of
[agentskills.io](https://agentskills.io/specification).

## Commands

| Command | Effect |
| --- | --- |
| `pycordis skill list` | lists the skills of pycordis and of the plugins that the project lists, and where they are installed |
| `pycordis skill install [name]` | shows what will be copied, asks, and copies one skill or all of them |
| `pycordis skill remove <name>` | removes a copy |

| Option | Meaning |
| --- | --- |
| `-t`, `--to <directory>` | another directory, such as `.claude/skills` for Claude Code |
| `-y`, `--yes` | do not ask |

> **An AI program follows these instructions with your rights, and may run the scripts in them.** Only install skills that you trust. `install` shows the plugin, the description and the files.

- They are copied to `.agents/skills` in the current directory, which many AI programs share. Commit them to share them with your team.
- `list` shows if a plugin has a newer version. `install` then replaces the copy.
- A copy that you have changed is never replaced or removed without a question, not even with `--yes`. A skill that pycordis has not copied is left alone.
- The file `.pycordis.json` in each copy records its origin, to notice changes. Differences in the line ends do not count.
- Skills are read from the installed files, without running the plugin. A plugin installed with `pip install -e` is therefore not found; AI programs that are connected over MCP still see its skills.

The first skill, `pycordis-plugins`, teaches an AI to write a plugin. Its example is run by the tests.

## Skills of a plugin

Put them next to the code, and include them in the package:

```
pycordis_weather/
  __init__.py
  skills/
    weather-reports/
      SKILL.md
      scripts/report.py      # further files, if needed
```

```toml
[tool.setuptools.package-data]
pycordis_weather = ["skills/**/*"]
```

The commands find them there. Offer them to connected AI programs too:

```python
ctx.inject(["std:skills"], lambda ctx: ctx.std.skills.add(Path(__file__).with_name("skills")))
```

- The name has at most 64 lower case letters, digits and single hyphens, and is that of the directory. Start it with the name of your plugin.
- The description has at most 1024 characters. It is all that an AI sees at first, so say when to use the skill.
- A skill with a mistake is skipped, and logged. So is one whose name is already in use.
- Links, hidden files, and more than 512 files or 16 MiB are not possible.

## Service

`std:skills` has the methods `add(folder)`, `list()`, `get(name)` and `on("change", callback)`.
A skill has the attributes `name`, `description`, `files` and `source`, and leaves with the component that offered it.

[`pycordis mcp`](mcp.md) adds the service by itself, and offers the skills with the official extension
`io.modelcontextprotocol/skills`. Few AI programs support it so far, and the MCP library calls it beta.
Copy the skills for the others.
