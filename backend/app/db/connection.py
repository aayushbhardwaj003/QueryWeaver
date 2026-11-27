"""Async database connection manager with strict Admin vs. Read-Only role isolation."""

from __future__ import annotations

import asyncio
import json
import re
import time
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
from typing import Any, AsyncIterator
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings


def serialize_value(val: Any) -> Any:
    """Convert PostgreSQL/Python types into JSON-safe primitives."""
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, UUID):
        return str(val)
    if isinstance(val, (bytes, bytearray)):
        return val.decode("utf-8", errors="replace")
    return val


def serialize_rows(columns: list[str], rows: list[tuple[Any, ...]]) -> list[dict[str, Any]]:
    return [{col: serialize_value(val) for col, val in zip(columns, row)} for row in rows]


class DatabaseManager:
    """Manages async PostgreSQL pools (admin + qw_readonly) with optional local SQLite fallback."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.admin_engine: AsyncEngine | None = None
        self.readonly_engine: AsyncEngine | None = None
        self.admin_session_factory: async_sessionmaker[AsyncSession] | None = None
        self.readonly_session_factory: async_sessionmaker[AsyncSession] | None = None
        self.mode: str = "uninitialized"  # "postgres" | "local_sqlite"
        self._local_db = None

    async def initialize(self) -> str:
        """Connect to PostgreSQL if available; otherwise fall back to local analytical SQLite if permitted."""
        pg_ok = await self._try_init_postgres()
        if pg_ok:
            self.mode = "postgres"
            return self.mode

        if self.settings.allow_local_fallback:
            from app.db.local_fallback import LocalFallbackDatabase

            self._local_db = LocalFallbackDatabase()
            await asyncio.to_thread(self._local_db.initialize)
            self.mode = "local_sqlite"
            return self.mode

        raise RuntimeError("PostgreSQL is unreachable and allow_local_fallback is False.")

    async def _try_init_postgres(self) -> bool:
        try:
            admin_engine = create_async_engine(
                self.settings.database_admin_url,
                pool_size=5,
                max_overflow=10,
                pool_pre_ping=True,
                connect_args={"timeout": 3},
            )
            async with admin_engine.connect() as conn:
                await conn.execute(text("SELECT 1"))

            self.admin_engine = admin_engine
            self.admin_session_factory = async_sessionmaker(
                admin_engine, expire_on_commit=False, class_=AsyncSession
            )
            return True
        except Exception:
            if self.admin_engine is not None:
                await self.admin_engine.dispose()
                self.admin_engine = None
            return False

    async def ensure_readonly_pool(self) -> None:
        """Initialize the qw_readonly engine after seed.py creates the role."""
        if self.mode != "postgres":
            return
        if self.readonly_engine is not None:
            return
        timeout_ms = self.settings.statement_timeout_ms
        self.readonly_engine = create_async_engine(
            self.settings.database_readonly_url,
            pool_size=8,
            max_overflow=12,
            pool_pre_ping=True,
            connect_args={
                "timeout": 5,
                "server_settings": {
                    "statement_timeout": f"{timeout_ms}ms",
                    "search_path": "ecommerce,public",
                },
            },
        )
        self.readonly_session_factory = async_sessionmaker(
            self.readonly_engine, expire_on_commit=False, class_=AsyncSession
        )

    @asynccontextmanager
    async def admin_session(self) -> AsyncIterator[AsyncSession]:
        if self.mode != "postgres" or self.admin_session_factory is None:
            raise RuntimeError("Postgres admin session requested while not in postgres mode.")
        async with self.admin_session_factory() as session:
            yield session

    @asynccontextmanager
    async def readonly_session(self) -> AsyncIterator[AsyncSession]:
        if self.mode != "postgres":
            raise RuntimeError("Postgres readonly session requested while not in postgres mode.")
        await self.ensure_readonly_pool()
        assert self.readonly_session_factory is not None
        async with self.readonly_session_factory() as session:
            # Enforce per-session statement_timeout and read-only transaction posture
            await session.execute(
                text(f"SET LOCAL statement_timeout = '{self.settings.statement_timeout_ms}ms'")
            )
            await session.execute(text("SET LOCAL search_path TO ecommerce, public"))
            yield session

    async def health_check(self) -> dict[str, Any]:
        if self.mode == "postgres":
            admin_ok = False
            readonly_ok = False
            pgvector_ok = False
            try:
                async with self.admin_session() as s:
                    await s.execute(text("SELECT 1"))
                    admin_ok = True
                    ext = await s.execute(
                        text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                    )
                    pgvector_ok = ext.scalar_one_or_none() == 1
            except Exception:
                pass
            try:
                async with self.readonly_session() as s:
                    await s.execute(text("SELECT 1"))
                    readonly_ok = True
            except Exception:
                pass
            return {
                "status": "ok" if (admin_ok and readonly_ok) else "degraded",
                "mode": "postgres",
                "postgres_admin": admin_ok,
                "postgres_readonly": readonly_ok,
                "pgvector": pgvector_ok,
                "llm_provider": self.settings.resolved_llm_provider(),
            }

        return {
            "status": "ok",
            "mode": "local_sqlite",
            "postgres_admin": False,
            "postgres_readonly": True,
            "pgvector": False,
            "llm_provider": self.settings.resolved_llm_provider(),
        }

    async def explain_query(self, sql: str) -> dict[str, Any]:
        """Run EXPLAIN (FORMAT JSON) on the read-only role and parse scan types, cost, and rows."""
        if self.mode == "local_sqlite":
            assert self._local_db is not None
            return await asyncio.to_thread(self._local_db.explain_query, sql)

        async with self.readonly_session() as session:
            result = await session.execute(text(f"EXPLAIN (FORMAT JSON) {sql}"))
            raw = result.scalar_one()
            plan_doc = raw[0] if isinstance(raw, list) else json.loads(raw)[0]
            root_plan = plan_doc.get("Plan", {})
            return parse_postgres_plan(root_plan)

    async def execute_readonly(self, sql: str) -> dict[str, Any]:
        """Execute a validated SELECT query on qw_readonly and measure execution time."""
        if self.mode == "local_sqlite":
            assert self._local_db is not None
            return await asyncio.to_thread(self._local_db.execute_readonly, sql)

        start = time.perf_counter()
        async with self.readonly_session() as session:
            result = await session.execute(text(sql))
            columns = list(result.keys())
            raw_rows = result.fetchall()
        elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
        rows = serialize_rows(columns, [tuple(r) for r in raw_rows])
        return {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "execution_ms": elapsed_ms,
        }

    async def fuzzy_distinct_lookup(
        self, table: str, column: str, value: str, limit: int = 5
    ) -> list[str]:
        """Find candidate distinct values matching a failed string filter."""
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", table) or not re.fullmatch(
            r"[a-z_][a-z0-9_]*", column
        ):
            return []

        if self.mode == "local_sqlite":
            assert self._local_db is not None
            return await asyncio.to_thread(
                self._local_db.fuzzy_distinct_lookup, table, column, value, limit
            )

        async with self.readonly_session() as session:
            # 1) Direct substring ILIKE match
            stmt = text(
                f"SELECT DISTINCT CAST({column} AS TEXT) AS val FROM ecommerce.{table} "
                f"WHERE CAST({column} AS TEXT) ILIKE :pattern LIMIT :lim"
            )
            res = await session.execute(stmt, {"pattern": f"%{value}%", "lim": limit})
            vals = [row[0] for row in res.fetchall() if row[0] is not None]
            if vals:
                return vals

            # 2) Fallback: fetch top distinct values for LLM semantic mapping (e.g. 'US' -> 'North America')
            fallback_stmt = text(
                f"SELECT CAST({column} AS TEXT) AS val, COUNT(*) AS cnt "
                f"FROM ecommerce.{table} WHERE {column} IS NOT NULL "
                f"GROUP BY {column} ORDER BY cnt DESC LIMIT :lim"
            )
            res2 = await session.execute(fallback_stmt, {"lim": max(limit, 10)})
            return [row[0] for row in res2.fetchall() if row[0] is not None]

    async def close(self) -> None:
        if self.admin_engine is not None:
            await self.admin_engine.dispose()
        if self.readonly_engine is not None:
            await self.readonly_engine.dispose()
        if self._local_db is not None:
            self._local_db.close()


def parse_postgres_plan(root_plan: dict[str, Any]) -> dict[str, Any]:
    """Walk a PostgreSQL EXPLAIN (FORMAT JSON) plan tree and extract scan metrics."""
    scan_types: list[str] = []
    seq_scan_tables: list[str] = []
    max_seq_scan_rows = 0

    def walk(node: dict[str, Any]) -> None:
        nonlocal max_seq_scan_rows
        node_type = node.get("Node Type", "")
        if node_type and node_type not in scan_types:
            scan_types.append(node_type)
        if node_type == "Seq Scan":
            rel = node.get("Relation Name", "unknown")
            est_rows = int(node.get("Plan Rows", 0) or 0)
            if rel not in seq_scan_tables:
                seq_scan_tables.append(rel)
            if est_rows > max_seq_scan_rows:
                max_seq_scan_rows = est_rows
        for child in node.get("Plans", []) or []:
            walk(child)

    walk(root_plan)
    return {
        "planner_cost": float(root_plan.get("Total Cost", 0.0) or 0.0),
        "estimated_rows": int(root_plan.get("Plan Rows", 0) or 0),
        "max_seq_scan_rows": max_seq_scan_rows,
        "seq_scan_tables": seq_scan_tables,
        "scan_types": scan_types,
        "primary_scan": scan_types[0] if scan_types else "Unknown",
    }


db_manager = DatabaseManager()
