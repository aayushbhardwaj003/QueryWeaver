# QueryWeaver

**Stateful Self-Correcting Text-to-SQL & Query Optimization Workbench**

QueryWeaver translates natural-language analytics questions into safe, verified, performant PostgreSQL queries. Rather than running a single-shot LLM prompt against a database, QueryWeaver orchestrates a **cyclic LangGraph state machine** backed by **PostgreSQL checkpointing (`AsyncPostgresSaver`)**, **mid-execution Human-in-the-Loop (HITL) interrupts**, **SQLGlot AST security guardrails**, **pre-execution `EXPLAIN (FORMAT JSON)` cost gates**, **zero-row value-grounding self-correction**, and a **workload-driven Index Advisor**.

---

## Table of Contents

1. [Architecture Overview](#architecture-overview)
2. [LangGraph Cyclic Pipeline & HITL](#langgraph-cyclic-pipeline--hitl)
3. [Security & Execution Guardrails](#security--execution-guardrails)
4. [Database Schema & Benchmark Dataset](#database-schema--benchmark-dataset)
5. [Workload-Driven Index Advisor](#workload-driven-index-advisor)
6. [3-Pane Workbench UI & Demo Scenarios](#3-pane-workbench-ui--demo-scenarios)
7. [API & SSE Event Reference](#api--sse-event-reference)
8. [Repository Structure](#repository-structure)
9. [Quickstart](#quickstart)
10. [Configuration](#configuration)
11. [Testing](#testing)

---

## Architecture Overview

```text
┌──────────────────────────────────────────────────────────────────────────────┐
│                     React 18 + TypeScript + Tailwind UI                      │
│   SchemaSidebar (260px)  │  QueryWorkbench + Recharts  │  AgentInspector     │
└──────────────┬───────────────────────────▲────────────────────────┬──────────┘
               │ POST /query/stream        │ SSE events             │ POST /resume
               ▼                           │                        ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                          FastAPI Backend (app/main.py)                       │
│     • Async SSE streaming (node_update, clarification_required, sql_ready)   │
│     • Schema introspection & pgvector sync                                   │
│     • Workload Index Advisor & EXPLAIN ANALYZE benchmarker                   │
└──────────────┬────────────────────────────────────────────────────┬──────────┘
               │                                                    │
               ▼                                                    ▼
┌────────────────────────────────────┐    ┌────────────────────────────────────┐
│    LangGraph StateGraph Pipeline   │    │     PostgreSQL 16 + pgvector       │
│  • AsyncPostgresSaver checkpoints  │◄──►│  • ecommerce (456k seeded rows)    │
│  • SQLGlot AST guardrail           │    │  • queryweaver_meta (catalog/logs) │
│  • NetworkX FK shortest-path join  │    │  • qw_readonly role (5s timeout)   │
└────────────────────────────────────┘    └────────────────────────────────────┘
```

---

## LangGraph Cyclic Pipeline & HITL

QueryWeaver compiles a cyclic `StateGraph` (`backend/app/agent/graph.py`) persisted via `AsyncPostgresSaver` so execution can suspend at mid-flight `interrupt()` gates and resume across separate HTTP requests using `Command(resume=answer)`:

```text
[User Question]
       │
       ▼
┌─────────────────────┐
│ 1. schema_linker    │  Hybrid pgvector similarity + keyword boost + NetworkX FK shortest paths
└──────────┬──────────┘
           ▼
┌─────────────────────┐   Ambiguous?    ┌──────────────────────────────────────────┐
│ 2. ambiguity_gate   │ ──(interrupt)──►│ Pause & stream ClarificationCard + chips │
└──────────┬──────────┘                 └────────────────────┬─────────────────────┘
           │ Clear / Resumed                                 │ Command(resume=answer)
           ▼                                                 │
┌─────────────────────┐ ◄────────────────────────────────────┘
│ 3. sql_generator    │  Generates PostgreSQL SQL from pruned DDL, FKs & sample values
└──────────┬──────────┘
           ▼
┌─────────────────────┐
│ 4. ast_guardrail    │  SQLGlot AST check: SELECT-only, PII blocklist, LIMIT 500 injection
└──────────┬──────────┘  (Accidental violation -> self_corrector; explicit policy probe -> block)
           ▼
┌─────────────────────┐   Seq Scan >80k ┌──────────────────────────────────────────┐
│ 5. cost_plan_gate   │ ──(interrupt)──►│ Pause & offer date filter or full scan   │
└──────────┬──────────┘                 └────────────────────┬─────────────────────┘
           │ Approved / Low Cost                             │ Command(resume=choice)
           ▼                                                 │
┌─────────────────────┐ ◄────────────────────────────────────┘ (Date filter routes to sql_generator)
│ 6. safe_executor    │  Executes on qw_readonly pool (5000ms statement_timeout)
└──────────┬──────────┘  (DB error OR 0 rows -> self_corrector, max 3 retries)
           ▼
┌─────────────────────┐
│ 7. workload_logger  │  Logs predicates, cost & latency -> updates Index Advisor
└─────────────────────┘
```

### Key Node Responsibilities (`backend/app/agent/nodes.py`)

- **`schema_linker`:** Queries `queryweaver_meta.schema_catalog` (`pgvector` cosine distance `<=>`) combined with domain keyword reinforcement, then runs **NetworkX** `nx.shortest_path` over the foreign-key graph to include required bridge tables (e.g., `orders` when connecting `customers` and `order_items`). Attaches categorical sample values for columns like `orders.status` and `customers.region`.
- **`ambiguity_gate` (Interrupt #1):** Detects unresolved metric ambiguity (e.g., *"top 10 customers"* → `Total Net Revenue` vs `Total Order Count` vs `Average Order Value`) or temporal/SLA ambiguity (e.g., *"delayed orders"* → `delivered_at > estimated_delivery_date` vs `shipped_at - created_at > 3 days`). Suspends via `interrupt(...)` and resumes directly into `sql_generator` without re-running `schema_linker`.
- **`cost_and_plan_gate` (Interrupt #2):** Runs `EXPLAIN (FORMAT JSON)` prior to execution. When a `Seq Scan` node exceeds `SEQ_SCAN_ROW_THRESHOLD` (`80,000` estimated rows), execution suspends to let the user choose `"Filter to Last 90 Days"`, `"Filter to Year-to-Date"` (routing back to `sql_generator`), or `"Run Full Historical Scan"`.
- **`safe_executor` & `self_corrector`:**
  - Executes validated SQL on the `qw_readonly` connection pool.
  - On PostgreSQL syntax/column errors, passes the exact error and pruned DDL to `self_corrector` (up to `max_retries = 3`).
  - On **0-row results**, parses `WHERE` string predicates via SQLGlot, executes `fuzzy_distinct_lookup` (`ILIKE` + top distinct values), and passes verified values back to `self_corrector` (e.g., automatically rewriting `c.region = 'US'` to `c.region = 'North America'`).

---

## Security & Execution Guardrails

Defense-in-depth combines deterministic AST validation with database-level role isolation:

1. **SQLGlot AST Policy Engine (`backend/app/security/ast_guardrail.py`):**
   - Parses with `sqlglot.parse(..., read="postgres")` and rejects multi-statement payloads.
   - Walks every node in the root AST, CTEs (`WITH`), and subqueries to enforce a strict `SELECT` / `UNION` allowlist—blocking `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `TRUNCATE`, `COPY`, `GRANT`, `SET`, `MERGE`, and `Command` nodes.
   - Blocks dangerous PostgreSQL functions (`pg_sleep`, `pg_terminate_backend`, `pg_read_file`, `dblink`, `lo_import`, etc.).
   - Restricts table access strictly to the `ecommerce` allowlist (`customers`, `products`, `orders`, `order_items`, `support_tickets`), blocking `queryweaver_meta`, `pg_catalog`, and `information_schema`.
   - Enforces the PII column blocklist (`customers.email`, `customers.phone_hash`, and `SELECT *` on `customers`).
   - Programmatically injects `LIMIT 500` on outer `SELECT` / `UNION` queries when no `LIMIT` or top-level ungrouped aggregate is present.

2. **Database Role Isolation (`backend/app/db/connection.py` & `seed.py`):**
   - Executes all user queries under a dedicated `qw_readonly` PostgreSQL role granted only `USAGE` on `ecommerce` and `SELECT` on `ecommerce` tables (`REVOKE ALL ON SCHEMA queryweaver_meta FROM PUBLIC, qw_readonly`).
   - Enforces `SET LOCAL statement_timeout = '5000ms'` and `search_path = ecommerce, public` on every read-only session.

---

## Database Schema & Benchmark Dataset

The seed script (`backend/app/db/seed.py`) populates two isolated PostgreSQL schemas with **456,000 rows**:

### `ecommerce` (Target Analytics Schema)

| Table | Rows | Key Columns |
| :--- | ---: | :--- |
| `customers` | 10,000 | `id` (PK), `name`, `email` *(PII blocked)*, `phone_hash` *(PII blocked)*, `region` *(unindexed)*, `tier`, `created_at` |
| `products` | 1,000 | `id` (PK), `sku` (UNIQUE), `name`, `category`, `unit_cost`, `list_price` |
| `orders` | 120,000 | `id` (PK), `customer_id` (FK), `status` *(unindexed)*, `gross_amount`, `discount_amount`, `created_at` *(unindexed)*, `shipped_at`, `delivered_at`, `estimated_delivery_date` |
| `order_items` | 300,000 | `id` (PK), `order_id` (FK), `product_id` (FK), `quantity`, `unit_price` |
| `support_tickets` | 25,000 | `id` (PK), `customer_id` (FK), `order_id` (FK), `priority`, `status`, `created_at`, `resolved_at` |

> **Intentional Performance Bottlenecks:** Secondary indexes on `orders.status`, `orders.created_at`, and `customers.region` are deliberately omitted at seed time so `EXPLAIN (FORMAT JSON)` surfaces real `Seq Scan` warnings and measurable speedups once indexed via the Index Advisor.

### `queryweaver_meta` (System Metadata Schema)

- `schema_catalog`: Stores column metadata, PK/FK relationships, business descriptions, categorical sample values, and `vector(1536)` embeddings.
- `query_audit_logs`: Records `trace_id`, `thread_id`, `user_question`, `final_sql`, `retry_count`, `planner_cost`, `scan_types`, `execution_ms`, `row_count`, `status`, and normalized `predicates_json`.
- `index_recommendations`: Tracks candidate `CREATE INDEX CONCURRENTLY` DDL statements, affected query counts, average latency, and before/after benchmark telemetry.

---

## Workload-Driven Index Advisor

`backend/app/advisor/index_advisor.py` extracts `WHERE` and `JOIN` predicate columns from executed ASTs and tracks tables experiencing sequential scans or high latency.

From the **Index Advisor** modal in the UI (or `POST /api/v1/advisor/benchmark-apply`):
1. Runs `EXPLAIN (ANALYZE, FORMAT JSON)` on the representative slow query before creating the index.
2. Executes `CREATE INDEX CONCURRENTLY IF NOT EXISTS ...` (using `AUTOCOMMIT` outside a transaction block in PostgreSQL) followed by `ANALYZE`.
3. Re-runs `EXPLAIN (ANALYZE, FORMAT JSON)` and returns `{ before_ms, after_ms, speedup_pct, plan_change }`.
4. Refreshes `schema_catalog` so unindexed bottleneck badges clear in the Schema Explorer.

---

## 3-Pane Workbench UI & Demo Scenarios

Built with **React 18, TypeScript, Vite, Tailwind CSS, Lucide Icons, and Recharts**:

- **Left Pane (`SchemaSidebar`):** Collapsible table/column tree with `PK`/`FK`/`PII` indicators, row counts, amber `!` badges on unindexed bottleneck columns, and **4 one-click Demo Scenarios**:
  1. **Ambiguous Query (HITL #1):** `"Show our top 10 customers last quarter"` → pauses for metric selection (`Total Net Revenue`, `Total Order Count`, `Average Order Value`).
  2. **Heavy Scan Query (HITL #2):** `"Aggregate monthly order count by status across all years"` → pauses at `Cost & Sequential Scan Gate` (~120,000 rows).
  3. **Blocked PII / DDL (AST Block):** `"Show all customer emails and phone hashes"` → blocked with `[PII_BLOCKED]` and `AST POLICY BLOCKED` badge.
  4. **Zero-Row Repair (Value Grounding):** `"Total revenue for completed orders in region 'US'"` → returns 0 rows initially, discovers `'North America'` via fuzzy lookup, and auto-repairs.
- **Center Pane (`QueryWorkbench` + `ClarificationCard` + `ResultVisualizer`):** Conversational analytics stream, inline HITL option chips + custom input, and auto-inferred Recharts `LineChart` / `BarChart` with searchable/sortable Table View and CSV/SQL export.
- **Right Pane (`AgentInspector`):** Live 7-step pipeline trace with per-node latency (`ms`), syntax-formatted SQL with `READ-ONLY AST VERIFIED` / `AST POLICY BLOCKED` badge, collapsible Self-Correction SQL History diff, and `EXPLAIN` Plan Telemetry.

---

## API & SSE Event Reference

| Method & Path | Description |
| :--- | :--- |
| `GET /api/v1/health` | Checks admin DB, `qw_readonly` pool, `pgvector` extension, and active LLM provider |
| `GET /api/v1/schema` | Returns introspected `ecommerce` tables, columns, row counts, and bottleneck flags |
| `POST /api/v1/schema/sync` | Re-introspects `ecommerce` and refreshes `pgvector` catalog embeddings |
| `POST /api/v1/query/stream` | Accepts `{ "question", "thread_id" }` and streams `text/event-stream` SSE events |
| `POST /api/v1/query/resume` | Accepts `{ "thread_id", "answer" }` and resumes checkpointed execution via `Command(resume=answer)` |
| `GET /api/v1/advisor/indexes` | Lists ranked `CREATE INDEX` recommendations with workload frequency and latency |
| `POST /api/v1/advisor/benchmark-apply` | Benchmarks before/after `EXPLAIN ANALYZE` and applies `{ "recommendation_id" }` |

**SSE Event Types:** `node_update`, `clarification_required`, `sql_ready`, `explain_metrics`, `self_correction`, `query_result`, `error`.

---

## Repository Structure

```text
QueryWeaver/
├── docker-compose.yml
├── .env.example
├── README.md
├── backend/
│   ├── Dockerfile
│   ├── pytest.ini
│   ├── requirements.txt
│   ├── app/
│   │   ├── main.py
│   │   ├── config.py
│   │   ├── db/
│   │   │   ├── connection.py
│   │   │   ├── introspector.py
│   │   │   ├── seed.py
│   │   │   └── local_fallback.py
│   │   ├── agent/
│   │   │   ├── state.py
│   │   │   ├── graph.py
│   │   │   ├── nodes.py
│   │   │   └── prompts.py
│   │   ├── security/
│   │   │   └── ast_guardrail.py
│   │   └── advisor/
│   │       └── index_advisor.py
│   └── tests/
│       └── test_guardrails_and_graph.py
└── frontend/
    ├── Dockerfile
    ├── package.json
    ├── tsconfig.json
    ├── vite.config.ts
    └── src/
        ├── App.tsx
        ├── types/queryweaver.ts
        ├── hooks/useAgentStream.ts
        └── components/
            ├── TopBar.tsx
            ├── SchemaSidebar.tsx
            ├── QueryWorkbench.tsx
            ├── ClarificationCard.tsx
            ├── ResultVisualizer.tsx
            ├── AgentInspector.tsx
            └── IndexAdvisorModal.tsx
```

---

## Quickstart

### 1. Containerized Full Stack (Recommended — PostgreSQL 16 + `pgvector`)

```bash
cp .env.example .env
# Add OPENAI_API_KEY or ANTHROPIC_API_KEY in .env (optional: deterministic fallback runs if omitted)

docker compose up --build -d
```

- **Frontend Workbench:** http://localhost:5173
- **FastAPI Docs / OpenAPI:** http://localhost:8000/docs
- **Health Check:** http://localhost:8000/api/v1/health

On startup (`AUTO_SEED_ON_STARTUP=true`), the backend automatically provisions `ecommerce` and `queryweaver_meta`, creates `qw_readonly`, seeds 456,000 rows, syncs `pgvector` embeddings, and initializes LangGraph's `AsyncPostgresSaver` tables.

### 2. Local Development (Without Docker)

If PostgreSQL is not running locally and `ALLOW_LOCAL_FALLBACK=true` (the default), QueryWeaver automatically falls back to an in-process SQLite analytical mirror (`local_fallback.py`) seeding the 456,000-row dataset so you can explore the full UI and LangGraph pipeline immediately:

```bash
# Backend
cd backend
python -m venv .venv
source .venv/bin/activate        # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000

# Frontend (in a second terminal)
cd frontend
npm install
npm run dev
```

---

## Configuration

| Variable | Default | Description |
| :--- | :--- | :--- |
| `DATABASE_ADMIN_URL` | `postgresql+asyncpg://postgres:postgres@localhost:5432/queryweaver` | Admin SQLAlchemy URL for seeding, `schema_catalog`, and `CREATE INDEX` |
| `DATABASE_READONLY_URL` | `postgresql+asyncpg://qw_readonly:qw_readonly_secret@localhost:5432/queryweaver` | Restricted `SELECT`-only pool for executing generated queries |
| `CHECKPOINT_DB_URL` | `postgresql://postgres:postgres@localhost:5432/queryweaver` | `psycopg` URL for LangGraph `AsyncPostgresSaver` |
| `LLM_PROVIDER` | `auto` | `"auto"`, `"openai"`, `"anthropic"`, or `"deterministic"` |
| `OPENAI_API_KEY` | *(empty)* | Enables `ChatOpenAI` + `OpenAIEmbeddings` (`text-embedding-3-small`) |
| `ANTHROPIC_API_KEY` | *(empty)* | Enables `ChatAnthropic` |
| `STATEMENT_TIMEOUT_MS` | `5000` | Per-session `statement_timeout` enforced on `qw_readonly` |
| `DEFAULT_ROW_LIMIT` | `500` | Automatic outer `LIMIT` injected by `ast_guardrail.py` |
| `SEQ_SCAN_ROW_THRESHOLD` | `80000` | Estimated `Seq Scan` rows triggering `cost_and_plan_gate` interrupt |
| `MAX_SELF_CORRECT_RETRIES` | `3` | Maximum repair cycles in `self_corrector` |

---

## Testing

Run the backend test suite (`pytest`):

```bash
cd backend
pytest -v tests/test_guardrails_and_graph.py
```

The suite verifies:
- Blocking `DROP TABLE`, `DELETE`, CTE mutations, `pg_sleep()`, `customers.email`, `SELECT * FROM customers`, and `queryweaver_meta` access
- Automatic `LIMIT 500` injection on non-aggregated `SELECT` queries
- Mid-execution `ambiguity_gate` interrupt & checkpoint resume via `Command(resume="Total Net Revenue")`
- `cost_and_plan_gate` detection of `Seq Scan > 80,000` rows & resume
- Zero-row self-correction repairing `'US'` → `'North America'` via fuzzy distinct lookup
- End-to-end PII guardrail blocking and Index Advisor before/after benchmarking
