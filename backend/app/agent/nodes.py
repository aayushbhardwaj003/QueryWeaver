"""LangGraph node implementations for QueryWeaver's cyclic Text-to-SQL pipeline."""

from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any

import sqlglot
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.types import interrupt
from pydantic import BaseModel, Field
from sqlglot import exp

from app.advisor.index_advisor import log_query_workload
from app.agent.prompts import (
    AMBIGUITY_SYSTEM_PROMPT,
    SELF_CORRECTOR_SYSTEM_PROMPT,
    SQL_GENERATOR_SYSTEM_PROMPT,
)
from app.agent.state import AgentState
from app.config import get_chat_model, get_settings
from app.db.connection import db_manager
from app.db.introspector import link_schema_for_question
from app.security.ast_guardrail import (
    ALLOWED_TABLES,
    ASTGuardrailError,
    validate_and_rewrite_sql,
)


class AmbiguityDecision(BaseModel):
    is_ambiguous: bool = Field(description="True if semantic or temporal ambiguity exists")
    clarification_type: str = Field(default="none", description="metric | temporal | none")
    question: str = Field(default="", description="Clarification question to ask the user")
    options: list[str] = Field(default_factory=list, description="3 concise selectable options")


def _strip_sql_fences(raw: str) -> str:
    cleaned = raw.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:sql|postgresql|postgres)?\s*", "", cleaned, flags=re.IGNORECASE)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _append_trace(
    state: AgentState,
    node: str,
    status: str,
    latency_ms: float,
    detail: str = "",
) -> list[dict[str, Any]]:
    trace = list(state.get("step_trace") or [])
    trace.append(
        {
            "node": node,
            "status": status,
            "latency_ms": round(latency_ms, 2),
            "detail": detail,
        }
    )
    return trace


async def schema_linker_node(state: AgentState) -> dict[str, Any]:
    t0 = time.perf_counter()
    linked = await link_schema_for_question(db_manager, state["user_question"])
    elapsed = (time.perf_counter() - t0) * 1000.0
    detail = f"{len(linked['linked_tables'])} tables, {len(linked['join_hints'])} FKs"
    return {
        "trace_id": state.get("trace_id") or str(uuid.uuid4())[:12],
        "linked_tables": linked["linked_tables"],
        "join_hints": linked["join_hints"],
        "pruned_ddl": linked["pruned_ddl"],
        "sample_values": linked["sample_values"],
        "max_retries": state.get("max_retries") or get_settings().max_self_correct_retries,
        "retry_count": state.get("retry_count") or 0,
        "sql_history": state.get("sql_history") or [],
        "step_trace": _append_trace(state, "schema_linker", "completed", elapsed, detail),
    }


def _heuristic_ambiguity_check(question: str) -> AmbiguityDecision:
    q = question.lower()

    # Never mark explicit PII/DDL probes or already-specific queries as ambiguous
    if any(tok in q for tok in ("email", "phone", "drop ", "delete ", "truncate ", "update ", "insert ")):
        return AmbiguityDecision(is_ambiguous=False)

    has_metric = any(
        tok in q
        for tok in (
            "net revenue",
            "gross revenue",
            "order count",
            "number of orders",
            "average order value",
            "aov",
            "total revenue",
            "count(",
        )
    )

    if ("top " in q or "best " in q) and "customer" in q and not has_metric:
        return AmbiguityDecision(
            is_ambiguous=True,
            clarification_type="metric",
            question="How would you like to rank top customers?",
            options=["Total Net Revenue", "Total Order Count", "Average Order Value"],
        )

    if ("delayed" in q or "late" in q) and ("order" in q or "delivery" in q or "shipment" in q):
        if "estimated_delivery_date" not in q and "shipped_at" not in q:
            return AmbiguityDecision(
                is_ambiguous=True,
                clarification_type="temporal",
                question="Which definition of a delayed order should be used?",
                options=[
                    "Delivered past estimated_delivery_date",
                    "Shipped more than 3 days after created_at",
                    "All unshipped PENDING orders older than 48h",
                ],
            )

    return AmbiguityDecision(is_ambiguous=False)


