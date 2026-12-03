#!/usr/bin/env python3
"""Exercise the controller clock with a controlled signal on real Quest VMs."""

import argparse
import json
import re
import time
from pathlib import Path

import yaml

from run import command, on, start, until


ROOT = Path(__file__).resolve().parents[1]
TARGETS = {"desk-01": "desk", "app-01": "app-server", "app-02": "app-agent",
           "data-01": "data", "ops-01": "ops"}

STUB = r'''import os
import time
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web

import quest.main as quest_main
from quest.catalog import Incident
from quest.evaluator import Check, Evaluator, Report

quest_main.STATE = Path("/tmp/quest-stub-run.json")
FLAG = Path("/tmp/quest-stub-signal")


class StubEvaluator(Evaluator):
    async def evaluate(self, session):
        live = await super().evaluate(session)
        signal = FLAG.read_text().strip() if FLAG.exists() else "unknown"
        return Report(live.checks + (Check("stub evidence", signal),))


class StubQuest(quest_main.Quest):
    def __init__(self):
        super().__init__()
        self.evaluator = StubEvaluator(os.environ["QUEST_EVALUATOR_PASSWORD"])

    async def prepare(self):
        if not await self.wait_for_shop():
            raise RuntimeError("the real shop did not become ready")
        self.incident = Incident("stub", "stub-signal", "", "/stub", 1, service="stub")
        self.started = datetime.now(timezone.utc)
        self.clock.page(time.time())
        self.save()


web.run_app(quest_main.build_app(StubQuest()), host="127.0.0.1", port=8081,
            access_log=None, print=None)
'''


def digests(manifest):
    versions = set()
    result = {}
    for machine in manifest["playground"]["machines"]:
        source = machine["drives"][0]["source"]
        match = re.search(r":(v[0-9]+)@(sha256:[a-f0-9]{64})$", source)
        if not match:
            raise ValueError(f"unpinned image for {machine['name']}")
        versions.add(match.group(1))
        result[TARGETS[machine["name"]]] = match.group(2)
    if len(versions) != 1 or len(result) != 5:
        raise ValueError("expected one version and five pinned images")
    return versions.pop(), result


def state(session):
    return json.loads(on(session, "ops-01", "curl -fsS http://127.0.0.1:8081/state"))


def signal(session, value):
    if value not in {"unknown", "fail", "pass"}:
        raise ValueError(value)
    on(session, "ops-01", f"printf '%s' '{value}' >/tmp/quest-stub-signal")


def checks(session):
    # Stop the normal incident while it is still preparing. The stub gets its own
    # state and port, and reads the real shop, database, logs and synthetic activity.
    on(session, "ops-01", """set -e
systemctl stop quest-service
curl -fsS -X DELETE http://127.0.0.1:9201/attack >/dev/null || true
rm -f /tmp/quest-stub-run.json /tmp/quest-stub-signal
printf '%s' unknown >/tmp/quest-stub-signal
""")
    on(session, "ops-01", "cat >/tmp/quest-stub.py <<'PY'\n" + STUB + "\nPY")
    on(session, "ops-01", """set -e
set -a
. /etc/quest/ops.env
set +a
PYTHONPATH=/opt/quest KUBECONFIG=/etc/quest/kubeconfig nohup python3 /tmp/quest-stub.py >/tmp/quest-stub.log 2>&1 </dev/null &
""")
    until("stub page", lambda: state(session)["phase"] == "active", 120)
    first = state(session)["remaining"]
    time.sleep(12)
    unknown = state(session)
    if unknown["phase"] != "active" or unknown["remaining"] >= first - 5:
        raise RuntimeError(f"missing evidence did not keep the clock active: {unknown}")

    signal(session, "pass")
    until("stability check", lambda: state(session)["phase"] == "checking", 120)
    frozen = state(session)["remaining"]
    time.sleep(12)
    during = state(session)
    if during["phase"] != "checking" or during["remaining"] != frozen:
        raise RuntimeError(f"clock moved during stability check: {during}")

    signal(session, "fail")
    until("clock resumes", lambda: state(session)["phase"] == "active", 30)
    resumed = state(session)["remaining"]
    time.sleep(12)
    after = state(session)
    if after["phase"] != "active" or after["remaining"] >= resumed - 5:
        raise RuntimeError(f"clock did not resume after recurrence: {after}")

    signal(session, "pass")
    until("second stability check", lambda: state(session)["phase"] == "checking", 120)
    until("resolved stub", lambda: state(session)["phase"] == "resolved", 160)
    final = state(session)
    if final["remaining"] <= 0:
        raise RuntimeError(f"stub exceeded the repair clock: {final}")
    print(f"stub passed: missing evidence blocked resolution; clock froze at {frozen}s, "
          f"resumed at {resumed}s, and resolved with {final['remaining']}s left", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=ROOT / "playground" / "v2.yaml")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    tag, pinned = digests(yaml.safe_load(args.manifest.read_text()))
    session = start(tag, "client", pinned)
    print(f"stub session {session}", flush=True)
    try:
        checks(session)
    finally:
        if not args.keep:
            command(["labctl", "playground", "destroy", session])


if __name__ == "__main__":
    main()
