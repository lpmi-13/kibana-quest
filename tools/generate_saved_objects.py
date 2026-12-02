#!/usr/bin/env python3
"""Generate the Quest data view and Lens-only Shop overview dashboard.

All panels use Lens because legacy charts fail in Kibana 9.5.2. `--check` compares the generated file.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SAVED_OBJECTS = ROOT / "kibana" / "saved-objects.ndjson"
DATA_VIEW = "shop-logs"
DURATION = {"id": "duration", "params": {"decimals": 0, "fromUnit": "nanoseconds", "toUnit": "asMilliseconds", "useShortSuffix": True}}


def count(label):
    return {"label": label, "customLabel": True, "dataType": "number", "operationType": "count", "isBucketed": False, "scale": "ratio", "sourceField": "___records___", "params": {"emptyAsNull": True}}


def average(field, label, fmt=DURATION):
    return {"label": label, "customLabel": True, "dataType": "number", "operationType": "average", "isBucketed": False, "scale": "ratio", "sourceField": field, "params": {"emptyAsNull": True, "format": fmt}}


def percentile(field, value):
    return {"label": f"p{value}", "customLabel": True, "dataType": "number", "operationType": "percentile", "isBucketed": False, "scale": "ratio", "sourceField": field, "params": {"percentile": value, "format": DURATION}}


def terms(field, label, order_by, size=8, data_type="string"):
    return {"label": label, "customLabel": True, "dataType": data_type, "operationType": "terms", "scale": "ordinal", "sourceField": field, "isBucketed": True,
            "params": {"size": size, "orderBy": {"type": "column", "columnId": order_by}, "orderDirection": "desc", "otherBucket": False, "missingBucket": False, "parentFormat": {"id": "terms"}}}


def over_time():
    return {"label": "@timestamp", "dataType": "date", "operationType": "date_histogram", "sourceField": "@timestamp", "isBucketed": True, "scale": "interval", "params": {"interval": "auto", "includeEmptyRows": True, "dropPartials": False}}


def lens(identifier, title, description, query, columns, order, visualization, visualization_type="lnsXY"):
    return {
        "type": "lens", "id": identifier, "coreMigrationVersion": "8.8.0", "typeMigrationVersion": "8.9.0",
        "attributes": {
            "title": title, "description": description, "visualizationType": visualization_type,
            "state": {
                "datasourceStates": {"formBased": {"layers": {"layer": {"columns": columns, "columnOrder": order, "incompleteColumns": {}}}}},
                "visualization": visualization,
                "query": {"query": query, "language": "kuery"}, "filters": [], "adHocDataViews": {}, "internalReferences": [],
            },
        },
        "references": [{"type": "index-pattern", "id": DATA_VIEW, "name": "indexpattern-datasource-layer-layer"}],
    }


def xy(series_type, accessors, x, split=None, legend=True):
    layer = {"layerId": "layer", "accessors": accessors, "position": "top", "seriesType": series_type, "showGridlines": False, "layerType": "data", "xAccessor": x}
    if split:
        layer["splitAccessor"] = split
    return {"legend": {"isVisible": legend, "position": "right", "showSingleSeries": legend}, "valueLabels": "hide", "fittingFunction": "None", "preferredSeriesType": series_type, "layers": [layer]}


def breakdown(identifier, title, description, query, field, label, metric, data_type="string"):
    """A bar per value of `field`, coloured by that same value so the legend lists each one: clicking a
    bar or a legend entry's "Filter for" filters every panel to it."""
    columns = {"value": terms(field, label, "metric", data_type=data_type), "series": terms(field, label, "metric", data_type=data_type), "metric": metric}
    return lens(identifier, title, description, query, columns, ["value", "series", "metric"], xy("bar_stacked", ["metric"], "value", "series"))


def timeline(identifier, title, description, query, metrics, series_type="bar_stacked"):
    columns = {"time": over_time(), **metrics}
    return lens(identifier, title, description, query, columns, ["time", *metrics], xy(series_type, list(metrics), "time", legend=len(metrics) > 1))