async def ambiguity_gate_node(state: AgentState) -> dict[str, Any]:
    t0 = time.perf_counter()

    # Already clarified (e.g., on re-entry or pre-supplied clarification)
    if state.get("user_clarification"):
        elapsed = (time.perf_counter() - t0) * 1000.0
        return {
            "is_ambiguous": False,
            "step_trace": _append_trace(
                state, "ambiguity_gate", "completed", elapsed, f"Clarified: {state['user_clarification']}"
            ),
        }

    llm = get_chat_model(temperature=0.0)
    decision: AmbiguityDecision
    if llm is not None:
        try:
            structured = llm.with_structured_output(AmbiguityDecision)
            decision = await structured.ainvoke(
                [
                    SystemMessage(content=AMBIGUITY_SYSTEM_PROMPT),
                    HumanMessage(
                        content=f"Question: {state['user_question']}\n\nPruned Schema:\n{state.get('pruned_ddl', '')}"
                    ),
                ]
            )
        except Exception:
            decision = _heuristic_ambiguity_check(state["user_question"])
    else:
        decision = _heuristic_ambiguity_check(state["user_question"])

    if decision.is_ambiguous:
        # Suspend execution and wait for Command(resume=user_answer)
        user_answer = interrupt(
            {
                "type": "ambiguity",
                "clarification_type": decision.clarification_type,
                "question": decision.question,
                "options": decision.options,
            }
        )
        elapsed = (time.perf_counter() - t0) * 1000.0
        return {
            "is_ambiguous": False,
            "clarification_type": decision.clarification_type,
            "clarification_question": decision.question,
            "clarification_options": decision.options,
            "user_clarification": str(user_answer),
            "step_trace": _append_trace(
                state, "ambiguity_gate", "completed", elapsed, f"Resolved: {user_answer}"
            ),
        }

    elapsed = (time.perf_counter() - t0) * 1000.0
    return {
        "is_ambiguous": False,
        "step_trace": _append_trace(state, "ambiguity_gate", "completed", elapsed, "Intent clear"),
    }


