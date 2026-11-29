"""Health summary aggregation across database, Kubernetes, and cloud clients."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from mcp_server.config import ServerSettings
from mcp_server.security.sanitizer import sanitize_text
from mcp_server.services.db import DatabaseService
from mcp_server.services.k8s import KubernetesService


def check_aws_health(aws_region: str | None) -> dict[str, Any]:
    """Report optional AWS CloudWatch client availability without failing if unconfigured."""
    if not aws_region:
        return {"status": "not_configured", "configured": False}
    try:
        import boto3

        client = boto3.client("cloudwatch", region_name=aws_region)
        return {
            "status": "configured",
            "configured": True,
            "region": aws_region,
            "service": getattr(client.meta.service_model, "service_name", "cloudwatch"),
        }
    except Exception as exc:
        return {
            "status": "unavailable",
            "configured": True,
            "region": aws_region,
            "error": sanitize_text(str(exc)),
        }


def build_health_summary(
    settings: ServerSettings,
    db_service: DatabaseService,
    k8s_service: KubernetesService,
) -> dict[str, Any]:
    """Assemble the JSON payload returned by the ``sys://health`` MCP resource."""
    db_health = db_service.check_health()
    k8s_health = k8s_service.check_health()
    aws_health = check_aws_health(settings.aws_region)

    component_statuses = [
        db_health.get("status"),
        k8s_health.get("status"),
    ]
    overall = "degraded" if "unhealthy" in component_statuses else "ok"

    return {
        "server": settings.server_name,
        "status": overall,
        "timestamp_utc": datetime.now(UTC).isoformat(),
        "components": {
            "database": db_health,
            "kubernetes": k8s_health,
            "aws_cloudwatch": aws_health,
        },
    }
