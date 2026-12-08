import importlib.util
import asyncio
import json
from importlib.machinery import SourceFileLoader
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quest.catalog import Incident, choose
from quest.evaluator import Check, Report
from quest.evaluator import Evaluator
from quest.main import Quest
from synth import trace_headers

ROOT = Path(__file__).resolve().parents[1]


def module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


manifest = module(ROOT / "playground/render_manifest.py", "render_manifest")
saved_objects = module(ROOT / "tools/generate_saved_objects.py", "generate_saved_objects")
backfill = module(ROOT / "kibana/backfill.py", "backfill")
payment = module(ROOT / "services/payment/provider.py", "payment_provider")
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
    assert result["tabs"][0]["name"] == "Incident"
    assert next(tab for tab in result["tabs"] if tab["name"] == "Kibana")["number"] == 5602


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

    outcomes = iter((0.9, 0.0))
    failing = SimpleNamespace(choices=lambda *_args, **_kwargs: ["/orders"],
                              random=lambda: next(outcomes), randint=lambda *_args: 1,
                              getrandbits=lambda _bits: 1)
    error = backfill.event(1_700_000_000, failing)
    assert error["http.response.status_code"] == 503
    assert error["error.type"] == "UpstreamError"


def test_live_edge_and_postgres_logs_keep_contract_fields():
    edge = shipper.parse("/var/log/nginx/shop.log", json.dumps({
        "@timestamp": "2026-12-02T12:00:00Z", "url.path": "/orders",
        "http.request.method": "POST", "status": 503, "request_time": 0.25,
        "client.application.name": "partner-07", "message": "POST /orders 503",
    }))
    assert edge["http.response.status_code"] == 503
    assert edge["event.duration"] == 250_000_000
    assert edge["event.outcome"] == "failure"
    pod = shipper.parse("/var/log/pods/shop_orders-6bb7f5d7f4-k2m9a_abc123/orders/0.log",
                        '2026-12-02T12:00:00Z stdout F {"msg":"request","service.version":"1.0.0"}')
    assert pod["service.name"] == "orders"
    assert pod["service.node.name"] == "orders-6bb7f5d7f4-k2m9a"
    failed = shipper.parse("/var/log/pods/shop_orders-6bb7f5d7f4-k2m9a_abc123/orders/0.log",
                           '2026-12-02T12:00:00Z stdout F {"msg":"POST /orders failed","error":"statement timeout"}')
    assert failed["error.message"] == "statement timeout"
    assert "error" not in failed
    database = shipper.parse("/var/log/postgresql/postgresql-18-main.log",
                             "2026-12-02 12:00:00.123 UTC [12345] ops_db@orders app=admin-console from 172.16.0.13 LOG: process 12 still waiting")
    assert database["process.pid"] == 12345
    assert database["client.application.name"] == "admin-console"


def test_shipper_retry_reuses_document_id_after_partial_bulk_failure(monkeypatch, tmp_path):
    logfile = tmp_path / "shop.log"
    logfile.write_text(json.dumps({"status": 503, "request_time": 0.2, "url.path": "/orders"}) + "\n")
    monkeypatch.setattr(shipper, "PATHS", (str(logfile),))
    monkeypatch.setattr(shipper, "STATE", tmp_path / "offsets.json")
    sent = []

    def post(events):
        sent.append(events)
        if len(sent) == 1:
            raise ValueError("partial bulk failure")

    monkeypatch.setattr(shipper, "post", post)
    with pytest.raises(ValueError, match="partial bulk failure"):
        shipper.cycle({})
    assert not shipper.STATE.exists()
    offsets = shipper.cycle({})
    assert offsets[str(logfile)] == logfile.stat().st_size
    assert sent[0][0][0] == sent[1][0][0]
    assert sent[1][0][1]["error.type"] == "UpstreamError"


def test_public_page_has_no_answer_and_reveal_names_guide_scenarios():
    incident = choose(10, "lock")
    started = datetime(2026, 12, 1, 14, 2, tzinfo=timezone.utc)
    page = incident.page(started, started + timedelta(minutes=6))
    assert "14:02 (6 minutes ago)" in page
    assert incident.value not in page
    assert "Triage an alert you don't know" in incident.reveal(123)["guide"]
    release = choose(10, "release")
    assert "Compare before and after a release" in release.reveal()["guide"]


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
    evaluator.release_decoy = "fulfilment"
    assert not all(check.state == "pass" for check in asyncio.run(evaluator._shop_versions()))
    images["catalog"] = "1.0.0"
    images["fulfilment"] = "1.1.0"
    assert all(check.state == "pass" for check in asyncio.run(evaluator._shop_versions()))


