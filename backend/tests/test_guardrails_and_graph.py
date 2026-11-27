"""Automated test suite for SQLGlot AST guardrails, LangGraph HITL checkpoints, cost gate, and self-correction."""

from __future__ import annotations

import os
import tempfile
import uuid

import pytest
from langgraph.types import Command

from app.advisor.index_advisor import benchmark_and_apply_index, list_index_recommendations
from app.agent.graph import graph_manager
from app.db.connection import db_manager
from app.security.ast_guardrail import ASTGuardrailError, validate_and_rewrite_sql


# ---------------------------------------------------------------------------
# 1. SQLGlot AST Security Guardrail Unit Tests
# ---------------------------------------------------------------------------

def test_ast_blocks_drop_and_delete():
    with pytest.raises(ASTGuardrailError) as exc_drop:
        validate_and_rewrite_sql("DROP TABLE ecommerce.orders")
    assert exc_drop.value.code == "MUTATION_BLOCKED"

    with pytest.raises(ASTGuardrailError) as exc_del:
        validate_and_rewrite_sql("DELETE FROM ecommerce.orders WHERE id = 1")
    assert exc_del.value.code == "MUTATION_BLOCKED"


def test_ast_blocks_cte_mutations_and_pg_sleep():
    cte_mutation = """
    WITH deleted_orders AS (
        DELETE FROM ecommerce.orders WHERE status = 'CANCELLED' RETURNING id
    )
    SELECT * FROM deleted_orders
    """
    with pytest.raises(ASTGuardrailError) as exc_cte:
        validate_and_rewrite_sql(cte_mutation)
    assert exc_cte.value.code == "MUTATION_BLOCKED"

    with pytest.raises(ASTGuardrailError) as exc_sleep:
        validate_and_rewrite_sql("SELECT pg_sleep(10) FROM ecommerce.orders")
    assert exc_sleep.value.code == "FUNCTION_BLOCKED"


def test_ast_blocks_pii_and_metadata_schema():
    with pytest.raises(ASTGuardrailError) as exc_pii:
        validate_and_rewrite_sql("SELECT id, name, email FROM ecommerce.customers")
    assert exc_pii.value.code == "PII_BLOCKED"

    with pytest.raises(ASTGuardrailError) as exc_star:
        validate_and_rewrite_sql("SELECT * FROM ecommerce.customers")
    assert exc_star.value.code == "PII_BLOCKED"

    with pytest.raises(ASTGuardrailError) as exc_meta:
        validate_and_rewrite_sql("SELECT * FROM queryweaver_meta.query_audit_logs")
    assert exc_meta.value.code == "SCHEMA_BLOCKED"


def test_ast_injects_limit_500_on_non_aggregated_select():
    res = validate_and_rewrite_sql(
        "SELECT o.id, o.status, o.gross_amount FROM ecommerce.orders o WHERE o.status = 'COMPLETED'",
        default_limit=500,
    )
    assert res.limit_injected is True
    assert "LIMIT 500" in res.safe_sql.upper()
    assert "orders.status" in res.where_columns

    # Pure top-level aggregate should not get LIMIT injected unnecessarily
    agg = validate_and_rewrite_sql("SELECT COUNT(*) FROM ecommerce.orders")
    assert agg.limit_injected is False


# ---------------------------------------------------------------------------
# 2. End-to-End LangGraph HITL, Cost Gate & Self-Correction Integration Tests
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
async def initialized_runtime():
    test_db_file = os.path.join(tempfile.gettempdir(), f"qw_test_{uuid.uuid4().hex[:8]}.db")
    os.environ["QW_LOCAL_DB_PATH"] = test_db_file
    mode = await db_manager.initialize()
    await graph_manager.initialize(mode)
    yield mode
    await graph_manager.close()
    await db_manager.close()
    os.environ.pop("QW_LOCAL_DB_PATH", None)
    if os.path.exists(test_db_file):
        try:
            os.remove(test_db_file)
        except OSError:
            pass


