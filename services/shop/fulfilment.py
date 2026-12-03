#!/usr/bin/env python3
"""The fulfilment worker: moves pending orders to fulfilled, using the database as a queue."""

import asyncio
import logging
import os
import json

import psycopg
from aiohttp import web
from opentelemetry import trace
from opentelemetry.trace import SpanKind, Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, generate_latest

import settings as settings_module
import tracing
from recycling_pool import RecyclingPool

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
        with trace.get_tracer("fulfilment").start_as_current_span(
            "UPDATE orders", kind=SpanKind.CLIENT,
            attributes={"db.system.name": "postgresql", "db.operation.name": "UPDATE",
                        "db.collection.name": "orders"},
        ) as span:
            try:
                cursor = await conn.execute(CLAIM)
                processed = len(await cursor.fetchall())
            except psycopg.Error as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                raise
        with trace.get_tracer("fulfilment").start_as_current_span(
            "SELECT pending orders", kind=SpanKind.CLIENT,
            attributes={"db.system.name": "postgresql", "db.operation.name": "SELECT",
                        "db.collection.name": "orders"},
        ) as span:
            try:
                cursor = await conn.execute(BACKLOG)
                backlog, oldest = await cursor.fetchone()
            except psycopg.Error as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                raise
    return processed, int(backlog), float(oldest)


async def loop(pool, processed, errors, backlog, oldest, interval=1.0):
    while True:
        with trace.get_tracer("fulfilment").start_as_current_span("fulfilment batch") as span:
            try:
                count, depth, age = await run_once(pool)
                processed.inc(count)
                backlog.set(depth)
                oldest.set(age)
                span.set_attribute("fulfilment.orders_processed", count)
                if count:
                    print(json.dumps({
                        "service.name": "fulfilment", "service.version": os.environ.get("SERVICE_VERSION", "1.0.0"),
                        "event.outcome": "success", "log.level": "info",
                        "trace.id": tracing.active_trace_id(), "message": f"finished {count} orders",
                    }), flush=True)
            except psycopg.Error as exc:
                errors.inc()
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                print(json.dumps({
                    "service.name": "fulfilment", "service.version": os.environ.get("SERVICE_VERSION", "1.0.0"),
                    "event.outcome": "failure", "log.level": "error",
                    "trace.id": tracing.active_trace_id(),
                    "error.type": type(exc).__name__, "error.message": str(exc).strip(),
                    "message": "could not process orders",
                }), flush=True)
        await asyncio.sleep(interval)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    provider = tracing.configure("fulfilment")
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
        if provider is not None:
            provider.shutdown()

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
