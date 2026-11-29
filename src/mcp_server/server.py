"""Enterprise MCP Server factory exposing tools, resources, prompts, and SSE FastAPI app."""

from __future__ import annotations

import json
from typing import Any

import anyio
from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import ValidationError

from mcp_server.config import ServerSettings
from mcp_server.models import ToolResult
from mcp_server.security.sanitizer import sanitize_text
from mcp_server.security.sql_validator import SqlSafetyError
from mcp_server.services.db import DatabaseService, TableNotFoundError
from mcp_server.services.health import build_health_summary
from mcp_server.services.k8s import KubernetesService


def create_mcp_server(
    settings: ServerSettings | None = None,
    db_service: DatabaseService | None = None,
    k8s_service: KubernetesService | None = None,
) -> MCPServer:
    """Create and configure an ``MCPServer`` instance with tools, resources, and prompts."""
    cfg = settings or ServerSettings.from_env()
    db = db_service or DatabaseService(
        database_url=cfg.database_url,
        sql_dialect=cfg.sql_dialect,
        anonymize=cfg.anonymize_sensitive_data,
    )
    k8s = k8s_service or KubernetesService(
        kubeconfig=cfg.kubeconfig,
        demo_mode=cfg.demo_mode,
    )

    mcp = MCPServer(
        name=cfg.server_name,
        title="Enterprise Ops Bridge MCP Server",
        description=(
            "Secure read-only SQL querying, database schema introspection, "
            "and Kubernetes workload diagnostics over MCP."
        ),
        version="0.1.0",
    )

    readonly_annotations = ToolAnnotations(
        read_only_hint=True,
        destructive_hint=False,
        idempotent_hint=True,
        open_world_hint=False,
    )

    @mcp.tool(
        name="execute_readonly_sql",
        description=(
            "Execute a pure read-only SQL SELECT query after AST safety verification "
            "and automatic LIMIT enforcement."
        ),
        annotations=readonly_annotations,
    )
    async def execute_readonly_sql(query: str, max_rows: int = 50) -> ToolResult:
        """Validate SQL AST and execute a bounded read-only SELECT query."""
        try:
            rows = await anyio.to_thread.run_sync(db.execute_readonly_sql, query, max_rows)
            return ToolResult(success=True, data=rows)
        except (SqlSafetyError, ValidationError) as exc:
            return ToolResult(success=False, error=f"Validation error: {exc}")
        except Exception as exc:
            return ToolResult(
                success=False,
                error=f"Database execution error: {sanitize_text(str(exc))}",
            )

    @mcp.tool(
        name="inspect_k8s_workload",
        description=(
            "Retrieve Kubernetes pod health, container restart counts, "
            "and recent warning/error events for a namespace."
        ),
        annotations=readonly_annotations,
    )
    async def inspect_k8s_workload(
        namespace: str = "default",
        service_name: str | None = None,
    ) -> ToolResult:
        """Inspect Kubernetes pods and recent error events."""
        try:
            workload = await anyio.to_thread.run_sync(
                k8s.inspect_workload, namespace, service_name
            )
            return ToolResult(success=True, data=workload)
        except ValidationError as exc:
            return ToolResult(success=False, error=f"Validation error: {exc}")
        except Exception as exc:
            return ToolResult(
                success=False,
                error=f"Kubernetes inspection error: {sanitize_text(str(exc))}",
            )

    @mcp.tool(
        name="describe_db_table_schema",
        description=(
            "Inspect column types, nullability, primary keys, foreign keys, "
            "and indexes for a database table."
        ),
        annotations=readonly_annotations,
    )
    async def describe_db_table_schema(table_name: str) -> ToolResult:
        """Describe relational table structure to support accurate SQL synthesis."""
        try:
            schema_info = await anyio.to_thread.run_sync(
                db.describe_table_schema, table_name
            )
            return ToolResult(success=True, data=schema_info)
        except (ValidationError, TableNotFoundError) as exc:
            return ToolResult(success=False, error=str(exc))
        except Exception as exc:
            return ToolResult(
                success=False,
                error=f"Schema inspection error: {sanitize_text(str(exc))}",
            )

    @mcp.resource(
        "db://schema/{table_name}",
        name="table_ddl_schema",
        title="Database Table DDL Schema",
        description="Returns the DDL schema and column metadata for a table as Markdown.",
        mime_type="text/markdown",
    )
    async def get_table_schema_resource(table_name: str) -> str:
        """Return Markdown DDL representation for ``table_name``."""
        return await anyio.to_thread.run_sync(db.render_table_ddl_markdown, table_name)

    @mcp.resource(
        "sys://health",
        name="system_health",
        title="System & Dependency Health",
        description="Returns a JSON health summary of database and cloud/Kubernetes clients.",
        mime_type="application/json",
    )
    async def get_system_health_resource() -> str:
        """Return JSON health summary across downstream integrations."""
        summary = await anyio.to_thread.run_sync(build_health_summary, cfg, db, k8s)
        return json.dumps(summary, indent=2)

    @mcp.prompt(
        name="incident_triage_prompt",
        description="Structured workflow for triaging production incidents using K8s and SQL.",
    )
    def incident_triage_prompt(service_name: str, namespace: str = "default") -> str:
        """Generate a diagnostic triage prompt for an affected service."""
        return (
            f"Triage the operational status of service '{service_name}' in namespace "
            f"'{namespace}'.\n"
            "1. Read resource `sys://health` to confirm downstream connectivity.\n"
            f"2. Call `inspect_k8s_workload` with namespace='{namespace}' and "
            f"service_name='{service_name}'.\n"
            "3. If database anomalies are suspected, inspect table schemas with "
            "`describe_db_table_schema` before running `execute_readonly_sql`.\n"
            "4. Summarize root causes, failing pods/events, and safe remediation steps."
        )

    @mcp.prompt(
        name="sql_generation_prompt",
        description="Workflow for synthesizing safe read-only SQL queries from table schemas.",
    )
    def sql_generation_prompt(question: str, table_name: str) -> str:
        """Generate a prompt instructing the model to inspect schema before querying."""
        return (
            f"Answer the user question using read-only SQL: {question}\n"
            f"1. Inspect the schema via `db://schema/{table_name}` or "
            f"`describe_db_table_schema(table_name='{table_name}')`.\n"
            "2. Write a single pure SELECT statement (no mutations or DDL).\n"
            "3. Execute it via `execute_readonly_sql` with an appropriate `max_rows` limit."
        )

    return mcp


