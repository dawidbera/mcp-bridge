"""Unit tests for SQL AST safety verification and pre-connection rejection."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from mcp_server.security.sql_validator import (
    SqlSafetyError,
    validate_and_enforce_readonly_sql,
)
from mcp_server.services.db import DatabaseService


@pytest.mark.parametrize(
    "malicious_sql",
    [
        "INSERT INTO users (name) VALUES ('mallory')",
        "UPDATE users SET role = 'admin' WHERE id = 1",
        "DELETE FROM users WHERE id = 1",
        "DROP TABLE logs",
        "ALTER TABLE users ADD COLUMN backdoor TEXT",
        "TRUNCATE TABLE audit_events",
        "CREATE TABLE evil (id INT)",
        "COMMIT",
        "ROLLBACK",
        "GRANT ALL PRIVILEGES ON users TO public",
        "REVOKE SELECT ON users FROM readonly_user",
        "PRAGMA table_info(users)",
        "SELECT * FROM users; DROP TABLE logs;",
        "SELECT * INTO archive_users FROM users",
        "SELECT * FROM users FOR UPDATE",
        "WITH deleted AS (DELETE FROM users RETURNING *) SELECT * FROM deleted",
        "",
        "   ",
        "SELECT FROM WHERE",
    ],
)
def test_rejects_unsafe_or_invalid_sql(malicious_sql: str) -> None:
    """All mutating, DDL, multi-statement, and invalid SQL inputs must raise SqlSafetyError."""
    with pytest.raises(SqlSafetyError):
        validate_and_enforce_readonly_sql(malicious_sql, max_rows=50)


def test_rejects_before_opening_db_connection() -> None:
    """Unsafe queries must fail AST validation before DatabaseService opens a DB connection."""
    spy_engine = MagicMock()
    spy_engine.dialect.name = "postgresql"
    spy_engine.connect.side_effect = AssertionError("DB connection must not be opened!")

    service = DatabaseService(engine=spy_engine)

    with pytest.raises(SqlSafetyError):
        service.execute_readonly_sql("SELECT * FROM users; DROP TABLE logs;", max_rows=25)

    spy_engine.connect.assert_not_called()


def test_enforces_limit_when_omitted() -> None:
    """Queries without LIMIT must automatically receive LIMIT <= max_rows."""
    normalized = validate_and_enforce_readonly_sql(
        "SELECT id, name FROM users WHERE active = true",
        max_rows=50,
    )
    assert "LIMIT 50" in normalized.upper()


def test_clamps_limit_exceeding_max_rows() -> None:
    """Queries requesting more than max_rows must be clamped to max_rows."""
    normalized = validate_and_enforce_readonly_sql(
        "SELECT id, name FROM users LIMIT 500",
        max_rows=20,
    )
    assert "LIMIT 20" in normalized.upper()
    assert "500" not in normalized


def test_preserves_smaller_limit() -> None:
    """Queries with a smaller valid LIMIT must keep their requested limit."""
    normalized = validate_and_enforce_readonly_sql(
        "SELECT id, name FROM users LIMIT 5",
        max_rows=50,
    )
    assert "LIMIT 5" in normalized.upper()


def test_allows_cte_and_union_select() -> None:
    """Pure read-only CTEs and UNION SELECT queries should be accepted."""
    sql = (
        "WITH active_users AS (SELECT id, name FROM users WHERE active = 1) "
        "SELECT id, name FROM active_users UNION SELECT id, name FROM archived_users"
    )
    normalized = validate_and_enforce_readonly_sql(sql, max_rows=30)
    assert "LIMIT 30" in normalized.upper()
