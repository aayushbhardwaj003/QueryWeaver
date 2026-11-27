"""Schema introspection, pgvector catalog indexing, and NetworkX FK shortest-path join closure."""

from __future__ import annotations

import asyncio
import json
import math
from typing import Any

import networkx as nx
from sqlalchemy import text

from app.config import deterministic_embedding, get_embedding
from app.db.connection import DatabaseManager
from app.db.seed import COLUMN_DESCRIPTIONS

# Deliberate initial bottlenecks flagged in UI until secondary indexes exist
BOTTLENECK_COLUMNS = {
    ("orders", "status"),
    ("orders", "created_at"),
    ("customers", "region"),
}

CATEGORICAL_SAMPLE_COLUMNS = {
    ("customers", "region"),
    ("customers", "tier"),
    ("products", "category"),
    ("orders", "status"),
    ("support_tickets", "priority"),
    ("support_tickets", "status"),
}

SENSITIVE_PII_COLUMNS = {
    ("customers", "email"),
    ("customers", "phone_hash"),
}


async def sync_schema_catalog(db: DatabaseManager) -> dict[str, Any]:
    """Introspect ecommerce tables, PKs, FKs, row counts, indexes, sample values, and pgvector embeddings."""
    if db.mode == "local_sqlite":
        assert db._local_db is not None
        return await asyncio.to_thread(db._local_db.get_schema_overview)

    async with db.admin_session() as session:
        cols_res = await session.execute(
            text(
                """
                SELECT c.table_name, c.column_name, c.data_type
                FROM information_schema.columns c
                WHERE c.table_schema = 'ecommerce'
                ORDER BY c.table_name, c.ordinal_position
                """
            )
        )
        raw_columns = cols_res.fetchall()

        pk_res = await session.execute(
            text(
                """
                SELECT tc.table_name, kcu.column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                 AND tc.table_schema = kcu.table_schema
                WHERE tc.table_schema = 'ecommerce'
                  AND tc.constraint_type = 'PRIMARY KEY'
                """
            )
        )
        pk_set = {(r[0], r[1]) for r in pk_res.fetchall()}

        fk_res = await session.execute(
            text(
                """
                SELECT
                    kcu.table_name,
                    kcu.column_name,
                    ccu.table_name AS foreign_table_name,
                    ccu.column_name AS foreign_column_name
                FROM information_schema.table_constraints tc
                JOIN information_schema.key_column_usage kcu
                  ON tc.constraint_name = kcu.constraint_name
                 AND tc.table_schema = kcu.table_schema
                JOIN information_schema.constraint_column_usage ccu
                  ON ccu.constraint_name = tc.constraint_name
                 AND ccu.table_schema = tc.table_schema
                WHERE tc.table_schema = 'ecommerce'
                  AND tc.constraint_type = 'FOREIGN KEY'
                """
            )
        )
        fk_map = {(r[0], r[1]): f"{r[2]}.{r[3]}" for r in fk_res.fetchall()}

        idx_res = await session.execute(
            text(
                """
                SELECT tablename, indexdef
                FROM pg_indexes
                WHERE schemaname = 'ecommerce'
                """
            )
        )
        indexed_columns: set[tuple[str, str]] = set()
        for t_name, idx_def in idx_res.fetchall():
            # Extract columns inside parentheses in indexdef
            if "(" in idx_def and ")" in idx_def:
                cols_part = idx_def.split("(", 1)[1].rsplit(")", 1)[0]
                for col_expr in cols_part.split(","):
                    col_clean = col_expr.strip().strip('"').split()[0]
                    indexed_columns.add((t_name, col_clean))

        for t_name, col_name, data_type in raw_columns:
            samples: list[str] = []
            if (t_name, col_name) in CATEGORICAL_SAMPLE_COLUMNS:
                s_res = await session.execute(
                    text(
                        f"SELECT CAST({col_name} AS TEXT) FROM ecommerce.{t_name} "
                        f"WHERE {col_name} IS NOT NULL GROUP BY {col_name} "
                        f"ORDER BY COUNT(*) DESC LIMIT 10"
                    )
                )
                samples = [r[0] for r in s_res.fetchall()]

            desc = COLUMN_DESCRIPTIONS.get(
                (t_name, col_name),
                f"Column {col_name} ({data_type}) on table {t_name}.",
            )
            embed_text = f"table {t_name} column {col_name} type {data_type}. {desc} values: {' '.join(samples)}"
            vec = await get_embedding(embed_text)
            vec_literal = "[" + ",".join(str(x) for x in vec) + "]"

            await session.execute(
                text(
                    """
                    INSERT INTO queryweaver_meta.schema_catalog
                        (table_name, column_name, data_type, is_pk, is_fk, fk_target, business_description, sample_values, embedding)
                    VALUES
                        (:table_name, :column_name, :data_type, :is_pk, :is_fk, :fk_target, :desc, CAST(:samples AS jsonb), CAST(:vec AS vector))
                    ON CONFLICT (table_name, column_name)
                    DO UPDATE SET
                        data_type = EXCLUDED.data_type,
                        is_pk = EXCLUDED.is_pk,
                        is_fk = EXCLUDED.is_fk,
                        fk_target = EXCLUDED.fk_target,
                        business_description = EXCLUDED.business_description,
                        sample_values = EXCLUDED.sample_values,
                        embedding = EXCLUDED.embedding
                    """
                ),
                {
                    "table_name": t_name,
                    "column_name": col_name,
                    "data_type": data_type,
                    "is_pk": (t_name, col_name) in pk_set,
                    "is_fk": (t_name, col_name) in fk_map,
                    "fk_target": fk_map.get((t_name, col_name)),
                    "desc": desc,
                    "samples": json.dumps(samples),
                    "vec": vec_literal,
                },
            )

        await session.commit()

    return await get_schema_overview(db)


