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
    try:
        request("/api/alerting/rule/" + identifier, json.dumps(payload).encode())
    except HTTPError as exc:
        if exc.code != 409:
            raise
        # A conflicting id is safe only if the rule is present in this Space.
        request("/api/alerting/rule/" + identifier)


def main():
    while True:
        try:
            request("/api/status")
            break
        except (HTTPError, URLError, TimeoutError):
            time.sleep(2)
    import_objects()
    rule("quest-checkout-errors", "Checkout requests failing", {
        "bool": {"filter": [{"term": {"service.name.keyword": "edge"}},
                            {"terms": {"url.path.keyword": ["/orders", "/checkout", "/cart/checkout"]}},
                            {"range": {"http.response.status_code": {"gte": 500}}}]}
    }, 2)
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