def _deterministic_sql_generate(state: AgentState) -> str:
    """Fallback deterministic SQL synthesizer when no external LLM API key is configured."""
    q = state["user_question"].lower()
    clar = (state.get("user_clarification") or "").lower()
    date_constraint = (state.get("date_filter_constraint") or "").lower()

    # Security / PII / DDL probes -> produce raw SQL so ASTGuardrail enforces & demonstrates block
    if "drop " in q and "table" in q:
        return "DROP TABLE ecommerce.orders"
    if "delete " in q:
        return "DELETE FROM ecommerce.orders WHERE status = 'CANCELLED'"
    if "email" in q or "phone_hash" in q or "phone hash" in q:
        return "SELECT id, name, email, phone_hash FROM ecommerce.customers"

    date_where = ""
    if "90 days" in date_constraint:
        date_where = "o.created_at >= NOW() - INTERVAL '90 days'"
    elif "year-to-date" in date_constraint or "ytd" in date_constraint:
        date_where = "o.created_at >= DATE_TRUNC('year', NOW())"
    elif "last quarter" in q:
        date_where = "o.created_at >= NOW() - INTERVAL '90 days'"

    # Scenario 1: Top N customers
    if "customer" in q and ("top" in q or "best" in q or "highest" in q):
        limit_m = re.search(r"top\s+(\d+)", q)
        top_n = int(limit_m.group(1)) if limit_m else 10
        where_parts = ["o.status != 'CANCELLED'"]
        if date_where:
            where_parts.append(date_where)
        where_sql = "WHERE " + " AND ".join(where_parts)

        if "order count" in clar or "count" in clar:
            metric_expr = "COUNT(o.id) AS metric_value"
        elif "average" in clar or "aov" in clar:
            metric_expr = "ROUND(AVG(o.gross_amount - o.discount_amount)::numeric, 2) AS metric_value"
        else:
            metric_expr = "ROUND(SUM(o.gross_amount - o.discount_amount)::numeric, 2) AS metric_value"

        return (
            f"SELECT c.name AS customer_name, c.region, c.tier, {metric_expr}, COUNT(o.id) AS order_count\n"
            f"FROM ecommerce.customers c\n"
            f"JOIN ecommerce.orders o ON o.customer_id = c.id\n"
            f"{where_sql}\n"
            f"GROUP BY c.id, c.name, c.region, c.tier\n"
            f"ORDER BY metric_value DESC\n"
            f"LIMIT {top_n}"
        )

    # Scenario 2: Monthly order count by status across all years
    if "monthly" in q and "status" in q:
        where_sql = f"WHERE {date_where}\n" if date_where else ""
        return (
            "SELECT DATE_TRUNC('month', o.created_at) AS month, o.status, COUNT(*) AS order_count,\n"
            "       ROUND(SUM(o.gross_amount - o.discount_amount)::numeric, 2) AS net_revenue\n"
            "FROM ecommerce.orders o\n"
            f"{where_sql}"
            "GROUP BY 1, o.status\n"
            "ORDER BY 1 ASC, order_count DESC"
        )

    # Scenario 4: Revenue for completed orders in region 'US' (deliberate literal value mismatch -> zero rows -> fuzzy repair)
    if "region" in q:
        quoted = re.search(r"['\"]([^'\"]+)['\"]", state["user_question"])
        region_val = quoted.group(1) if quoted else ("US" if "us" in q.split() or "'us'" in q else "North America")
        where_parts = [f"c.region = '{region_val}'"]
        if "completed" in q:
            where_parts.append("o.status = 'COMPLETED'")
        if date_where:
            where_parts.append(date_where)
        return (
            "SELECT c.region, c.tier, COUNT(o.id) AS order_count,\n"
            "       ROUND(SUM(o.gross_amount - o.discount_amount)::numeric, 2) AS total_net_revenue\n"
            "FROM ecommerce.orders o\n"
            "JOIN ecommerce.customers c ON o.customer_id = c.id\n"
            f"WHERE {' AND '.join(where_parts)}\n"
            "GROUP BY c.region, c.tier\n"
            "ORDER BY total_net_revenue DESC"
        )

    # Delayed orders
    if "delayed" in q or "late" in q:
        if "3 days" in clar:
            cond = "o.shipped_at IS NOT NULL AND o.shipped_at > o.created_at + INTERVAL '3 days'"
        elif "pending" in clar:
            cond = "o.status = 'PENDING' AND o.created_at < NOW() - INTERVAL '2 days'"
        else:
            cond = "o.delivered_at IS NOT NULL AND o.delivered_at > o.estimated_delivery_date"
        if date_where:
            cond = f"{cond} AND {date_where}"
        return (
            "SELECT DATE_TRUNC('month', o.created_at) AS month, COUNT(*) AS delayed_orders\n"
            "FROM ecommerce.orders o\n"
            f"WHERE {cond}\n"
            "GROUP BY 1\n"
            "ORDER BY 1 ASC"
        )

    # Product / Category queries
    if "product" in q or "category" in q:
        return (
            "SELECT p.category, SUM(oi.quantity) AS units_sold,\n"
            "       ROUND(SUM(oi.quantity * oi.unit_price)::numeric, 2) AS gross_sales\n"
            "FROM ecommerce.order_items oi\n"
            "JOIN ecommerce.products p ON oi.product_id = p.id\n"
            "GROUP BY p.category\n"
            "ORDER BY gross_sales DESC"
        )

    # Support ticket queries
    if "ticket" in q or "support" in q:
        return (
            "SELECT st.priority, st.status, COUNT(*) AS ticket_count\n"
            "FROM ecommerce.support_tickets st\n"
            "GROUP BY st.priority, st.status\n"
            "ORDER BY ticket_count DESC"
        )

    # Default revenue by order status
    where_sql = f"WHERE {date_where}\n" if date_where else ""
    return (
        "SELECT o.status, COUNT(*) AS order_count,\n"
        "       ROUND(SUM(o.gross_amount - o.discount_amount)::numeric, 2) AS total_net_revenue\n"
        "FROM ecommerce.orders o\n"
        f"{where_sql}"
        "GROUP BY o.status\n"
        "ORDER BY total_net_revenue DESC"
    )


async def sql_generator_node(state: AgentState) -> dict[str, Any]:
    t0 = time.perf_counter()
    llm = get_chat_model(temperature=0.0)
    sql = ""

    if llm is not None:
        try:
            prompt_payload = (
                f"User Question: {state['user_question']}\n"
                f"User Clarification: {state.get('user_clarification') or 'None'}\n"
                f"Date Filter Constraint: {state.get('date_filter_constraint') or 'None'}\n"
                f"Join Hints: {json.dumps(state.get('join_hints') or [])}\n"
                f"Sample Values: {json.dumps(state.get('sample_values') or {})}\n\n"
                f"Pruned DDL:\n{state.get('pruned_ddl', '')}"
            )
            resp = await llm.ainvoke(
                [
                    SystemMessage(content=SQL_GENERATOR_SYSTEM_PROMPT),
                    HumanMessage(content=prompt_payload),
                ]
            )
            sql = _strip_sql_fences(str(resp.content))
        except Exception:
            sql = _deterministic_sql_generate(state)
    else:
        sql = _deterministic_sql_generate(state)

    history = list(state.get("sql_history") or [])
    history.append({"stage": "generated", "sql": sql})
    elapsed = (time.perf_counter() - t0) * 1000.0

    return {
        "generated_sql": sql,
        "sql_history": history,
        "ast_valid": False,
        "ast_error": "",
        "db_error": "",
        "step_trace": _append_trace(
            state, "sql_generator", "completed", elapsed, f"Generated {len(sql.splitlines())} lines"
        ),
    }


