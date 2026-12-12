"""demo-target API: a small "shop" backend used to demo AutoOps.

It depends on Postgres, Redis and Qdrant and exposes Prometheus metrics. Under normal traffic it
behaves like a healthy shop. A few code paths carry realistic defects that the chaos scenarios in
`chaos/scenarios/` exercise (they are the kind of bugs real services ship with):

* ``GET /products``                 trusts the Redis cache blindly: a corrupted cache entry turns
                                    every request into a 500 (api-error-storm).
* ``GET /orders/export``            opens a dedicated Postgres connection and never closes it
                                    (connection leak, pg-conn-exhaust).
* ``GET /recommendations``          memoizes results in an unbounded module-level dict keyed by a
                                    per-request value (memory leak, api-memory-leak).
* ``GET /reports/sales``            runs an expensive, unindexed aggregate (slow path, api-latency).

Plain code bugs (each has its own chaos scenario ``code-bug*``; AutoOps fixes them with a PR):

* ``GET /carts/{id}/summary``       divides by the item count: an empty cart -> ZeroDivisionError.
* ``GET /products/search``          requires ``min_price`` although clients may omit it -> KeyError.
* ``GET /orders/{id}``              does not handle an unknown order -> TypeError on ``None``.
* ``GET /customers/{id}/loyalty``   one tier per 100 points but only three tiers -> IndexError.
* ``GET /checkout/preview``         compares the ``qty`` query string with a number -> TypeError.
* ``GET /delivery-estimate``        parses only ``YYYY-MM-DD``; timestamps -> ValueError.
"""

import json
import logging
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

import asyncpg
import httpx
import redis.asyncio as redis
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

PG_DSN = os.getenv("DATABASE_URL", "postgresql://shop:shop@postgres:5432/shop")
REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
QDRANT_URL = os.getenv("QDRANT_URL", "http://qdrant:6333")
PRODUCTS_CACHE_TTL = int(os.getenv("PRODUCTS_CACHE_TTL", "30"))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("shop")
logging.getLogger("httpx").setLevel(logging.WARNING)

REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "path", "status"])
LATENCY = Histogram(
    "http_request_duration_seconds",
    "Request latency",
    ["path"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 0.75, 1, 1.5, 2, 3, 5, 10),
)
EXPORT_CONNECTIONS = Gauge(
    "shop_export_connections_open", "Postgres connections opened by /orders/export"
)
RECO_CACHE_ENTRIES = Gauge("shop_recommendation_cache_entries", "Entries in the reco cache")

