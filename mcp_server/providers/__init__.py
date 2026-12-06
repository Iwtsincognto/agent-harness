from typing import Protocol

from mcp.server.fastmcp import FastMCP


class ToolProvider(Protocol):
    def register_tools(self, server: FastMCP) -> None: ...