def create_sse_app(
    settings: ServerSettings | None = None,
    db_service: DatabaseService | None = None,
    k8s_service: KubernetesService | None = None,
) -> FastAPI:
    """Create a FastAPI ASGI application exposing MCP SSE endpoints and ``/health``."""
    cfg = settings or ServerSettings.from_env()
    db = db_service or DatabaseService(
        database_url=cfg.database_url,
        sql_dialect=cfg.sql_dialect,
        anonymize=cfg.anonymize_sensitive_data,
    )
    k8s = k8s_service or KubernetesService(
        kubeconfig=cfg.kubeconfig,
        demo_mode=cfg.demo_mode,
    )
    mcp = create_mcp_server(settings=cfg, db_service=db, k8s_service=k8s)

    app = FastAPI(
        title="Enterprise Ops Bridge MCP Server",
        version="0.1.0",
        description="MCP Server over SSE (GET /sse, POST /messages).",
    )

    @app.get("/health")
    async def health_endpoint() -> dict[str, Any]:
        """Lightweight HTTP healthcheck endpoint for container probes."""
        return await anyio.to_thread.run_sync(build_health_summary, cfg, db, k8s)

    sse_starlette = mcp.sse_app(
        sse_path="/sse",
        message_path="/messages",
        host=cfg.host,
    )
    app.mount("/", sse_starlette)
    return app