# Paths that are probes/scrapes, not user traffic. They are not counted in the request metrics.
UNTRACKED_PATHS = {"/metrics", "/health"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id SERIAL PRIMARY KEY, name TEXT NOT NULL, price NUMERIC NOT NULL
);
CREATE TABLE IF NOT EXISTS orders (
    id SERIAL PRIMARY KEY,
    product_id INT NOT NULL REFERENCES products(id),
    quantity INT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS cart_items (
    cart_id INT NOT NULL,
    product_id INT NOT NULL REFERENCES products(id),
    quantity INT NOT NULL
);
"""


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.pg = await asyncpg.create_pool(PG_DSN, min_size=1, max_size=10)
    app.state.redis = redis.from_url(REDIS_URL)
    async with app.state.pg.acquire() as conn:
        await conn.execute(SCHEMA)
        if await conn.fetchval("SELECT count(*) FROM products") == 0:
            await conn.executemany(
                "INSERT INTO products (name, price) VALUES ($1, $2)",
                [("keyboard", 49.0), ("mouse", 19.0), ("monitor", 199.0), ("webcam", 59.0)],
            )
        if await conn.fetchval("SELECT count(*) FROM orders") == 0:
            await conn.execute(
                "INSERT INTO orders (product_id, quantity, created_at)"
                " SELECT 1 + (i % 4), 1 + (i % 3), now() - (i || ' minutes')::interval"
                " FROM generate_series(1, 2000) AS i"
            )
        if await conn.fetchval("SELECT count(*) FROM cart_items") == 0:
            # carts 1 and 2 have items; cart 3 belongs to a user who has not added anything yet
            await conn.executemany(
                "INSERT INTO cart_items (cart_id, product_id, quantity) VALUES ($1, $2, $3)",
                [(1, 1, 1), (1, 2, 2), (2, 3, 1)],
            )
    log.info("shop api started")
    yield
    await app.state.pg.close()
    await app.state.redis.aclose()


app = FastAPI(title="demo-target", lifespan=lifespan)


@app.middleware("http")
async def metrics_middleware(request: Request, call_next):
    start = time.perf_counter()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    except Exception:
        log.exception("unhandled error on %s %s", request.method, request.url.path)
        return JSONResponse({"detail": "Internal Server Error"}, status_code=500)
    finally:
        route = request.scope.get("route")
        path = route.path if route else request.url.path
        if path not in UNTRACKED_PATHS:
            REQUESTS.labels(request.method, path, str(status)).inc()
            LATENCY.labels(path).observe(time.perf_counter() - start)


@app.get("/metrics")
async def metrics() -> Response:
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)


@app.get("/health")
async def health(request: Request):
    checks = {}
    try:
        async with request.app.state.pg.acquire(timeout=2) as conn:
            await conn.fetchval("SELECT 1")
        checks["postgres"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["postgres"] = f"error: {exc.__class__.__name__}"
    try:
        await request.app.state.redis.ping()
        checks["redis"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["redis"] = f"error: {exc.__class__.__name__}"
    try:
        async with httpx.AsyncClient(timeout=2) as client:
            (await client.get(f"{QDRANT_URL}/readyz")).raise_for_status()
        checks["qdrant"] = "ok"
    except Exception as exc:  # noqa: BLE001
        checks["qdrant"] = f"error: {exc.__class__.__name__}"
    healthy = all(v == "ok" for v in checks.values())
    if not healthy:
        log.warning("health check failed: %s", checks)
        raise HTTPException(503, detail=checks)
    return {"status": "ok", "checks": checks}


@app.get("/products")
async def list_products(request: Request):
    cached = await request.app.state.redis.get("products:all")
    if cached:
        products = json.loads(cached)
        return JSONResponse(products, headers={"x-cache": "hit"})
    async with request.app.state.pg.acquire(timeout=5) as conn:
        rows = await conn.fetch("SELECT id, name, price::float AS price FROM products ORDER BY id")
    products = [dict(r) for r in rows]
    await request.app.state.redis.set("products:all", json.dumps(products), ex=PRODUCTS_CACHE_TTL)
    return JSONResponse(products, headers={"x-cache": "miss"})


def parse_min_price(params) -> float:
    """The optional `min_price` filter of the product search."""
    return float(params["min_price"])


@app.get("/products/search")
async def search_products(request: Request):
    """Search the catalogue by name; `min_price` narrows the result."""
    q = request.query_params.get("q", "").lower()
    min_price = parse_min_price(request.query_params)
    async with request.app.state.pg.acquire(timeout=5) as conn:
        rows = await conn.fetch(
            "SELECT id, name, price::float AS price FROM products"
            " WHERE lower(name) LIKE $1 AND price::float >= $2 ORDER BY id",
            f"%{q}%",
            min_price,
        )
    return {"query": q, "results": [dict(r) for r in rows]}


@app.get("/products/{product_id}")
async def get_product(product_id: int, request: Request):
    async with request.app.state.pg.acquire(timeout=5) as conn:
        row = await conn.fetchrow(
            "SELECT id, name, price::float AS price FROM products WHERE id = $1", product_id
        )
    if row is None:
        raise HTTPException(404, "product not found")
    await request.app.state.redis.incr(f"views:{product_id}")
    return dict(row)


# Running exports, so an export can be cancelled from the admin page.
_running_exports: dict[str, asyncpg.Connection] = {}


@app.get("/orders/export")
async def export_orders(request: Request, limit: int = 100):
    """Export recent orders for the finance team's spreadsheet.

    Uses a dedicated connection so the long export does not hold a pool slot.
    """
    export_id = uuid.uuid4().hex
    conn = await asyncpg.connect(PG_DSN, server_settings={"application_name": "shop-export"})
    _running_exports[export_id] = conn
    EXPORT_CONNECTIONS.set(len(_running_exports))
    rows = await conn.fetch(
        "SELECT id, product_id, quantity, created_at::text AS created_at"
        " FROM orders ORDER BY created_at DESC LIMIT $1",
        limit,
    )
    return {"export_id": export_id, "orders": [dict(r) for r in rows]}


def order_view(row) -> dict:
    return {
        "id": row["id"],
        "product_id": row["product_id"],
        "quantity": row["quantity"],
        "created_at": row["created_at"],
    }


@app.get("/orders/{order_id}")
async def get_order(order_id: int, request: Request):
    async with request.app.state.pg.acquire(timeout=5) as conn:
        row = await conn.fetchrow(
            "SELECT id, product_id, quantity, created_at::text AS created_at"
            " FROM orders WHERE id = $1",
            order_id,
        )
    return order_view(row)


_recommendation_cache: dict[str, bytes] = {}


@app.get("/recommendations")
async def recommendations(request: Request, user_id: int = 1):
    """Product recommendations for a user (memoized per request for "speed")."""
    key = request.headers.get("x-request-id") or uuid.uuid4().hex
    if key not in _recommendation_cache:
        # pretend this is an expensive embedding lookup; keep the scored candidate buffer around
        _recommendation_cache[key] = os.urandom(1024 * 1024)
        RECO_CACHE_ENTRIES.set(len(_recommendation_cache))
    async with request.app.state.pg.acquire(timeout=5) as conn:
        rows = await conn.fetch(
            "SELECT id, name FROM products ORDER BY (id * $1) % 7 LIMIT 3", user_id
        )
    return {"user_id": user_id, "items": [dict(r) for r in rows]}


@app.get("/reports/sales")
async def sales_report(request: Request, days: int = 30):
    """Revenue per product over the last N days."""
    async with request.app.state.pg.acquire(timeout=10) as conn:
        # NOTE: orders.created_at has no index and the report re-aggregates the whole table on
        # every call; on production-sized data this takes 1-2 s (simulated with pg_sleep here).
        rows = await conn.fetch(
            "SELECT p.name, sum(o.quantity * p.price)::float AS revenue"
            " FROM orders o JOIN products p ON p.id = o.product_id"
            " CROSS JOIN (SELECT pg_sleep(1.2 + random() * 0.6)) AS full_scan"
            " WHERE o.created_at > now() - ($1 || ' days')::interval"
            " GROUP BY p.name ORDER BY revenue DESC",
            str(days),
        )
    return {"days": days, "rows": [{"name": r["name"], "revenue": r["revenue"]} for r in rows]}


@app.get("/carts/{cart_id}/summary")
async def cart_summary(cart_id: int, request: Request):
    """Totals for the cart page, including the average item price shown in the UI."""
    async with request.app.state.pg.acquire(timeout=5) as conn:
        items = await conn.fetch(
            "SELECT p.name, p.price::float AS price, c.quantity"
            " FROM cart_items c JOIN products p ON p.id = c.product_id WHERE c.cart_id = $1",
            cart_id,
        )
    total = sum(i["price"] * i["quantity"] for i in items)
    item_count = sum(i["quantity"] for i in items)
    average_price = total / item_count
    return {
        "cart_id": cart_id,
        "items": [dict(i) for i in items],
        "item_count": item_count,
        "total": round(total, 2),
        "average_item_price": round(average_price, 2),
    }


LOYALTY_TIERS = ["bronze", "silver", "gold"]


def loyalty_tier(points: int) -> str:
    """One tier per 100 points."""
    return LOYALTY_TIERS[points // 100]


@app.get("/customers/{customer_id}/loyalty")
async def customer_loyalty(customer_id: int, points: int = 0):
    """Loyalty tier from the points balance reported by the CRM."""
    return {"customer_id": customer_id, "points": points, "tier": loyalty_tier(points)}


def shipping_cost(qty) -> float:
    """Orders of more than 10 items ship free."""
    return 0.0 if qty > 10 else 4.99


@app.get("/checkout/preview")
async def checkout_preview(request: Request, product_id: int = 1):
    """Price preview for the checkout page: subtotal, shipping and total."""
    qty = request.query_params.get("qty", 1)
    async with request.app.state.pg.acquire(timeout=5) as conn:
        price = await conn.fetchval("SELECT price::float FROM products WHERE id = $1", product_id)
    if price is None:
        raise HTTPException(404, "product not found")
    shipping = shipping_cost(qty)
    subtotal = round(price * int(qty), 2)
    return {
        "product_id": product_id,
        "quantity": int(qty),
        "subtotal": subtotal,
        "shipping": shipping,
        "total": round(subtotal + shipping, 2),
    }


def parse_ship_date(value: str) -> datetime:
    return datetime.strptime(value, "%Y-%m-%d")


@app.get("/delivery-estimate")
async def delivery_estimate(ship_date: str):
    """Estimated delivery date: three days after shipping."""
    eta = parse_ship_date(ship_date) + timedelta(days=3)
    return {"ship_date": ship_date, "eta": eta.date().isoformat()}