async def get_schema_overview(db: DatabaseManager) -> dict[str, Any]:
    """Return structured tables, columns, row counts, FKs, and unindexed bottleneck flags."""
    if db.mode == "local_sqlite":
        assert db._local_db is not None
        return await asyncio.to_thread(db._local_db.get_schema_overview)

    async with db.admin_session() as session:
        idx_res = await session.execute(
            text("SELECT tablename, indexdef FROM pg_indexes WHERE schemaname = 'ecommerce'")
        )
        indexed_columns: set[tuple[str, str]] = set()
        for t_name, idx_def in idx_res.fetchall():
            if "(" in idx_def and ")" in idx_def:
                cols_part = idx_def.split("(", 1)[1].rsplit(")", 1)[0]
                for col_expr in cols_part.split(","):
                    col_clean = col_expr.strip().strip('"').split()[0]
                    indexed_columns.add((t_name, col_clean))

        cat_res = await session.execute(
            text(
                """
                SELECT table_name, column_name, data_type, is_pk, is_fk, fk_target, business_description, sample_values
                FROM queryweaver_meta.schema_catalog
                ORDER BY table_name, id
                """
            )
        )
        rows = cat_res.fetchall()
        if not rows:
            return await sync_schema_catalog(db)

        tables_map: dict[str, dict[str, Any]] = {}
        for t_name, col_name, dtype, is_pk, is_fk, fk_target, desc, samples in rows:
            if t_name not in tables_map:
                cnt_res = await session.execute(text(f"SELECT COUNT(*) FROM ecommerce.{t_name}"))
                row_count = int(cnt_res.scalar_one())
                tables_map[t_name] = {
                    "table_name": t_name,
                    "row_count": row_count,
                    "columns": [],
                }
            is_indexed = (t_name, col_name) in indexed_columns
            is_bottleneck = (t_name, col_name) in BOTTLENECK_COLUMNS and not is_indexed
            tables_map[t_name]["columns"].append(
                {
                    "column_name": col_name,
                    "data_type": dtype,
                    "is_pk": bool(is_pk),
                    "is_fk": bool(is_fk),
                    "fk_target": fk_target,
                    "is_indexed": is_indexed,
                    "is_bottleneck": is_bottleneck,
                    "is_pii": (t_name, col_name) in SENSITIVE_PII_COLUMNS,
                    "description": desc,
                    "sample_values": samples if isinstance(samples, list) else json.loads(samples or "[]"),
                }
            )

        ordered_names = ["customers", "orders", "order_items", "products", "support_tickets"]
        tables = [tables_map[n] for n in ordered_names if n in tables_map] + [
            v for k, v in tables_map.items() if k not in ordered_names
        ]
        return {
            "schema_name": "ecommerce",
            "mode": db.mode,
            "tables": tables,
        }


def compute_fk_join_closure(
    candidate_tables: list[str],
    all_tables_meta: list[dict[str, Any]],
) -> tuple[list[str], list[str]]:
    """Use NetworkX shortest paths over FK edges to include bridge tables and emit join hints."""
    graph = nx.Graph()
    fk_edges: dict[tuple[str, str], str] = {}

    for tbl in all_tables_meta:
        t_name = tbl["table_name"]
        graph.add_node(t_name)
        for col in tbl["columns"]:
            if col.get("is_fk") and col.get("fk_target"):
                target_table, target_col = col["fk_target"].split(".", 1)
                graph.add_edge(t_name, target_table)
                edge_desc = f"{t_name}.{col['column_name']} = {target_table}.{target_col}"
                fk_edges[(t_name, target_table)] = edge_desc
                fk_edges[(target_table, t_name)] = edge_desc

    valid_candidates = [t for t in candidate_tables if t in graph]
    if not valid_candidates:
        valid_candidates = ["orders"]

    included: list[str] = list(dict.fromkeys(valid_candidates))
    join_hints: list[str] = []

    if len(valid_candidates) >= 2:
        anchor = valid_candidates[0]
        for target in valid_candidates[1:]:
            try:
                path = nx.shortest_path(graph, source=anchor, target=target)
                for node in path:
                    if node not in included:
                        included.append(node)
                for a, b in zip(path, path[1:]):
                    hint = fk_edges.get((a, b))
                    if hint and hint not in join_hints:
                        join_hints.append(hint)
            except nx.NetworkXNoPath:
                continue

    return included, join_hints


