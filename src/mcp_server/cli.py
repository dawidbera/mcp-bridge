"""Command-line entrypoint for running the MCP server in stdio or SSE mode."""

from __future__ import annotations

import argparse
from collections.abc import Sequence

import uvicorn

from mcp_server.config import ServerSettings
from mcp_server.server import create_mcp_server, create_sse_app


def build_parser() -> argparse.ArgumentParser:
    """Construct the CLI argument parser for ``python -m mcp_server.cli``."""
    parser = argparse.ArgumentParser(
        prog="python -m mcp_server.cli",
        description="Enterprise Ops Bridge MCP Server CLI",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser(
        "run-stdio",
        help="Run the MCP server over standard input/output (JSON-RPC 2.0).",
    )

    sse_parser = subparsers.add_parser(
        "run-sse",
        help="Run the MCP server over FastAPI HTTP/SSE.",
    )
    sse_parser.add_argument(
        "--host",
        default=None,
        help="Bind host address (default: MCP_HOST or 127.0.0.1).",
    )
    sse_parser.add_argument(
        "--port",
        type=int,
        default=None,
        help="Bind TCP port (default: MCP_PORT or 8000).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments and launch the requested MCP transport."""
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    settings = ServerSettings.from_env()

    if args.command == "run-stdio":
        server = create_mcp_server(settings=settings)
        server.run(transport="stdio")
        return 0

    if args.command == "run-sse":
        host = args.host or settings.host
        port = args.port or settings.port
        effective_settings = ServerSettings(
            server_name=settings.server_name,
            database_url=settings.database_url,
            sql_dialect=settings.sql_dialect,
            kubeconfig=settings.kubeconfig,
            aws_region=settings.aws_region,
            demo_mode=settings.demo_mode,
            anonymize_sensitive_data=settings.anonymize_sensitive_data,
            host=host,
            port=port,
        )
        app = create_sse_app(settings=effective_settings)
        uvicorn.run(app, host=host, port=port, log_level="info")
        return 0

    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
