"""SQLGlot AST security guardrail for QueryWeaver.

Enforces:
- Single-statement SELECT / UNION / CTE queries only (no DML, DDL, COPY, or sleep/admin functions)
- Blocked PII columns (customers.email, customers.phone_hash)
- Blocked internal metadata schema access (queryweaver_meta, pg_catalog mutations)
- Automatic LIMIT 500 injection on outer SELECT when no LIMIT or top-level aggregate is present
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

import sqlglot
from sqlglot import exp

BLOCKED_STATEMENT_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Alter,
    exp.Create,
    exp.Command,
    exp.Commit,
    exp.Rollback,
    exp.Transaction,
    exp.Grant,
    exp.Set,
    exp.Copy,
    exp.Merge,
)

BLOCKED_FUNCTIONS = {
    "pg_sleep",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "lo_import",
    "lo_export",
    "dblink",
    "dblink_exec",
    "copy_to",
}

SENSITIVE_COLUMNS: dict[str, set[str]] = {
    "customers": {"email", "phone_hash"},
}

SENSITIVE_COLUMN_NAMES = {"email", "phone_hash"}

ALLOWED_TABLES = {
    "customers",
    "products",
    "orders",
    "order_items",
    "support_tickets",
}

BLOCKED_SCHEMAS = {"queryweaver_meta", "pg_catalog", "information_schema"}


class ASTGuardrailError(ValueError):
    """Raised when a SQL query violates AST security or schema policies."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(message)


@dataclass
class GuardrailResult:
    safe_sql: str
    limit_injected: bool = False
    tables_referenced: list[str] = field(default_factory=list)
    columns_referenced: list[str] = field(default_factory=list)
    where_columns: list[str] = field(default_factory=list)
    join_columns: list[str] = field(default_factory=list)


def _has_top_level_aggregate(select_node: exp.Select) -> bool:
    """Return True if the outer SELECT projection consists solely of aggregate expressions (without GROUP BY)."""
    if select_node.args.get("group"):
        return False
    expressions = select_node.expressions or []
    if not expressions:
        return False
    return any(node.find(exp.AggFunc) is not None for node in expressions)


def _collect_cte_names(tree: exp.Expression) -> set[str]:
    cte_names: set[str] = set()
    with_clause = tree.args.get("with_") or tree.find(exp.With)
    if with_clause:
        for cte in with_clause.expressions:
            alias = cte.alias_or_name
            if alias:
                cte_names.add(alias.lower())
    return cte_names


def _build_alias_map(tree: exp.Expression, cte_names: set[str]) -> dict[str, str]:
    """Map table aliases (e.g., 'c') to canonical lowercase table names (e.g., 'customers')."""
    alias_map: dict[str, str] = {}
    for table in tree.find_all(exp.Table):
        t_name = (table.name or "").lower()
        if not t_name or t_name in cte_names:
            continue
        alias_map[t_name] = t_name
        alias = (table.alias or "").lower()
        if alias:
            alias_map[alias] = t_name
    return alias_map


