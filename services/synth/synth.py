#!/usr/bin/env python3
"""Synthetic customers: exercise each endpoint through the edge and export what they saw.

The measurements live outside the proxy, so they keep working when the edge itself fails.
"""

import asyncio
import json
import logging
import os
import random
import time
import uuid
from pathlib import Path

import aiohttp
from aiohttp import web
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest

log = logging.getLogger("synth")

# Fine at the low end, because a fast page inside one wide bucket would hide all jitter.
BUCKETS = (0.0005, 0.00075, 0.001, 0.00125, 0.0015, 0.00175, 0.002, 0.0025, 0.003, 0.004, 0.005, 0.006, 0.008, 0.01, 0.015, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)


def judge_storefront(status, body):
    return status == 200 and b"<h1>" in body


def judge_products(status, body):
    if status != 200:
        return False
    try:
        return len(json.loads(body)) > 0
    except ValueError:
        return False


def judge_checkout(status, body):
    return status == 200 and b"<h1>Checkout</h1>" in body


def judge_order(status, body):
    if status != 201:
        return False
    try:
        return json.loads(body).get("order_id") is not None
    except (ValueError, AttributeError):
        return False


class Traffic:
    """Current traffic multiplier, raised briefly for a campaign bump."""

    def __init__(self, clock=time.monotonic):
        self._clock = clock
        self._until = 0.0
        self._factor = 1.0

    def bump(self, factor, seconds):
        self._factor = factor
        self._until = self._clock() + seconds

    @property
    def factor(self):
        return self._factor if self._clock() < self._until else 1.0


class Attack:
    def __init__(self):
        self.client = None
        self.path = "/orders/export"
        self.workers = 0


def trace_headers(client):
    trace_id = uuid.uuid4().hex
    return {
        "X-Client-Application": client,
        "X-Trace-Id": trace_id,
    }


async def costly_export_requests(session, base_url, attack, worker_id):
    while True:
        if attack.client and worker_id < attack.workers:
            started = time.monotonic()
            try:
                async with session.get(f"{base_url}{attack.path}",
                                       headers=trace_headers(attack.client)) as response:
                    await response.read()
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
            # A fast upstream failure must not turn the expensive client into the
            # busiest one by request count. Its simultaneous calls still use the pool.
            await asyncio.sleep(max(0.05, 9.0 - (time.monotonic() - started)))
        else:
            await asyncio.sleep(0.5)


# What each path answers once the shop is up. A GET reaches the orders service and is refused,
# which shows the service is there without placing an order.
OPEN_SHOP = {"/": 200, "/products": 200, "/checkout": 200,
             "/cart/checkout": 200, "/orders": 405}


async def shop_is_open(session, base_url):
    try:
        for path, expected in OPEN_SHOP.items():
            async with session.get(f"{base_url}{path}") as response:
                if response.status != expected:
                    return False
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return False
    return True


async def wait_for_shop(session, base_url, marker, interval=1.0):
    """Hold customers back until the shop has opened for the first time.

    At first boot the edge answers about 30 seconds before the cluster does, and counting that
    as customers failing would page the team for an outage that never happened. The marker
    outlives this process, so every failure counts after that and a restart cannot hide one.
    """
    if marker.exists():
        return
    while not await shop_is_open(session, base_url):
        await asyncio.sleep(interval)
    marker.touch()


async def customer(session, base_url, endpoint, requests, latency, traffic, interval, rng=random):
    while True:
        started = time.perf_counter()
        status, body = 0, b""
        client = "large-partner" if rng.random() < 0.35 else f"partner-{rng.randint(1, 30):02d}"
        headers = trace_headers(client)
        try:
            if endpoint == "storefront":
                async with session.get(f"{base_url}/", headers=headers) as response:
                    status, body = response.status, await response.read()
                ok = judge_storefront(status, body)
            elif endpoint == "products":
                async with session.get(f"{base_url}/products", headers=headers) as response:
                    status, body = response.status, await response.read()
                ok = judge_products(status, body)
            elif endpoint == "checkout":
                path = rng.choice(("/checkout", "/cart/checkout"))
                async with session.get(f"{base_url}{path}", headers=headers) as response:
                    status, body = response.status, await response.read()
                ok = judge_checkout(status, body)
            else:
                order = {
                    "product_id": rng.randint(1, 8),
                    "quantity": rng.randint(1, 3),
                    "client_ref": f"synth-{uuid.uuid4().hex}",
                }
                async with session.post(f"{base_url}/orders", json=order, headers=headers) as response:
                    status, body = response.status, await response.read()
                ok = judge_order(status, body)
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            ok = False
            log.info("%s request failed: %s", endpoint, exc)
        latency.labels(endpoint).observe(time.perf_counter() - started)
        requests.labels(endpoint, "ok" if ok else "error").inc()
        pause = interval / traffic.factor
        await asyncio.sleep(rng.uniform(0.8 * pause, 1.2 * pause))