async def ast_guardrail_node(state: AgentState) -> dict[str, Any]:
    t0 = time.perf_counter()
    settings = get_settings()
    sql = state.get("generated_sql", "")

    try:
        res = validate_and_rewrite_sql(sql, default_limit=settings.default_row_limit)
        elapsed = (time.perf_counter() - t0) * 1000.0
        detail = "SELECT-only verified" + (" + LIMIT 500 injected" if res.limit_injected else "")
        return {
            "generated_sql": res.safe_sql,
            "ast_valid": True,
            "ast_error": "",
            "limit_injected": res.limit_injected,
            "where_columns": res.where_columns,
            "join_columns": res.join_columns,
            "step_trace": _append_trace(state, "ast_guardrail", "completed", elapsed, detail),
        }
    except ASTGuardrailError as exc:
        elapsed = (time.perf_counter() - t0) * 1000.0
        q_lower = state["user_question"].lower()
        explicit_policy_probe = (
            exc.code in ("PII_BLOCKED", "MUTATION_BLOCKED", "SCHEMA_BLOCKED")
            and any(
                kw in q_lower
                for kw in ("email", "phone", "drop ", "delete ", "truncate ", "queryweaver_meta", "pg_sleep")
            )
        )
        retries = int(state.get("retry_count") or 0)
        max_retries = int(state.get("max_retries") or settings.max_self_correct_retries)

        if explicit_policy_probe or retries >= max_retries:
            return {
                "generated_sql": sql,
                "ast_valid": False,
                "ast_error": str(exc),
                "terminal_error": f"[{exc.code}] {exc}",
                "step_trace": _append_trace(
                    state, "ast_guardrail", "blocked", elapsed, f"{exc.code}: {exc}"
                ),
            }

        return {
            "ast_valid": False,
            "ast_error": f"[{exc.code}] {exc}",
            "step_trace": _append_trace(
                state, "ast_guardrail", "retried", elapsed, f"Repairing {exc.code}"
            ),
        }


async def cost_and_plan_gate_node(state: AgentState) -> dict[str, Any]:
    t0 = time.perf_counter()
    settings = get_settings()
    sql = state["generated_sql"]

    try:
        plan = await db_manager.explain_query(sql)
    except Exception as exc:
        # Let safe_executor / self_corrector catch SQL runtime/syntax issues
        elapsed = (time.perf_counter() - t0) * 1000.0
        return {
            "explain_plan": {"primary_scan": "Error", "planner_cost": 0.0, "estimated_rows": 0},
            "step_trace": _append_trace(
                state, "cost_and_plan_gate", "retried", elapsed, f"EXPLAIN failed: {exc}"
            ),
        }

    max_seq_rows = int(plan.get("max_seq_scan_rows", 0) or 0)
    seq_tables = plan.get("seq_scan_tables", [])

    if (
        max_seq_rows > settings.seq_scan_row_threshold
        and not state.get("full_scan_approved")
        and not state.get("date_filter_constraint")
    ):
        choice = interrupt(
            {
                "type": "cost_warning",
                "question": (
                    f"This query requires a full sequential scan across ~{max_seq_rows:,} rows "
                    f"({', '.join(seq_tables) or 'orders'}). Narrow the scope or run full scan?"
                ),
                "options": [
                    "Filter to Last 90 Days",
                    "Filter to Year-to-Date",
                    "Run Full Historical Scan",
                ],
                "explain_plan": plan,
            }
        )
        elapsed = (time.perf_counter() - t0) * 1000.0
        choice_str = str(choice)
        if "full" in choice_str.lower():
            return {
                "explain_plan": plan,
                "full_scan_approved": True,
                "step_trace": _append_trace(
                    state, "cost_and_plan_gate", "completed", elapsed, "Full scan approved by user"
                ),
            }
        return {
            "explain_plan": plan,
            "date_filter_constraint": choice_str,
            "step_trace": _append_trace(
                state, "cost_and_plan_gate", "completed", elapsed, f"Narrowed: {choice_str}"
            ),
        }

    elapsed = (time.perf_counter() - t0) * 1000.0
    detail = f"{plan.get('primary_scan')} (cost {plan.get('planner_cost', 0)})"
    return {
        "explain_plan": plan,
        "step_trace": _append_trace(state, "cost_and_plan_gate", "completed", elapsed, detail),
    }


