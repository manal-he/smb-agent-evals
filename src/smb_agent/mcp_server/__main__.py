"""``python -m smb_agent.mcp_server [stdio|http] [--host H] [--port P]``."""

from __future__ import annotations

import argparse

from smb_agent.config import get_settings
from smb_agent.mcp_server.server import create_server


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="smb_agent.mcp_server")
    parser.add_argument("transport", nargs="?", default="stdio", choices=["stdio", "http", "streamable-http"])
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    server = create_server(get_settings())
    if args.transport == "stdio":
        server.run("stdio")
    else:
        # Localhost by default; bind 0.0.0.0 only inside a container network, behind auth.
        server.run("streamable-http", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
