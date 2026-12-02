#!/usr/bin/env python3
"""Generate disposable VM credentials outside the tracked platform repo."""

import json
import secrets
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "rootfs" / "generated"
NAMES = ("orders_app", "reporting_ro", "evaluator_ro", "ops_db", "k3s_join", "k3s_user")


def load_values():
    path = OUT / "passwords.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    values = {name: old.get(name) or secrets.token_urlsafe(24) for name in NAMES}
    path.write_text(json.dumps(values, indent=2) + "\n")
    path.chmod(0o600)
    return values


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    values = load_values()
    roles = {
        "orders_app": "LOGIN",
        "reporting_ro": "LOGIN",
        "evaluator_ro": "LOGIN",
        "ops_db": "LOGIN",
    }
    (OUT / "roles.sql").write_text("\n".join(
        f"CREATE ROLE {name} {flags} PASSWORD '{values[name]}';"
        for name, flags in roles.items()
    ) + "\n")
    (OUT / "orders-db-secret.yaml").write_text(json.dumps({
        "apiVersion": "v1", "kind": "Secret",
        "metadata": {"name": "orders-db", "namespace": "shop"},
        "stringData": {"password": values["orders_app"]},
    }))
    common = {"flannel-iface": "eth0"}
    (OUT / "k3s-server.yaml").write_text(json.dumps({
        **common, "node-ip": "172.16.0.11", "token": values["k3s_join"],
        "tls-san": ["app-01"], "write-kubeconfig-mode": "0600",
        "disable": ["traefik", "servicelb", "metrics-server", "local-storage"],
        "disable-helm-controller": True, "disable-network-policy": True,
        "disable-cloud-controller": True,
        "kube-apiserver-arg": ["token-auth-file=/etc/rancher/k3s/tokens.csv"],
    }))
    (OUT / "k3s-agent.yaml").write_text(json.dumps({
        **common, "server": "https://app-01:6443", "token": values["k3s_join"],
        "node-ip": "172.16.0.14",
    }))
    (OUT / "tokens.csv").write_text(f"{values['k3s_user']},learner,learner,system:masters\n")
    (OUT / "kubeconfig").write_text(json.dumps({
        "apiVersion": "v1", "kind": "Config",
        "clusters": [{"name": "shop", "cluster": {"server": "https://app-01:6443", "insecure-skip-tls-verify": True}}],
        "users": [{"name": "learner", "user": {"token": values["k3s_user"]}}],
        "contexts": [{"name": "shop", "context": {"cluster": "shop", "user": "learner", "namespace": "shop"}}],
        "current-context": "shop",
    }))
    (OUT / "desk.env").write_text(f"PGPASSWORD={values['ops_db']}\n")
    (OUT / "ops.env").write_text(
        f"QUEST_EVALUATOR_PASSWORD={values['evaluator_ro']}\n"
        f"QUEST_OPS_DB_PASSWORD={values['ops_db']}\n"
    )
    for name in ("roles.sql", "orders-db-secret.yaml", "k3s-server.yaml", "k3s-agent.yaml",
                 "tokens.csv", "kubeconfig", "desk.env", "ops.env"):
        (OUT / name).chmod(0o600)
    key = OUT / "id_ed25519"
    if not key.exists():
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "quest-desk", "-f", str(key)], check=True)


if __name__ == "__main__":
    main()
