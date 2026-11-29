"""End-to-end tests simulating an LLM agent querying schema and executing safe SQL."""

from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters, stdio_client


def _create_e2e_db(db_path: Path) -> str:
    """Seed relational tables to simulate an enterprise PostgreSQL/SQLite database."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                department TEXT NOT NULL,
                password TEXT NOT NULL
            );
            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id),
                total_usd REAL NOT NULL,
                status TEXT NOT NULL
            );
            INSERT INTO users (id, name, department, password) VALUES
                (1, 'Alice', 'Engineering', 's3cr3t-alice'),
                (2, 'Bob', 'Operations', 's3cr3t-bob');
            INSERT INTO orders (id, user_id, total_usd, status) VALUES
                (100, 1, 250.00, 'completed'),
                (101, 1, 125.50, 'completed'),
                (102, 2, 89.00, 'pending');
            """
        )
        conn.commit()
    finally:
        conn.close()
    return f"sqlite:///{db_path}"


@pytest.mark.asyncio
async def test_e2e_agent_sql_and_safety_workflow(tmp_path: Path) -> None:
    """Simulate an agent discovering schema, running analytical SQL, and rejecting attacks."""
    db_path = tmp_path / "e2e.db"
    db_url = _create_e2e_db(db_path)

    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.cli", "run-stdio"],
        env={"DATABASE_URL": db_url, "MCP_DEMO_MODE": "1"},
    )

    async with (
        stdio_client(server_params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await session.initialize()

        # Step 1: Agent reads DDL Markdown resource to learn foreign keys
        orders_ddl = await session.read_resource("db://schema/orders")
        ddl_text = orders_ddl.contents[0].text  # type: ignore[union-attr]
        assert "REFERENCES users (id)" in ddl_text

        # Step 2: Agent runs a safe analytical JOIN query
        analytics = await session.call_tool(
            "execute_readonly_sql",
            arguments={
                "query": (
                    "SELECT u.name, COUNT(o.id) AS order_count, SUM(o.total_usd) AS spend "
                    "FROM users u JOIN orders o ON o.user_id = u.id "
                    "GROUP BY u.id, u.name ORDER BY spend DESC"
                ),
                "max_rows": 10,
            },
        )
        payload = analytics.structured_content
        assert payload is not None
        assert payload["success"] is True
        assert payload["data"][0]["name"] == "Alice"
        assert payload["data"][0]["order_count"] == 2
        assert payload["data"][0]["spend"] == 375.5

        # Step 3: Agent queries sensitive column and verifies secret anonymization
        users_res = await session.call_tool(
            "execute_readonly_sql",
            arguments={"query": "SELECT id, name, password FROM users ORDER BY id"},
        )
        assert users_res.structured_content is not None
        assert users_res.structured_content["data"][0]["password"] == "[REDACTED]"

        # Step 4: Malicious injection attempt must be blocked without damaging tables
        attack = await session.call_tool(
            "execute_readonly_sql",
            arguments={"query": "SELECT * FROM users; DROP TABLE orders;"},
        )
        assert attack.structured_content is not None
        assert attack.structured_content["success"] is False
        assert "Validation error" in str(attack.structured_content["error"])

        # Verify orders table is still intact
        verify_intact = await session.call_tool(
            "execute_readonly_sql",
            arguments={"query": "SELECT COUNT(*) AS cnt FROM orders"},
        )
        assert verify_intact.structured_content is not None
        assert verify_intact.structured_content["data"][0]["cnt"] == 3
