import importlib.util
import asyncio
import json
from importlib.machinery import SourceFileLoader
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quest.catalog import choose
from quest.evaluator import Check, Report
from quest.evaluator import Evaluator

ROOT = Path(__file__).resolve().parents[1]


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


manifest = module(ROOT / "playground/render_manifest.py", "render_manifest")
saved_objects = module(ROOT / "tools/generate_saved_objects.py", "generate_saved_objects")
backfill = module(ROOT / "kibana/backfill.py", "backfill")
shipper_loader = SourceFileLoader("quest_shipper", str(ROOT / "rootfs/common/usr/local/libexec/quest-shipper"))
shipper_spec = importlib.util.spec_from_loader("quest_shipper", shipper_loader)
shipper = importlib.util.module_from_spec(shipper_spec)
shipper_loader.exec_module(shipper)


def test_manifest_has_five_isolated_vms_and_four_learner_tabs():
    result = manifest.build("quest-test", "v1", {})["playground"]
    machines = {machine["name"]: machine for machine in result["machines"]}
    assert set(machines) == {"desk-01", "app-01", "app-02", "data-01", "ops-01"}
    assert all(machines[name]["noSSH"] for name in ("data-01", "ops-01"))
    assert sum(machine["resources"]["cpuCount"] for machine in machines.values()) == 10
    assert {tab["kind"] for tab in result["tabs"]} == {"http-port", "terminal", "ide"}
    assert {tab["name"] for tab in result["tabs"]} == {"Incident", "Kibana", "Terminal", "IDE"}


def test_published_manifest_requires_every_digest():
    with pytest.raises(ValueError):
        manifest.build("quest-test", "v1", {"ops": "sha256:" + "a" * 64})


def test_lens_dashboard_and_data_view_are_generated():
    objects = [json.loads(line) for line in saved_objects.render("").splitlines()]
    assert objects[0]["attributes"]["title"] == "shop-logs"
    assert all(item["type"] == "lens" for item in objects[1:-1])
    assert objects[-1]["attributes"]["title"] == "Shop overview"
    assert {ref["id"] for ref in objects[-1]["references"]} == {item["id"] for item in objects[1:-1]}


def test_backfill_uses_the_live_edge_fields():
    doc = backfill.event(1_700_000_000, __import__("random").Random(1))
    assert {"@timestamp", "service.name", "service.version", "url.path", "http.request.method",
            "http.response.status_code", "event.outcome", "event.duration", "client.application.name",
            "host.name", "service.node.name", "message"} <= set(doc)


def test_live_edge_and_postgres_logs_keep_contract_fields():
    edge = shipper.parse("/var/log/nginx/shop.log", json.dumps({
        "@timestamp": "2026-12-02T12:00:00Z", "url.path": "/orders",
        "http.request.method": "POST", "status": 503, "request_time": 0.25,
        "client.application.name": "partner-07", "message": "POST /orders 503",
    }))
    assert edge["http.response.status_code"] == 503
    assert edge["event.duration"] == 250_000_000
    assert edge["event.outcome"] == "failure"
    database = shipper.parse("/var/log/postgresql/postgresql-18-main.log",
                             "2026-12-02 12:00:00.123 UTC [12345] ops_db@orders app=admin-console from 172.16.0.13 LOG: process 12 still waiting")
    assert database["process.pid"] == 12345
    assert database["client.application.name"] == "admin-console"


def test_public_page_has_no_answer_and_reveal_names_guide_scenarios():
    incident = choose(10, "lock")
    started = datetime(2026, 12, 1, 14, 2, tzinfo=timezone.utc)
    page = incident.page(started, started + timedelta(minutes=6))
    assert "14:02 (6 minutes ago)" in page
    assert incident.value not in page
    assert "Triage an alert you don't know" in incident.reveal(123)["guide"]


def test_unknown_evidence_cannot_resolve_an_incident():
    assert Report((Check("order", "pass"), Check("SLO", "unknown"))).recovered is False
    assert Report(()).recovered is False
    assert Report((Check("order", "pass"),)).recovered is True


def test_release_rejects_reverting_the_healthy_decoy(monkeypatch):
    import quest.evaluator as evaluator_module

    images = {"orders": "1.0.0", "catalog": "1.0.0", "storefront": "1.0.0", "fulfilment": "1.0.0"}

    def get_deployments(*args, **kwargs):
        items = [{"metadata": {"name": service}, "spec": {"template": {"spec": {"containers": [
            {"image": f"registry.northwind.internal/{service}:{version}"}]}}}}
                 for service, version in images.items()]
        return SimpleNamespace(stdout=json.dumps({"items": items}))

    monkeypatch.setattr(evaluator_module.subprocess, "run", get_deployments)
    evaluator = Evaluator("unused")
    evaluator.release = True
    assert not all(check.state == "pass" for check in asyncio.run(evaluator._shop_versions()))
    images["catalog"] = "1.1.0"
    assert all(check.state == "pass" for check in asyncio.run(evaluator._shop_versions()))


def test_client_check_rejects_blocking_the_large_partner():
    evaluator = Evaluator("unused")
    evaluator.abusive_client = "partner-07"

    async def answer(session, method, path, **kwargs):
        return 403, b""

    evaluator.request = answer
    checks = asyncio.run(evaluator._client_side_effects(None))
    assert [check.state for check in checks] == ["pass", "fail"]
