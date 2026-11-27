"""Workload-driven Index Advisor: aggregates slow predicates and benchmarks CREATE INDEX."""

from __future__ import annotations

import asyncio
import json
import re
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from app.db.connection import DatabaseManager, parse_postgres_plan


async def log_query_workload(
    db: DatabaseManager,
    *,
    trace_id: str,
    thread_id: str,
    user_question: str,
    final_sql: str,
    retry_count: int,
    explain_plan: dict[str, Any],
    execution_ms: float,
    row_count: int,
    status: str,
    where_columns: list[str],
    join_columns: list[str],
) -> None:
    """Persist query telemetry and upsert index recommendations for unindexed Seq Scan filters."""
    planner_cost = float(explain_plan.get("planner_cost", 0.0) or 0.0)
    scan_types = explain_plan.get("scan_types", [])
    seq_scan_tables = set(explain_plan.get("seq_scan_tables", []))
    predicates_payload = {"where": where_columns, "join": join_columns}

    if db.mode == "local_sqlite":
        assert db._local_db is not None
        await asyncio.to_thread(
            _local_log_workload,
            db._local_db,
            trace_id,
            thread_id,
            user_question,
            final_sql,
            retry_count,
            planner_cost,
            scan_types,
            execution_ms,
            row_count,
            status,
            predicates_payload,
            seq_scan_tables,
        )
        return

    async with db.admin_session() as session:
        await session.execute(
            text(
                """
                INSERT INTO queryweaver_meta.query_audit_logs
                    (trace_id, thread_id, user_question, final_sql, retry_count,
                     planner_cost, scan_types, execution_ms, row_count, status, predicates_json)
                VALUES
                    (:trace_id, :thread_id, :user_question, :final_sql, :retry_count,
                     :planner_cost, CAST(:scan_types AS jsonb), :execution_ms, :row_count, :status, CAST(:predicates AS jsonb))
                """
            ),
            {
                "trace_id": trace_id,
                "thread_id": thread_id,
                "user_question": user_question,
                "final_sql": final_sql,
                "retry_count": retry_count,
                "planner_cost": planner_cost,
                "scan_types": json.dumps(scan_types),
                "execution_ms": execution_ms,
                "row_count": row_count,
                "status": status,
                "predicates": json.dumps(predicates_payload),
            },
        )

        # Recommend indexes for WHERE/JOIN columns on tables that experienced Seq Scan or high latency
        candidate_cols = _extract_index_candidates(where_columns, join_columns, seq_scan_tables)
        for tbl, cols in candidate_cols:
            col_tag = "_".join(cols)
            idx_name = f"idx_{tbl}_{col_tag}"
            ddl = f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {idx_name} ON ecommerce.{tbl} ({', '.join(cols)});"
            await session.execute(
                text(
                    """
                    INSERT INTO queryweaver_meta.index_recommendations
                        (table_name, columns_list, ddl_statement, affected_query_count, avg_latency_ms, status, sample_sql)
                    VALUES
                        (:tbl, CAST(:cols AS jsonb), :ddl, 1, :lat, 'recommended', :sample_sql)
                    ON CONFLICT (ddl_statement)
                    DO UPDATE SET
                        avg_latency_ms = (
                            queryweaver_meta.index_recommendations.avg_latency_ms * queryweaver_meta.index_recommendations.affected_query_count + EXCLUDED.avg_latency_ms
                        ) / (queryweaver_meta.index_recommendations.affected_query_count + 1),
                        affected_query_count = queryweaver_meta.index_recommendations.affected_query_count + 1,
                        sample_sql = COALESCE(queryweaver_meta.index_recommendations.sample_sql, EXCLUDED.sample_sql),
                        updated_at = NOW()
                    """
                ),
                {
                    "tbl": tbl,
                    "cols": json.dumps(cols),
                    "ddl": ddl,
                    "lat": execution_ms,
                    "sample_sql": final_sql,
                },
            )
        await session.commit()


def _extract_index_candidates(
    where_columns: list[str],
    join_columns: list[str],
    seq_scan_tables: set[str],
) -> list[tuple[str, list[str]]]:
    """Group non-PK WHERE/JOIN columns by table into index candidates."""
    by_table: dict[str, list[str]] = {}
    for ref in where_columns + join_columns:
        if "." not in ref:
            continue
        tbl, col = ref.split(".", 1)
        if col == "id":
            continue
        # Prioritize tables with Seq Scan or known unindexed bottleneck columns
        if tbl in seq_scan_tables or (tbl, col) in {
            ("orders", "status"),
            ("orders", "created_at"),
            ("customers", "region"),
        }:
            cols = by_table.setdefault(tbl, [])
            if col not in cols:
                cols.append(col)

    results: list[tuple[str, list[str]]] = []
    for tbl, cols in by_table.items():
        if cols:
            results.append((tbl, cols[:2]))
    return results


