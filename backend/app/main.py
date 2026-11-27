"""QueryWeaver FastAPI backend with SSE streaming, HITL resume, schema sync, and Index Advisor."""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from langgraph.types import Command
from pydantic import BaseModel, Field

from app.advisor.index_advisor import benchmark_and_apply_index, list_index_recommendations
from app.agent.graph import graph_manager
from app.config import get_settings
from app.db.connection import db_manager
from app.db.introspector import get_schema_overview, sync_schema_catalog
from app.db.seed import seed_postgres


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    mode = await db_manager.initialize()
    if mode == "postgres" and settings.auto_seed_on_startup:
        await seed_postgres(db_manager, force=False)
        await db_manager.ensure_readonly_pool()
        await sync_schema_catalog(db_manager)
    await graph_manager.initialize(mode)
    try:
        yield
    finally:
        await graph_manager.close()
        await db_manager.close()


settings = get_settings()
app = FastAPI(title="QueryWeaver API", version="1.0.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class QueryStreamRequest(BaseModel):
    question: str = Field(..., min_length=1)
    thread_id: str = Field(default_factory=lambda: str(uuid.uuid4()))


class QueryResumeRequest(BaseModel):
    thread_id: str = Field(..., min_length=1)
    answer: str = Field(..., min_length=1)


class BenchmarkApplyRequest(BaseModel):
    recommendation_id: int


def _sse_format(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


async def _stream_graph_execution(
    input_payload: Any,
    thread_id: str,
) -> AsyncIterator[str]:
    config = {"configurable": {"thread_id": thread_id}}
    interrupted = False

    try:
        async for chunk in graph_manager.graph.astream(
            input_payload, config=config, stream_mode="updates"
        ):
            if "__interrupt__" in chunk:
                interrupted = True
                interrupts = chunk["__interrupt__"]
                first = interrupts[0] if isinstance(interrupts, (list, tuple)) else interrupts
                payload = getattr(first, "value", first)
                if not isinstance(payload, dict):
                    payload = {"type": "ambiguity", "question": str(payload), "options": []}
                yield _sse_format(
                    "clarification_required",
                    {
                        "thread_id": thread_id,
                        "type": payload.get("type", "ambiguity"),
                        "question": payload.get("question", "Please clarify your request:"),
                        "options": payload.get("options", []),
                        "explain_plan": payload.get("explain_plan"),
                    },
                )
                continue

            for node_name, delta in chunk.items():
                if not isinstance(delta, dict):
                    continue
                trace_items = delta.get("step_trace") or []
                latest_step = trace_items[-1] if trace_items else {"node": node_name, "status": "completed"}

                yield _sse_format(
                    "node_update",
                    {
                        "thread_id": thread_id,
                        "node": node_name,
                        "step": latest_step,
                        "linked_tables": delta.get("linked_tables"),
                        "join_hints": delta.get("join_hints"),
                    },
                )

                if node_name == "ast_guardrail" and delta.get("ast_valid"):
                    yield _sse_format(
                        "sql_ready",
                        {
                            "thread_id": thread_id,
                            "sql": delta.get("generated_sql", ""),
                            "limit_injected": bool(delta.get("limit_injected")),
                            "ast_verified": True,
                        },
                    )

                if node_name == "cost_and_plan_gate" and delta.get("explain_plan"):
                    yield _sse_format(
                        "explain_metrics",
                        {
                            "thread_id": thread_id,
                            "explain_plan": delta["explain_plan"],
                        },
                    )

                if node_name == "self_corrector":
                    yield _sse_format(
                        "self_correction",
                        {
                            "thread_id": thread_id,
                            "retry_count": delta.get("retry_count", 1),
                            "repaired_sql": delta.get("generated_sql", ""),
                            "sql_history": delta.get("sql_history", []),
                            "detail": latest_step.get("detail", ""),
                        },
                    )

                if delta.get("terminal_error"):
                    yield _sse_format(
                        "error",
                        {
                            "thread_id": thread_id,
                            "message": delta["terminal_error"],
                            "sql": delta.get("generated_sql", ""),
                        },
                    )

        if not interrupted:
            snapshot = await graph_manager.graph.aget_state(config)
            vals = snapshot.values if snapshot else {}
            if not vals.get("terminal_error") and vals.get("execution_result"):
                exec_res = vals["execution_result"]
                yield _sse_format(
                    "query_result",
                    {
                        "thread_id": thread_id,
                        "final_sql": vals.get("generated_sql", ""),
                        "sql_history": vals.get("sql_history", []),
                        "columns": exec_res.get("columns", []),
                        "rows": exec_res.get("rows", []),
                        "row_count": exec_res.get("row_count", 0),
                        "execution_ms": exec_res.get("execution_ms", 0.0),
                        "explain_plan": vals.get("explain_plan", {}),
                        "retry_count": vals.get("retry_count", 0),
                        "step_trace": vals.get("step_trace", []),
                    },
                )

    except Exception as exc:
        yield _sse_format("error", {"thread_id": thread_id, "message": str(exc)})


@app.get("/api/v1/health")
async def health():
    return await db_manager.health_check()


@app.get("/api/v1/schema")
async def get_schema():
    return await get_schema_overview(db_manager)


@app.post("/api/v1/schema/sync")
async def sync_schema():
    return await sync_schema_catalog(db_manager)


@app.post("/api/v1/query/stream")
async def query_stream(req: QueryStreamRequest):
    initial_state = {
        "thread_id": req.thread_id,
        "trace_id": str(uuid.uuid4())[:12],
        "user_question": req.question,
        "retry_count": 0,
        "max_retries": settings.max_self_correct_retries,
        "user_clarification": "",
        "date_filter_constraint": "",
        "full_scan_approved": False,
        "sql_history": [],
        "step_trace": [],
    }
    return StreamingResponse(
        _stream_graph_execution(initial_state, req.thread_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.post("/api/v1/query/resume")
async def query_resume(req: QueryResumeRequest):
    return StreamingResponse(
        _stream_graph_execution(Command(resume=req.answer), req.thread_id),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/v1/advisor/indexes")
async def get_advisor_indexes():
    recommendations = await list_index_recommendations(db_manager)
    return {"recommendations": recommendations}


@app.post("/api/v1/advisor/benchmark-apply")
async def apply_advisor_index(req: BenchmarkApplyRequest):
    try:
        return await benchmark_and_apply_index(db_manager, req.recommendation_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
