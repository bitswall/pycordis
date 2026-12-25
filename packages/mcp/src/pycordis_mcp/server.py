"""The protocol side: answers the requests of AI programs with the service `std:mcp`."""

from __future__ import annotations

import asyncio
import functools
import logging
from typing import Any

from mcp import types
from mcp.extensions.skills.catalog import SkillCatalog
from mcp.extensions.skills.server import Skills
from mcp.server import apply_extensions
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.session import ServerSession
from mcp.server.subscriptions import InMemorySubscriptionBus, ListenHandler, ResourcesListChanged, ToolsListChanged
from pycordis import Context
from pycordis_tools import Call

from . import __version__
from .mcp import TEXTS

# Receives the errors of notifications.
logger = logging.getLogger("pycordis.mcp")
# Seconds in which several changes are announced together.
_DELAY = 0.1
# Seconds that an AI program may take to receive an announcement.
_TIMEOUT = 5
# Largest number of AI programs with an older protocol that are connected at once.
MAX_SESSIONS = 100


def _measure(call: Call, previous: float) -> tuple[float, float | None]:
    """Return the progress of a call in the form of the protocol: a number that always grows, and its final value.

    The number is the duration. Its final value is chosen so that their ratio is the finished share.

    Args:
        call: call that is running.
        previous: number of the previous message, which must be exceeded even if the clock shows the same time.
    """
    # Seconds since the start.
    elapsed = max(call.elapsed, previous + 0.001)
    return elapsed, elapsed / call.progress if call.progress else None


