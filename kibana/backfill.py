#!/usr/bin/env python3
"""Seed two hours of ordinary edge history in the live log index."""

import json
import random
import time
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from urllib.request import Request, urlopen

ES = "http://127.0.0.1:9200"
MARKER = Path("/var/lib/quest/backfill-done")


def event(stamp, rng):
    path = rng.choices(("/", "/products", "/checkout", "/cart/checkout", "/orders"),
                       weights=(2, 2, 2, 2, 3))[0]
    client = "large-partner" if rng.random() < 0.35 else f"partner-{rng.randint(1, 30):02d}"
    method = "POST" if path == "/orders" else "GET"
    status = 201 if path == "/orders" else 200
    if client == "large-partner" and rng.random() < 0.18:
        status = 405
        method = "GET"
    elif rng.random() < 0.002:
        status = 503
    document = {
        "@timestamp": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
        "service.name": "edge", "service.version": "1.0.0", "service.node.name": "ops-01",
        "host.name": "ops-01", "log.level": "info", "url.path": path,
        "http.request.method": method, "http.response.status_code": status,
        "client.application.name": client, "event.outcome": "failure" if status >= 400 else "success",
        "trace.id": f"{rng.getrandbits(128):032x}",
        "event.duration": rng.randint(2_000_000, 50_000_000),
        "message": f"{method} {path} {status}",
    }
    if status >= 500:
        document["error.type"] = "UpstreamError"
    return document


def bulk(events):
    lines = []
    for doc in events:
        lines.append(json.dumps({"index": {"_index": "shop-logs"}}))
        lines.append(json.dumps(doc))
    req = Request(ES + "/_bulk?pipeline=quest-logs", data=("\n".join(lines) + "\n").encode(),
                  headers={"Content-Type": "application/x-ndjson"}, method="POST")
    with urlopen(req, timeout=30) as response:
        result = json.load(response)
    if result.get("errors"):
        raise RuntimeError("Elasticsearch rejected backfill events")


def main():
    if MARKER.exists():
        return
    while True:
        try:
            with urlopen(ES + "/_cluster/health", timeout=5):
                break
        except (OSError, urllib.error.URLError):
            time.sleep(2)
    end = time.time()
    rng = random.Random(int(end))
    for start in range(0, 7200, 500):
        docs = [event(end - 7200 + i, rng) for i in range(start, min(start + 500, 7200))]
        bulk(docs)
    MARKER.parent.mkdir(parents=True, exist_ok=True)
    MARKER.touch()


if __name__ == "__main__":
    main()
