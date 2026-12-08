# Using the MCP server from MCP clients

The server is a plain MCP server built with the official Python SDK (`mcp` 2.x, `MCPServer`).
It runs over **stdio** (desktop clients launch it as a subprocess) or **streamable HTTP**
(`/mcp` endpoint). The demo backend is a seeded SQLite file, so any client can explore it
with zero credentials.

What a generic client can and cannot do:

* read tools (mailbox, CRM lookup, free slots, price list) and internal writes (CRM upsert, notes,
  quote PDF, reply drafts) work as-is;
* `book_slot` and `send_reply` refuse every call without an approval token. Tokens are HMACs
  minted by the agent service after a human decision; a desktop client does not hold the
  secret, so it can prepare work but cannot act on the outside world. That is intentional.

Verified in this repository: the stdio transport (`tests/test_mcp_server.py::test_stdio_transport`)
and the in-process transport. The client configuration snippets below follow each client's
documented format but were not run as part of CI.

## Claude Desktop / Claude Code (stdio)

After `make install`, point the client at the venv's Python:

```json
{
  "mcpServers": {
    "atelier-demo": {
      "command": "/absolute/path/to/smb-agent-evals/.venv/bin/python",
      "args": ["-m", "smb_agent.mcp_server", "stdio"],
      "env": { "SMB_DATA_DIR": "/absolute/path/to/a/data/dir" }
    }
  }
}
```

On Windows use `.venv\\Scripts\\python.exe`. With Claude Code:

```bash
claude mcp add atelier-demo -- /absolute/path/to/.venv/bin/python -m smb_agent.mcp_server stdio
```

## Streamable HTTP (MCP Inspector, remote agents)

```bash
make mcp-http                 # http://127.0.0.1:8765/mcp
# or: docker compose up       # same port, its own demo data volume
npx @modelcontextprotocol/inspector   # then connect to http://127.0.0.1:8765/mcp
```

The HTTP server binds to `127.0.0.1` by default. Expose it beyond localhost only behind
authentication (the SDK supports OAuth resource-server mode; not configured here).

## Google ADK

ADK agents consume MCP servers through its MCP toolset (`McpToolset`; older ADK releases name it
`MCPToolset`). Sketch, not part of the test suite:

```python
from google.adk.agents import LlmAgent
from google.adk.tools.mcp_tool import McpToolset, StreamableHTTPConnectionParams

agent = LlmAgent(
    model="gemini-2.5-flash",
    name="atelier_backoffice",
    instruction="Use the tools to answer questions about customers, slots and prices.",
    tools=[McpToolset(connection_params=StreamableHTTPConnectionParams(url="http://127.0.0.1:8765/mcp"))],
)
```

## The agent itself

The LangGraph agent is just another MCP client (`smb_agent/agent/gateway.py`):

* default: in-process (`Client(server)`), same validation as the other transports;
* `SMB_MCP_URL=http://mcp:8765/mcp`: remote server over streamable HTTP. Both sides must then
  share `SMB_APPROVAL_SECRET` so the server can verify approval tokens, and inline e-mails on the
  webhook are refused (send a `message_id` of a message already in the remote mailbox).
