#!/usr/bin/env python3
"""Derive the learner's managed app files from the copied shop manifest."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "rootfs/app-server/opt/shop/manifests/shop.yaml"
TARGET = ROOT / "platform/apps"


def main():
    docs = [doc for doc in yaml.safe_load_all(SOURCE.read_text()) if doc]
    shared = [doc for doc in docs if doc["metadata"]["name"] in {"shop-settings", "postgres", "postgres-data-01"}]
    TARGET.mkdir(parents=True, exist_ok=True)
    (TARGET / "shared.yaml").write_text(yaml.safe_dump_all(shared, sort_keys=False))
    for service in ("storefront", "catalog", "orders", "fulfilment"):
        parts = [doc for doc in docs if doc["metadata"]["name"] == service]
        folder = TARGET / service
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "deployment.yaml").write_text(yaml.safe_dump_all(parts, sort_keys=False))
        (folder / "cronjobs.yaml").write_text("# Scheduled jobs for this service.\n")


if __name__ == "__main__":
    main()
