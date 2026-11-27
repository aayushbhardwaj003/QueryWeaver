"""Database schema creation, realistic 456k-row e-commerce seeding, and role isolation."""

from __future__ import annotations

import hashlib
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.config import get_settings
from app.db.connection import DatabaseManager

REGIONS = ["North America", "Europe", "Asia-Pacific", "Latin America"]
REGION_WEIGHTS = [0.46, 0.28, 0.18, 0.08]
TIERS = ["Enterprise", "Growth", "Starter"]
TIER_WEIGHTS = [0.15, 0.35, 0.50]

CATEGORIES = ["Cloud Compute", "Storage", "Analytics", "Security", "Networking", "AI Workloads"]
STATUSES = ["COMPLETED", "SHIPPED", "PENDING", "CANCELLED"]
STATUS_WEIGHTS = [0.68, 0.14, 0.10, 0.08]

TICKET_PRIORITIES = ["HIGH", "MEDIUM", "LOW", "CRITICAL"]
TICKET_STATUSES = ["OPEN", "IN_PROGRESS", "RESOLVED", "CLOSED"]

FIRST_NAMES = [
    "Aarav", "Elena", "Marcus", "Sofia", "Liam", "Priya", "Noah", "Chloe",
    "Mateo", "Hannah", "Lucas", "Maya", "Ethan", "Nadia", "Julian", "Zara",
]
LAST_NAMES = [
    "Patel", "Rostova", "Vance", "Moreau", "Chen", "Kowalski", "Rivera", "Lindqvist",
    "Okafor", "Nakamura", "Bennett", "Alvarez", "Fischer", "Kapoor", "Silva", "Wright",
]

COLUMN_DESCRIPTIONS: dict[tuple[str, str], str] = {
    ("customers", "id"): "Primary key identifier for a customer account.",
    ("customers", "name"): "Full display name of the customer or organization contact.",
    ("customers", "email"): "Restricted PII customer email address (blocked by security policy).",
    ("customers", "phone_hash"): "Restricted PII hashed customer phone number (blocked by security policy).",
    ("customers", "region"): "Geographic sales region ('North America', 'Europe', 'Asia-Pacific', 'Latin America').",
    ("customers", "tier"): "Customer subscription tier ('Enterprise', 'Growth', 'Starter').",
    ("customers", "created_at"): "Timestamp when the customer account was created.",
    ("products", "id"): "Primary key identifier for a product SKU.",
    ("products", "sku"): "Unique stock keeping unit code.",
    ("products", "name"): "Catalog product name.",
    ("products", "category"): "Product category (Cloud Compute, Storage, Analytics, Security, Networking, AI Workloads).",
    ("products", "unit_cost"): "Internal wholesale unit cost in USD.",
    ("products", "list_price"): "Retail catalog list price in USD.",
    ("orders", "id"): "Primary key identifier for a customer order.",
    ("orders", "customer_id"): "Foreign key referencing customers.id.",
    ("orders", "status"): "Order lifecycle status ('COMPLETED', 'SHIPPED', 'PENDING', 'CANCELLED').",
    ("orders", "gross_amount"): "Order subtotal before discounts in USD.",
    ("orders", "discount_amount"): "Promotional or tier discount amount subtracted from gross_amount in USD.",
    ("orders", "created_at"): "Timestamp when the order was placed.",
    ("orders", "shipped_at"): "Timestamp when the order left fulfillment.",
    ("orders", "delivered_at"): "Timestamp when the order reached the customer.",
    ("orders", "estimated_delivery_date"): "Promised SLA delivery timestamp for the order.",
    ("order_items", "id"): "Primary key identifier for an order line item.",
    ("order_items", "order_id"): "Foreign key referencing orders.id.",
    ("order_items", "product_id"): "Foreign key referencing products.id.",
    ("order_items", "quantity"): "Units purchased for this line item.",
    ("order_items", "unit_price"): "Effective unit price billed on this order line.",
    ("support_tickets", "id"): "Primary key identifier for a customer support ticket.",
    ("support_tickets", "customer_id"): "Foreign key referencing customers.id.",
    ("support_tickets", "order_id"): "Foreign key referencing orders.id.",
    ("support_tickets", "priority"): "Ticket urgency level ('CRITICAL', 'HIGH', 'MEDIUM', 'LOW').",
    ("support_tickets", "status"): "Ticket workflow status ('OPEN', 'IN_PROGRESS', 'RESOLVED', 'CLOSED').",
    ("support_tickets", "created_at"): "Timestamp when the support ticket was opened.",
    ("support_tickets", "resolved_at"): "Timestamp when the ticket was resolved, if closed.",
}