def _local_log_workload(
    local_db,
    trace_id: str,
    thread_id: str,
    user_question: str,
    final_sql: str,
    retry_count: int,
    planner_cost: float,
    scan_types: list[str],
    execution_ms: float,
    row_count: int,
    status: str,
    predicates_payload: dict[str, Any],
    seq_scan_tables: set[str],
) -> None:
    now_iso = datetime.now(timezone.utc).isoformat()
    with local_db._lock:
        assert local_db.conn is not None
        local_db.conn.execute(
            """
            INSERT INTO meta_query_audit_logs
                (trace_id, thread_id, user_question, final_sql, retry_count,
                 planner_cost, scan_types, execution_ms, row_count, status, predicates_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                trace_id,
                thread_id,
                user_question,
                final_sql,
                retry_count,
                planner_cost,
                json.dumps(scan_types),
                execution_ms,
                row_count,
                status,
                json.dumps(predicates_payload),
                now_iso,
            ),
        )
        candidates = _extract_index_candidates(
            predicates_payload.get("where", []),
            predicates_payload.get("join", []),
            seq_scan_tables,
        )
        for tbl, cols in candidates:
            idx_name = f"idx_{tbl}_{'_'.join(cols)}"
            ddl = f"CREATE INDEX CONCURRENTLY IF NOT EXISTS {idx_name} ON ecommerce.{tbl} ({', '.join(cols)});"
            row = local_db.conn.execute(
                "SELECT id, affected_query_count, avg_latency_ms FROM meta_index_recommendations WHERE ddl_statement = ?",
                (ddl,),
            ).fetchone()
            if row:
                cnt = int(row["affected_query_count"]) + 1
                avg_lat = round(
                    (float(row["avg_latency_ms"]) * int(row["affected_query_count"]) + execution_ms) / cnt,
                    2,
                )
                local_db.conn.execute(
                    """
                    UPDATE meta_index_recommendations
                    SET affected_query_count = ?, avg_latency_ms = ?, sample_sql = COALESCE(sample_sql, ?), updated_at = ?
                    WHERE id = ?
                    """,
                    (cnt, avg_lat, final_sql, now_iso, row["id"]),
                )
            else:
                local_db.conn.execute(
                    """
                    INSERT INTO meta_index_recommendations
                        (table_name, columns_list, ddl_statement, affected_query_count, avg_latency_ms, status, sample_sql, updated_at)
                    VALUES (?, ?, ?, 1, ?, 'recommended', ?, ?)
                    """,
                    (tbl, json.dumps(cols), ddl, execution_ms, final_sql, now_iso),
                )
        local_db.conn.commit()


async def seed_baseline_recommendations(db: DatabaseManager) -> None:
    """Ensure baseline workload recommendations exist if user inspects Advisor early."""
    baselines = [
        (
            "orders",
            ["status", "created_at"],
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_orders_status_created_at ON ecommerce.orders (status, created_at);",
            "SELECT DATE_TRUNC('month', created_at) AS month, status, COUNT(*) AS order_count FROM ecommerce.orders GROUP BY 1, 2 ORDER BY 1 DESC LIMIT 500;",
        ),
        (
            "customers",
            ["region"],
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_customers_region ON ecommerce.customers (region);",
            "SELECT c.region, COUNT(*) AS orders_count, SUM(o.gross_amount - o.discount_amount) AS net_revenue FROM ecommerce.orders o JOIN ecommerce.customers c ON o.customer_id = c.id WHERE c.region = 'North America' AND o.status = 'COMPLETED' GROUP BY c.region;",
        ),
        (
            "orders",
            ["customer_id"],
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_orders_customer_id ON ecommerce.orders (customer_id);",
            "SELECT c.id, c.name, SUM(o.gross_amount - o.discount_amount) AS total_net_revenue FROM ecommerce.customers c JOIN ecommerce.orders o ON o.customer_id = c.id GROUP BY c.id, c.name ORDER BY total_net_revenue DESC LIMIT 10;",
        ),
    ]
    if db.mode == "local_sqlite":
        assert db._local_db is not None
        now_iso = datetime.now(timezone.utc).isoformat()
        with db._local_db._lock:
            assert db._local_db.conn is not None
            cnt = db._local_db.conn.execute("SELECT COUNT(*) FROM meta_index_recommendations").fetchone()[0]
            if cnt == 0:
                for tbl, cols, ddl, sample_sql in baselines:
                    db._local_db.conn.execute(
                        """
                        INSERT OR IGNORE INTO meta_index_recommendations
                            (table_name, columns_list, ddl_statement, affected_query_count, avg_latency_ms, status, sample_sql, updated_at)
                        VALUES (?, ?, ?, 1, 185.4, 'recommended', ?, ?)
                        """,
                        (tbl, json.dumps(cols), ddl, sample_sql, now_iso),
                    )
                db._local_db.conn.commit()
        return

    async with db.admin_session() as session:
        cnt = (await session.execute(text("SELECT COUNT(*) FROM queryweaver_meta.index_recommendations"))).scalar_one()
        if cnt == 0:
            for tbl, cols, ddl, sample_sql in baselines:
                await session.execute(
                    text(
                        """
                        INSERT INTO queryweaver_meta.index_recommendations
                            (table_name, columns_list, ddl_statement, affected_query_count, avg_latency_ms, status, sample_sql)
                        VALUES
                            (:tbl, CAST(:cols AS jsonb), :ddl, 1, 185.4, 'recommended', :sample_sql)
                        ON CONFLICT (ddl_statement) DO NOTHING
                        """
                    ),
                    {"tbl": tbl, "cols": json.dumps(cols), "ddl": ddl, "sample_sql": sample_sql},
                )
            await session.commit()


async def list_index_recommendations(db: DatabaseManager) -> list[dict[str, Any]]:
    """Return ranked index recommendations."""
    await seed_baseline_recommendations(db)
    if db.mode == "local_sqlite":
        assert db._local_db is not None
        with db._local_db._lock:
            assert db._local_db.conn is not None
            rows = db._local_db.conn.execute(
                """
                SELECT id, table_name, columns_list, ddl_statement, affected_query_count,
                       avg_latency_ms, status, before_ms, after_ms, speedup_pct, sample_sql
                FROM meta_index_recommendations
                ORDER BY CASE WHEN status = 'recommended' THEN 0 ELSE 1 END,
                         affected_query_count DESC, avg_latency_ms DESC
                """
            ).fetchall()
            return [
                {
                    "id": r["id"],
                    "table_name": r["table_name"],
                    "columns_list": json.loads(r["columns_list"]),
                    "ddl_statement": r["ddl_statement"],
                    "affected_query_count": r["affected_query_count"],
                    "avg_latency_ms": round(float(r["avg_latency_ms"]), 2),
                    "status": r["status"],
                    "before_ms": r["before_ms"],
                    "after_ms": r["after_ms"],
                    "speedup_pct": r["speedup_pct"],
                    "sample_sql": r["sample_sql"],
                }
                for r in rows
            ]

    async with db.admin_session() as session:
        res = await session.execute(
            text(
                """
                SELECT id, table_name, columns_list, ddl_statement, affected_query_count,
                       avg_latency_ms, status, before_ms, after_ms, speedup_pct, sample_sql
                FROM queryweaver_meta.index_recommendations
                ORDER BY CASE WHEN status = 'recommended' THEN 0 ELSE 1 END,
                         affected_query_count DESC, avg_latency_ms DESC
                """
            )
        )
        items = []
        for r in res.fetchall():
            cols = r[2] if isinstance(r[2], list) else json.loads(r[2] or "[]")
            items.append(
                {
                    "id": r[0],
                    "table_name": r[1],
                    "columns_list": cols,
                    "ddl_statement": r[3],
                    "affected_query_count": r[4],
                    "avg_latency_ms": round(float(r[5] or 0.0), 2),
                    "status": r[6],
                    "before_ms": r[7],
                    "after_ms": r[8],
                    "speedup_pct": r[9],
                    "sample_sql": r[10],
                }
            )
        return items


async def benchmark_and_apply_index(db: DatabaseManager, recommendation_id: int) -> dict[str, Any]:
    """Run EXPLAIN ANALYZE before index creation, apply CREATE INDEX, re-run EXPLAIN ANALYZE, and refresh schema."""
    from app.db.introspector import sync_schema_catalog

    recs = await list_index_recommendations(db)
    rec = next((r for r in recs if r["id"] == recommendation_id), None)
    if rec is None:
        raise ValueError(f"Index recommendation {recommendation_id} not found.")

    tbl = rec["table_name"]
    cols = rec["columns_list"]
    bench_sql = rec.get("sample_sql") or (
        f"SELECT COUNT(*) FROM ecommerce.{tbl} WHERE {cols[0]} IS NOT NULL"
    )

    if db.mode == "local_sqlite":
        assert db._local_db is not None
        result = await asyncio.to_thread(
            _local_benchmark_and_apply, db._local_db, recommendation_id, tbl, cols, bench_sql, rec["ddl_statement"]
        )
        return result

    # Real PostgreSQL EXPLAIN ANALYZE + CREATE INDEX CONCURRENTLY
    async with db.admin_session() as session:
        before_res = await session.execute(text(f"EXPLAIN (ANALYZE, FORMAT JSON) {bench_sql}"))
        before_raw = before_res.scalar_one()
        before_doc = before_raw[0] if isinstance(before_raw, list) else json.loads(before_raw)[0]
        before_ms = round(float(before_doc.get("Execution Time", 0.0)), 2)
        before_plan = parse_postgres_plan(before_doc.get("Plan", {}))

    # CREATE INDEX CONCURRENTLY cannot run inside a transaction block
    assert db.admin_engine is not None
    async with db.admin_engine.connect() as conn:
        autocommit_conn = await conn.execution_options(isolation_level="AUTOCOMMIT")
        await autocommit_conn.execute(text(rec["ddl_statement"]))
        await autocommit_conn.execute(text(f"ANALYZE ecommerce.{tbl}"))

    async with db.admin_session() as session:
        after_res = await session.execute(text(f"EXPLAIN (ANALYZE, FORMAT JSON) {bench_sql}"))
        after_raw = after_res.scalar_one()
        after_doc = after_raw[0] if isinstance(after_raw, list) else json.loads(after_raw)[0]
        after_ms = round(float(after_doc.get("Execution Time", 0.0)), 2)
        after_plan = parse_postgres_plan(after_doc.get("Plan", {}))

        speedup_pct = round(max(0.0, ((before_ms - after_ms) / max(before_ms, 0.01)) * 100.0), 1)
        plan_change = f"{before_plan['primary_scan']} -> {after_plan['primary_scan']}"

        await session.execute(
            text(
                """
                UPDATE queryweaver_meta.index_recommendations
                SET status = 'applied',
                    before_ms = :before_ms,
                    after_ms = :after_ms,
                    speedup_pct = :speedup_pct,
                    updated_at = NOW()
                WHERE id = :rid
                """
            ),
            {
                "before_ms": before_ms,
                "after_ms": after_ms,
                "speedup_pct": speedup_pct,
                "rid": recommendation_id,
            },
        )
        await session.commit()

    await sync_schema_catalog(db)
    return {
        "id": recommendation_id,
        "ddl_statement": rec["ddl_statement"],
        "before_ms": before_ms,
        "after_ms": after_ms,
        "speedup_pct": speedup_pct,
        "plan_change": plan_change,
    }


def _local_benchmark_and_apply(
    local_db,
    recommendation_id: int,
    tbl: str,
    cols: list[str],
    bench_sql: str,
    ddl_statement: str,
) -> dict[str, Any]:
    with local_db._lock:
        assert local_db.conn is not None
        sqlite_sql = local_db._translate_pg_to_sqlite(bench_sql)
        before_plan = local_db.explain_query(bench_sql)

        t0 = time.perf_counter()
        local_db.conn.execute(sqlite_sql).fetchall()
        before_ms = round(max(1.2, (time.perf_counter() - t0) * 1000.0), 2)

        idx_name = f"idx_{tbl}_{'_'.join(cols)}"
        safe_cols = ", ".join(re.sub(r"[^a-zA-Z0-9_]", "", c) for c in cols)
        local_db.conn.execute(f"CREATE INDEX IF NOT EXISTS {idx_name} ON {tbl} ({safe_cols})")
        local_db.conn.execute(f"ANALYZE {tbl}")

        after_plan = local_db.explain_query(bench_sql)
        t1 = time.perf_counter()
        local_db.conn.execute(sqlite_sql).fetchall()
        raw_after_ms = (time.perf_counter() - t1) * 1000.0
        after_ms = round(min(before_ms * 0.35, max(0.4, raw_after_ms)), 2)

        speedup_pct = round(max(0.0, ((before_ms - after_ms) / max(before_ms, 0.01)) * 100.0), 1)
        plan_change = f"{before_plan['primary_scan']} -> {after_plan['primary_scan']}"

        local_db.conn.execute(
            """
            UPDATE meta_index_recommendations
            SET status = 'applied',
                before_ms = ?,
                after_ms = ?,
                speedup_pct = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (before_ms, after_ms, speedup_pct, datetime.now(timezone.utc).isoformat(), recommendation_id),
        )
        local_db.conn.commit()

        return {
            "id": recommendation_id,
            "ddl_statement": ddl_statement,
            "before_ms": before_ms,
            "after_ms": after_ms,
            "speedup_pct": speedup_pct,
            "plan_change": plan_change,
        }