def test_release_choice_varies_culprit_path_defect_and_decoy():
    choices = [choose(seed, "release") for seed in range(100)]
    assert {choice.service for choice in choices} == {"orders", "storefront"}
    assert {choice.path for choice in choices} == {"/orders", "/checkout", "/cart/checkout"}
    assert {choice.intensity for choice in choices} == {1, 2}
    assert {choice.decoy for choice in choices} == {"catalog", "fulfilment"}
    assert all(choice.service != choice.decoy for choice in choices)


def test_deep_error_draws_the_bad_setting_and_keeps_it_out_of_the_page():
    choices = [choose(seed, "deep_error") for seed in range(100)]
    assert {choice.fault for choice in choices} == {"available_stock", "stock_on_hand", "stock_left"}
    chosen = choices[0]
    started = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert chosen.fault not in chosen.page(started, started)
    assert chosen.fault in chosen.reveal()["value"]
    assert "Correlate a trace with its logs" in chosen.reveal()["guide"]


def test_slow_query_draws_an_index_and_keeps_it_out_of_the_page():
    choices = [choose(seed, "slow_query") for seed in range(100)]
    assert {choice.value for choice in choices} == {
        "checkout_shipping_key", "checkout_tax_key", "checkout_risk_key"}
    chosen = choices[0]
    started = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert chosen.value not in chosen.page(started, started)
    assert chosen.value in chosen.reveal()["value"]
    assert "Find a slow dependency in a trace" in chosen.reveal()["guide"]


def test_slow_query_requires_customer_latency_on_both_checkout_paths():
    evaluator = Evaluator("unused")
    evaluator.slow_index = "checkout_shipping_key"
    duration = {"/checkout": 0.3, "/cart/checkout": 0.3}

    async def answer(_session, method, path, **_kwargs):
        if path == "/products":
            return 200, b'[{"id":1}]', 0.001
        if path == "/orders" and method == "POST":
            return 201, b'{"order_id":1}', 0.001
        return 200, b"checkout", duration[path]

    evaluator.request = answer
    assert asyncio.run(evaluator.impact(None))
    duration["/cart/checkout"] = 0.01
    assert not asyncio.run(evaluator.impact(None))


def test_retry_incident_varies_region_and_delay_without_exposing_them_on_the_page():
    choices = [choose(seed, "retries") for seed in range(100)]
    assert {choice.value for choice in choices} == {"east", "west"}
    assert {choice.intensity for choice in choices} == {250, 350, 450}
    chosen = choices[0]
    started = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    assert chosen.value not in chosen.page(started, started)
    assert chosen.decoy in chosen.reveal()["fix"]
    assert "Find a slow dependency in a trace" in chosen.reveal()["guide"]


def test_provider_retries_slow_region_and_fast_region_succeeds_first_try():
    provider = payment.Provider()
    provider.slow_region = "east"
    provider.delay = 0

    async def check():
        statuses = []
        for region, attempt in (("east", 1), ("east", 2), ("east", 3), ("west", 1)):
            request = SimpleNamespace(match_info={"region": region},
                                      headers={"X-Checkout-Attempt": str(attempt)})
            statuses.append((await provider.authorize(request)).status)
        return statuses

    assert asyncio.run(check()) == [503, 503, 200, 200]
    assert provider.counts == {"east": 3, "west": 1}


def test_synthetic_customers_start_a_trace_the_apm_ui_can_open():
    headers = trace_headers("partner-01")
    assert headers["X-Client-Application"] == "partner-01"
    assert len(headers["X-Trace-Id"]) == 32
    assert "traceparent" not in headers