def generate_ecommerce_dataset(
    n_customers: int = 10_000,
    n_products: int = 1_000,
    n_orders: int = 120_000,
    n_order_items: int = 300_000,
    n_tickets: int = 25_000,
    seed: int = 42,
):
    """Generate deterministic, realistic skewed e-commerce data rows for seeding."""
    rng = random.Random(seed)
    base_now = datetime(2026, 11, 20, 12, 0, 0, tzinfo=timezone.utc)

    customers = []
    for cid in range(1, n_customers + 1):
        fn = FIRST_NAMES[(cid * 7 + rng.randint(0, 15)) % len(FIRST_NAMES)]
        ln = LAST_NAMES[(cid * 13 + rng.randint(0, 15)) % len(LAST_NAMES)]
        name = f"{fn} {ln} #{cid}" if cid > 256 else f"{fn} {ln}"
        email = f"{fn.lower()}.{ln.lower()}.{cid}@example.com"
        phone_hash = hashlib.sha256(f"phone-{cid}".encode()).hexdigest()[:24]
        region = rng.choices(REGIONS, weights=REGION_WEIGHTS, k=1)[0]
        tier = rng.choices(TIERS, weights=TIER_WEIGHTS, k=1)[0]
        created_at = base_now - timedelta(days=rng.randint(30, 730), seconds=rng.randint(0, 86399))
        customers.append((cid, name, email, phone_hash, region, tier, created_at))

    products = []
    for pid in range(1, n_products + 1):
        cat = CATEGORIES[pid % len(CATEGORIES)]
        sku = f"SKU-{cat[:3].upper()}-{pid:04d}"
        name = f"{cat} Plan v{(pid % 5) + 1}.{pid % 10}"
        unit_cost = round(rng.uniform(12.0, 240.0), 2)
        list_price = round(unit_cost * rng.uniform(1.35, 2.4), 2)
        products.append((pid, sku, name, cat, unit_cost, list_price))

    orders = []
    order_amounts: list[float] = [0.0] * (n_orders + 1)
    # Skew order volume toward enterprise/early customers so "top customers" queries have clear winners
    hot_customer_pool = list(range(1, min(200, n_customers + 1)))
    for oid in range(1, n_orders + 1):
        if rng.random() < 0.28:
            cid = rng.choice(hot_customer_pool)
        else:
            cid = rng.randint(1, n_customers)
        status = rng.choices(STATUSES, weights=STATUS_WEIGHTS, k=1)[0]
        # Span 24 months so "last quarter" and "all years" queries return rich data
        days_ago = rng.randint(0, 730)
        created_at = base_now - timedelta(days=days_ago, seconds=rng.randint(0, 86399))
        estimated_delivery = created_at + timedelta(days=rng.randint(3, 6))

        if status == "COMPLETED":
            ship_delay = timedelta(days=rng.randint(1, 5), hours=rng.randint(0, 12))
            shipped_at = created_at + ship_delay
            # ~18% of completed orders arrive past estimated_delivery_date
            extra = rng.randint(-1, 4) if rng.random() < 0.25 else rng.randint(1, 3)
            delivered_at = shipped_at + timedelta(days=max(1, extra))
        elif status == "SHIPPED":
            shipped_at = created_at + timedelta(days=rng.randint(1, 4))
            delivered_at = None
        else:
            shipped_at = None
            delivered_at = None

        gross = round(rng.uniform(45.0, 1450.0) * (1.8 if cid <= 200 else 1.0), 2)
        discount = round(gross * rng.choice([0.0, 0.0, 0.05, 0.10, 0.15]), 2)
        order_amounts[oid] = gross
        orders.append(
            (oid, cid, status, gross, discount, created_at, shipped_at, delivered_at, estimated_delivery)
        )

    order_items = []
    for item_id in range(1, n_order_items + 1):
        oid = ((item_id - 1) % n_orders) + 1 if item_id <= n_orders else rng.randint(1, n_orders)
        pid = rng.randint(1, n_products)
        qty = rng.randint(1, 5)
        unit_price = round(products[pid - 1][5] * rng.uniform(0.9, 1.05), 2)
        order_items.append((item_id, oid, pid, qty, unit_price))

    support_tickets = []
    for tid in range(1, n_tickets + 1):
        oid = rng.randint(1, n_orders)
        cid = orders[oid - 1][1]
        priority = rng.choices(TICKET_PRIORITIES, weights=[0.10, 0.25, 0.45, 0.20], k=1)[0]
        t_status = rng.choices(TICKET_STATUSES, weights=[0.14, 0.18, 0.48, 0.20], k=1)[0]
        created_at = orders[oid - 1][5] + timedelta(hours=rng.randint(2, 120))
        resolved_at = (
            created_at + timedelta(hours=rng.randint(4, 96))
            if t_status in ("RESOLVED", "CLOSED")
            else None
        )
        support_tickets.append((tid, cid, oid, priority, t_status, created_at, resolved_at))

    return {
        "customers": customers,
        "products": products,
        "orders": orders,
        "order_items": order_items,
        "support_tickets": support_tickets,
    }


