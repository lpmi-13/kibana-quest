#!/usr/bin/env python3
"""The fulfilment worker: moves pending orders to fulfilled, using the database as a queue."""

import asyncio
import logging
import os
import json

import psycopg
from aiohttp import web
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, generate_latest

import settings as settings_module
from recycling_pool import RecyclingPool

log = logging.getLogger("fulfilment")

CLAIM = """
WITH next AS (
  SELECT id FROM orders WHERE status = 'pending' ORDER BY id LIMIT 50 FOR UPDATE SKIP LOCKED
)
UPDATE orders SET status = 'fulfilled', fulfilled_at = now()
FROM next WHERE orders.id = next.id
RETURNING orders.id
"""
BACKLOG = """
SELECT count(*), COALESCE(EXTRACT(EPOCH FROM now() - min(created_at)), 0)
FROM orders WHERE status = 'pending'
"""


async def run_once(pool):
    """Process one batch and return (processed, backlog, oldest_age_seconds)."""
    async with pool.connection() as conn:
        cursor = await conn.execute(CLAIM)
        processed = len(await cursor.fetchall())
        cursor = await conn.execute(BACKLOG)
        backlog, oldest = await cursor.fetchone()
    return processed, int(backlog), float(oldest)


async def loop(pool, processed, errors, backlog, oldest, interval=1.0):
    while True:
        try:
            count, depth, age = await run_once(pool)
            processed.inc(count)
            backlog.set(depth)
            oldest.set(age)
            if count:
                print(json.dumps({
                    "service.name": "fulfilment", "service.version": os.environ.get("SERVICE_VERSION", "1.0.0"),
                    "event.outcome": "success", "log.level": "info", "message": f"finished {count} orders",
                }), flush=True)
        except psycopg.Error as exc:
            errors.inc()
            log.error("could not process orders: %s", str(exc).strip())
        await asyncio.sleep(interval)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    settings = settings_module.from_env("fulfilment")
    pool = RecyclingPool(settings.conninfo, 1, settings.lifetime_min, settings.lifetime_max)

    registry = CollectorRegistry()
    processed = Counter("fulfilment_orders_processed", "Orders fulfilled", registry=registry)
    errors = Counter("db_errors", "Database errors", registry=registry)
    backlog = Gauge("fulfilment_backlog", "Pending orders", registry=registry)
    oldest = Gauge(
        "fulfilment_oldest_pending_seconds", "Age of the oldest pending order", registry=registry
    )

    async def metrics(_):
        return web.Response(
            body=generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST}
        )

    async def healthz(_):
        # Process liveness only. A failing database does not change this answer.
        return web.json_response({"status": "ok"})

    async def start_loop(app):
        app["loop"] = asyncio.create_task(loop(pool, processed, errors, backlog, oldest))

    async def stop_loop(app):
        app["loop"].cancel()
        await pool.close()

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_get("/healthz", healthz)
    app.on_startup.append(start_loop)
    app.on_cleanup.append(stop_loop)
    web.run_app(
        app,
        host="0.0.0.0",
        port=int(os.environ.get("METRICS_PORT", "8001")),
        access_log=None,
        print=None,
    )


if __name__ == "__main__":
    main()
