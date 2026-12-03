#!/usr/bin/env python3
"""Measure a Git push reaching k3s and Nginx, and verify drift is restored."""

import argparse
import json
import time

from run import on, until


def edge_status(session, client):
    return on(session, "ops-01", "curl -s -o /dev/null -w '%{http_code}' "
              f"-H 'X-Client-Application: {client}' http://127.0.0.1/products")


def catalog_replicas(session):
    return on(session, "app-01", "kubectl --kubeconfig=/etc/rancher/k3s/k3s.yaml "
              "-n shop get deployment catalog -o jsonpath='{.spec.replicas}'")


def audit(session):
    client = f"quest-latency-{int(time.time())}"
    assert edge_status(session, client) == "200"
    assert catalog_replicas(session) == "2"
    pushed = False
    try:
        on(session, "desk-01", f"""set -e
cd /home/laborant/platform
git pull --ff-only
printf '%s\\n' '{client}' >> edge/blocked-clients.txt
sed -i 's/^  replicas: 2$/  replicas: 3/' apps/catalog/deployment.yaml
git add edge/blocked-clients.txt apps/catalog/deployment.yaml
git -c user.name='Quest test' -c user.email='test@shop.invalid' commit -m 'Test platform apply latency'
git push
""", user="laborant")
        pushed = True
        pushed_at = time.monotonic()
        until("edge block", lambda: edge_status(session, client) == "403", 45)
        edge_seconds = round(time.monotonic() - pushed_at, 2)
        until("catalog replica apply", lambda: catalog_replicas(session) == "3", 45)
        cluster_seconds = round(time.monotonic() - pushed_at, 2)
    finally:
        if pushed:
            on(session, "desk-01", """set -e
cd /home/laborant/platform
git -c user.name='Quest test' -c user.email='test@shop.invalid' revert --no-edit HEAD
git push
""", user="laborant")
            until("edge unblock", lambda: edge_status(session, client) == "200", 45)
            until("catalog replica revert", lambda: catalog_replicas(session) == "2", 45)

    drift = "quest-drift-probe"
    assert edge_status(session, drift) == "200"
    on(session, "ops-01", """set -e
printf '%s\\n' 'quest-drift-probe 1;' >> /etc/nginx/blocked-clients.map
nginx -t
systemctl reload nginx
""")
    assert edge_status(session, drift) == "403"
    drift_at = time.monotonic()
    until("manual drift restoration", lambda: edge_status(session, drift) == "200", 45)
    drift_seconds = round(time.monotonic() - drift_at, 2)

    print(json.dumps({"session": session, "push_to_edge_seconds": edge_seconds,
                      "push_to_cluster_seconds": cluster_seconds,
                      "manual_drift_restored_seconds": drift_seconds}, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", required=True)
    audit(parser.parse_args().session)
