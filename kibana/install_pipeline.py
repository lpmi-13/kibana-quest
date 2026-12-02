#!/usr/bin/env python3
"""Install the Shop ingest pipeline before backfill starts."""

import json
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import Request, urlopen

ES = "http://127.0.0.1:9200"
PIPELINE = Path(__file__).with_name("shop-logs-pipeline.json")


def main():
    body = json.dumps(json.loads(PIPELINE.read_text())).encode()
    request = Request(ES + "/_ingest/pipeline/quest-logs", data=body,
                      headers={"Content-Type": "application/json"}, method="PUT")
    while True:
        try:
            with urlopen(request, timeout=10) as response:
                if not json.load(response).get("acknowledged"):
                    raise RuntimeError("Elasticsearch did not acknowledge the Shop log pipeline")
            return
        except (URLError, TimeoutError):
            time.sleep(2)


if __name__ == "__main__":
    main()
