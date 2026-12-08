"""The agent's only path to tools: an MCP client session.

The agent never imports the store. In-process (tests, evals, single-container deploy), over
stdio, or against a remote streamable-HTTP server, it sees the same tool list and the same
server-side validation.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any

from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.server.mcpserver import MCPServer

from smb_agent.agent.llm.base import ToolSpec


@dataclass
class ToolResult:
    ok: bool
    payload: Any
    error: str | None
    duration_ms: float


class MCPGateway:
    def __init__(self, target: MCPServer | StdioServerParameters | str) -> None:
        self._target = target
        self._client: Client | None = None

    async def __aenter__(self) -> MCPGateway:
        self._client = Client(self._target)
        await self._client.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self._client is not None:
            await self._client.__aexit__(*exc)
            self._client = None

    @property
    def client(self) -> Client:
        if self._client is None:
            raise RuntimeError("MCPGateway used outside 'async with'")
        return self._client

    async def list_tools(self) -> list[ToolSpec]:
        result = await self.client.list_tools()
        return [ToolSpec(t.name, t.description or "", dict(t.input_schema)) for t in result.tools]

    async def call(self, name: str, arguments: dict[str, Any]) -> ToolResult:
        start = time.perf_counter()
        res = await self.client.call_tool(name, arguments)
        duration = (time.perf_counter() - start) * 1000
        text = "".join(getattr(c, "text", "") for c in res.content)
        if res.is_error:
            return ToolResult(False, None, text[:800] or "tool error", duration)
        payload: Any = res.structured_content
        if payload is None:
            try:
                payload = json.loads(text)
            except json.JSONDecodeError:
                payload = {"text": text}
        return ToolResult(True, payload, None, duration)
