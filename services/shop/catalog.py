#!/usr/bin/env python3
"""The catalog service: lists products from the database."""

import logging
import os
import json
import time

import psycopg
from aiohttp import web
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, generate_latest

import settings as settings_module
from recycling_pool import RecyclingPool

log = logging.getLogger("catalog")


def build_app(pool, registry=None):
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
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            requests.labels(route, str(exc.status)).inc()
            raise
        except psycopg.Error as exc:
            db_errors.inc()
            log.error("%s %s failed: %s", request.method, request.path, str(exc).strip())
            response = web.json_response({"error": "internal error"}, status=500)
        requests.labels(route, str(response.status)).inc()
        if request.path not in ("/healthz", "/metrics"):
            print(json.dumps({
                "service.name": "catalog", "service.version": os.environ.get("SERVICE_VERSION", "1.0.0"),
                "url.path": request.path, "http.request.method": request.method,
                "http.response.status_code": response.status,
                "event.outcome": "failure" if response.status >= 400 else "success",
                "event.duration": time.perf_counter_ns() - started,
                "client.application.name": request.headers.get("X-Client-Application", ""),
                "trace.id": request.headers.get("X-Trace-Id", ""),
                "message": f"{request.method} {request.path} {response.status}",
            }), flush=True)
        return response

    async def products(_):
        async with pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT id, name, price_cents, stock FROM products ORDER BY id"
            )
            rows = await cursor.fetchall()
        return web.json_response(
            [{"id": r[0], "name": r[1], "price_cents": r[2], "stock": r[3]} for r in rows]
        )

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
    app.router.add_get("/healthz", healthz)
    app.router.add_get("/metrics", metrics)
    app.on_cleanup.append(close_pool)
    return app


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    settings = settings_module.from_env("catalog")
    pool = RecyclingPool(
        settings.conninfo, settings.pool_size, settings.lifetime_min, settings.lifetime_max
    )
    web.run_app(
        build_app(pool),
        host="0.0.0.0",
        port=int(os.environ.get("LISTEN_PORT", "8000")),
        access_log=None,
        print=None,
    )


if __name__ == "__main__":
    main()
