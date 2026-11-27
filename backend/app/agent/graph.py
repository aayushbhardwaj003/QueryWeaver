"""LangGraph StateGraph compilation with AsyncPostgresSaver (and MemorySaver fallback)."""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from app.agent.nodes import (
    ambiguity_gate_node,
    ast_guardrail_node,
    cost_and_plan_gate_node,
    safe_executor_node,
    schema_linker_node,
    self_corrector_node,
    sql_generator_node,
    workload_logger_node,
)
from app.agent.state import AgentState
from app.config import get_settings


def _route_after_ast(state: AgentState) -> str:
    if state.get("terminal_error"):
        return "workload_logger"
    if state.get("ast_valid"):
        return "cost_and_plan_gate"
    return "self_corrector"


def _route_after_cost_gate(state: AgentState) -> str:
    # If user picked a date filter constraint after interrupt, regenerate SQL with that filter
    if state.get("date_filter_constraint") and not state.get("full_scan_approved"):
        # Avoid infinite loop: check if generated_sql already reflects a date filter
        sql_lower = (state.get("generated_sql") or "").lower()
        if "created_at >=" not in sql_lower and "interval" not in sql_lower and "date_trunc('year'" not in sql_lower:
            return "sql_generator"
    return "safe_executor"


def _route_after_executor(state: AgentState) -> str:
    if state.get("terminal_error"):
        return "workload_logger"
    if state.get("db_error") or state.get("fuzzy_candidates"):
        return "self_corrector"
    return "workload_logger"


def build_state_graph() -> StateGraph:
    builder = StateGraph(AgentState)

    builder.add_node("schema_linker", schema_linker_node)
    builder.add_node("ambiguity_gate", ambiguity_gate_node)
    builder.add_node("sql_generator", sql_generator_node)
    builder.add_node("ast_guardrail", ast_guardrail_node)
    builder.add_node("cost_and_plan_gate", cost_and_plan_gate_node)
    builder.add_node("safe_executor", safe_executor_node)
    builder.add_node("self_corrector", self_corrector_node)
    builder.add_node("workload_logger", workload_logger_node)

    builder.add_edge(START, "schema_linker")
    builder.add_edge("schema_linker", "ambiguity_gate")
    builder.add_edge("ambiguity_gate", "sql_generator")
    builder.add_edge("sql_generator", "ast_guardrail")
    builder.add_conditional_edges(
        "ast_guardrail",
        _route_after_ast,
        {
            "cost_and_plan_gate": "cost_and_plan_gate",
            "self_corrector": "self_corrector",
            "workload_logger": "workload_logger",
        },
    )
    builder.add_conditional_edges(
        "cost_and_plan_gate",
        _route_after_cost_gate,
        {
            "sql_generator": "sql_generator",
            "safe_executor": "safe_executor",
        },
    )
    builder.add_conditional_edges(
        "safe_executor",
        _route_after_executor,
        {
            "self_corrector": "self_corrector",
            "workload_logger": "workload_logger",
        },
    )
    builder.add_edge("self_corrector", "ast_guardrail")
    builder.add_edge("workload_logger", END)

    return builder


class GraphManager:
    """Manages compiled LangGraph instance and AsyncPostgresSaver pool lifecycle."""

    def __init__(self) -> None:
        self.checkpointer: Any = None
        self._pg_cm: Any = None
        self.graph: Any = None

    async def initialize(self, db_mode: str) -> None:
        builder = build_state_graph()
        settings = get_settings()

        if db_mode == "postgres":
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            self._pg_cm = AsyncPostgresSaver.from_conn_string(settings.checkpoint_db_url)
            self.checkpointer = await self._pg_cm.__aenter__()
            await self.checkpointer.setup()
        else:
            self.checkpointer = MemorySaver()

        self.graph = builder.compile(checkpointer=self.checkpointer)

    async def close(self) -> None:
        if self._pg_cm is not None:
            await self._pg_cm.__aexit__(None, None, None)
            self._pg_cm = None


graph_manager = GraphManager()
