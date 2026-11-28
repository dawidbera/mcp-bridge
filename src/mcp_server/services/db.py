"""Read-only database execution and schema introspection service."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine

from mcp_server.models import ReadonlySqlInput, TableSchemaInput
from mcp_server.security.sanitizer import sanitize_payload, sanitize_text
from mcp_server.security.sql_validator import validate_and_enforce_readonly_sql


class TableNotFoundError(LookupError):
    """Raised when a requested database table does not exist."""


def _serialize_value(value: Any) -> Any:
    """Convert database driver values into JSON-safe primitives."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


def _split_table_name(table_name: str) -> tuple[str | None, str]:
    """Split optional ``schema.table`` identifier into ``(schema, table)``."""
    if "." in table_name:
        schema, table = table_name.split(".", 1)
        return schema, table
    return None, table_name


class DatabaseService:
    """Encapsulates read-only SQL execution and schema inspection via SQLAlchemy."""

    def __init__(
        self,
        database_url: str | None = None,
        sql_dialect: str | None = None,
        anonymize: bool = True,
        engine: Engine | None = None,
    ) -> None:
        self._database_url = database_url
        self._sql_dialect = sql_dialect
        self._anonymize = anonymize
        self._engine = engine

    def _get_engine(self) -> Engine:
        """Lazily construct and return the SQLAlchemy Engine."""
        if self._engine is not None:
            return self._engine
        if not self._database_url:
            raise RuntimeError(
                "DATABASE_URL is not configured. Set DATABASE_URL to execute SQL queries."
            )
        self._engine = create_engine(self._database_url, pool_pre_ping=True, future=True)
        return self._engine

    def _effective_dialect(self) -> str | None:
        """Infer sqlglot dialect from explicit config, engine, or URL."""
        if self._sql_dialect:
            return self._sql_dialect
        if self._engine is not None:
            name = self._engine.dialect.name
            return "postgres" if name.startswith("postgresql") else name
        if self._database_url:
            if self._database_url.startswith("postgresql"):
                return "postgres"
            if self._database_url.startswith("sqlite"):
                return "sqlite"
        return None

    def execute_readonly_sql(self, query: str, max_rows: int = 50) -> list[dict[str, Any]]:
        """Validate SQL AST first, then execute read-only query and return rows."""
        validated_input = ReadonlySqlInput(query=query, max_rows=max_rows)
        dialect = self._effective_dialect()
        safe_sql = validate_and_enforce_readonly_sql(
            validated_input.query,
            max_rows=validated_input.max_rows,
            dialect=dialect,
        )

        # Connection is only opened after AST validation passes.
        engine = self._get_engine()
        with engine.connect() as conn:
            dialect_name = engine.dialect.name
            if dialect_name == "sqlite":
                conn.execute(text("PRAGMA query_only = ON"))
            elif dialect_name.startswith("postgresql"):
                conn.execute(text("SET TRANSACTION READ ONLY"))

            result = conn.execute(text(safe_sql))
            rows = [
                {str(k): _serialize_value(v) for k, v in dict(row).items()}
                for row in result.mappings().all()
            ]
            conn.rollback()

        if self._anonymize:
            sanitized = sanitize_payload(rows)
            return list(sanitized)
        return rows

    def describe_table_schema(self, table_name: str) -> dict[str, Any]:
        """Inspect columns, primary keys, foreign keys, and indexes for a table."""
        validated = TableSchemaInput(table_name=table_name)
        schema_name, raw_table = _split_table_name(validated.table_name)

        engine = self._get_engine()
        inspector = inspect(engine)
        if not inspector.has_table(raw_table, schema=schema_name):
            raise TableNotFoundError(f"Table '{validated.table_name}' does not exist.")

        columns = [
            {
                "name": str(col["name"]),
                "type": str(col["type"]),
                "nullable": bool(col.get("nullable", True)),
                "default": str(col["default"]) if col.get("default") is not None else None,
                "autoincrement": bool(col.get("autoincrement", False)),
            }
            for col in inspector.get_columns(raw_table, schema=schema_name)
        ]

        pk = inspector.get_pk_constraint(raw_table, schema=schema_name) or {}
        foreign_keys = [
            {
                "name": fk.get("name"),
                "constrained_columns": list(fk.get("constrained_columns") or []),
                "referred_schema": fk.get("referred_schema"),
                "referred_table": fk.get("referred_table"),
                "referred_columns": list(fk.get("referred_columns") or []),
            }
            for fk in inspector.get_foreign_keys(raw_table, schema=schema_name)
        ]
        indexes = [
            {
                "name": idx.get("name"),
                "column_names": list(idx.get("column_names") or []),
                "unique": bool(idx.get("unique", False)),
            }
            for idx in inspector.get_indexes(raw_table, schema=schema_name)
        ]

        return {
            "table_name": validated.table_name,
            "schema": schema_name,
            "columns": columns,
            "primary_key": {
                "name": pk.get("name"),
                "constrained_columns": list(pk.get("constrained_columns") or []),
            },
            "foreign_keys": foreign_keys,
            "indexes": indexes,
        }

    def render_table_ddl_markdown(self, table_name: str) -> str:
        """Render table DDL and metadata as Markdown for ``db://schema/{table_name}``."""
        details = self.describe_table_schema(table_name)
        pk_cols = set(details["primary_key"]["constrained_columns"])
        ddl_lines: list[str] = []

        for col in details["columns"]:
            parts = [f"  {col['name']} {col['type']}"]
            if not col["nullable"]:
                parts.append("NOT NULL")
            if col["default"] is not None:
                parts.append(f"DEFAULT {col['default']}")
            ddl_lines.append(" ".join(parts))

        if pk_cols:
            ordered_pk = ", ".join(details["primary_key"]["constrained_columns"])
            ddl_lines.append(f"  PRIMARY KEY ({ordered_pk})")

        for fk in details["foreign_keys"]:
            src = ", ".join(fk["constrained_columns"])
            ref_table = (
                f"{fk['referred_schema']}.{fk['referred_table']}"
                if fk["referred_schema"]
                else str(fk["referred_table"])
            )
            dst = ", ".join(fk["referred_columns"])
            ddl_lines.append(f"  FOREIGN KEY ({src}) REFERENCES {ref_table} ({dst})")

        ddl = f"CREATE TABLE {details['table_name']} (\n" + ",\n".join(ddl_lines) + "\n);"

        md_lines = [
            f"# Schema: `{details['table_name']}`",
            "",
            "## DDL",
            "```sql",
            ddl,
            "```",
            "",
            "## Columns",
            "| Column | Type | Nullable | Primary Key | Default |",
            "| --- | --- | --- | --- | --- |",
        ]
        for col in details["columns"]:
            is_pk = "yes" if col["name"] in pk_cols else "no"
            nullable = "yes" if col["nullable"] else "no"
            default = col["default"] or "-"
            md_lines.append(
                f"| `{col['name']}` | `{col['type']}` | {nullable} | {is_pk} | {default} |"
            )

        if details["indexes"]:
            md_lines.extend(["", "## Indexes"])
            for idx in details["indexes"]:
                cols = ", ".join(idx["column_names"])
                unique_label = "UNIQUE " if idx["unique"] else ""
                md_lines.append(f"- `{idx['name']}` ({unique_label}`{cols}`)")

        return "\n".join(md_lines)

    def check_health(self) -> dict[str, Any]:
        """Check database connectivity without raising exceptions."""
        if self._engine is None and not self._database_url:
            return {"status": "not_configured", "configured": False}
        try:
            engine = self._get_engine()
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            return {
                "status": "healthy",
                "configured": True,
                "dialect": engine.dialect.name,
            }
        except Exception as exc:
            return {
                "status": "unhealthy",
                "configured": True,
                "error": sanitize_text(str(exc)),
            }
