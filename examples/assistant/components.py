"""A task list that an AI program can use."""

import asyncio
import json
import os
from pathlib import Path

from pycordis import Service
from pycordis_tools import ToolError, report_progress


class Tasks(Service):
    """Provides `ctx.tasks`, the list of tasks, and stores it in a file."""

    def __init__(self, ctx, config):
        """Read the tasks from the file that the `config` names; `ctx` is the context of the component."""
        super().__init__(ctx, "tasks")
        # Context of the component, which emits the events.
        self.ctx = ctx
        # File with the tasks, next to this module.
        self.path = Path(__file__).with_name(config["file"])
        # Tasks, each with the keys `title` and `done`.
        self.items = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else []

    def add(self, title):
        """Add a task with this `title`, and tell the listeners of `tasks/added`."""
        self.save([*self.items, {"title": title, "done": False}])
        self.ctx.emit("tasks/added", title)

    def finish(self, number):
        """Mark a task as done, and return its title. The `number` starts at 1."""
        if not 1 <= number <= len(self.items):
            raise ToolError(f"there is no task {number}")
        # Tasks after the change.
        items = [dict(item) for item in self.items]
        items[number - 1]["done"] = True
        self.save(items)
        return items[number - 1]["title"]

    def save(self, items):
        """Store the `items` in the file, which is never half-written, and use them."""
        # New file, which then replaces the old one.
        draft = self.path.with_suffix(".tmp")
        draft.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(draft, self.path)
        self.items = items


def task_tools(ctx, config):
    """Offer the tasks to AI programs; `ctx` has both services, and `config` the seconds for each task of a report."""
    # Decorator that offers a function.
    tool = ctx.std.tools.tool

    @tool(read_only=True)
    async def tasks_list() -> list[str]:
        """Return all tasks with their numbers."""
        return [f"{number}. [{'x' if item['done'] else ' '}] {item['title']}" for number, item in enumerate(ctx.tasks.items, 1)]

    @tool
    async def tasks_add(title: str) -> str:
        """Add a task to the list.

        Args:
            title: what has to be done, in a few words.
        """
        if not title.strip():
            raise ToolError("the title is empty")
        ctx.tasks.add(title.strip())
        return f"added as number {len(ctx.tasks.items)}: {title.strip()}"

    @tool
    async def tasks_finish(number: int) -> str:
        """Mark a task as done.

        Args:
            number: number of the task in tasks_list.
        """
        return f"done: {ctx.tasks.finish(number)}"

    @tool
    async def tasks_clear() -> str:
        """Delete all tasks. This cannot be undone."""
        ctx.tasks.save([])
        return "all tasks are deleted"

    @tool(read_only=True, background=True)
    async def tasks_report() -> str:
        """Write a report about the tasks. This is slow, and continues in the background."""
        # Tasks at the start of the report.
        items = list(ctx.tasks.items)
        for index, item in enumerate(items):
            report_progress(f"looking at: {item['title']}", index / len(items))
            await asyncio.sleep(config["seconds"])
        return f"{sum(item['done'] for item in items)} of {len(items)} tasks are done"


def reminder(ctx):
    """Send a message about each new task; `ctx` has the service `mail`, which this example does not contain."""
    ctx.std.logger.info("reminders are on")
    ctx.on("tasks/added", lambda title: ctx.mail.send(f"new task: {title}"))
