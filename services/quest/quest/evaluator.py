"""Independent recovery checks. Missing evidence never passes."""

import asyncio
import json
import re
import subprocess
import time
import uuid
from dataclasses import dataclass

import aiohttp
import psycopg


@dataclass(frozen=True)
class Check:
    name: str
    state: str


@dataclass(frozen=True)
class Report:
    checks: tuple[Check, ...]

    @property
    def recovered(self):
        return bool(self.checks) and all(check.state == "pass" for check in self.checks)


class Evaluator:
    def __init__(self, db_password: str, edge="http://127.0.0.1", es="http://127.0.0.1:9200"):
        self.db_password = db_password
        self.edge = edge
        self.es = es
        self.backup_pid = None
        self.abusive_client = None
        self.release = False
        self.release_decoy = "catalog"
        self.deep_error = False
        self.slow_index = None
        self.retry_bad_region = None
        self.retry_healthy_region = None
        self.last_provider_count = None
        self.last_synth = None

    async def request(self, session, method, path, **kwargs):
        headers = {"X-Trace-Id": uuid.uuid4().hex, **kwargs.pop("headers", {})}
        started = time.monotonic()
        try:
            async with session.request(method, self.edge + path, timeout=aiohttp.ClientTimeout(total=4),
                                       headers=headers, **kwargs) as response:
                return response.status, await response.read(), time.monotonic() - started
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None, b"", time.monotonic() - started

    async def impact(self, session):
        browse, checkout, cart_checkout, order = await asyncio.gather(
            self.request(session, "GET", "/products"),
            self.request(session, "GET", "/checkout"),
            self.request(session, "GET", "/cart/checkout"),
            self.request(session, "POST", "/orders", json={
                "product_id": 1, "quantity": 1, "client_ref": f"confirm-{uuid.uuid4().hex}"}),
        )
        try:
            products = json.loads(browse[1])
        except (ValueError, TypeError):
            products = None
        checkout_broken = checkout[0] != 200 or cart_checkout[0] != 200
        latency_fault = self.slow_index is not None or self.retry_bad_region is not None
        impacted = (checkout[2] > 0.15 and cart_checkout[2] > 0.15) if latency_fault else (
            order[0] != 201 or checkout_broken)
        return browse[0] == 200 and isinstance(products, list) and bool(products) and impacted

    async def _slo(self, session):
        query = {
            "size": 0,
            "query": {"bool": {"filter": [
                {"term": {"service.name.keyword": "edge"}},
                {"range": {"@timestamp": {"gte": "now-1m"}}},
            ], "should": [
                {"terms": {"url.path.keyword": ["/checkout", "/cart/checkout"]}},
                {"bool": {"filter": [
                    {"term": {"url.path.keyword": "/orders"}},
                    {"term": {"http.request.method.keyword": "POST"}},
                ]}},
            ], "minimum_should_match": 1}},
            "aggs": {"failures": {"filter": {"range": {"http.response.status_code": {"gte": 500}}}}},
            "track_total_hits": True,
        }
        try:
            async with session.post(self.es + "/shop-logs/_search", json=query,
                                    timeout=aiohttp.ClientTimeout(total=4)) as response:
                if response.status != 200:
                    return Check("customer SLO", "unknown")
                body = await response.json()
                total = body["hits"]["total"]["value"]
                failed = body["aggregations"]["failures"]["doc_count"]
                if total < 30:
                    return Check("customer SLO", "unknown")
                return Check("customer SLO", "pass" if failed / total <= 0.01 else "fail")
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, ValueError):
            return Check("customer SLO", "unknown")

    async def _latency_slo(self, session):
        if self.slow_index is None and self.retry_bad_region is None:
            return ()
        query = {
            "size": 0,
            "query": {"bool": {"filter": [
                {"term": {"service.name.keyword": "edge"}},
                {"terms": {"url.path.keyword": ["/checkout", "/cart/checkout"]}},
                {"range": {"@timestamp": {"gte": "now-1m"}}},
            ]}},
            "aggs": {"mean_ns": {"avg": {"field": "event.duration"}}},
            "track_total_hits": True,
        }
        try:
            async with session.post(self.es + "/shop-logs/_search", json=query,
                                    timeout=aiohttp.ClientTimeout(total=4)) as response:
                if response.status != 200:
                    return (Check("checkout latency", "unknown"),)
                body = await response.json()
            total = body["hits"]["total"]["value"]
            mean = body["aggregations"]["mean_ns"]["value"]
            if total < 30 or mean is None:
                return (Check("checkout latency", "unknown"),)
            return (Check("checkout latency", "pass" if mean <= 100_000_000 else "fail"),)
        except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, TypeError, ValueError):
            return (Check("checkout latency", "unknown"),)

    async def _slow_index_state(self):
        if self.slow_index is None:
            return ()
        names = {"checkout_shipping_key", "checkout_tax_key", "checkout_risk_key"}
        try:
            async with await psycopg.AsyncConnection.connect(
                host="data-01", dbname="orders", user="evaluator_ro", password=self.db_password,
                connect_timeout=3, application_name="quest-evaluator", autocommit=True,
            ) as conn:
                cursor = await conn.execute(
                    "SELECT idx.relname FROM pg_index link "
                    "JOIN pg_class tab ON tab.oid = link.indrelid "
                    "JOIN pg_namespace ns ON ns.oid = tab.relnamespace "
                    "JOIN pg_class idx ON idx.oid = link.indexrelid "
                    "WHERE ns.nspname = 'public' AND tab.relname = 'checkout_lookup' "
                    "AND link.indisvalid AND link.indisready")
                found = {row[0] for row in await cursor.fetchall()}
            return (Check("checkout lookup indexes", "pass" if names <= found else "fail"),)
        except (psycopg.Error, asyncio.TimeoutError):
            return (Check("checkout lookup indexes", "unknown"),)

    async def _payment_setting(self):
        if self.retry_bad_region is None:
            return ()

        def read_deployment():
            return subprocess.run(["kubectl", "get", "deployment", "storefront", "-n", "shop", "-o", "json"],
                                  capture_output=True, text=True, timeout=5, check=True).stdout

        try:
            deployment = json.loads(await asyncio.to_thread(read_deployment))
            container = deployment["spec"]["template"]["spec"]["containers"][0]
            env = {item["name"]: item.get("value") for item in container["env"]}
            expected = {"PAYMENT_URL": "http://checkout-provider:9300",
                        "PAYMENT_REGION": self.retry_healthy_region, "PAYMENT_RETRIES": "3"}
            if not all(name in env for name in expected):
                return (Check("provider route", "unknown"),)
            return (Check("provider route", "pass" if all(env[name] == value for name, value in expected.items())
                          else "fail"),)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError):
            return (Check("provider route", "unknown"),)

    async def _provider_activity(self, session):
        if self.retry_bad_region is None:
            return ()
        try:
            async with session.get("http://127.0.0.1:9300/status",
                                   timeout=aiohttp.ClientTimeout(total=3)) as response:
                if response.status != 200:
                    return (Check("provider traffic", "unknown"),)
                body = await response.json()
            if body["slow_region"] != self.retry_bad_region:
                return (Check("provider traffic", "fail"),)
            count = int(body["counts"].get(self.retry_healthy_region, 0))
            previous, self.last_provider_count = self.last_provider_count, count
            if previous is None:
                return (Check("provider traffic", "unknown"),)
            return (Check("provider traffic", "pass" if count > previous else "fail"),)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, KeyError):
            return (Check("provider traffic", "unknown"),)

    async def _database(self, client_ref, order_id):
        if order_id is None:
            checks = [Check("order stored", "unknown"), Check("order finished", "unknown")]
            if self.backup_pid is not None:
                checks.append(Check("backup session", "unknown"))
            return tuple(checks)
        try:
            async with await psycopg.AsyncConnection.connect(
                host="data-01", dbname="orders", user="evaluator_ro", password=self.db_password,
                connect_timeout=3, application_name="quest-evaluator", autocommit=True,
            ) as conn:
                row = await (await conn.execute("SELECT id, status FROM orders WHERE client_ref = %s", (client_ref,))).fetchone()
                stored = Check("order stored", "pass" if row and row[0] == order_id else "fail")
                if row and row[0] == order_id:
                    for _ in range(10):
                        if row[1] == "fulfilled":
                            break
                        await asyncio.sleep(0.5)
                        row = await (await conn.execute("SELECT id, status FROM orders WHERE id = %s", (order_id,))).fetchone()
                finished = Check("order finished", "pass" if row and row[1] == "fulfilled" else "fail")
                checks = [stored, finished]
                if self.backup_pid is not None:
                    alive = await (await conn.execute("SELECT 1 FROM pg_stat_activity WHERE pid = %s", (self.backup_pid,))).fetchone()
                    checks.append(Check("backup session", "pass" if alive else "fail"))
                return tuple(checks)
        except (psycopg.Error, asyncio.TimeoutError):
            checks = [Check("order stored", "unknown"), Check("order finished", "unknown")]
            if self.backup_pid is not None:
                checks.append(Check("backup session", "unknown"))
            return tuple(checks)

    async def _client_side_effects(self, session):
        if self.abusive_client is None:
            return ()
        blocked, partner = await asyncio.gather(
            self.request(session, "GET", "/products", headers={"X-Client-Application": self.abusive_client}),
            self.request(session, "GET", "/products", headers={"X-Client-Application": "large-partner"}),
        )
        return (Check("abusive client blocked", "pass" if blocked[0] == 403 else "fail" if blocked[0] else "unknown"),
                Check("large partner works", "pass" if partner[0] == 200 else "fail" if partner[0] else "unknown"))

    async def _shop_versions(self):
        def read_images():
            return subprocess.run(
                ["kubectl", "get", "deployment", "orders", "catalog", "storefront", "fulfilment",
                 "-n", "shop", "-o", "json"], capture_output=True, text=True, timeout=5, check=True).stdout
        try:
            document = json.loads(await asyncio.to_thread(read_images))
            images = {item["metadata"]["name"]: item["spec"]["template"]["spec"]["containers"][0]["image"]
                      for item in document["items"]}
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            return (Check("service versions", "unknown"),)
        expected = {"orders": "1.0.0", "catalog": "1.0.0",
                    "storefront": "1.0.0", "fulfilment": "1.0.0"}
        if self.release:
            expected[self.release_decoy] = "1.1.0"
        return tuple(Check(f"{service} version", "pass" if images.get(service) ==
                           f"registry.northwind.internal/{service}:{version}" else "fail")
                     for service, version in expected.items())

    async def _catalog_setting(self):
        if not self.deep_error:
            return ()

        def read_deployment():
            return subprocess.run(["kubectl", "get", "deployment", "catalog", "-n", "shop", "-o", "json"],
                                  capture_output=True, text=True, timeout=5, check=True).stdout

        try:
            deployment = json.loads(await asyncio.to_thread(read_deployment))
            containers = deployment["spec"]["template"]["spec"]["containers"]
            setting = next((item["value"] for item in containers[0]["env"]
                            if item["name"] == "CHECKOUT_STOCK_COLUMN"), None)
            if setting is None:
                return (Check("catalog checkout setting", "unknown"),)
            return (Check("catalog checkout setting", "pass" if setting == "stock" else "fail"),)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, IndexError):
            return (Check("catalog checkout setting", "unknown"),)

    async def _synthetic_activity(self, session):
        try:
            async with session.get("http://127.0.0.1:9201/metrics", timeout=aiohttp.ClientTimeout(total=3)) as response:
                if response.status != 200:
                    return Check("synthetic customers", "unknown")
                metrics = await response.text()
            counts = {}
            for endpoint, outcome, value in re.findall(
                r'synth_requests_total\{endpoint="([^"]+)",outcome="([^"]+)"\} ([0-9.]+)', metrics):
                counts[(endpoint, outcome)] = float(value)
            needed = {(endpoint, "ok") for endpoint in ("storefront", "products", "checkout", "orders")}
            if not needed <= set(counts):
                return Check("synthetic customers", "unknown")
            previous, self.last_synth = self.last_synth, counts
            if previous is None:
                return Check("synthetic customers", "unknown")
            working = all(counts[key] > previous.get(key, -1) for key in needed)
            return Check("synthetic customers", "pass" if working else "fail")
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return Check("synthetic customers", "unknown")

    async def evaluate(self, session):
        client_ref = f"evaluator-{uuid.uuid4().hex}"
        storefront, products, checkout, cart_checkout, order = await asyncio.gather(
            self.request(session, "GET", "/"),
            self.request(session, "GET", "/products"),
            self.request(session, "GET", "/checkout"),
            self.request(session, "GET", "/cart/checkout"),
            self.request(session, "POST", "/orders", json={
                "product_id": 1, "quantity": 1, "client_ref": client_ref}),
        )
        checks = [
            Check("storefront", "pass" if storefront[0] == 200 and b"<h1>" in storefront[1] else "fail"),
            Check("catalog", "pass" if products[0] == 200 and products[1].startswith(b"[") else "fail"),
            Check("checkout", "pass" if checkout[0] == 200 and b"<h1>Checkout</h1>" in checkout[1] else "fail"),
            Check("cart checkout", "pass" if cart_checkout[0] == 200 and b"<h1>Checkout</h1>" in cart_checkout[1] else "fail"),
        ]
        order_id = None
        if order[0] == 201:
            try:
                body = json.loads(order[1])
                if body.get("client_ref") == client_ref and isinstance(body.get("order_id"), int):
                    order_id = body["order_id"]
            except (ValueError, AttributeError):
                pass
        checks.append(Check("order placed", "pass" if order_id is not None else "fail" if order[0] else "unknown"))
        database, slo, latency, indexes, payment, provider, side_effects, versions, setting, synthetics = await asyncio.gather(
            self._database(client_ref, order_id), self._slo(session),
            self._latency_slo(session), self._slow_index_state(),
            self._payment_setting(), self._provider_activity(session),
            self._client_side_effects(session), self._shop_versions(), self._catalog_setting(),
            self._synthetic_activity(session))
        checks.extend(database)
        checks.append(slo)
        checks.extend(latency)
        checks.extend(indexes)
        checks.extend(payment)
        checks.extend(provider)
        checks.extend(side_effects)
        checks.extend(versions)
        checks.extend(setting)
        checks.append(synthetics)
        return Report(tuple(checks))