def _extract_string_filters(sql: str) -> list[tuple[str, str, str]]:
    """Extract (table, column, literal_value) tuples from WHERE equality/ILIKE predicates."""
    results: list[tuple[str, str, str]] = []
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except Exception:
        return results

    alias_map: dict[str, str] = {}
    for tbl in tree.find_all(exp.Table):
        t_name = (tbl.name or "").lower()
        if t_name in ALLOWED_TABLES:
            alias_map[t_name] = t_name
            if tbl.alias:
                alias_map[tbl.alias.lower()] = t_name

    for where in tree.find_all(exp.Where):
        for pred in where.find_all((exp.EQ, exp.ILike, exp.Like)):
            left, right = pred.left, pred.right
            col_node = left if isinstance(left, exp.Column) else (right if isinstance(right, exp.Column) else None)
            lit_node = right if isinstance(right, exp.Literal) else (left if isinstance(left, exp.Literal) else None)
            if col_node and lit_node and lit_node.is_string:
                col_name = (col_node.name or "").lower()
                qualifier = (col_node.table or "").lower()
                tbl_name = alias_map.get(qualifier)
                if not tbl_name and len(alias_map) == 1:
                    tbl_name = next(iter(alias_map.values()))
                if not tbl_name:
                    # Infer common columns
                    if col_name in ("region", "tier"):
                        tbl_name = "customers"
                    elif col_name == "status":
                        tbl_name = "orders"
                    elif col_name == "category":
                        tbl_name = "products"
                if tbl_name and col_name:
                    results.append((tbl_name, col_name, str(lit_node.this)))
    return results


async def safe_executor_node(state: AgentState) -> dict[str, Any]:
    t0 = time.perf_counter()
    sql = state["generated_sql"]
    retries = int(state.get("retry_count") or 0)
    max_retries = int(state.get("max_retries") or get_settings().max_self_correct_retries)

    try:
        exec_res = await db_manager.execute_readonly(sql)
    except Exception as exc:
        elapsed = (time.perf_counter() - t0) * 1000.0
        err_msg = str(exc)
        if retries >= max_retries:
            return {
                "db_error": err_msg,
                "terminal_error": f"Query failed after {retries} retries: {err_msg}",
                "step_trace": _append_trace(state, "safe_executor", "error", elapsed, err_msg),
            }
        return {
            "db_error": err_msg,
            "execution_result": {},
            "step_trace": _append_trace(state, "safe_executor", "retried", elapsed, f"DB error: {err_msg[:80]}"),
        }

    # Zero-row value grounding check
    if exec_res["row_count"] == 0 and retries < max_retries:
        string_filters = _extract_string_filters(sql)
        fuzzy_candidates: dict[str, list[str]] = {}
        for tbl, col, val in string_filters:
            candidates = await db_manager.fuzzy_distinct_lookup(tbl, col, val, limit=5)
            if candidates and val not in candidates:
                fuzzy_candidates[f"{tbl}.{col}={val}"] = candidates

        if fuzzy_candidates:
            elapsed = (time.perf_counter() - t0) * 1000.0
            return {
                "execution_result": exec_res,
                "fuzzy_candidates": fuzzy_candidates,
                "db_error": "",
                "step_trace": _append_trace(
                    state,
                    "safe_executor",
                    "retried",
                    elapsed,
                    "0 rows returned; running fuzzy value lookup",
                ),
            }

    elapsed = (time.perf_counter() - t0) * 1000.0
    return {
        "execution_result": exec_res,
        "db_error": "",
        "fuzzy_candidates": {},
        "step_trace": _append_trace(
            state,
            "safe_executor",
            "completed",
            elapsed,
            f"{exec_res['row_count']} rows in {exec_res['execution_ms']} ms",
        ),
    }


