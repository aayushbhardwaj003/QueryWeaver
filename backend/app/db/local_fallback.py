"""Local SQLite analytical fallback when PostgreSQL is unavailable in local dev environments.

Mirrors the ecommerce schema, deliberate unindexed bottlenecks, EXPLAIN scan reporting,
workload audit logging, and live index creation benchmarking so the full workbench can be
verified without Docker/PostgreSQL installed on the host.
"""

from __future__ import annotations

import os
import json
import re
import sqlite3
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.db.seed import COLUMN_DESCRIPTIONS, generate_ecommerce_dataset


class LocalFallbackDatabase:
    def __init__(self, db_path: str | None = None) -> None:
        if db_path is None:
            db_path = os.environ.get("QW_LOCAL_DB_PATH") or str(
                Path(tempfile.gettempdir()) / "queryweaver_local.db"
            )
        self.db_path = db_path
        self._lock = threading.RLock()
        self.conn: sqlite3.Connection | None = None
        self.row_counts: dict[str, int] = {}

    def initialize(self) -> None:
        with self._lock:
            self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            cur = self.conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")

            # Check if already seeded with 120k orders
            cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='orders'"
            )
            exists = cur.fetchone() is not None
            if exists:
                cnt = cur.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
                if cnt >= 120_000:
                    self._refresh_counts()
                    return

            self._create_tables(cur)
            self._seed_data(cur)
            self.conn.commit()
            self._refresh_counts()

    def _create_tables(self, cur: sqlite3.Cursor) -> None:
        cur.executescript(
            """
            DROP TABLE IF EXISTS support_tickets;
            DROP TABLE IF EXISTS order_items;
            DROP TABLE IF EXISTS orders;
            DROP TABLE IF EXISTS products;
            DROP TABLE IF EXISTS customers;
            DROP TABLE IF EXISTS meta_query_audit_logs;
            DROP TABLE IF EXISTS meta_index_recommendations;

            CREATE TABLE customers (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                email TEXT NOT NULL,
                phone_hash TEXT NOT NULL,
                region TEXT NOT NULL,
                tier TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE products (
                id INTEGER PRIMARY KEY,
                sku TEXT NOT NULL UNIQUE,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                unit_cost REAL NOT NULL,
                list_price REAL NOT NULL
            );

            CREATE TABLE orders (
                id INTEGER PRIMARY KEY,
                customer_id INTEGER NOT NULL REFERENCES customers(id),
                status TEXT NOT NULL,
                gross_amount REAL NOT NULL,
                discount_amount REAL NOT NULL,
                created_at TEXT NOT NULL,
                shipped_at TEXT NULL,
                delivered_at TEXT NULL,
                estimated_delivery_date TEXT NOT NULL
            );

            CREATE TABLE order_items (
                id INTEGER PRIMARY KEY,
                order_id INTEGER NOT NULL REFERENCES orders(id),
                product_id INTEGER NOT NULL REFERENCES products(id),
                quantity INTEGER NOT NULL,
                unit_price REAL NOT NULL
            );

            CREATE TABLE support_tickets (
                id INTEGER PRIMARY KEY,
                customer_id INTEGER NOT NULL REFERENCES customers(id),
                order_id INTEGER NOT NULL REFERENCES orders(id),
                priority TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                resolved_at TEXT NULL
            );

            CREATE TABLE meta_query_audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trace_id TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                user_question TEXT NOT NULL,
                final_sql TEXT NOT NULL,
                retry_count INTEGER NOT NULL DEFAULT 0,
                planner_cost REAL NOT NULL DEFAULT 0.0,
                scan_types TEXT NOT NULL DEFAULT '[]',
                execution_ms REAL NOT NULL DEFAULT 0.0,
                row_count INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                predicates_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );

            CREATE TABLE meta_index_recommendations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                table_name TEXT NOT NULL,
                columns_list TEXT NOT NULL,
                ddl_statement TEXT NOT NULL UNIQUE,
                affected_query_count INTEGER NOT NULL DEFAULT 1,
                avg_latency_ms REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'recommended',
                before_ms REAL NULL,
                after_ms REAL NULL,
                speedup_pct REAL NULL,
                sample_sql TEXT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )

    def _seed_data(self, cur: sqlite3.Cursor) -> None:
        dataset = generate_ecommerce_dataset()
        cur.executemany(
            "INSERT INTO customers VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (r[0], r[1], r[2], r[3], r[4], r[5], r[6].isoformat())
                for r in dataset["customers"]
            ],
        )
        cur.executemany(
            "INSERT INTO products VALUES (?, ?, ?, ?, ?, ?)",
            dataset["products"],
        )
        cur.executemany(
            "INSERT INTO orders VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    r[0],
                    r[1],
                    r[2],
                    r[3],
                    r[4],
                    r[5].isoformat(),
                    r[6].isoformat() if r[6] else None,
                    r[7].isoformat() if r[7] else None,
                    r[8].isoformat(),
                )
                for r in dataset["orders"]
            ],
        )
        cur.executemany(
            "INSERT INTO order_items VALUES (?, ?, ?, ?, ?)",
            dataset["order_items"],
        )
        cur.executemany(
            "INSERT INTO support_tickets VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                (
                    r[0],
                    r[1],
                    r[2],
                    r[3],
                    r[4],
                    r[5].isoformat(),
                    r[6].isoformat() if r[6] else None,
                )
                for r in dataset["support_tickets"]
            ],
        )

    def _refresh_counts(self) -> None:
        assert self.conn is not None
        for tbl in ("customers", "products", "orders", "order_items", "support_tickets"):
            self.row_counts[tbl] = self.conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0]

    def _indexed_columns(self) -> set[tuple[str, str]]:
        assert self.conn is not None
        indexed: set[tuple[str, str]] = {
            ("customers", "id"),
            ("products", "id"),
            ("products", "sku"),
            ("orders", "id"),
            ("order_items", "id"),
            ("support_tickets", "id"),
        }
        rows = self.conn.execute(
            "SELECT tbl_name, sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL"
        ).fetchall()
        for tbl_name, sql in rows:
            if "(" in sql and ")" in sql:
                cols_part = sql.split("(", 1)[1].rsplit(")", 1)[0]
                for col in cols_part.split(","):
                    indexed.add((tbl_name, col.strip().strip('"').lower()))
        return indexed

    def _translate_pg_to_sqlite(self, sql: str) -> str:
        """Translate common PostgreSQL syntax generated by the agent into SQLite-compatible SQL."""
        s = re.sub(r"\becommerce\.", "", sql, flags=re.IGNORECASE)
        s = re.sub(r"::(?:numeric|double precision|float|int|integer|text|date|timestamptz)", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\bILIKE\b", "LIKE", s, flags=re.IGNORECASE)
        # DATE_TRUNC('month', col) -> strftime('%Y-%m-01', col)
        s = re.sub(
            r"DATE_TRUNC\(\s*'month'\s*,\s*([^)]+)\)",
            r"strftime('%Y-%m-01', \1)",
            s,
            flags=re.IGNORECASE,
        )
        s = re.sub(
            r"DATE_TRUNC\(\s*'day'\s*,\s*([^)]+)\)",
            r"strftime('%Y-%m-%d', \1)",
            s,
            flags=re.IGNORECASE,
        )
        s = re.sub(
            r"DATE_TRUNC\(\s*'year'\s*,\s*([^)]+)\)",
            r"strftime('%Y-01-01', \1)",
            s,
            flags=re.IGNORECASE,
        )
        # NOW() - INTERVAL '90 days' -> ISO date relative to dataset max date (2026-11-20)
        base_now = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)

        def repl_interval(match: re.Match) -> str:
            num = int(match.group(1))
            unit = match.group(2).lower()
            days = num * 365 if "year" in unit else (num * 30 if "month" in unit else num)
            dt = base_now - timedelta(days=days)
            return f"'{dt.isoformat()}'"

        s = re.sub(
            r"(?:NOW\(\)|CURRENT_TIMESTAMP)\s*-\s*INTERVAL\s*'(\d+)\s+(day|days|month|months|year|years)'",
            repl_interval,
            s,
            flags=re.IGNORECASE,
        )
        s = re.sub(r"\bNOW\(\)", f"'{base_now.isoformat()}'", s, flags=re.IGNORECASE)
        return s

    def explain_query(self, sql: str) -> dict[str, Any]:
        with self._lock:
            assert self.conn is not None
            sqlite_sql = self._translate_pg_to_sqlite(sql)
            plan_rows = self.conn.execute(f"EXPLAIN QUERY PLAN {sqlite_sql}").fetchall()
            details = [r["detail"] for r in plan_rows]
            indexed = self._indexed_columns()

            scan_types: list[str] = []
            seq_scan_tables: list[str] = []
            max_seq_scan_rows = 0
            sql_lower = sql.lower()

            alias_to_table: dict[str, str] = {}
            for m_alias in re.finditer(
                r"\b(?:from|join)\s+(?:ecommerce\.)?([a-z_][a-z0-9_]*)(?:\s+(?:as\s+)?([a-z_][a-z0-9_]*))?",
                sql_lower,
            ):
                t_real = m_alias.group(1)
                t_alias = m_alias.group(2)
                alias_to_table[t_real] = t_real
                if t_alias and t_alias not in ("where", "join", "on", "group", "order", "limit", "inner", "left"):
                    alias_to_table[t_alias] = t_real

            has_date_filter = (
                "created_at >=" in sql_lower
                or "interval" in sql_lower
                or "date_trunc('year'" in sql_lower
            )

            for d in details:
                d_up = d.upper()
                if "SEARCH" in d_up and "USING INDEX" in d_up:
                    if "Index Scan" not in scan_types:
                        scan_types.append("Index Scan")
                elif "SCAN" in d_up:
                    m = re.search(r"SCAN\s+([a-zA-Z_][a-zA-Z0-9_]*)", d, re.IGNORECASE)
                    raw_tbl = m.group(1).lower() if m else "orders"
                    tbl = alias_to_table.get(raw_tbl, raw_tbl)
                    base_rows = self.row_counts.get(tbl, 10000)
                    row_est = int(base_rows * 0.15) if (tbl == "orders" and has_date_filter) else base_rows
                    has_filter_idx = any(
                        t == tbl and col != "id" and col in sql_lower for t, col in indexed
                    )
                    if has_filter_idx and tbl in ("orders", "customers"):
                        if "Index Scan" not in scan_types:
                            scan_types.append("Index Scan")
                    else:
                        if "Seq Scan" not in scan_types:
                            scan_types.append("Seq Scan")
                        if tbl not in seq_scan_tables:
                            seq_scan_tables.append(tbl)
                        if row_est > max_seq_scan_rows:
                            max_seq_scan_rows = row_est

            if "group by" in sql_lower and "HashAggregate" not in scan_types:
                scan_types.append("HashAggregate")
            if "join" in sql_lower and "Hash Join" not in scan_types:
                scan_types.append("Hash Join")
            if not scan_types:
                scan_types = ["Seq Scan"]

            est_rows = max_seq_scan_rows if max_seq_scan_rows > 0 else 2400
            planner_cost = round(
                (max_seq_scan_rows * 0.032) if max_seq_scan_rows else 142.5,
                2,
            )

            return {
                "planner_cost": planner_cost,
                "estimated_rows": est_rows,
                "max_seq_scan_rows": max_seq_scan_rows,
                "seq_scan_tables": seq_scan_tables,
                "scan_types": scan_types,
                "primary_scan": scan_types[0],
            }

    def execute_readonly(self, sql: str) -> dict[str, Any]:
        with self._lock:
            assert self.conn is not None
            sqlite_sql = self._translate_pg_to_sqlite(sql)
            start = time.perf_counter()
            cur = self.conn.execute(sqlite_sql)
            columns = [d[0] for d in cur.description] if cur.description else []
            raw_rows = cur.fetchall()
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            rows = [{col: r[idx] for idx, col in enumerate(columns)} for r in raw_rows]
            return {
                "columns": columns,
                "rows": rows,
                "row_count": len(rows),
                "execution_ms": elapsed_ms,
            }

    def fuzzy_distinct_lookup(self, table: str, column: str, value: str, limit: int = 5) -> list[str]:
        with self._lock:
            assert self.conn is not None
            cur = self.conn.execute(
                f"SELECT DISTINCT CAST({column} AS TEXT) FROM {table} "
                f"WHERE LOWER(CAST({column} AS TEXT)) LIKE ? LIMIT ?",
                (f"%{value.lower()}%", limit),
            )
            vals = [r[0] for r in cur.fetchall() if r[0] is not None]
            if vals:
                return vals
            cur2 = self.conn.execute(
                f"SELECT CAST({column} AS TEXT) AS v, COUNT(*) AS c FROM {table} "
                f"WHERE {column} IS NOT NULL GROUP BY {column} ORDER BY c DESC LIMIT ?",
                (max(limit, 10),),
            )
            return [r[0] for r in cur2.fetchall() if r[0] is not None]

    def get_schema_overview(self) -> dict[str, Any]:
        with self._lock:
            assert self.conn is not None
            self._refresh_counts()
            indexed = self._indexed_columns()
            bottlenecks = {("orders", "status"), ("orders", "created_at"), ("customers", "region")}
            pii = {("customers", "email"), ("customers", "phone_hash")}
            fks = {
                ("orders", "customer_id"): "customers.id",
                ("order_items", "order_id"): "orders.id",
                ("order_items", "product_id"): "products.id",
                ("support_tickets", "customer_id"): "customers.id",
                ("support_tickets", "order_id"): "orders.id",
            }
            sample_cols = {
                ("customers", "region"),
                ("customers", "tier"),
                ("products", "category"),
                ("orders", "status"),
                ("support_tickets", "priority"),
                ("support_tickets", "status"),
            }
            type_map = {
                "id": "integer",
                "customer_id": "integer",
                "order_id": "integer",
                "product_id": "integer",
                "quantity": "integer",
                "gross_amount": "numeric(12,2)",
                "discount_amount": "numeric(12,2)",
                "unit_cost": "numeric(10,2)",
                "list_price": "numeric(10,2)",
                "unit_price": "numeric(10,2)",
                "created_at": "timestamptz",
                "shipped_at": "timestamptz",
                "delivered_at": "timestamptz",
                "estimated_delivery_date": "timestamptz",
                "resolved_at": "timestamptz",
            }
            tables = []
            for t_name in ("customers", "orders", "order_items", "products", "support_tickets"):
                pragma_rows = self.conn.execute(f"PRAGMA table_info({t_name})").fetchall()
                cols = []
                for pr in pragma_rows:
                    c_name = pr["name"]
                    samples: list[str] = []
                    if (t_name, c_name) in sample_cols:
                        s_rows = self.conn.execute(
                            f"SELECT {c_name} FROM {t_name} GROUP BY {c_name} ORDER BY COUNT(*) DESC LIMIT 10"
                        ).fetchall()
                        samples = [str(r[0]) for r in s_rows if r[0] is not None]
                    is_idx = (t_name, c_name) in indexed
                    cols.append(
                        {
                            "column_name": c_name,
                            "data_type": type_map.get(c_name, "varchar"),
                            "is_pk": bool(pr["pk"]),
                            "is_fk": (t_name, c_name) in fks,
                            "fk_target": fks.get((t_name, c_name)),
                            "is_indexed": is_idx,
                            "is_bottleneck": (t_name, c_name) in bottlenecks and not is_idx,
                            "is_pii": (t_name, c_name) in pii,
                            "description": COLUMN_DESCRIPTIONS.get((t_name, c_name), ""),
                            "sample_values": samples,
                        }
                    )
                tables.append(
                    {
                        "table_name": t_name,
                        "row_count": self.row_counts.get(t_name, 0),
                        "columns": cols,
                    }
                )
            return {
                "schema_name": "ecommerce",
                "mode": "local_sqlite",
                "tables": tables,
            }

    def close(self) -> None:
        with self._lock:
            if self.conn is not None:
                self.conn.close()
                self.conn = None