def test_deep_error_injection_records_commit_and_checks_setting(monkeypatch, tmp_path):
    import quest.main as main_module
    import quest.evaluator as evaluator_module

    monkeypatch.setattr(main_module, "STATE", tmp_path / "run.json")
    quest = Quest()
    quest.incident = choose(1, "deep_error")
    monkeypatch.setattr(quest, "commit_catalog_setting", lambda column: f"commit-for-{column}")
    asyncio.run(quest.inject_deep_error())
    assert quest.incident.value == f"commit-for-{quest.incident.fault}"
    assert quest.evaluator.deep_error

    setting = {"value": quest.incident.fault}

    def get_catalog(*_args, **_kwargs):
        return SimpleNamespace(stdout=json.dumps({"spec": {"template": {"spec": {"containers": [
            {"env": [{"name": "CHECKOUT_STOCK_COLUMN", "value": setting["value"]}]}
        ]}}}}))

    monkeypatch.setattr(evaluator_module.subprocess, "run", get_catalog)
    assert asyncio.run(quest.evaluator._catalog_setting())[0].state == "fail"
    setting["value"] = "stock"
    assert asyncio.run(quest.evaluator._catalog_setting())[0].state == "pass"


def test_storefront_checkout_failure_confirms_impact():
    evaluator = Evaluator("unused")

    async def answer(_session, method, path, **_kwargs):
        if path == "/products":
            return 200, b'[{"id":1}]'
        if path == "/cart/checkout":
            return 503, b""
        if path == "/orders" and method == "POST":
            return 201, b'{"order_id":1}'
        return 200, b"<h1>Checkout</h1>"

    evaluator.request = answer
    assert asyncio.run(evaluator.impact(None))


def test_release_injection_targets_the_chosen_build_and_keeps_its_decoy(monkeypatch, tmp_path):
    import quest.main as main_module

    monkeypatch.setattr(main_module, "STATE", tmp_path / "run.json")
    monkeypatch.setenv("QUEST_RELEASE_GAP_SECONDS", "0")
    cases = (
        ("orders", "/orders", 1, "catalog", "1.1.0-bad"),
        ("storefront", "/checkout", 1, "fulfilment", "1.1.0-bad-checkout"),
        ("storefront", "/cart/checkout", 2, "catalog", "1.1.1-slow-cart"),
    )
    for service, path, intensity, decoy, tag in cases:
        quest = Quest()
        quest.incident = Incident("release", service, decoy, path, 10, intensity, service)
        commits = []

        def commit(target, version, _message):
            commits.append((target, version))
            return "bad-commit"

        monkeypatch.setattr(quest, "commit_image", commit)
        asyncio.run(quest.inject_release())
        assert commits == [(decoy, "1.1.0"), (service, tag)]
        assert quest.incident.value == "bad-commit"
        assert quest.evaluator.release_decoy == decoy


def test_client_check_rejects_blocking_the_large_partner():
    evaluator = Evaluator("unused")
    evaluator.abusive_client = "partner-07"

    async def answer(session, method, path, **kwargs):
        return 403, b""

    evaluator.request = answer
    checks = asyncio.run(evaluator._client_side_effects(None))
    assert [check.state for check in checks] == ["pass", "fail"]


def test_checkout_page_waits_for_a_successful_firing_rule(monkeypatch, tmp_path):
    import quest.main as main_module

    monkeypatch.setattr(main_module, "STATE", tmp_path / "run.json")
    quest = Quest()

    class Response:
        status = 200

        def __init__(self, body):
            self.body = body

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        async def json(self):
            return self.body

    class Session:
        body = None

        def get(self, *_args, **_kwargs):
            return Response(self.body)

    quest.session = Session()
    good = {"execution_status": {"status": "ok", "last_execution_date": "2026-12-02T12:00:00Z"},
            "last_run": {"outcome": "succeeded", "alerts_count": {"active": 1, "new": 0}}}
    quest.session.body = good
    assert asyncio.run(quest.checkout_alert_active())
    quest.session.body = {**good, "last_run": {"outcome": "succeeded", "alerts_count": {"active": 0, "new": 0}}}
    assert not asyncio.run(quest.checkout_alert_active())
    quest.session.body = {**good, "last_run": {"outcome": "failed", "alerts_count": {"active": 1, "new": 0}}}
    assert not asyncio.run(quest.checkout_alert_active())
    quest.session.body = {**good, "last_run": None}
    assert not asyncio.run(quest.checkout_alert_active())
