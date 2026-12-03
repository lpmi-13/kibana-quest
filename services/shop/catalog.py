#!/usr/bin/env python3
"""The catalog service: lists products from the database."""

import logging
import os
import json
import time
import hashlib

import psycopg
from psycopg import sql
from aiohttp import web
from opentelemetry import trace
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from opentelemetry.trace import SpanKind, Status, StatusCode
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, generate_latest

import settings as settings_module
import tracing
from recycling_pool import RecyclingPool

log = logging.getLogger("catalog")


def build_app(pool, registry=None, provider=None):
    registry = registry or CollectorRegistry()
    requests = Counter("http_requests", "Requests served", ["route", "status"], registry=registry)
    db_errors = Counter("db_errors", "Database errors", registry=registry)
    open_connections = Gauge("db_connections_open", "Open pool connections", registry=registry)
    open_connections.set_function(lambda: pool.open_connections)

    @web.middleware
    async def observe(request, handler):
        started = time.perf_counter_ns()
        resource = request.match_info.route.resource
        route = resource.canonical if resource else "other"
        parent = TraceContextTextMapPropagator().extract(request.headers)
        with trace.get_tracer("catalog").start_as_current_span(
            f"{request.method} {route}", context=parent, kind=SpanKind.SERVER,
            attributes={"http.request.method": request.method, "url.path": request.path},
        ) as span:
            try:
                response = await handler(request)
            except web.HTTPException as exc:
                requests.labels(route, str(exc.status)).inc()
                raise
            except psycopg.Error as exc:
                db_errors.inc()
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                error = {
                    "service.name": "catalog", "service.version": os.environ.get("SERVICE_VERSION", "1.0.0"),
                    "url.path": request.path, "http.request.method": request.method,
                    "http.response.status_code": 500, "event.outcome": "failure",
                    "error.type": type(exc).__name__, "error.message": str(exc).strip(),
                    "trace.id": tracing.active_trace_id(request.headers.get("X-Trace-Id", "")),
                    "message": f"{request.method} {request.path} database query failed",
                }
                if request.path == "/checkout-availability":
                    error["config.name"] = "CHECKOUT_STOCK_COLUMN"
                    error["config.value"] = os.environ.get("CHECKOUT_STOCK_COLUMN", "stock")
                print(json.dumps(error), flush=True)
                response = web.json_response({"error": "internal error"}, status=500)
            span.set_attribute("http.response.status_code", response.status)
            if response.status >= 500:
                span.set_status(Status(StatusCode.ERROR))
            requests.labels(route, str(response.status)).inc()
            if request.path not in ("/healthz", "/metrics"):
                print(json.dumps({
                    "service.name": "catalog", "service.version": os.environ.get("SERVICE_VERSION", "1.0.0"),
                    "url.path": request.path, "http.request.method": request.method,
                    "http.response.status_code": response.status,
                    "event.outcome": "failure" if response.status >= 400 else "success",
                    "event.duration": time.perf_counter_ns() - started,
                    "client.application.name": request.headers.get("X-Client-Application", ""),
                    "trace.id": tracing.active_trace_id(request.headers.get("X-Trace-Id", "")),
                    "message": f"{request.method} {request.path} {response.status}",
                }), flush=True)
            return response

    async def products(_):
        with trace.get_tracer("catalog").start_as_current_span(
            "SELECT products", kind=SpanKind.CLIENT,
            attributes={"db.system.name": "postgresql", "db.operation.name": "SELECT",
                        "db.collection.name": "products"},
        ) as span:
            try:
                async with pool.connection() as conn:
                    cursor = await conn.execute(
                        "SELECT id, name, price_cents, stock FROM products ORDER BY id"
                    )
                    rows = await cursor.fetchall()
            except psycopg.Error as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                raise
        return web.json_response(
            [{"id": r[0], "name": r[1], "price_cents": r[2], "stock": r[3]} for r in rows]
        )

    async def checkout_availability(_):
        column = os.environ.get("CHECKOUT_STOCK_COLUMN", "stock")
        query = sql.SQL("SELECT {} FROM products ORDER BY id LIMIT 1").format(sql.Identifier(column))
        with trace.get_tracer("catalog").start_as_current_span(
            "SELECT checkout availability", kind=SpanKind.CLIENT,
            attributes={"db.system.name": "postgresql", "db.operation.name": "SELECT",
                        "db.collection.name": "products"},
        ) as span:
            try:
                async with pool.connection() as conn:
                    cursor = await conn.execute(query)
                    row = await cursor.fetchone()
            except psycopg.Error as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)))
                raise
        available = bool(row and row[0] > 0)
        for column, label in (("shipping_key", "shipping"),
                              ("tax_key", "tax"), ("risk_key", "risk")):
            token = (hashlib.md5(f"499999:{label}".encode()).hexdigest()
                     + hashlib.md5(f"499999:{label}:tail".encode()).hexdigest())
            lookup = sql.SQL(
                "SELECT available FROM checkout_lookup WHERE lower({}) = lower(%s) LIMIT 1"
            ).format(sql.Identifier(column))
            with trace.get_tracer("catalog").start_as_current_span(
                f"SELECT {label} checkout lookup", kind=SpanKind.CLIENT,
                attributes={"db.system.name": "postgresql", "db.operation.name": "SELECT",
                            "db.collection.name": "checkout_lookup"},
            ) as span:
                try:
                    async with pool.connection() as conn:
                        cursor = await conn.execute(lookup, (token,))
                        match = await cursor.fetchone()
                except psycopg.Error as exc:
                    span.record_exception(exc)
                    span.set_status(Status(StatusCode.ERROR, str(exc)))
                    raise
            available = available and bool(match and match[0])
        return web.json_response({"available": available})

    async def healthz(_):
        # Process liveness only. A failing database does not change this answer.
        return web.json_response({"status": "ok"})

    async def metrics(_):
        return web.Response(
            body=generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST}
        )

    async def close_pool(_):
        await pool.close()

    app = web.Application(middlewares=[observe])
    app.router.add_get("/products", products)
    app.router.add_get("/checkout-availability", checkout_availability)
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/metrics", metrics)
    app.on_cleanup.append(close_pool)
    if provider is not None:
        async def close_tracing(_):
            provider.shutdown()
        app.on_cleanup.append(close_tracing)
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    provider = tracing.configure("catalog")
    settings = settings_module.from_env("catalog")
    pool = RecyclingPool(
        settings.conninfo, settings.pool_size, settings.lifetime_min, settings.lifetime_max
    )
    web.run_app(
        build_app(pool, provider=provider),
        host="0.0.0.0",
        port=int(os.environ.get("LISTEN_PORT", "8000")),
        access_log=None,
        print=None,
    )


if __name__ == "__main__":
    main()
