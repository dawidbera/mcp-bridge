"""Runtime configuration for the Enterprise MCP Bridge server."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _parse_bool(value: str | None, default: bool = False) -> bool:
    """Parse common boolean environment variable values."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class ServerSettings:
    """Configuration settings loaded from environment variables."""

    server_name: str = "enterprise-ops-bridge"
    database_url: str | None = None
    sql_dialect: str | None = None
    kubeconfig: str | None = None
    aws_region: str | None = None
    demo_mode: bool = False
    anonymize_sensitive_data: bool = True
    host: str = "127.0.0.1"
    port: int = 8000

    @classmethod
    def from_env(cls) -> ServerSettings:
        """Build settings from process environment variables."""
        port_raw = os.getenv("MCP_PORT", "8000")
        try:
            port = int(port_raw)
        except ValueError:
            port = 8000

        return cls(
            server_name=os.getenv("MCP_SERVER_NAME", "enterprise-ops-bridge"),
            database_url=os.getenv("DATABASE_URL") or None,
            sql_dialect=os.getenv("MCP_SQL_DIALECT") or None,
            kubeconfig=os.getenv("KUBECONFIG") or None,
            aws_region=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or None,
            demo_mode=_parse_bool(os.getenv("MCP_DEMO_MODE"), default=False),
            anonymize_sensitive_data=_parse_bool(
                os.getenv("MCP_ANONYMIZE_SENSITIVE_DATA"), default=True
            ),
            host=os.getenv("MCP_HOST", "127.0.0.1"),
            port=port,
        )
