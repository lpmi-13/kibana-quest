#!/usr/bin/env python3
"""Import the data view and Lens dashboard, then create customer-symptom rules."""

import json
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

URL = "http://127.0.0.1:5601/kibana"
OBJECTS = Path(__file__).with_name("saved-objects.ndjson")


def request(path, data=None, content_type="application/json"):
    req = Request(URL + path, data=data, headers={"kbn-xsrf": "quest-setup", "Content-Type": content_type})
    with urlopen(req, timeout=30) as response:
        return response.status, json.load(response)


def import_objects():
    boundary = f"quest-{uuid.uuid4().hex}"
    body = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="saved-objects.ndjson"\r\n'
            "Content-Type: application/ndjson\r\n\r\n").encode() + OBJECTS.read_bytes() + f"\r\n--{boundary}--\r\n".encode()
    _, result = request("/api/saved_objects/_import?overwrite=true", body,
                        f"multipart/form-data; boundary={boundary}")
    if not result.get("success"):
        raise RuntimeError(f"saved-object import failed: {result}")


def install_rule(identifier, payload):
    encoded = json.dumps(payload).encode()
    try:
        request("/api/alerting/rule/" + identifier, encoded)
    except HTTPError as exc:
        if exc.code != 409:
            raise
        # Only update a rule that already exists in this Space.
        request("/api/alerting/rule/" + identifier)
        update = {key: payload[key] for key in ("name", "params", "schedule", "actions")}
        req = Request(URL + "/api/alerting/rule/" + identifier, data=json.dumps(update).encode(), method="PUT",
                      headers={"kbn-xsrf": "quest-setup", "Content-Type": "application/json"})
        with urlopen(req, timeout=30) as response:
            json.load(response)


def rule(identifier, name, filter_query, threshold):
    payload = {
        "name": name, "consumer": "stackAlerts", "rule_type_id": ".es-query", "enabled": True,
        "schedule": {"interval": "10s"}, "actions": [],
        "params": {
            "searchType": "esQuery", "esQuery": json.dumps({"query": filter_query}),
            "index": ["shop-logs"], "timeField": "@timestamp", "timeWindowSize": 1,
            "timeWindowUnit": "m", "size": 100, "thresholdComparator": ">",
            "threshold": [threshold], "aggType": "count", "groupBy": "all",
            "excludeHitsFromPreviousRun": False,
        },
    }
    install_rule(identifier, payload)


def checkout_slo_rule():
    # Kibana applies the one-minute window to @timestamp before this ES|QL runs.
    # The routine GET /orders rejections are not customer checkout attempts.
    query = """FROM shop-logs
| WHERE service.name.keyword == "edge" AND url.path.keyword IN ("/orders", "/checkout", "/cart/checkout")
| WHERE url.path.keyword != "/orders" OR http.request.method.keyword == "POST"
| STATS total = COUNT(*), failures = COUNT(*) WHERE http.response.status_code >= 500
| WHERE total >= 30 AND failures * 100 > total"""
    install_rule("quest-checkout-errors", {
        "name": "Checkout requests failing", "consumer": "stackAlerts", "rule_type_id": ".es-query",
        "enabled": True, "schedule": {"interval": "10s"}, "actions": [],
        "params": {
            "searchType": "esqlQuery", "esqlQuery": {"esql": query}, "timeField": "@timestamp",
            "timeWindowSize": 1, "timeWindowUnit": "m", "size": 0,
            "thresholdComparator": ">", "threshold": [0], "aggType": "count", "groupBy": "all",
        },
    })


def checkout_latency_rule():
    query = """FROM shop-logs
| WHERE service.name.keyword == "edge" AND url.path.keyword IN ("/checkout", "/cart/checkout")
| STATS total = COUNT(*), mean_ns = AVG(event.duration)
| WHERE total >= 30 AND mean_ns > 150000000"""
    install_rule("quest-checkout-latency", {
        "name": "Checkout requests slow", "consumer": "stackAlerts", "rule_type_id": ".es-query",
        "enabled": True, "schedule": {"interval": "10s"}, "actions": [],
        "params": {
            "searchType": "esqlQuery", "esqlQuery": {"esql": query}, "timeField": "@timestamp",
            "timeWindowSize": 1, "timeWindowUnit": "m", "size": 0,
            "thresholdComparator": ">", "threshold": [0], "aggType": "count", "groupBy": "all",
        },
    })


def main():
    while True:
        try:
            request("/api/status")
            break
        except (HTTPError, URLError, TimeoutError):
            time.sleep(2)
    import_objects()
    checkout_slo_rule()
    checkout_latency_rule()
    rule("quest-product-errors", "Product pages failing", {
        "bool": {"filter": [{"term": {"service.name.keyword": "edge"}},
                            {"term": {"url.path.keyword": "/products"}},
                            {"range": {"http.response.status_code": {"gte": 500}}}]}
    }, 2)
    rule("quest-partner-rejections", "Partner requests rejected", {
        "bool": {"filter": [{"term": {"service.name.keyword": "edge"}},
                            {"term": {"client.application.name.keyword": "large-partner"}},
                            {"range": {"http.response.status_code": {"gte": 400, "lt": 500}}}]}
    }, 20)
    rule("quest-missing-pages", "Missing pages requested", {
        "bool": {"filter": [{"term": {"service.name.keyword": "edge"}},
                            {"term": {"url.path.keyword": "/not-found"}},
                            {"term": {"http.response.status_code": 404}}]}
    }, 3)


if __name__ == "__main__":
    main()