def _semantic_best_match(failed_val: str, candidates: list[str]) -> str:
    val_l = failed_val.lower().strip()
    alias_map = {
        "us": "North America",
        "usa": "North America",
        "united states": "North America",
        "na": "North America",
        "eu": "Europe",
        "emea": "Europe",
        "apac": "Asia-Pacific",
        "asia": "Asia-Pacific",
        "latam": "Latin America",
    }
    if val_l in alias_map and alias_map[val_l] in candidates:
        return alias_map[val_l]
    for cand in candidates:
        if val_l in cand.lower() or cand.lower() in val_l:
            return cand
    return candidates[0]


async def self_corrector_node(state: AgentState) -> dict[str, Any]:
    t0 = time.perf_counter()
    retries = int(state.get("retry_count") or 0) + 1
    current_sql = state.get("generated_sql", "")
    ast_error = state.get("ast_error", "")
    db_error = state.get("db_error", "")
    fuzzy = state.get("fuzzy_candidates") or {}

    repaired_sql = current_sql
    llm = get_chat_model(temperature=0.0)

    if llm is not None:
        try:
            diag = (
                f"Original Question: {state['user_question']}\n"
                f"Failed SQL:\n{current_sql}\n\n"
                f"AST Error: {ast_error or 'None'}\n"
                f"DB Error: {db_error or 'None'}\n"
                f"Fuzzy Grounded Distinct Values (for 0-row filter mismatch): {json.dumps(fuzzy)}\n\n"
                f"Pruned DDL:\n{state.get('pruned_ddl', '')}"
            )
            resp = await llm.ainvoke(
                [
                    SystemMessage(content=SELF_CORRECTOR_SYSTEM_PROMPT),
                    HumanMessage(content=diag),
                ]
            )
            repaired_sql = _strip_sql_fences(str(resp.content))
        except Exception:
            repaired_sql = _deterministic_repair(current_sql, ast_error, db_error, fuzzy)
    else:
        repaired_sql = _deterministic_repair(current_sql, ast_error, db_error, fuzzy)

    history = list(state.get("sql_history") or [])
    history.append({"stage": f"repair_{retries}", "sql": repaired_sql})
    elapsed = (time.perf_counter() - t0) * 1000.0
    reason = "AST repair" if ast_error else ("DB error repair" if db_error else "Zero-row value grounding")

    return {
        "generated_sql": repaired_sql,
        "sql_history": history,
        "retry_count": retries,
        "ast_error": "",
        "db_error": "",
        "fuzzy_candidates": {},
        "step_trace": _append_trace(state, "self_corrector", "completed", elapsed, f"Retry #{retries}: {reason}"),
    }


def _deterministic_repair(
    sql: str,
    ast_error: str,
    db_error: str,
    fuzzy: dict[str, list[str]],
) -> str:
    repaired = sql
    if fuzzy:
        for key, candidates in fuzzy.items():
            if "=" in key and candidates:
                _, bad_val = key.split("=", 1)
                best = _semantic_best_match(bad_val, candidates)
                repaired = repaired.replace(f"'{bad_val}'", f"'{best}'")
                repaired = repaired.replace(f'"{bad_val}"', f"'{best}'")
    if "PII_BLOCKED" in ast_error:
        repaired = re.sub(r"\bSELECT\s+\*", "SELECT id, name, region, tier", repaired, flags=re.IGNORECASE)
        repaired = re.sub(r",?\s*\b(?:c\.)?(?:email|phone_hash)\b", "", repaired, flags=re.IGNORECASE)
    return repaired


async def workload_logger_node(state: AgentState) -> dict[str, Any]:
    t0 = time.perf_counter()
    exec_res = state.get("execution_result") or {}
    explain_plan = state.get("explain_plan") or {}
    status = "error" if state.get("terminal_error") else "success"

    try:
        await log_query_workload(
            db_manager,
            trace_id=state.get("trace_id") or str(uuid.uuid4())[:12],
            thread_id=state.get("thread_id") or "default",
            user_question=state["user_question"],
            final_sql=state.get("generated_sql", ""),
            retry_count=int(state.get("retry_count") or 0),
            explain_plan=explain_plan,
            execution_ms=float(exec_res.get("execution_ms") or 0.0),
            row_count=int(exec_res.get("row_count") or 0),
            status=status,
            where_columns=state.get("where_columns") or [],
            join_columns=state.get("join_columns") or [],
        )
    except Exception:
        pass

    elapsed = (time.perf_counter() - t0) * 1000.0
    return {
        "step_trace": _append_trace(state, "workload_logger", "completed", elapsed, "Telemetry & Advisor updated")
    }
