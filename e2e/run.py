#!/usr/bin/env python3
"""Check a real debug playground, including Git reconciliation and incident repair."""

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "playground"))
import render_manifest  # noqa: E402


def command(args, stdin=None, timeout=120):
    result = subprocess.run(args, input=stdin, text=True, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{' '.join(args[:5])}: {result.stderr[-500:] or result.stdout[-500:]}")
    return result.stdout.strip()


def on(session, machine, shell, timeout=120, user="root"):
    return command(["labctl", "ssh", session, "--machine", machine, "--user", user, "--", "bash", "-s"],
                   shell, timeout)


def until(label, check, seconds=300):
    end = time.monotonic() + seconds
    last = None
    while time.monotonic() < end:
        try:
            last = check()
            if last:
                return last
        except (RuntimeError, ValueError, KeyError) as exc:
            last = exc
        time.sleep(3)
    raise RuntimeError(f"{label} did not become ready: {last}")


def start(tag, kind, digests):
    # Debug runs can use a development tag before the release gate. Supplying all five
    # digests pins a reproducible run once the images have been uploaded.
    manifest = render_manifest.build("kibana-quest-e2e", tag, digests, debug=True, kind=kind)
    with tempfile.NamedTemporaryFile("w", suffix=".yaml") as file:
        yaml.safe_dump(manifest, file, sort_keys=False)
        file.flush()
        output = command(["labctl", "playground", "start", "flexbox", "-f", file.name,
                          "--title", "kibana-quest-e2e", "--quiet", "--safety-disclaimer-consent"], timeout=900)
    return output.split()[-1]


def checks(session, repair, started_at=None):
    for machine, unit in (("app-01", "k3s"), ("app-02", "k3s-agent"),
                          ("data-01", "postgresql@18-main"), ("ops-01", "elasticsearch"),
                          ("ops-01", "kibana"), ("ops-01", "quest-service"),
                          ("ops-01", "payment-provider")):
        until(f"{machine} {unit}", lambda m=machine, u=unit: on(session, m, f"systemctl is-active {u}") == "active")
    until("both app nodes", lambda: "app-02" in on(session, "desk-01", "kubectl --kubeconfig=/home/laborant/.kube/config get nodes", user="laborant"))
    until("live edge logs", lambda: int(on(session, "ops-01",
          "curl -fsS 'http://127.0.0.1:9200/shop-logs/_count?q=service.name:edge' | jq -r .count")) > 100)
    until("ingest pipeline", lambda: '"quest-logs"' in on(session, "ops-01",
          "curl -fsS http://127.0.0.1:9200/_ingest/pipeline/quest-logs"))
    until("dashboard", lambda: "Shop overview" in on(session, "ops-01",
          "curl -fsS -H 'kbn-xsrf: quest-e2e' http://127.0.0.1:5601/kibana/api/saved_objects/dashboard/shop-overview"))
    for rule_id in ("quest-checkout-errors", "quest-checkout-latency", "quest-partner-rejections", "quest-missing-pages"):
        until(rule_id, lambda ident=rule_id: ident in on(session, "ops-01",
              f"curl -fsS http://127.0.0.1:5601/kibana/api/alerting/rule/{ident}"))
    until("active page", lambda: json.loads(on(session, "ops-01", "curl -fsS http://127.0.0.1:8080/state"))["phase"] == "active", 600)
    if started_at is not None:
        print(f"start to active page: {time.monotonic() - started_at:.1f}s", flush=True)

    # A push from the learner workstation must reach the load balancer and survive reconciliation.
    on(session, "desk-01", """set -e
cd /home/laborant/platform
git pull --ff-only
printf 'quest-e2e-client\\n' >> edge/blocked-clients.txt
git add edge/blocked-clients.txt
git -c user.name='Quest test' -c user.email='test@shop.invalid' commit -m 'Test one client block'
git push
""", user="laborant")
    until("client block", lambda: on(session, "ops-01",
          "curl -s -o /dev/null -w '%{http_code}' -H 'X-Client-Application: quest-e2e-client' http://127.0.0.1/products") == "403", 90)
    on(session, "desk-01", """set -e
cd /home/laborant/platform
git -c user.name='Quest test' -c user.email='test@shop.invalid' revert --no-edit HEAD
git push
""", user="laborant")
    until("client unblock", lambda: on(session, "ops-01",
          "curl -s -o /dev/null -w '%{http_code}' -H 'X-Client-Application: quest-e2e-client' http://127.0.0.1/products") == "200", 90)

    details = json.loads(on(session, "ops-01", "cat /var/lib/quest/run.json"))
    if repair == "auto" and details["incident"]["kind"] == "lock":
        # The private e2e session can read ops state. Learners get the pid through Kibana logs.
        pid = details["blocker_pid"]
        on(session, "desk-01", f"PGHOST=data-01 PGDATABASE=orders PGUSER=ops_db psql -Atc 'SELECT pg_terminate_backend({pid})'", user="laborant")
        until("resolved page", lambda: json.loads(on(session, "ops-01", "curl -fsS http://127.0.0.1:8080/state"))["phase"] == "resolved", 600)
    elif repair == "auto" and details["incident"]["kind"] == "client":
        client = details["incident"]["value"]
        on(session, "desk-01", f"""set -e
cd /home/laborant/platform
git pull --ff-only
printf '%s\\n' '{client}' >> edge/blocked-clients.txt
git add edge/blocked-clients.txt
git -c user.name='Quest test' -c user.email='test@shop.invalid' commit -m 'Block affected client'
git push
""", user="laborant")
        until("resolved page", lambda: json.loads(on(session, "ops-01", "curl -fsS http://127.0.0.1:8080/state"))["phase"] == "resolved", 600)
    elif repair == "wrong":
        kind = details["incident"]["kind"]
        if kind == "lock":
            on(session, "desk-01", """set -e
pid=$(PGHOST=data-01 PGDATABASE=orders PGUSER=ops_db psql -Atc "SELECT pid FROM pg_stat_activity WHERE application_name = 'backup-worker' ORDER BY backend_start DESC LIMIT 1")
PGHOST=data-01 PGDATABASE=orders PGUSER=ops_db psql -Atc "SELECT pg_terminate_backend($pid)"
""", user="laborant")
        elif kind == "client":
            on(session, "desk-01", """set -e
cd /home/laborant/platform
git pull --ff-only
printf '%s\\n' 'large-partner' >> edge/blocked-clients.txt
git add edge/blocked-clients.txt
git commit -m 'Block large partner'
git push
""", user="laborant")
        elif kind == "release":
            bad_commit = details["incident"]["value"]
            decoy = details["incident"]["decoy"]
            if decoy not in {"catalog", "fulfilment"}:
                raise RuntimeError("unexpected release decoy")
            on(session, "desk-01", f"""set -e
cd /home/laborant/platform
git pull --ff-only
decoy_commit=$(git log -1 --format=%H --grep='Update {decoy} release')
git revert --no-edit {bad_commit}
git revert --no-edit "$decoy_commit"
git push
""", user="laborant")
        elif kind == "deep_error":
            on(session, "desk-01", """set -e
kubectl --kubeconfig=/home/laborant/.kube/config -n shop rollout restart deployment/catalog
kubectl --kubeconfig=/home/laborant/.kube/config -n shop rollout status deployment/catalog --timeout=90s
""", user="laborant")
        elif kind == "slow_query":
            column = details["incident"]["fault"]
            if column not in {"shipping_key", "tax_key", "risk_key"}:
                raise RuntimeError("unexpected slow query column")
            on(session, "desk-01",
               f"PGHOST=data-01 PGDATABASE=orders PGUSER=ops_db psql -v ON_ERROR_STOP=1 -c 'CREATE INDEX CONCURRENTLY checkout_wrong_index ON checkout_lookup ({column})'",
               user="laborant")
        elif kind == "retries":
            on(session, "desk-01", """set -e
cd /home/laborant/platform
git pull --ff-only
sed -i '/- name: PAYMENT_RETRIES/{n;s/3/1/;}' apps/storefront/deployment.yaml
git add apps/storefront/deployment.yaml
git -c user.name='Quest test' -c user.email='test@shop.invalid' commit -m 'Reduce checkout retries'
git push
""", user="laborant")
        time.sleep(150)
        phase = json.loads(on(session, "ops-01", "curl -fsS http://127.0.0.1:8080/state"))["phase"]
        if phase in {"resolved", "resolved_late"}:
            raise RuntimeError(f"wrong {kind} fix was accepted")
    elif repair == "auto" and details["incident"]["kind"] == "release":
        bad_commit = details["incident"]["value"]
        on(session, "desk-01", f"""set -e
cd /home/laborant/platform
git pull --ff-only
git revert --no-edit {bad_commit}
git push
""", user="laborant")
        until("resolved page", lambda: json.loads(on(session, "ops-01", "curl -fsS http://127.0.0.1:8080/state"))["phase"] == "resolved", 600)
    elif repair == "auto" and details["incident"]["kind"] == "deep_error":
        bad_commit = details["incident"]["value"]
        on(session, "desk-01", f"""set -e
cd /home/laborant/platform
git pull --ff-only
git revert --no-edit {bad_commit}
git push
""", user="laborant")
        until("resolved page", lambda: json.loads(on(session, "ops-01", "curl -fsS http://127.0.0.1:8080/state"))["phase"] == "resolved", 600)
    elif repair == "auto" and details["incident"]["kind"] == "slow_query":
        index = details["incident"]["value"]
        column = details["incident"]["fault"]
        if (index, column) not in {("checkout_shipping_key", "shipping_key"),
                                  ("checkout_tax_key", "tax_key"), ("checkout_risk_key", "risk_key")}:
            raise RuntimeError("unexpected slow query index")
        on(session, "desk-01",
           f"PGHOST=data-01 PGDATABASE=orders PGUSER=ops_db psql -v ON_ERROR_STOP=1 -c 'DROP INDEX CONCURRENTLY IF EXISTS checkout_wrong_index'",
           user="laborant")
        on(session, "desk-01",
           f"PGHOST=data-01 PGDATABASE=orders PGUSER=ops_db psql -v ON_ERROR_STOP=1 -c 'CREATE INDEX CONCURRENTLY {index} ON checkout_lookup (lower({column}))'",
           user="laborant", timeout=300)
        until("resolved page", lambda: json.loads(on(session, "ops-01", "curl -fsS http://127.0.0.1:8080/state"))["phase"] == "resolved", 600)
    elif repair == "auto" and details["incident"]["kind"] == "retries":
        healthy = details["incident"]["decoy"]
        if healthy not in {"east", "west"}:
            raise RuntimeError("unexpected provider region")
        on(session, "desk-01", f"""set -e
cd /home/laborant/platform
git pull --ff-only
sed -i '/- name: PAYMENT_RETRIES/{{n;s/1/3/;}}' apps/storefront/deployment.yaml
sed -i '/- name: PAYMENT_REGION/{{n;s/value: .*/value: {healthy}/;}}' apps/storefront/deployment.yaml
git add apps/storefront/deployment.yaml
git -c user.name='Quest test' -c user.email='test@shop.invalid' commit -m 'Use healthy checkout provider region'
git push
""", user="laborant")
        until("resolved page", lambda: json.loads(on(session, "ops-01", "curl -fsS http://127.0.0.1:8080/state"))["phase"] == "resolved", 600)
    print("real-VM checks passed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", help="reuse an existing debug session")
    parser.add_argument("--tag", help="start a new debug session from an uploaded image tag")
    parser.add_argument("--digest", action="append", default=[], metavar="TARGET=SHA256",
                        help="pin an uploaded debug image; pass one for each VM target")
    parser.add_argument("--kind", choices=["lock", "client", "release", "deep_error", "slow_query", "retries"], default="lock")
    parser.add_argument("--repair", choices=["auto", "wrong", "none"], default="auto")
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()
    if not args.session and not args.tag:
        parser.error("pass --session or --tag")
    if args.digest and not args.tag:
        parser.error("--digest requires --tag")
    try:
        digests = dict(pair.split("=", 1) for pair in args.digest)
    except ValueError:
        parser.error("each --digest must be TARGET=SHA256")
    if len(digests) != len(args.digest):
        parser.error("each --digest target must be unique")
    started_at = time.monotonic() if not args.session else None
    session = args.session or start(args.tag, args.kind, digests)
    print(f"checking {session}", flush=True)
    if started_at is not None:
        print(f"playground start returned after {time.monotonic() - started_at:.1f}s", flush=True)
    try:
        checks(session, args.repair, started_at)
    finally:
        if not args.session and not args.keep:
            command(["labctl", "playground", "destroy", session], timeout=120)


if __name__ == "__main__":
    main()
