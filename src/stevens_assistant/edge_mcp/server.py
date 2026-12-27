"""The MCP server of the product's tools, over a relay's connection (Stevens project,
`docs/design/claude-code-edge.md`)."""

from __future__ import annotations

import contextlib
from importlib.metadata import version
from typing import Any, TextIO, cast

import anyio
import anyio.to_thread
import mcp_types as types
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel.server import Server
from mcp.server.stdio import stdio_server

from stevens_assistant.edge_mcp.pipes import Relayed
from stevens_assistant.edge_mcp.tools import LONGEST_ANSWER, Tools


class ToolServer:
    def __init__(self, tools: Tools) -> None:
        self._tools = tools
        self._offered = [
            types.Tool(
                name=tool.name,
                description=tool.description,
                input_schema=tool.schema,
                # Without it Claude Code saves an answer past 50,000 characters to a file instead.
                _meta={"anthropic/maxResultSizeChars": LONGEST_ANSWER},
            )
            for tool in tools.offered
        ]

    def serve(self, session: str, relayed: Relayed) -> None:
        """Runs in the connection's own thread until the relay has gone. A tool call that is running
        then is carried to its end, so that what it did is recorded."""
        anyio.run(self._serve, session, relayed)

    async def _serve(self, session: str, relayed: Relayed) -> None:
        async def list_tools(
            _: ServerRequestContext[Any], _params: types.PaginatedRequestParams | None
        ) -> types.ListToolsResult:
            return types.ListToolsResult(tools=self._offered)

        async def call_tool(
            _: ServerRequestContext[Any], params: types.CallToolRequestParams
        ) -> types.CallToolResult:
            answer = await anyio.to_thread.run_sync(
                self._tools.call, session, params.name, params.arguments or {}
            )
            content = types.TextContent(type="text", text=answer.text)
            return types.CallToolResult(content=[content], is_error=answer.failed)

        # The interface's version is the product's, since both ends ship in one install (Stevens
        # project, `docs/design/claude-code-edge.md`, Interface; CH-25).
        server = Server(
            "assistant",
            version=version("stevens-assistant"),
            on_list_tools=list_tools,
            on_call_tool=call_tool,
        )
        # The SDK's transport for lines of text, given the relay's in place of standard input's.
        lines = anyio.wrap_file(cast(TextIO, _Lines(relayed)))
        async with stdio_server(lines, lines) as (read, write):
            await server.run(read, write, server.create_initialization_options())


class _Lines:
    """The part of a text file that the SDK's transport uses. It calls each method in a thread."""

    def __init__(self, relayed: Relayed) -> None:
        self._relayed = relayed

    def readline(self) -> str:
        return self._relayed.read_line().decode("utf-8", errors="replace")

    def write(self, line: str) -> None:
        with contextlib.suppress(OSError):  # The relay has gone, which ends the reading too.
            self._relayed.write(line.encode())

    def flush(self) -> None:
        """Each line has gone once it is written."""
