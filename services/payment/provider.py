#!/usr/bin/python3
"""Two checkout-provider regions with a controllable private fault."""

import asyncio
from collections import Counter

from aiohttp import web


class Provider:
    def __init__(self):
        self.slow_region = None
        self.delay = 0.25
        self.counts = Counter()

    async def authorize(self, request):
        region = request.match_info["region"]
        if region not in {"east", "west"}:
            raise web.HTTPNotFound()
        try:
            attempt = int(request.headers.get("X-Checkout-Attempt", "0"))
        except ValueError:
            raise web.HTTPBadRequest(text="invalid attempt")
        if attempt not in {1, 2, 3}:
            raise web.HTTPBadRequest(text="invalid attempt")
        self.counts[region] += 1
        if region == self.slow_region:
            await asyncio.sleep(self.delay)
            if attempt < 3:
                return web.json_response({"available": False}, status=503)
        return web.json_response({"available": True})

    async def control(self, request):
        region = request.query.get("region", "")
        if region not in {"east", "west"}:
            raise web.HTTPBadRequest(text="invalid region")
        try:
            delay = float(request.query.get("delay", "0.25"))
        except ValueError:
            raise web.HTTPBadRequest(text="invalid delay")
        if delay not in {0.25, 0.35, 0.45}:
            raise web.HTTPBadRequest(text="invalid delay")
        self.slow_region = region
        self.delay = delay
        return web.json_response({"region": region, "delay": delay})

    async def status(self, _request):
        return web.json_response({"slow_region": self.slow_region,
                                  "counts": dict(self.counts)})


def build_app(provider=None):
    provider = provider or Provider()

    async def healthz(_request):
        return web.json_response({"status": "ok"})

    app = web.Application()
    app.router.add_get("/{region}/authorize", provider.authorize)
    app.router.add_post("/control", provider.control)
    app.router.add_get("/status", provider.status)
    app.router.add_get("/healthz", healthz)
    return app


if __name__ == "__main__":
    web.run_app(build_app(), host="0.0.0.0", port=9300, access_log=None, print=None)
