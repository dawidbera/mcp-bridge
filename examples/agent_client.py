"""Standalone sample MCP Python client demonstrating discovery and execution."""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters, stdio_client


def _seed_sample_db(db_path: Path) -> None:
    """Create a temporary SQLite database for standalone client demonstration."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE services (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                owner_team TEXT NOT NULL,
                status TEXT NOT NULL
            );
            INSERT INTO services (name, owner_team, status) VALUES
                ('payments-api', 'core-payments', 'healthy'),
                ('orders-worker', 'fulfillment', 'degraded'),
                ('auth-gateway', 'platform-security', 'healthy');
            """
        )
        conn.commit()
    finally:
        conn.close()


async def run_demo_session(database_url: str) -> dict[str, Any]:
    """Connect over stdio to ``mcp_server.cli`` and execute a full discovery/query loop."""
    env = os.environ.copy()
    env["DATABASE_URL"] = database_url
    env["MCP_DEMO_MODE"] = "1"

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.cli", "run-stdio"],
        env=env,
    )

    async with (
        stdio_client(server_params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()

        tools_resp = await session.list_tools()
        tool_names = [tool.name for tool in tools_resp.tools]

        schema_res = await session.call_tool(
            "describe_db_table_schema", arguments={"table_name": "services"}
        )
        query_res = await session.call_tool(
            "execute_readonly_sql",
            arguments={
                "query": "SELECT name, owner_team, status FROM services ORDER BY id",
                "max_rows": 10,
            },
        )
        k8s_res = await session.call_tool(
            "inspect_k8s_workload",
            arguments={"namespace": "production", "service_name": "orders-worker"},
        )
        health_res = await session.read_resource("sys://health")

        return {
            "tools": tool_names,
            "schema": schema_res.structured_content,
            "query_result": query_res.structured_content,
            "k8s_result": k8s_res.structured_content,
            "health": json.loads(health_res.contents[0].text),  # type: ignore[union-attr]
        }


def main() -> None:
    """Seed a temporary database and run the MCP client demonstration."""
    with tempfile.TemporaryDirectory() as tmp_dir:
        db_path = Path(tmp_dir) / "demo.db"
        _seed_sample_db(db_path)
        summary = asyncio.run(run_demo_session(f"sqlite:///{db_path}"))
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
