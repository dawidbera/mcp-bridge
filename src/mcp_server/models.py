"""Pydantic v2 input and output models for MCP tools and resources."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ReadonlySqlInput(BaseModel):
    """Input schema for ``execute_readonly_sql``."""

    query: str = Field(..., min_length=1, description="A pure SELECT SQL query to execute.")
    max_rows: int = Field(
        default=50,
        ge=1,
        le=500,
        description="Maximum number of rows to return.",
    )


class K8sWorkloadInput(BaseModel):
    """Input schema for ``inspect_k8s_workload``."""

    namespace: str = Field(
        default="default",
        min_length=1,
        max_length=63,
        pattern=r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$",
        description="The Kubernetes namespace to inspect.",
    )
    service_name: str | None = Field(
        default=None,
        max_length=128,
        description="Optional service name filter.",
    )


class TableSchemaInput(BaseModel):
    """Input schema for ``describe_db_table_schema``."""

    table_name: str = Field(
        ...,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$",
        description="Target database table name (optionally schema-qualified).",
    )


class ToolResult(BaseModel):
    """Standardized envelope returned by MCP tools."""

    success: bool
    data: Any | None = None
    error: str | None = None


class PodContainerState(BaseModel):
    """Container execution state summary inside a Kubernetes pod."""

    name: str
    ready: bool
    restart_count: int
    state: str
    reason: str | None = None


class PodSummary(BaseModel):
    """Health summary for a single Kubernetes pod."""

    name: str
    namespace: str
    phase: str
    node_name: str | None = None
    total_restarts: int
    containers: list[PodContainerState] = Field(default_factory=list)


class K8sEventSummary(BaseModel):
    """Recent Kubernetes warning or error event."""

    type: str
    reason: str
    message: str
    involved_object: str
    count: int = 1
    last_timestamp: str | None = None
