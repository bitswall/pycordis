# Trying pycordis with Claude Code

[`examples/assistant`](../examples/assistant) is a small task list that an AI program can
use and extend. Its tests are in `tests/mcp_server/test_assistant_example.py`.

| Part | Purpose |
| --- | --- |
| `components.py:Tasks` | the service `tasks`, which stores the tasks in `tasks.json` |
| `components.py:task_tools` | the tools `tasks_list`, `tasks_add`, `tasks_finish`, `tasks_report` and `tasks_clear` |
| `components.py:reminder` | waits for the service `mail`, which is missing on purpose |
| `cordis.yml` | the entries, and the tools that an AI may use |

## Preparing a folder

Use a copy with a Python environment of its own, since the AI will change files. The
packages are not on PyPI yet, so build them first. In PowerShell, in this repository:

```
python -m pip install -r scripts/requirements.txt
python scripts/build_packages.py
mkdir D:\pycordis-demo
copy examples\assistant\components.py, examples\assistant\cordis.yml D:\pycordis-demo
python -m venv D:\pycordis-demo\.venv
D:\pycordis-demo\.venv\Scripts\python -m pip install (Get-ChildItem dist\*.whl).FullName "mcp[skills]>=2.4,<3"
cd D:\pycordis-demo
.venv\Scripts\pycordis skill install --to .claude/skills
```

Then create `.mcp.json` in this folder, with complete paths:

```json
{
  "mcpServers": {
    "tasks": {
      "command": "D:\\pycordis-demo\\.venv\\Scripts\\pycordis.exe",
      "args": ["mcp", "--watch", "D:\\pycordis-demo\\cordis.yml"]
    }
  }
}
```

## Connecting

Start `claude` in the folder. It asks whether you trust the folder, and whether to use the
server `tasks`. Approve both. The command `/mcp` then shows `tasks` as connected.

## What to try

| Say | Expected |
| --- | --- |
| Add the tasks: buy milk, call Anna, write the report, book a train. | It calls `tasks_add` four times, after asking you. |
| Show my tasks, and mark the first one as done. | It calls `tasks_list` and `tasks_finish`. |
| Write the report about my tasks. | This takes 20 seconds. After 15 seconds, the AI is told that the work continues, and asks for the result with `call_result`. |
| Delete all tasks with the tasks server. | There is no such tool: `tasks_clear` is not allowed in `cordis.yml`. |
| Which components of the application are not running, and why? | `app_components` shows that `reminder` waits for `mail`. |
| Write a component that provides the missing service `mail`. Its method `send(text)` writes the text to the log. Add it to `cordis.yml`. | It uses the skill `pycordis-plugins`. The reminder starts without a restart. |
| Add a task, and check the log. | The log has the message about the new task. |

- The permissions of pycordis only cover its tools. Claude Code can still change `tasks.json` with its own tools, and asks you before.
- `plugin_search` reports an error until the list of the built-in marketplace is published.
- The application ends with Claude Code. The tasks stay in `tasks.json`.

To remove everything, close Claude Code and delete the folder.
