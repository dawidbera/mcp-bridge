"""AST-based SQL safety verifier ensuring strict read-only SELECT execution."""

from __future__ import annotations

from sqlglot import exp, parse
from sqlglot.errors import ParseError


class SqlSafetyError(ValueError):
    """Raised when a SQL query fails syntax parsing or read-only AST verification."""


_FORBIDDEN_EXPR_NAMES: tuple[str, ...] = (
    "Insert",
    "Update",
    "Delete",
    "Drop",
    "Alter",
    "Create",
    "TruncateTable",
    "Commit",
    "Rollback",
    "Transaction",
    "Into",
    "Merge",
    "Grant",
    "Revoke",
    "Command",
    "Copy",
    "LoadData",
    "Set",
    "Use",
    "Kill",
    "Lock",
    "Cache",
    "Refresh",
    "Attach",
    "Detach",
    "Pragma",
    "Analyze",
    "Call",
    "Execute",
)

FORBIDDEN_EXPRESSIONS: tuple[type[exp.Expression], ...] = tuple(
    expr_cls
    for name in _FORBIDDEN_EXPR_NAMES
    if (expr_cls := getattr(exp, name, None)) is not None
    and isinstance(expr_cls, type)
    and issubclass(expr_cls, exp.Expression)
)

ALLOWED_ROOT_EXPRESSIONS: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.Union,
    exp.Except,
    exp.Intersect,
    exp.Subquery,
)


def _apply_limit(ast: exp.Expression, max_rows: int) -> exp.Expression:
    """Apply LIMIT ``max_rows`` to a read-only AST root."""
    if isinstance(ast, (exp.Select, exp.Union, exp.Except, exp.Intersect)):
        return ast.limit(max_rows)
    return exp.select("*").from_(exp.subquery(ast, alias="_sub")).limit(max_rows)


def _enforce_limit(ast: exp.Expression, max_rows: int) -> exp.Expression:
    """Ensure the top-level query enforces a LIMIT <= ``max_rows``."""
    limit_expr = ast.args.get("limit")
    if limit_expr is None:
        return _apply_limit(ast, max_rows)

    limit_value_expr = limit_expr.args.get("expression")
    if isinstance(limit_value_expr, exp.Literal) and not limit_value_expr.is_string:
        try:
            requested = int(str(limit_value_expr.this))
        except ValueError:
            requested = max_rows + 1
        if 1 <= requested <= max_rows:
            return ast

    return _apply_limit(ast, max_rows)


def validate_and_enforce_readonly_sql(
    query: str,
    max_rows: int = 50,
    dialect: str | None = None,
) -> str:
    """Validate that ``query`` is a single pure SELECT statement and enforce LIMIT.

    Args:
        query: Raw SQL string supplied by the LLM or caller.
        max_rows: Maximum allowed row limit (1..500).
        dialect: Optional sqlglot dialect (e.g., ``postgres``, ``sqlite``).

    Returns:
        Normalized SQL string guaranteed to be read-only and bounded by ``max_rows``.

    Raises:
        SqlSafetyError: On empty input, syntax error, multi-statement input,
            or any mutating/DDL/transaction AST construct.
    """
    if not query or not query.strip():
        raise SqlSafetyError("SQL query must not be empty.")
    if not 1 <= max_rows <= 500:
        raise SqlSafetyError("max_rows must be between 1 and 500.")

    try:
        expressions = parse(query, read=dialect)
    except ParseError as exc:
        raise SqlSafetyError(f"SQL syntax error: {exc}") from exc

    non_empty = [expr for expr in expressions if expr is not None]
    if len(non_empty) == 0:
        raise SqlSafetyError("SQL query must contain a valid SELECT statement.")
    if len(non_empty) > 1:
        raise SqlSafetyError(
            "Multiple SQL statements are prohibited; only a single SELECT query is allowed."
        )

    root = non_empty[0]

    for node in root.walk():
        if isinstance(node, FORBIDDEN_EXPRESSIONS):
            raise SqlSafetyError(
                f"Prohibited SQL operation detected in AST: {type(node).__name__}."
            )
        if isinstance(node, exp.Select):
            if node.args.get("into") is not None:
                raise SqlSafetyError("SELECT ... INTO is prohibited in read-only mode.")
            if node.args.get("locks"):
                raise SqlSafetyError("Row locking clauses (FOR UPDATE/SHARE) are prohibited.")

    if not isinstance(root, ALLOWED_ROOT_EXPRESSIONS):
        raise SqlSafetyError(
            f"Only pure SELECT queries are permitted; got {type(root).__name__}."
        )

    bounded = _enforce_limit(root, max_rows=max_rows)
    return bounded.sql(dialect=dialect)