def _cosine_sim(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


async def link_schema_for_question(db: DatabaseManager, question: str) -> dict[str, Any]:
    """Hybrid pgvector/lexical search + NetworkX FK closure + categorical sample attachment."""
    overview = await get_schema_overview(db)
    tables_meta = overview["tables"]
    q_lower = question.lower()

    # Score tables via pgvector similarity (when postgres) or embedding + keyword hybrid
    table_scores: dict[str, float] = {t["table_name"]: 0.0 for t in tables_meta}

    if db.mode == "postgres":
        try:
            q_vec = await get_embedding(question)
            vec_literal = "[" + ",".join(str(x) for x in q_vec) + "]"
            async with db.admin_session() as session:
                res = await session.execute(
                    text(
                        """
                        SELECT table_name, column_name, 1 - (embedding <=> CAST(:qvec AS vector)) AS score
                        FROM queryweaver_meta.schema_catalog
                        WHERE embedding IS NOT NULL
                        ORDER BY embedding <=> CAST(:qvec AS vector)
                        LIMIT 15
                        """
                    ),
                    {"qvec": vec_literal},
                )
                for t_name, _col, score in res.fetchall():
                    table_scores[t_name] = max(table_scores.get(t_name, 0.0), float(score or 0.0))
        except Exception:
            pass
    else:
        q_vec = deterministic_embedding(question, dims=1536)
        for tbl in tables_meta:
            t_name = tbl["table_name"]
            for col in tbl["columns"]:
                c_text = f"{t_name} {col['column_name']} {col['description']} {' '.join(col['sample_values'])}"
                sim = _cosine_sim(q_vec, deterministic_embedding(c_text, dims=1536))
                table_scores[t_name] = max(table_scores[t_name], sim)

    # Keyword reinforcement for reliable hybrid linking
    keyword_boosts = {
        "customers": ["customer", "client", "region", "tier", "email", "phone", "buyer", "us", "europe"],
        "orders": ["order", "revenue", "sales", "amount", "discount", "quarter", "month", "shipped", "delivered", "delayed", "status", "completed"],
        "order_items": ["item", "quantity", "units", "line item", "product", "sku", "sold"],
        "products": ["product", "sku", "category", "price", "cost", "margin"],
        "support_tickets": ["ticket", "support", "priority", "resolved", "issue", "complaint"],
    }
    for t_name, kws in keyword_boosts.items():
        hits = sum(1 for kw in kws if kw in q_lower)
        if hits:
            table_scores[t_name] = table_scores.get(t_name, 0.0) + 0.35 * hits

    ranked = sorted(table_scores.items(), key=lambda x: x[1], reverse=True)
    candidates = [t for t, sc in ranked if sc > 0.3][:3]
    if not candidates:
        candidates = [ranked[0][0]] if ranked else ["orders"]

    linked_tables, join_hints = compute_fk_join_closure(candidates, tables_meta)

    # Build pruned DDL and sample values
    ddl_lines: list[str] = []
    sample_values: dict[str, list[str]] = {}
    table_lookup = {t["table_name"]: t for t in tables_meta}

    for t_name in linked_tables:
        tbl = table_lookup.get(t_name)
        if not tbl:
            continue
        col_defs = []
        for col in tbl["columns"]:
            flags = []
            if col["is_pk"]:
                flags.append("PK")
            if col["is_fk"]:
                flags.append(f"FK -> {col['fk_target']}")
            if col["is_pii"]:
                flags.append("RESTRICTED_PII")
            flag_str = f" -- {', '.join(flags)}" if flags else ""
            col_defs.append(f"    {col['column_name']} {col['data_type']}{flag_str}")
            if col["sample_values"]:
                sample_values[f"{t_name}.{col['column_name']}"] = col["sample_values"]
        ddl_lines.append(f"CREATE TABLE ecommerce.{t_name} (\n" + ",\n".join(col_defs) + "\n);")

    return {
        "linked_tables": linked_tables,
        "join_hints": join_hints,
        "pruned_ddl": "\n\n".join(ddl_lines),
        "sample_values": sample_values,
        "schema_overview": overview,
    }