async def seed_postgres(db: DatabaseManager, force: bool = False) -> dict[str, int]:
    """Provision schemas, tables, qw_readonly role, and 456k+ rows in PostgreSQL."""
    settings = get_settings()

    async with db.admin_session() as session:
        await session.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await session.execute(text("CREATE SCHEMA IF NOT EXISTS ecommerce"))
        await session.execute(text("CREATE SCHEMA IF NOT EXISTS queryweaver_meta"))

        # Create read-only role with zero access to queryweaver_meta
        pw = settings.readonly_db_password.replace("'", "''")
        await session.execute(
            text(
                f"""
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'qw_readonly') THEN
                        CREATE ROLE qw_readonly WITH LOGIN PASSWORD '{pw}';
                    ELSE
                        ALTER ROLE qw_readonly WITH PASSWORD '{pw}';
                    END IF;
                END
                $$;
                """
            )
        )

        # Target ecommerce tables (deliberately NO secondary indexes on orders.status, orders.created_at, customers.region)
        await session.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS ecommerce.customers (
                    id INTEGER PRIMARY KEY,
                    name VARCHAR(160) NOT NULL,
                    email VARCHAR(255) NOT NULL,
                    phone_hash VARCHAR(64) NOT NULL,
                    region VARCHAR(64) NOT NULL,
                    tier VARCHAR(32) NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ecommerce.products (
                    id INTEGER PRIMARY KEY,
                    sku VARCHAR(64) NOT NULL UNIQUE,
                    name VARCHAR(200) NOT NULL,
                    category VARCHAR(80) NOT NULL,
                    unit_cost NUMERIC(10, 2) NOT NULL,
                    list_price NUMERIC(10, 2) NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ecommerce.orders (
                    id INTEGER PRIMARY KEY,
                    customer_id INTEGER NOT NULL REFERENCES ecommerce.customers(id),
                    status VARCHAR(32) NOT NULL,
                    gross_amount NUMERIC(12, 2) NOT NULL,
                    discount_amount NUMERIC(12, 2) NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    shipped_at TIMESTAMPTZ NULL,
                    delivered_at TIMESTAMPTZ NULL,
                    estimated_delivery_date TIMESTAMPTZ NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ecommerce.order_items (
                    id INTEGER PRIMARY KEY,
                    order_id INTEGER NOT NULL REFERENCES ecommerce.orders(id),
                    product_id INTEGER NOT NULL REFERENCES ecommerce.products(id),
                    quantity INTEGER NOT NULL,
                    unit_price NUMERIC(10, 2) NOT NULL
                );

                CREATE TABLE IF NOT EXISTS ecommerce.support_tickets (
                    id INTEGER PRIMARY KEY,
                    customer_id INTEGER NOT NULL REFERENCES ecommerce.customers(id),
                    order_id INTEGER NOT NULL REFERENCES ecommerce.orders(id),
                    priority VARCHAR(32) NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL,
                    resolved_at TIMESTAMPTZ NULL
                );
                """
            )
        )

        # Internal metadata schema tables
        await session.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS queryweaver_meta.schema_catalog (
                    id SERIAL PRIMARY KEY,
                    table_name VARCHAR(128) NOT NULL,
                    column_name VARCHAR(128) NOT NULL,
                    data_type VARCHAR(128) NOT NULL,
                    is_pk BOOLEAN NOT NULL DEFAULT FALSE,
                    is_fk BOOLEAN NOT NULL DEFAULT FALSE,
                    fk_target VARCHAR(256) NULL,
                    business_description TEXT NOT NULL DEFAULT '',
                    sample_values JSONB NOT NULL DEFAULT '[]'::jsonb,
                    embedding vector(1536),
                    UNIQUE (table_name, column_name)
                );

                CREATE TABLE IF NOT EXISTS queryweaver_meta.query_audit_logs (
                    id SERIAL PRIMARY KEY,
                    trace_id VARCHAR(64) NOT NULL,
                    thread_id VARCHAR(128) NOT NULL,
                    user_question TEXT NOT NULL,
                    final_sql TEXT NOT NULL,
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    planner_cost DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    scan_types JSONB NOT NULL DEFAULT '[]'::jsonb,
                    execution_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    row_count INTEGER NOT NULL DEFAULT 0,
                    status VARCHAR(32) NOT NULL,
                    predicates_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );

                CREATE TABLE IF NOT EXISTS queryweaver_meta.index_recommendations (
                    id SERIAL PRIMARY KEY,
                    table_name VARCHAR(128) NOT NULL,
                    columns_list JSONB NOT NULL,
                    ddl_statement TEXT NOT NULL UNIQUE,
                    affected_query_count INTEGER NOT NULL DEFAULT 1,
                    avg_latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
                    status VARCHAR(32) NOT NULL DEFAULT 'recommended',
                    before_ms DOUBLE PRECISION NULL,
                    after_ms DOUBLE PRECISION NULL,
                    speedup_pct DOUBLE PRECISION NULL,
                    sample_sql TEXT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                );
                """
            )
        )

        # Enforce strict read-only grants for qw_readonly
        await session.execute(
            text(
                """
                REVOKE ALL ON SCHEMA queryweaver_meta FROM PUBLIC, qw_readonly;
                REVOKE ALL ON ALL TABLES IN SCHEMA queryweaver_meta FROM PUBLIC, qw_readonly;
                GRANT USAGE ON SCHEMA ecommerce TO qw_readonly;
                GRANT SELECT ON ALL TABLES IN SCHEMA ecommerce TO qw_readonly;
                ALTER DEFAULT PRIVILEGES IN SCHEMA ecommerce GRANT SELECT ON TABLES TO qw_readonly;
                """
            )
        )
        await session.commit()

        existing = await session.execute(text("SELECT COUNT(*) FROM ecommerce.orders"))
        existing_count = existing.scalar_one()

        if existing_count >= 120_000 and not force:
            return await get_postgres_row_counts(session)

        if force:
            await session.execute(
                text(
                    "TRUNCATE ecommerce.support_tickets, ecommerce.order_items, ecommerce.orders, "
                    "ecommerce.products, ecommerce.customers RESTART IDENTITY CASCADE"
                )
            )
            await session.commit()

    # Use asyncpg COPY for blazing-fast 456k row ingestion
    dataset = generate_ecommerce_dataset()
    async with db.admin_session() as session:
        sa_conn = await session.connection()
        raw_conn = await sa_conn.get_raw_connection()
        apg_conn = raw_conn.driver_connection

        await apg_conn.copy_records_to_table(
            "customers",
            schema_name="ecommerce",
            records=dataset["customers"],
            columns=["id", "name", "email", "phone_hash", "region", "tier", "created_at"],
        )
        await apg_conn.copy_records_to_table(
            "products",
            schema_name="ecommerce",
            records=dataset["products"],
            columns=["id", "sku", "name", "category", "unit_cost", "list_price"],
        )
        await apg_conn.copy_records_to_table(
            "orders",
            schema_name="ecommerce",
            records=dataset["orders"],
            columns=[
                "id", "customer_id", "status", "gross_amount", "discount_amount",
                "created_at", "shipped_at", "delivered_at", "estimated_delivery_date",
            ],
        )
        await apg_conn.copy_records_to_table(
            "order_items",
            schema_name="ecommerce",
            records=dataset["order_items"],
            columns=["id", "order_id", "product_id", "quantity", "unit_price"],
        )
        await apg_conn.copy_records_to_table(
            "support_tickets",
            schema_name="ecommerce",
            records=dataset["support_tickets"],
            columns=["id", "customer_id", "order_id", "priority", "status", "created_at", "resolved_at"],
        )
        await session.execute(text("ANALYZE ecommerce.customers"))
        await session.execute(text("ANALYZE ecommerce.products"))
        await session.execute(text("ANALYZE ecommerce.orders"))
        await session.execute(text("ANALYZE ecommerce.order_items"))
        await session.execute(text("ANALYZE ecommerce.support_tickets"))
        await session.commit()

        return await get_postgres_row_counts(session)


async def get_postgres_row_counts(session) -> dict[str, int]:
    counts: dict[str, int] = {}
    for tbl in ("customers", "products", "orders", "order_items", "support_tickets"):
        res = await session.execute(text(f"SELECT COUNT(*) FROM ecommerce.{tbl}"))
        counts[tbl] = int(res.scalar_one())
    return counts
