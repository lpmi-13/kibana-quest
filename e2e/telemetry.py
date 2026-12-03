#!/usr/bin/env python3
"""Audit indexed shop fields and the backfill-to-live boundary on a debug playground."""

import argparse
import json
import shlex
from datetime import datetime, timezone

from run import on

COMMON = {"@timestamp", "service.name", "service.node.name", "host.name", "log.level", "message"}
REQUEST = {"service.version", "url.path", "http.request.method", "http.response.status_code",
           "event.outcome", "event.duration", "client.application.name", "trace.id"}


def request(session, body):
    payload = shlex.quote(json.dumps(body, separators=(",", ":")))
    shell = ("curl -fsS -H 'Content-Type: application/json' --data-binary " + payload
             + " http://127.0.0.1:9200/shop-logs/_search")
    return json.loads(on(session, "ops-01", shell))


def search(session, filters, size=1):
    body = {"size": size, "query": {"bool": {"filter": filters}},
            "sort": [{"@timestamp": "desc"}], "track_total_hits": True}
    return request(session, body)


def sample(session, service, *extra):
    filters = [{"term": {"service.name.keyword": service}}, *extra]
    result = search(session, filters)
    hits = result["hits"]["hits"]
    return result["hits"]["total"]["value"], hits[0]["_source"] if hits else None


def audit(session):
    issues = []
    counts = {}
    for service in ("edge", "orders", "catalog", "storefront", "fulfilment", "postgres",
                    "platform-reconciler"):
        filters = []
        if service in {"edge", "orders", "catalog", "storefront"}:
            filters.append({"exists": {"field": "url.path"}})
        if service == "postgres":
            filters.append({"exists": {"field": "process.pid"}})
        count, doc = sample(session, service, *filters)
        counts[service] = count
        if doc is None:
            issues.append(f"no indexed {service} document")
            continue
        needed = COMMON | (REQUEST if service in {"edge", "orders", "catalog", "storefront"} else set())
        if service == "fulfilment":
            needed |= {"service.version", "event.outcome"}
        if service == "postgres":
            needed |= {"process.pid", "client.application.name"}
        missing = sorted(needed - doc.keys())
        if missing:
            issues.append(f"{service} missing {missing}")
        if service in {"orders", "catalog", "storefront", "fulfilment"}:
            if doc.get("service.node.name") == doc.get("host.name"):
                issues.append(f"{service} has a host name instead of a pod instance name")

    fulfilment_error_count, fulfilment_error = sample(
        session, "fulfilment", {"term": {"log.level": "error"}})
    counts["fulfilment_errors"] = fulfilment_error_count
    if fulfilment_error is not None:
        needed = COMMON | {"service.version", "event.outcome", "trace.id",
                           "error.type", "error.message"}
        if missing := sorted(needed - fulfilment_error.keys()):
            issues.append(f"fulfilment error missing {missing}")

    historical_count, historical = sample(session, "edge", {"range": {"@timestamp": {"lt": "now-90m"}}})
    live_count, live = sample(session, "edge", {"range": {"@timestamp": {"gte": "now-2m"}}})
    counts["edge_backfill_older_than_90m"] = historical_count
    counts["edge_live_last_2m"] = live_count
    minute_result = request(session, {
        "size": 0,
        "query": {"bool": {"filter": [
            {"term": {"service.name.keyword": "edge"}},
            {"range": {"@timestamp": {"gte": "now-120m"}}},
        ]}},
        "aggs": {"minutes": {"date_histogram": {
            "field": "@timestamp", "fixed_interval": "1m", "min_doc_count": 0,
        }}},
    })
    minutes = minute_result["aggregations"]["minutes"]["buckets"]
    counts["edge_minutes_last_2h"] = len(minutes)
    counts["empty_edge_minutes_last_2h"] = sum(not bucket["doc_count"] for bucket in minutes)
    if len(minutes) < 119 or counts["empty_edge_minutes_last_2h"]:
        issues.append("edge history has a missing minute in the last two hours")
    for label, doc in (("backfill", historical), ("live", live)):
        if doc is None:
            issues.append(f"no {label} edge document")
        elif missing := sorted((COMMON | REQUEST) - doc.keys()):
            issues.append(f"{label} edge missing {missing}")

    old_error_count, old_error = sample(session, "edge", {"range": {"@timestamp": {"lt": "now-10m"}}},
                                        {"range": {"http.response.status_code": {"gte": 500}}})
    live_error_count, live_error = sample(session, "edge", {"range": {"@timestamp": {"gte": "now-2m"}}},
                                          {"range": {"http.response.status_code": {"gte": 500}}})
    counts["historical_5xx"] = old_error_count
    counts["live_5xx_last_2m"] = live_error_count
    for label, doc in (("historical", old_error), ("live", live_error)):
        if doc is not None and doc.get("error.type") != "UpstreamError":
            issues.append(f"{label} edge 5xx missing error.type")

    result = {"checked_at": datetime.now(timezone.utc).isoformat(), "session": session,
              "counts": counts, "issues": issues}
    print(json.dumps(result, indent=2))
    return not issues


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    args = parser.parse_args()
    if not audit(args.session):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