def validate_and_rewrite_sql(
    sql: str,
    default_limit: int = 500,
    allowed_tables: Iterable[str] | None = None,
) -> GuardrailResult:
    """Parse, validate, and optionally rewrite a PostgreSQL SELECT query via SQLGlot AST."""
    cleaned = (sql or "").strip().rstrip(";").strip()
    if not cleaned:
        raise ASTGuardrailError("EMPTY_SQL", "Generated SQL is empty.")

    try:
        statements = sqlglot.parse(cleaned, read="postgres")
    except Exception as exc:
        raise ASTGuardrailError("PARSE_ERROR", f"SQLGlot failed to parse SQL: {exc}") from exc

    if len(statements) != 1 or statements[0] is None:
        raise ASTGuardrailError(
            "MULTIPLE_STATEMENTS",
            "Only a single read-only SELECT statement is allowed.",
        )

    tree = statements[0]

    # Reject any DML/DDL node anywhere in the AST (including inside CTEs or subqueries)
    for node in tree.walk():
        if isinstance(node, BLOCKED_STATEMENT_TYPES):
            raise ASTGuardrailError(
                "MUTATION_BLOCKED",
                f"Blocked forbidden SQL operation: {node.__class__.__name__.upper()}. Only read-only SELECT queries are permitted.",
            )
        if isinstance(node, exp.Anonymous):
            func_name = (node.name or "").lower()
            if func_name in BLOCKED_FUNCTIONS:
                raise ASTGuardrailError(
                    "FUNCTION_BLOCKED",
                    f"Blocked forbidden PostgreSQL function: {func_name}().",
                )
        if isinstance(node, exp.Func):
            func_name = node.sql_name().lower() if hasattr(node, "sql_name") else ""
            if func_name in BLOCKED_FUNCTIONS:
                raise ASTGuardrailError(
                    "FUNCTION_BLOCKED",
                    f"Blocked forbidden PostgreSQL function: {func_name}().",
                )

    if not isinstance(tree, (exp.Select, exp.Union, exp.Subquery)):
        raise ASTGuardrailError(
            "NON_SELECT_ROOT",
            f"Root statement must be SELECT or UNION, got {tree.__class__.__name__}.",
        )

    # Check raw SQL text for TRUNCATE (SQLGlot sometimes parses TRUNCATE as Command/Truncate)
    if tree.find(exp.Command):
        raise ASTGuardrailError(
            "MUTATION_BLOCKED",
            "Blocked command/DDL statement.",
        )

    cte_names = _collect_cte_names(tree)
    valid_tables = set(allowed_tables) if allowed_tables is not None else ALLOWED_TABLES
    alias_map = _build_alias_map(tree, cte_names)

    referenced_tables: list[str] = []
    for table in tree.find_all(exp.Table):
        schema_name = (table.db or "").lower()
        table_name = (table.name or "").lower()
        if schema_name in BLOCKED_SCHEMAS:
            raise ASTGuardrailError(
                "SCHEMA_BLOCKED",
                f"Access to restricted schema '{schema_name}' is prohibited.",
            )
        if schema_name and schema_name != "ecommerce":
            raise ASTGuardrailError(
                "SCHEMA_BLOCKED",
                f"Only the 'ecommerce' schema is accessible (got '{schema_name}').",
            )
        if table_name and table_name not in cte_names:
            if table_name not in valid_tables:
                raise ASTGuardrailError(
                    "TABLE_BLOCKED",
                    f"Table '{table_name}' is not in the authorized ecommerce allowlist.",
                )
            if table_name not in referenced_tables:
                referenced_tables.append(table_name)

    # Enforce sensitive column blocklist across every Column node (including SELECT *, qualified & unqualified)
    referenced_columns: list[str] = []
    for col in tree.find_all(exp.Column):
        col_name = (col.name or "").lower()
        qualifier = (col.table or "").lower()
        resolved_table = alias_map.get(qualifier, qualifier)

        if col_name == "*":
            # Block SELECT * on customers if customers is in the query to prevent leaking PII
            if resolved_table == "customers" or (not resolved_table and "customers" in referenced_tables):
                raise ASTGuardrailError(
                    "PII_BLOCKED",
                    "Blocked wildcard SELECT * on 'customers' because it exposes restricted PII columns (email, phone_hash).",
                )
            continue

        if resolved_table in SENSITIVE_COLUMNS and col_name in SENSITIVE_COLUMNS[resolved_table]:
            raise ASTGuardrailError(
                "PII_BLOCKED",
                f"Access to restricted PII column '{resolved_table}.{col_name}' is blocked by security policy.",
            )

        if col_name in SENSITIVE_COLUMN_NAMES:
            raise ASTGuardrailError(
                "PII_BLOCKED",
                f"Access to restricted PII column '{col_name}' is blocked by security policy.",
            )

        full_col = f"{resolved_table}.{col_name}" if resolved_table else col_name
        if full_col not in referenced_columns:
            referenced_columns.append(full_col)

    # Also catch SELECT * without exp.Column wrapper (exp.Star)
    if "customers" in referenced_tables:
        for star in tree.find_all(exp.Star):
            parent = star.parent
            if isinstance(parent, exp.Select):
                # Check if SELECT * belongs to a query referencing customers directly
                from_clause = parent.args.get("from_")
                joins = parent.args.get("joins") or []
                local_tables = []
                if from_clause and isinstance(from_clause.this, exp.Table):
                    local_tables.append((from_clause.this.name or "").lower())
                for j in joins:
                    if isinstance(j.this, exp.Table):
                        local_tables.append((j.this.name or "").lower())
                if "customers" in local_tables:
                    raise ASTGuardrailError(
                        "PII_BLOCKED",
                        "Blocked wildcard SELECT * on 'customers' because it exposes restricted PII columns (email, phone_hash).",
                    )

    # Extract WHERE and JOIN predicate columns for Index Advisor telemetry
    where_columns = _extract_where_columns(tree, alias_map)
    join_columns = _extract_join_columns(tree, alias_map)

    # Inject LIMIT 500 if absent on outer query and not a pure ungrouped aggregate
    limit_injected = False
    if isinstance(tree, exp.Select):
        if tree.args.get("limit") is None and not _has_top_level_aggregate(tree):
            tree.set("limit", exp.Limit(expression=exp.Literal.number(default_limit)))
            limit_injected = True
    elif isinstance(tree, exp.Union):
        if tree.args.get("limit") is None:
            tree.set("limit", exp.Limit(expression=exp.Literal.number(default_limit)))
            limit_injected = True

    safe_sql = tree.sql(dialect="postgres")
    return GuardrailResult(
        safe_sql=safe_sql,
        limit_injected=limit_injected,
        tables_referenced=referenced_tables,
        columns_referenced=referenced_columns,
        where_columns=where_columns,
        join_columns=join_columns,
    )


def _resolve_col(col: exp.Column, alias_map: dict[str, str]) -> str | None:
    col_name = (col.name or "").lower()
    if not col_name or col_name == "*":
        return None
    qualifier = (col.table or "").lower()
    table = alias_map.get(qualifier, qualifier)
    if table and table in ALLOWED_TABLES:
        return f"{table}.{col_name}"
    return col_name


def _extract_where_columns(tree: exp.Expression, alias_map: dict[str, str]) -> list[str]:
    cols: list[str] = []
    for where in tree.find_all(exp.Where):
        for col in where.find_all(exp.Column):
            resolved = _resolve_col(col, alias_map)
            if resolved and resolved not in cols:
                cols.append(resolved)
    return cols


def _extract_join_columns(tree: exp.Expression, alias_map: dict[str, str]) -> list[str]:
    cols: list[str] = []
    for join in tree.find_all(exp.Join):
        on_expr = join.args.get("on")
        if not on_expr:
            continue
        for col in on_expr.find_all(exp.Column):
            resolved = _resolve_col(col, alias_map)
            if resolved and resolved not in cols:
                cols.append(resolved)
    return cols