async def routine_rejections(session, base_url):
    """A busy partner's routine 4xx answers make the headline error panel worth inspecting."""
    while True:
        for _ in range(45):
            try:
                async with session.get(f"{base_url}/orders", headers=trace_headers("large-partner")) as response:
                    await response.read()
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
            await asyncio.sleep(1)
        await asyncio.sleep(75)


async def routine_missing_pages(session, base_url):
    """Occasional stale links make a second routine alert fire and recover."""
    while True:
        for _ in range(8):
            try:
                async with session.get(f"{base_url}/not-found", headers=trace_headers("site-check")) as response:
                    await response.read()
            except (aiohttp.ClientError, asyncio.TimeoutError):
                pass
            await asyncio.sleep(1)
        await asyncio.sleep(232)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    base_url = os.environ.get("TARGET_URL", "http://127.0.0.1")
    interval = float(os.environ.get("REQUEST_INTERVAL_SECONDS", "0.5"))
    marker = Path(os.environ.get("SHOP_OPENED_MARKER", "/var/lib/synth/shop-opened"))

    registry = CollectorRegistry()
    requests = Counter(
        "synth_requests", "Customer requests by outcome", ["endpoint", "outcome"], registry=registry
    )
    latency = Histogram(
        "synth_request_duration_seconds", "Customer request latency", ["endpoint"],
        buckets=BUCKETS, registry=registry,
    )
    traffic = Traffic()
    attack = Attack()

    for endpoint in ("storefront", "products", "checkout", "orders"):
        requests.labels(endpoint, "ok")
        requests.labels(endpoint, "error")

    async def metrics(_):
        return web.Response(
            body=generate_latest(registry), headers={"Content-Type": CONTENT_TYPE_LATEST}
        )

    async def bump(request):
        factor = min(float(request.query.get("factor", "2")), 3.0)
        seconds = min(float(request.query.get("seconds", "30")), 60.0)
        traffic.bump(factor, seconds)
        return web.json_response({"factor": factor, "seconds": seconds})

    async def start_attack(request):
        client = request.query.get("client", "")
        path = request.query.get("path", "")
        try:
            workers = int(request.query.get("workers", "0"))
        except ValueError:
            workers = 0
        if not client.startswith("partner-") or len(client) != 10:
            raise web.HTTPBadRequest(text="bad client name")
        if path not in {"/orders/export", "/orders/report"} or workers not in {16, 20, 24}:
            raise web.HTTPBadRequest(text="bad attack settings")
        attack.client = client
        attack.path = path
        attack.workers = workers
        return web.json_response({"started": True})

    async def stop_attack(_):
        attack.client = None
        attack.workers = 0
        return web.json_response({"stopped": True})

    async def start(app):
        timeout = aiohttp.ClientTimeout(total=5)
        app["session"] = aiohttp.ClientSession(timeout=timeout)

        async def customers():
            await wait_for_shop(app["session"], base_url, marker)
            await asyncio.gather(*(
                customer(app["session"], base_url, endpoint, requests, latency, traffic, interval)
                for endpoint in ("storefront", "products", "checkout", "orders")
            ), routine_rejections(app["session"], base_url), routine_missing_pages(app["session"], base_url),
                *(costly_export_requests(app["session"], base_url, attack, index) for index in range(24)))

        app["customers"] = asyncio.create_task(customers())

    async def stop(app):
        app["customers"].cancel()
        await app["session"].close()

    app = web.Application()
    app.router.add_get("/metrics", metrics)
    app.router.add_post("/bump", bump)
    app.router.add_post("/attack", start_attack)
    app.router.add_delete("/attack", stop_attack)
    app.on_startup.append(start)
    app.on_cleanup.append(stop)
    web.run_app(app, host="0.0.0.0", port=int(os.environ.get("METRICS_PORT", "9200")), access_log=None, print=None)


if __name__ == "__main__":
    main()