class _Handlers:
    """Handlers of the requests. They look up the service each time, since it may be reloaded at any time."""

    def __init__(self, ctx: Context) -> None:
        """Follow the changes of the service.

        Args:
            ctx: root context of the application.
        """
        self.ctx = ctx
        # Returns the texts of this package.
        self.t = TEXTS.bind(ctx)
        # Distributes changes to AI programs that use the newest protocol.
        self.bus = InMemorySubscriptionBus()
        # Connections of AI programs that use an older protocol, by their identifier, the latest one last.
        self._sessions: dict[str, ServerSession] = {}
        # Pending announcement, and the kinds of changes that it will tell.
        self._announcement: asyncio.Task[None] | None = None
        self._changed: set[str] = set()
        # Skills in the form of the library, and the skills of the application that they were made from.
        self._catalog = SkillCatalog()
        self._skills: list[Any] = []
        # The same for each skill by name, or `None` if the library refuses it.
        self._parts: dict[str, tuple[Any, SkillCatalog | None]] = {}

        def follow_skills(ctx: Context) -> Any:
            """Announce changed skills in the same way.

            Args:
                ctx: context with the service.
            """
            # Announces a change of the skills.
            change = functools.partial(self._change, "resources")
            ctx.std.skills.on("change", change)
            change()
            return change

        def follow(ctx: Context) -> Any:
            """Announce changes while the service is there, and also that it comes and goes.

            Args:
                ctx: context with the service.
            """
            ctx.std.mcp.on("change", self._change)
            self._change()
            return self._change

        # Component that lives as long as the application.
        ctx.inject(["std:mcp"], follow)
        ctx.inject(["std:skills"], follow_skills)

    async def get_catalog(self, request: ServerRequestContext[Any]) -> SkillCatalog:
        """Return the skills of the application. One that the library refuses is logged and left out.

        Args:
            request: request of the AI program.
        """
        # Service with the skills, which an application may lack.
        service = self.ctx.get("std:skills")
        # Current skills.
        skills = service.list() if service is not None else []
        if len(skills) == len(self._skills) and all(new is old for new, old in zip(skills, self._skills, strict=True)):
            return self._catalog
        # Results for the current skills.
        parts: dict[str, tuple[Any, SkillCatalog | None]] = {}
        for skill in skills:
            if self._parts.get(skill.name, (None,))[0] is skill:
                parts[skill.name] = self._parts[skill.name]
                continue
            # This skill in the form of the library.
            catalog = None
            try:
                catalog = SkillCatalog({f"{skill.name}/{path}": content for path, content in skill.files.items()})
            except ValueError as error:
                logger.warning('skipped the skill "%s" of %s: %s', skill.name, skill.source, error)
            parts[skill.name] = (skill, catalog)
        self._catalog = SkillCatalog(*(catalog for _, catalog in parts.values() if catalog is not None))
        self._parts, self._skills = parts, skills
        return self._catalog

    def _change(self, kind: str = "tools") -> None:
        """Announce a change soon, together with the ones that follow.

        Args:
            kind: `tools`, or `resources` for the skills.
        """
        self._changed.add(kind)
        if self._announcement is None or self._announcement.done():
            self._announcement = asyncio.get_running_loop().create_task(self._announce())

    async def _announce(self) -> None:
        """Tell the connected AI programs that the tools or skills have changed."""
        await asyncio.sleep(_DELAY)
        # A change from now on needs another announcement.
        self._announcement = None
        changed, self._changed = self._changed, set()
        if "tools" in changed:
            await self.bus.publish(ToolsListChanged())
        if "resources" in changed:
            await self.bus.publish(ResourcesListChanged())
        await asyncio.gather(*(self._tell(id, session, changed) for id, session in list(self._sessions.items())))

    async def _tell(self, id: str, session: ServerSession, changed: set[str]) -> None:
        """Announce a change to an AI program that uses an older protocol.

        Args:
            id: identifier of the connection.
            session: the connection.
            changed: kinds of changes.
        """
        try:
            async with asyncio.timeout(_TIMEOUT):
                if "tools" in changed:
                    await session.send_tool_list_changed()
                if "resources" in changed:
                    await session.send_resource_list_changed()
        except Exception as error:
            # The connection has ended.
            self._sessions.pop(id, None)
            logger.debug("cannot announce a change: %s", error)

    async def list_tools(
        self, request: ServerRequestContext[Any], params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        """Answer the question for the tools.

        Args:
            request: request of the AI program.
            params: position in a long list, which is not used.
        """
        if request.protocol_version < "2026":
            # Request of a web connection, which names its session; there is only one session otherwise.
            source = getattr(request, "request", None)
            id = source.headers.get("mcp-session-id", "") if source is not None else ""
            self._sessions.pop(id, None)
            self._sessions[id] = request.session
            if len(self._sessions) > MAX_SESSIONS:
                del self._sessions[next(iter(self._sessions))]
        # Service with the permissions.
        service = self.ctx.get("std:mcp")
        # Tools in the form of the protocol.
        tools = [
            types.Tool(
                name=tool.name,
                description=tool.description,
                input_schema=tool.schema,
                annotations=types.ToolAnnotations(read_only_hint=tool.read_only),
            )
            for tool in (service.list() if service is not None else ())
        ]
        return types.ListToolsResult(tools=tools)

    async def call_tool(self, request: ServerRequestContext[Any], params: types.CallToolRequestParams) -> types.CallToolResult:
        """Call a tool, and pass its progress on.

        Args:
            request: request of the AI program.
            params: name of the tool, and the values.
        """
        # Service with the permissions.
        service = self.ctx.get("std:mcp")
        if service is None:
            return self._answer(self.t("unavailable"), True)
        # Progress that has not been sent yet, followed by `None` at the end.
        progress: asyncio.Queue[tuple[float, float | None, str] | None] = asyncio.Queue()

        # Number of the latest message.
        latest = 0.0

        async def send() -> None:
            """Send the progress in order."""
            while (item := await progress.get()) is not None:
                await request.session.report_progress(*item)

        def listen(call: Call) -> None:
            """Queue the state of a call.

            Args:
                call: the call.
            """
            nonlocal latest
            # Service that describes the call, unless it is being unloaded.
            tools = self.ctx.get("std:tools")
            if tools is not None:
                # Number of this message, and its final value.
                latest, total = _measure(call, latest)
                progress.put_nowait((latest, total, tools.describe(call)))

        # Sends while the tool works.
        sender = asyncio.create_task(send())
        try:
            # What the AI program is told.
            answer = await service.call(params.name, params.arguments, on_progress=listen)
            progress.put_nowait(None)
            await asyncio.wait([sender], timeout=1)
        finally:
            sender.cancel()
        if sender.done() and not sender.cancelled() and sender.exception() is not None:
            logger.debug("cannot send the progress: %s", sender.exception())
        return self._answer(answer.text, answer.is_error)

    @staticmethod
    def _answer(text: str, is_error: bool) -> types.CallToolResult:
        """Return an answer in the form of the protocol.

        Args:
            text: result or message.
            is_error: whether the call failed.
        """
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=is_error)


class _Server(Server[Any]):
    """A server that states in every version of the protocol that it announces changed tools and skills."""

    def create_initialization_options(self, notification_options: NotificationOptions | None = None, *args: Any, **kwargs: Any) -> Any:
        """Describe the server to an AI program that uses an older protocol.

        Args:
            notification_options: kinds of changes that are announced.
            args: further options of the library.
            kwargs: further options of the library.
        """
        return super().create_initialization_options(notification_options or NotificationOptions(tools_changed=True, resources_changed=True), *args, **kwargs)


def create_server(ctx: Context) -> Server[Any]:
    """Return an MCP server for one connection to an application.

    Args:
        ctx: root context of the application.
    """
    # Handlers of this connection.
    handlers = _Handlers(ctx)
    # The server, with the official extension for skills.
    server = _Server(
        "pycordis",
        version=__version__,
        on_list_tools=handlers.list_tools,
        on_call_tool=handlers.call_tool,
        on_subscriptions_listen=ListenHandler(handlers.bus),
    )
    apply_extensions(server, [Skills(get_catalog=handlers.get_catalog)])
    return server
