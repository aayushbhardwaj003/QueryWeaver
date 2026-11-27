"""LangGraph TypedDict AgentState definition."""

from __future__ import annotations

from typing import Any, TypedDict


class AgentState(TypedDict, total=False):
    thread_id: str
    trace_id: str
    user_question: str

    # 1. schema_linker outputs
    linked_tables: list[str]
    join_hints: list[str]
    pruned_ddl: str
    sample_values: dict[str, list[str]]

    # 2. ambiguity_gate outputs
    is_ambiguous: bool
    clarification_type: str
    clarification_question: str
    clarification_options: list[str]
    user_clarification: str

    # 3. sql_generator & 4. ast_guardrail outputs
    date_filter_constraint: str
    generated_sql: str
    sql_history: list[dict[str, str]]
    ast_valid: bool
    ast_error: str
    limit_injected: bool
    where_columns: list[str]
    join_columns: list[str]

    # 5. cost_and_plan_gate outputs
    explain_plan: dict[str, Any]
    full_scan_approved: bool

    # 6. safe_executor & self_corrector outputs
    execution_result: dict[str, Any]
    db_error: str
    fuzzy_candidates: dict[str, list[str]]
    retry_count: int
    max_retries: int
    terminal_error: str

    # Telemetry trace for AgentInspector
    step_trace: list[dict[str, Any]]