def table(identifier, title, description, query, field, label, metric):
    columns = {"value": terms(field, label, "metric", size=10), "metric": metric}
    visualization = {"layerId": "layer", "layerType": "data", "columns": [{"columnId": "value"}, {"columnId": "metric"}], "sorting": {"columnId": "metric", "direction": "desc"}}
    return lens(identifier, title, description, query, columns, ["value", "metric"], visualization, "lnsDatatable")


PANELS = [
    timeline("shop-requests", "Shop requests", "Requests reaching the edge, over time.", "service.name:edge", {"metric": count("Requests")}),
    timeline("shop-5xx", "Server errors", "5xx answers from the edge, over time.", "service.name:edge and http.response.status_code >= 500", {"metric": count("5xx answers")}),
    timeline("shop-all-errors", "All error answers", "4xx and 5xx answers together. Check which kind changed.", "service.name:edge and http.response.status_code >= 400", {"metric": count("4xx and 5xx")}),
    timeline("shop-latency", "Request time", "p50, p95 and p99 edge request time.", "service.name:edge and event.duration:*",
             {"p50": percentile("event.duration", 50), "p95": percentile("event.duration", 95), "p99": percentile("event.duration", 99)}, "line"),
    breakdown("shop-failures-service", "Failures by service", "Failed requests by service.", "event.outcome:failure", "service.name.keyword", "Service", count("Failures")),
    table("shop-failures-path", "Failures by path", "Failed requests by path.", "event.outcome:failure and url.path:*", "url.path.keyword", "Path", count("Failures")),
    table("shop-failures-client", "Failures by client", "Failed requests by calling client.", "event.outcome:failure and client.application.name:*", "client.application.name.keyword", "Client", count("Failures")),
]

DASHBOARDS = [
    ("shop-overview", "Shop overview", "Customer requests, errors and request time.",
     ["shop-requests", "shop-5xx", "shop-all-errors", "shop-latency", "shop-failures-service", "shop-failures-path", "shop-failures-client"]),
]


def dashboard(identifier, title, description, panel_ids):
    panels, references = [], []
    for index, panel_id in enumerate(panel_ids):
        panels.append({"version": "9.5.2", "type": "lens", "gridData": {"x": (index % 2) * 24, "y": (index // 2) * 15, "w": 24, "h": 15, "i": str(index + 1)},
                       "panelIndex": str(index + 1), "embeddableConfig": {}, "panelRefName": f"panel_{index}"})
        references.append({"name": f"panel_{index}", "type": "lens", "id": panel_id})
    return {
        "type": "dashboard", "id": identifier, "coreMigrationVersion": "8.8.0", "typeMigrationVersion": "8.9.0",
        "attributes": {
            "title": title, "description": description, "panelsJSON": json.dumps(panels, separators=(",", ":")),
            "optionsJSON": json.dumps({"useMargins": True, "syncColors": False, "syncCursor": True, "syncTooltips": False, "hidePanelTitles": False}, separators=(",", ":")),
            "timeRestore": True, "timeFrom": "now-10m", "timeTo": "now",
            "kibanaSavedObjectMeta": {"searchSourceJSON": json.dumps({"query": {"query": "", "language": "kuery"}, "filter": []}, separators=(",", ":"))},
        },
        "references": references,
    }


def render(existing):
    data_view = {"type": "index-pattern", "id": DATA_VIEW,
                 "attributes": {"title": "shop-logs", "timeFieldName": "@timestamp", "name": "Shop logs", "allowNoIndex": True},
                 "references": [], "coreMigrationVersion": "8.8.0", "typeMigrationVersion": "8.0.0"}
    objects = [data_view, *PANELS, *(dashboard(*spec) for spec in DASHBOARDS)]
    return "".join(json.dumps(item, separators=(",", ":")) + "\n" for item in objects)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", nargs="?", type=Path, default=SAVED_OBJECTS)
    parser.add_argument("--check", action="store_true", help="report whether the file is up to date without writing it")
    args = parser.parse_args()
    existing = args.path.read_text(encoding="utf-8") if args.path.exists() else ""
    generated = render(existing)
    if args.check:
        if generated != existing:
            raise SystemExit(f"{args.path} is out of date: run python scripts/generate-saved-objects.py")
        print(f"{args.path} is up to date")
        return
    args.path.write_text(generated, encoding="utf-8")
    print(f"wrote {generated.count(chr(10))} objects to {args.path}")


if __name__ == "__main__":
    main()
