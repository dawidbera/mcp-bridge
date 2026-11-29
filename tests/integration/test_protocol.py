"""Integration tests verifying MCP protocol conformance over stdio and SSE transports."""

from __future__ import annotations

import json
import socket
import sqlite3
import sys
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters, stdio_client
from mcp.client.sse import sse_client

from mcp_server.config import ServerSettings
from mcp_server.server import create_sse_app


def _seed_db(db_path: Path) -> str:
    """Create a temporary SQLite database and return its SQLAlchemy URL."""
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT NOT NULL
            );
            INSERT INTO users (id, name, role) VALUES
                (1, 'Alice', 'platform-engineer'),
                (2, 'Bob', 'sre');
            """
        )
        conn.commit()
    finally:
        conn.close()
    return f"sqlite:///{db_path}"


def _free_tcp_port() -> int:
    """Reserve and return an available localhost TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _verify_mcp_session(session: ClientSession) -> None:
    """Run full MCP handshake, tools, resources, and prompts checks on an active session."""
    init_res = await session.initialize()
    assert init_res.server_info.name == "enterprise-ops-bridge"

    tools = await session.list_tools()
    tool_names = {t.name for t in tools.tools}
    assert {
        "execute_readonly_sql",
        "inspect_k8s_workload",
        "describe_db_table_schema",
    }.issubset(tool_names)

    resources = await session.list_resources()
    resource_uris = {str(r.uri) for r in resources.resources}
    assert "sys://health" in resource_uris

    templates = await session.list_resource_templates()
    template_uris = {str(t.uri_template) for t in templates.resource_templates}
    assert "db://schema/{table_name}" in template_uris

    prompts = await session.list_prompts()
    prompt_names = {p.name for p in prompts.prompts}
    assert {"incident_triage_prompt", "sql_generation_prompt"}.issubset(prompt_names)

    schema_call = await session.call_tool(
        "describe_db_table_schema", arguments={"table_name": "users"}
    )
    assert schema_call.structured_content is not None
    assert schema_call.structured_content["success"] is True

    sql_call = await session.call_tool(
        "execute_readonly_sql",
        arguments={"query": "SELECT id, name, role FROM users ORDER BY id", "max_rows": 10},
    )
    assert sql_call.structured_content is not None
    assert sql_call.structured_content["success"] is True
    assert len(sql_call.structured_content["data"]) == 2

    k8s_call = await session.call_tool(
        "inspect_k8s_workload",
        arguments={"namespace": "default", "service_name": "payments-api"},
    )
    assert k8s_call.structured_content is not None
    assert k8s_call.structured_content["success"] is True
    assert k8s_call.structured_content["data"]["pod_count"] == 1

    ddl_resource = await session.read_resource("db://schema/users")
    assert "CREATE TABLE users" in ddl_resource.contents[0].text  # type: ignore[union-attr]

    health_resource = await session.read_resource("sys://health")
    health_json: dict[str, Any] = json.loads(
        health_resource.contents[0].text  # type: ignore[union-attr]
    )
    assert health_json["status"] == "ok"
    assert health_json["components"]["database"]["status"] == "healthy"


@pytest.mark.asyncio
async def test_stdio_protocol_conformance(tmp_path: Path) -> None:
    """Verify full JSON-RPC lifecycle over stdio transport."""
    db_url = _seed_db(tmp_path / "stdio.db")
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "mcp_server.cli", "run-stdio"],
        env={
            "DATABASE_URL": db_url,
            "MCP_DEMO_MODE": "1",
        },
    )

    async with (
        stdio_client(server_params) as (read_stream, write_stream),
        ClientSession(read_stream, write_stream) as session,
    ):
        await _verify_mcp_session(session)


@pytest.mark.asyncio
async def test_sse_protocol_conformance(tmp_path: Path) -> None:
    """Verify FastAPI SSE transport endpoints (GET /sse, POST /messages, GET /health)."""
    db_url = _seed_db(tmp_path / "sse.db")
    port = _free_tcp_port()
    settings = ServerSettings(
        database_url=db_url,
        demo_mode=True,
        host="127.0.0.1",
        port=port,
    )
    app = create_sse_app(settings=settings)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            try:
                resp = httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0)
                if resp.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.05)
        else:
            pytest.fail("SSE server failed to start within timeout")

        health_resp = httpx.get(f"http://127.0.0.1:{port}/health", timeout=2.0)
        assert health_resp.status_code == 200
        assert health_resp.json()["status"] == "ok"

        async with (
            sse_client(f"http://127.0.0.1:{port}/sse") as (read_stream, write_stream),
            ClientSession(read_stream, write_stream) as session,
        ):
            await _verify_mcp_session(session)
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
