"""Prepare one private incident, assess recovery, and serve the learner's page."""

import asyncio
import fcntl
import json
import os
import random
import secrets
import subprocess
import time
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
import psycopg
from aiohttp import web

from .catalog import Incident, choose
from .clock import IncidentClock
from .evaluator import Evaluator

STATE = Path(os.getenv("QUEST_STATE", "/var/lib/quest/run.json"))
HTML = Path(__file__).with_name("page.html")


class Quest:
    def __init__(self):
        self.clock = IncidentClock()
        self.incident = None
        self.started = None
        self.blocker_pid = None
        self.blocker = None
        self.backup = None
        self.reason = None
        self.evaluator = Evaluator(os.environ.get("QUEST_EVALUATOR_PASSWORD", ""))
        self.task = None
        self.session = None
        if STATE.exists():
            saved = json.loads(STATE.read_text())
            self.clock = IncidentClock(**saved["clock"])
            self.incident = Incident(**saved["incident"]) if saved.get("incident") else None
            self.started = datetime.fromisoformat(saved["started"]) if saved.get("started") else None
            self.blocker_pid = saved.get("blocker_pid")
            self.reason = saved.get("reason")

    def save(self):
        STATE.parent.mkdir(parents=True, exist_ok=True)
        STATE.write_text(json.dumps({
            "clock": asdict(self.clock), "incident": self.incident.private() if self.incident else None,
            "started": self.started.isoformat() if self.started else None,
            "blocker_pid": self.blocker_pid, "reason": self.reason,
        }))
        STATE.chmod(0o600)

    async def launch(self):
        self.session = aiohttp.ClientSession()
        self.task = asyncio.create_task(self.run())

    async def stop(self):
        if self.task:
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
        for conn in (self.blocker, self.backup):
            if conn:
                await conn.close()
        if self.session:
            await self.session.close()

    async def ready(self, url):
        try:
            async with self.session.get(url, timeout=aiohttp.ClientTimeout(total=3)) as response:
                return response.status == 200
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return False

    async def wait_for_shop(self):
        deadline = time.monotonic() + 480
        while time.monotonic() < deadline:
            if (await self.ready("http://127.0.0.1:9200/_cluster/health")
                    and await self.ready("http://127.0.0.1:5601/kibana/api/status")
                    and await self.ready("http://127.0.0.1:9201/metrics")
                    and await self.ready("http://127.0.0.1:9300/healthz")
                    and await self.ready("http://127.0.0.1/checkout")
                    and await self.ready("http://127.0.0.1/cart/checkout")
                    and await self.ready("http://127.0.0.1/products")):
                return True
            await asyncio.sleep(3)
        return False

    async def checkout_alert_active(self, identifier="quest-checkout-errors"):
        try:
            async with self.session.get(
                f"http://127.0.0.1:5601/kibana/api/alerting/rule/{identifier}",
                timeout=aiohttp.ClientTimeout(total=5),
            ) as response:
                if response.status != 200:
                    return False
                rule = await response.json()
            execution = rule.get("execution_status", {})
            last_run = rule.get("last_run", {})
            if not isinstance(execution, dict) or not isinstance(last_run, dict):
                return False
            counts = last_run.get("alerts_count", {})
            if not isinstance(counts, dict):
                return False
            return (execution.get("status") in {"ok", "active"}
                    and bool(execution.get("last_execution_date"))
                    and last_run.get("outcome") == "succeeded"
                    and int(counts.get("active", 0)) + int(counts.get("new", 0)) > 0)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError, AttributeError):
            return False

    async def connect(self, user, password, name):
        return await psycopg.AsyncConnection.connect(
            host="data-01", dbname="orders", user=user, password=password,
            application_name=name, connect_timeout=5, autocommit=True)

    async def inject_lock(self):
        self.backup = await self.connect("evaluator_ro", os.environ["QUEST_EVALUATOR_PASSWORD"], "backup-worker")
        self.evaluator.backup_pid = (await (await self.backup.execute("SELECT pg_backend_pid()")).fetchone())[0]
        self.blocker = await self.connect("ops_db", os.environ["QUEST_OPS_DB_PASSWORD"], self.incident.value)
        self.blocker_pid = (await (await self.blocker.execute("SELECT pg_backend_pid()")).fetchone())[0]
        await self.blocker.execute("BEGIN")
        if self.incident.path not in {"SHARE", "SHARE ROW EXCLUSIVE", "ACCESS EXCLUSIVE"}:
            raise RuntimeError("Unknown lock mode")
        await self.blocker.execute(f"LOCK TABLE orders IN {self.incident.path} MODE")

    async def inject_client(self):
        async with self.session.post("http://127.0.0.1:9201/attack",
                                     params={"client": self.incident.value, "path": self.incident.path,
                                             "workers": self.incident.intensity},
                                     timeout=aiohttp.ClientTimeout(total=5)) as response:
            if response.status != 200:
                raise RuntimeError("Customer traffic could not be changed.")
        self.evaluator.abusive_client = self.incident.value

    @staticmethod
    def commit_image(service, version, message):
        repo = Path("/var/lib/quest/seed")
        with open("/var/lib/quest/git.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            subprocess.run(["git", "fetch", "origin", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "reset", "--hard", "origin/main"], cwd=repo, check=True, capture_output=True)
            path = repo / "apps" / service / "deployment.yaml"
            current = path.read_text()
            old_image = f"registry.northwind.internal/{service}:1.0.0"
            if old_image not in current or "value: 1.0.0" not in current:
                raise RuntimeError("Expected service version is missing from the platform repo.")
            changed = current.replace(old_image, f"registry.northwind.internal/{service}:{version}", 1)
            changed = changed.replace("value: 1.0.0", f"value: {version}", 1)
            path.write_text(changed)
            subprocess.run(["git", "add", str(path.relative_to(repo))], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", message], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "push", "origin", "main"], cwd=repo, check=True, capture_output=True)
            return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()

    async def inject_release(self):
        await asyncio.to_thread(self.commit_image, self.incident.decoy, "1.1.0",
                                f"Update {self.incident.decoy} release")
        gap = int(os.environ.get("QUEST_RELEASE_GAP_SECONDS", random.Random(self.incident.seed).randint(60, 90)))
        await asyncio.sleep(gap)
        if self.incident.service == "orders":
            version = "1.1.0-bad" if self.incident.intensity == 1 else "1.1.1-slow"
        else:
            suffix = {"/checkout": "checkout", "/cart/checkout": "cart"}[self.incident.path]
            version = f"{'1.1.0-bad' if self.incident.intensity == 1 else '1.1.1-slow'}-{suffix}"
        bad = await asyncio.to_thread(self.commit_image, self.incident.service, version,
                                      f"Update {self.incident.service} release")
        self.incident = replace(self.incident, value=bad)
        self.evaluator.release = True
        self.evaluator.release_decoy = self.incident.decoy
        self.save()

    @staticmethod
    def commit_catalog_setting(column):
        repo = Path("/var/lib/quest/seed")
        with open("/var/lib/quest/git.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            subprocess.run(["git", "fetch", "origin", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "reset", "--hard", "origin/main"], cwd=repo, check=True, capture_output=True)
            path = repo / "apps" / "catalog" / "deployment.yaml"
            current = path.read_text()
            expected = "- name: CHECKOUT_STOCK_COLUMN\n          value: stock"
            if expected not in current:
                raise RuntimeError("Expected catalog setting is missing from the platform repo.")
            path.write_text(current.replace(expected,
                                            f"- name: CHECKOUT_STOCK_COLUMN\n          value: {column}", 1))
            subprocess.run(["git", "add", str(path.relative_to(repo))], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", "Adjust checkout availability setting"],
                           cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "push", "origin", "main"], cwd=repo, check=True, capture_output=True)
            return subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, check=True,
                                  capture_output=True, text=True).stdout.strip()

    async def inject_deep_error(self):
        bad = await asyncio.to_thread(self.commit_catalog_setting, self.incident.fault)
        self.incident = replace(self.incident, value=bad)
        self.evaluator.deep_error = True
        self.save()

    async def inject_slow_query(self):
        async with await self.connect("ops_db", os.environ["QUEST_OPS_DB_PASSWORD"],
                                      "checkout-index-maintenance") as conn:
            await conn.execute(f"DROP INDEX CONCURRENTLY {self.incident.value}")
        self.evaluator.slow_index = self.incident.value
        self.save()

    @staticmethod
    def commit_payment_region(region):
        repo = Path("/var/lib/quest/seed")
        with open("/var/lib/quest/git.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            subprocess.run(["git", "fetch", "origin", "main"], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "reset", "--hard", "origin/main"], cwd=repo, check=True, capture_output=True)
            path = repo / "apps" / "storefront" / "deployment.yaml"
            current = path.read_text()
            expected = "- name: PAYMENT_REGION\n          value: east"
            if expected not in current:
                raise RuntimeError("Expected provider region is missing from the platform repo.")
            path.write_text(current.replace(expected,
                                            f"- name: PAYMENT_REGION\n          value: {region}", 1))
            subprocess.run(["git", "add", str(path.relative_to(repo))], cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "commit", "-m", f"Route checkout provider to {region}"],
                           cwd=repo, check=True, capture_output=True)
            subprocess.run(["git", "push", "origin", "main"], cwd=repo, check=True, capture_output=True)

    async def inject_retries(self):
        if self.incident.value == "west":
            await asyncio.to_thread(self.commit_payment_region, "west")
        async with self.session.post("http://127.0.0.1:9300/control",
                                     params={"region": self.incident.value,
                                             "delay": self.incident.intensity / 1000},
                                     timeout=aiohttp.ClientTimeout(total=5)) as response:
            if response.status != 200:
                raise RuntimeError("Checkout provider fault could not be applied.")
        self.evaluator.retry_bad_region = self.incident.value
        self.evaluator.retry_healthy_region = self.incident.decoy
        self.save()

    async def prepare(self):
        if not await self.wait_for_shop():
            raise RuntimeError("The shop or Kibana did not become ready within eight minutes.")
        await asyncio.sleep(45)
        seed = secrets.randbits(64)
        kind = os.environ.get("QUEST_KIND") or None
        if kind is not None and kind not in {"lock", "client", "release", "deep_error", "slow_query", "retries"}:
            raise RuntimeError("Unknown incident kind")
        self.incident = choose(seed, kind)
        self.save()
        if self.incident.kind == "lock":
            await self.inject_lock()
        elif self.incident.kind == "client":
            await self.inject_client()
        elif self.incident.kind == "release":
            await self.inject_release()
        elif self.incident.kind == "deep_error":
            await self.inject_deep_error()
        elif self.incident.kind == "slow_query":
            await self.inject_slow_query()
        else:
            await self.inject_retries()
        for _ in range(24):
            if await self.evaluator.impact(self.session):
                for _ in range(18):
                    alert = ("quest-checkout-latency" if self.incident.kind in {"slow_query", "retries"}
                             else "quest-checkout-errors")
                    if await self.checkout_alert_active(alert):
                        self.started = datetime.now(timezone.utc)
                        self.clock.page(time.time())
                        self.save()
                        return
                    await asyncio.sleep(5)
                raise RuntimeError("The checkout alert did not fire on confirmed customer impact.")
            await asyncio.sleep(5)
        raise RuntimeError("Customer impact could not be confirmed.")

    async def run(self):
        try:
            if self.clock.phase == "preparing":
                await self.prepare()
            elif self.clock.phase in {"active", "checking"}:
                if self.incident.kind == "lock":
                    self.backup = await self.connect("evaluator_ro", os.environ["QUEST_EVALUATOR_PASSWORD"], "backup-worker")
                    self.evaluator.backup_pid = (await (await self.backup.execute("SELECT pg_backend_pid()")).fetchone())[0]
                elif self.incident.kind == "client":
                    await self.inject_client()
                elif self.incident.kind == "release":
                    self.evaluator.release = True
                    self.evaluator.release_decoy = self.incident.decoy
                elif self.incident.kind == "deep_error":
                    self.evaluator.deep_error = True
                elif self.incident.kind == "slow_query":
                    self.evaluator.slow_index = self.incident.value
                elif self.incident.kind == "retries":
                    self.evaluator.retry_bad_region = self.incident.value
                    self.evaluator.retry_healthy_region = self.incident.decoy
            while self.clock.phase in {"active", "checking"}:
                report = await self.evaluator.evaluate(self.session)
                self.clock.tick(time.time(), report.recovered)
                self.save()
                await asyncio.sleep(5)
        except asyncio.CancelledError:
            raise
        except (OSError, RuntimeError, psycopg.Error, KeyError, subprocess.CalledProcessError) as exc:
            self.reason = str(exc)
            self.clock.setup_failed()
            self.save()

    async def give_up(self):
        self.clock.give_up()
        self.save()
        if self.blocker:
            await self.blocker.close()
            self.blocker = None
        if self.incident and self.incident.kind == "client":
            async with self.session.delete("http://127.0.0.1:9201/attack"):
                pass

    async def restart(self):
        if self.clock.phase != "setup_failed":
            raise ValueError("fresh start is only available after preparation fails")
        if self.blocker:
            await self.blocker.close()
            self.blocker = None
        if self.backup:
            await self.backup.close()
            self.backup = None
        if self.incident and self.incident.kind == "client":
            try:
                async with self.session.delete("http://127.0.0.1:9201/attack"):
                    pass
            except aiohttp.ClientError:
                pass
        self.evaluator.backup_pid = None
        self.evaluator.abusive_client = None
        self.evaluator.release = False
        self.evaluator.deep_error = False
        self.evaluator.slow_index = None
        self.evaluator.retry_bad_region = None
        self.evaluator.retry_healthy_region = None
        self.clock = IncidentClock()
        self.incident = None
        self.started = None
        self.blocker_pid = None
        self.reason = None
        self.save()
        self.task = asyncio.create_task(self.run())

    def public(self):
        phase = self.clock.phase
        result = {"phase": phase, "remaining": round(self.clock.remaining(time.time())),
                  "message": self.incident.page(self.started, datetime.now(timezone.utc))
                  if self.incident and self.started else None}
        if phase == "preparing":
            result["preparation_elapsed"] = round(time.monotonic())
        if phase == "setup_failed":
            result["reason"] = self.reason
        if phase in {"resolved", "resolved_late", "given_up"} and self.incident:
            result["reveal"] = self.incident.reveal(self.blocker_pid)
        return result


def build_app(quest=None):
    quest = quest or Quest()
    app = web.Application()

    async def index(_):
        return web.Response(text=HTML.read_text(), content_type="text/html")

    async def state(_):
        return web.json_response(quest.public())

    async def health(_):
        return web.json_response({"status": "ok"})

    async def kibana_proxy(request):
        # The incident tab can open a saved Discover view on its own public origin.
        headers = {key: value for key, value in request.headers.items()
                   if key.lower() not in {"host", "connection", "content-length", "transfer-encoding"}}
        try:
            async with quest.session.request(
                request.method, "http://127.0.0.1:5601" + request.rel_url.path_qs,
                data=await request.read(), headers=headers, allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=60), auto_decompress=False,
            ) as response:
                body = await response.read()
                returned = {key: value for key, value in response.headers.items()
                            if key.lower() not in {"connection", "transfer-encoding", "content-length"}}
                return web.Response(body=body, status=response.status, headers=returned)
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise web.HTTPBadGateway(text="Kibana is still starting")

    async def give_up(_):
        await quest.give_up()
        return web.json_response(quest.public())

    async def restart(_):
        try:
            await quest.restart()
        except ValueError as exc:
            raise web.HTTPConflict(text=str(exc)) from exc
        return web.json_response(quest.public())

    app.router.add_get("/", index)
    app.router.add_get("/state", state)
    app.router.add_get("/healthz", health)
    app.router.add_post("/give-up", give_up)
    app.router.add_post("/restart", restart)
    app.router.add_route("*", "/kibana/{tail:.*}", kibana_proxy)
    app.on_startup.append(lambda _: quest.launch())
    app.on_cleanup.append(lambda _: quest.stop())
    return app


def main():
    web.run_app(build_app(), host="127.0.0.1", port=8081, access_log=None, print=None)


if __name__ == "__main__":
    main()
