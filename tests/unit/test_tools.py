"""Unit tests for database tools, Kubernetes workload inspector, and sanitizer."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, text

from mcp_server.config import ServerSettings
from mcp_server.models import K8sWorkloadInput, ReadonlySqlInput, TableSchemaInput
from mcp_server.security.sanitizer import sanitize_payload, sanitize_text
from mcp_server.services.db import DatabaseService, TableNotFoundError
from mcp_server.services.health import build_health_summary
from mcp_server.services.k8s import KubernetesService


@pytest.fixture()
def sqlite_db_service(tmp_path: Path) -> DatabaseService:
    """Provide a DatabaseService backed by a seeded SQLite database."""
    db_path = tmp_path / "test.db"
    engine = create_engine(f"sqlite:///{db_path}", future=True)
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE users (
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL,
                    api_key TEXT NOT NULL,
                    email TEXT NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE orders (
                    id INTEGER PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    amount REAL NOT NULL,
                    notes TEXT
                )
                """
            )
        )
        conn.execute(text("CREATE INDEX idx_orders_user_id ON orders(user_id)"))
        conn.execute(
            text(
                "INSERT INTO users (id, username, api_key, email) VALUES "
                "(1, 'alice', 'sk-supersecretkey1234567890', 'alice@example.com')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO orders (id, user_id, amount, notes) VALUES "
                "(10, 1, 99.50, 'Bearer abcdef1234567890')"
            )
        )
    return DatabaseService(engine=engine, anonymize=True)


def test_sanitizer_redacts_secrets_and_tokens() -> None:
    """Sensitive keys and inline credential tokens must be redacted."""
    payload = [
        {
            "username": "alice",
            "password": "my-secret-password",
            "note": "Connect via postgresql://admin:hunter2@db.internal:5432/prod",
            "token_hint": "Bearer secretToken123",
            "aws": "AKIA1234567890ABCDEF",
        }
    ]
    cleaned = sanitize_payload(payload)
    assert cleaned[0]["username"] == "alice"
    assert cleaned[0]["password"] == "[REDACTED]"
    assert "hunter2" not in cleaned[0]["note"]
    assert "secretToken123" not in cleaned[0]["token_hint"]
    assert "[REDACTED_AWS_KEY]" in cleaned[0]["aws"]
    assert sanitize_text("SSN 123-45-6789") == "SSN [REDACTED_SSN]"


def test_db_execute_readonly_and_schema(sqlite_db_service: DatabaseService) -> None:
    """DatabaseService should return sanitized rows, structured schema, and Markdown DDL."""
    rows = sqlite_db_service.execute_readonly_sql(
        "SELECT id, username, api_key FROM users",
        max_rows=10,
    )
    assert len(rows) == 1
    assert rows[0]["username"] == "alice"
    assert rows[0]["api_key"] == "[REDACTED]"

    order_rows = sqlite_db_service.execute_readonly_sql(
        "SELECT id, amount, notes FROM orders",
        max_rows=10,
    )
    assert order_rows[0]["notes"] == "Bearer [REDACTED_TOKEN]"

    schema = sqlite_db_service.describe_table_schema("orders")
    assert schema["table_name"] == "orders"
    col_names = [c["name"] for c in schema["columns"]]
    assert col_names == ["id", "user_id", "amount", "notes"]
    assert schema["primary_key"]["constrained_columns"] == ["id"]
    assert schema["foreign_keys"][0]["referred_table"] == "users"
    assert schema["indexes"][0]["name"] == "idx_orders_user_id"

    ddl_md = sqlite_db_service.render_table_ddl_markdown("orders")
    assert "CREATE TABLE orders" in ddl_md
    assert "FOREIGN KEY (user_id) REFERENCES users (id)" in ddl_md

    with pytest.raises(TableNotFoundError):
        sqlite_db_service.describe_table_schema("nonexistent_table")


def test_k8s_inspector_with_mock_api() -> None:
    """KubernetesService should filter pods and extract restarts and warning events."""
    mock_pods = SimpleNamespace(
        items=[
            SimpleNamespace(
                metadata=SimpleNamespace(
                    name="payments-api-abc123",
                    namespace="prod",
                    labels={"app": "payments-api"},
                ),
                spec=SimpleNamespace(node_name="node-1"),
                status=SimpleNamespace(
                    phase="Running",
                    container_statuses=[
                        SimpleNamespace(
                            name="api",
                            ready=True,
                            restart_count=2,
                            state=SimpleNamespace(running=object(), waiting=None, terminated=None),
                        )
                    ],
                ),
            ),
            SimpleNamespace(
                metadata=SimpleNamespace(
                    name="billing-worker-xyz",
                    namespace="prod",
                    labels={"app": "billing-worker"},
                ),
                spec=SimpleNamespace(node_name="node-2"),
                status=SimpleNamespace(
                    phase="Pending",
                    container_statuses=[
                        SimpleNamespace(
                            name="worker",
                            ready=False,
                            restart_count=5,
                            state=SimpleNamespace(
                                running=None,
                                waiting=SimpleNamespace(reason="CrashLoopBackOff"),
                                terminated=None,
                            ),
                        )
                    ],
                ),
            ),
        ]
    )
    mock_events = SimpleNamespace(
        items=[
            SimpleNamespace(
                type="Warning",
                reason="BackOff",
                message="Back-off restarting failed container",
                involved_object=SimpleNamespace(kind="Pod", name="billing-worker-xyz"),
                count=5,
                last_timestamp=datetime(2026, 11, 28, 21, 0, tzinfo=UTC),
            ),
            SimpleNamespace(
                type="Normal",
                reason="Scheduled",
                message="Successfully assigned pod",
                involved_object=SimpleNamespace(kind="Pod", name="payments-api-abc123"),
                count=1,
                last_timestamp=None,
            ),
        ]
    )

    mock_api = SimpleNamespace(
        list_namespaced_pod=lambda namespace, limit=None: mock_pods,
        list_namespaced_event=lambda namespace: mock_events,
    )
    k8s = KubernetesService(client_factory=lambda: mock_api)

    all_workloads = k8s.inspect_workload(namespace="prod")
    assert all_workloads["pod_count"] == 2
    assert len(all_workloads["error_events"]) == 1
    assert all_workloads["error_events"][0]["reason"] == "BackOff"

    filtered = k8s.inspect_workload(namespace="prod", service_name="billing-worker")
    assert filtered["pod_count"] == 1
    assert filtered["pods"][0]["total_restarts"] == 5
    assert filtered["pods"][0]["containers"][0]["reason"] == "CrashLoopBackOff"

    health = build_health_summary(
        settings=ServerSettings(),
        db_service=DatabaseService(),
        k8s_service=k8s,
    )
    assert health["status"] == "ok"
    assert health["components"]["kubernetes"]["status"] == "healthy"


def test_pydantic_input_validation() -> None:
    """Pydantic input schemas should reject out-of-range limits and unsafe identifiers."""
    with pytest.raises(ValidationError):
        ReadonlySqlInput(query="SELECT 1", max_rows=0)
    with pytest.raises(ValidationError):
        ReadonlySqlInput(query="SELECT 1", max_rows=501)
    with pytest.raises(ValidationError):
        K8sWorkloadInput(namespace="INVALID_NS")
    with pytest.raises(ValidationError):
        TableSchemaInput(table_name="users; DROP TABLE logs")