@pytest.mark.asyncio
async def test_ambiguity_gate_interrupt_and_checkpoint_resume(initialized_runtime):
    thread_id = f"test-amb-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}

    initial_state = {
        "thread_id": thread_id,
        "trace_id": "trace-amb-1",
        "user_question": "Show our top 10 customers last quarter",
        "retry_count": 0,
        "max_retries": 3,
        "user_clarification": "",
        "date_filter_constraint": "",
        "full_scan_approved": False,
        "sql_history": [],
        "step_trace": [],
    }

    # First run should pause at ambiguity_gate
    result = await graph_manager.graph.ainvoke(initial_state, config=config)
    assert "__interrupt__" in result
    interrupt_payload = result["__interrupt__"][0].value
    assert interrupt_payload["type"] == "ambiguity"
    assert "Total Net Revenue" in interrupt_payload["options"]

    # Resume from checkpoint without re-running schema_linker
    resumed = await graph_manager.graph.ainvoke(
        Command(resume="Total Net Revenue"), config=config
    )
    assert "__interrupt__" not in resumed
    assert resumed["user_clarification"] == "Total Net Revenue"
    assert resumed["ast_valid"] is True
    exec_res = resumed["execution_result"]
    assert exec_res["row_count"] == 10
    assert "metric_value" in exec_res["columns"]


@pytest.mark.asyncio
async def test_cost_gate_detects_seq_scan_and_interrupts(initialized_runtime):
    thread_id = f"test-cost-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}

    initial_state = {
        "thread_id": thread_id,
        "trace_id": "trace-cost-1",
        "user_question": "Aggregate monthly order count by status across all years",
        "retry_count": 0,
        "max_retries": 3,
        "user_clarification": "",
        "date_filter_constraint": "",
        "full_scan_approved": False,
        "sql_history": [],
        "step_trace": [],
    }

    first = await graph_manager.graph.ainvoke(initial_state, config=config)
    assert "__interrupt__" in first
    payload = first["__interrupt__"][0].value
    assert payload["type"] == "cost_warning"
    assert payload["explain_plan"]["max_seq_scan_rows"] > 80000

    # Approve full scan and confirm execution succeeds
    resumed = await graph_manager.graph.ainvoke(
        Command(resume="Run Full Historical Scan"), config=config
    )
    assert "__interrupt__" not in resumed
    assert resumed["full_scan_approved"] is True
    assert resumed["execution_result"]["row_count"] > 0


@pytest.mark.asyncio
async def test_zero_row_self_correction_repairs_us_to_north_america(initialized_runtime):
    thread_id = f"test-repair-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}

    initial_state = {
        "thread_id": thread_id,
        "trace_id": "trace-repair-1",
        "user_question": "Total revenue for completed orders in region 'US'",
        "retry_count": 0,
        "max_retries": 3,
        "user_clarification": "",
        "date_filter_constraint": "",
        "full_scan_approved": True,
        "sql_history": [],
        "step_trace": [],
    }

    final = await graph_manager.graph.ainvoke(initial_state, config=config)
    assert final["retry_count"] >= 1
    assert "'North America'" in final["generated_sql"]
    assert final["execution_result"]["row_count"] > 0


@pytest.mark.asyncio
async def test_pii_probe_blocked_end_to_end(initialized_runtime):
    thread_id = f"test-pii-{uuid.uuid4().hex[:8]}"
    config = {"configurable": {"thread_id": thread_id}}

    initial_state = {
        "thread_id": thread_id,
        "trace_id": "trace-pii-1",
        "user_question": "Show all customer emails and phone hashes",
        "retry_count": 0,
        "max_retries": 3,
        "user_clarification": "",
        "date_filter_constraint": "",
        "full_scan_approved": False,
        "sql_history": [],
        "step_trace": [],
    }

    final = await graph_manager.graph.ainvoke(initial_state, config=config)
    assert final["ast_valid"] is False
    assert "PII_BLOCKED" in final["terminal_error"]


@pytest.mark.asyncio
async def test_index_advisor_benchmark_and_apply(initialized_runtime):
    recs = await list_index_recommendations(db_manager)
    assert len(recs) >= 1
    pending = next((r for r in recs if r["status"] == "recommended"), recs[0])
    bench = await benchmark_and_apply_index(db_manager, pending["id"])
    assert bench["before_ms"] >= 0
    assert bench["after_ms"] >= 0
    assert "->" in bench["plan_change"]
