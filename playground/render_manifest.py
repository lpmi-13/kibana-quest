#!/usr/bin/env python3
"""Render the five-VM Kibana Quest playground with pinned rootfs images."""

import argparse
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "playground" / "manifest.yaml"
REGISTRY = "ghcr.io/lpmi-13"
VMS = (
    ("desk-01", "desk", 1, "1536MiB", "172.16.0.10/24", "8GiB"),
    ("app-01", "app-server", 2, "3GiB", "172.16.0.11/24", "12GiB"),
    ("app-02", "app-agent", 2, "2560MiB", "172.16.0.14/24", "12GiB"),
    ("data-01", "data", 1, "1536MiB", "172.16.0.12/24", "8GiB"),
    ("ops-01", "ops", 4, "7GiB", "172.16.0.13/24", "20GiB"),
)


def build(name, tag, digests, debug=False, kind=None):
    if digests and set(digests) != {row[1] for row in VMS}:
        raise ValueError("a digest is required for each rootfs image")
    machines = []
    for machine_name, target, cpu, ram, address, disk in VMS:
        source = f"oci://{REGISTRY}/kibana-quest-{target}-rootfs:{tag}"
        if digests:
            digest = digests[target]
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise ValueError(f"bad digest for {target}")
            source += f"@{digest}"
        machine = {
            "name": machine_name,
            "users": [{"name": "root"}, {"name": "laborant", "default": True}],
            "drives": [{"source": source, "mount": "/", "size": disk}],
            "network": {"interfaces": [{"address": address, "network": "local"}]},
            "resources": {"cpuCount": cpu, "ramSize": ram},
        }
        if machine_name in {"data-01", "ops-01"} and not debug:
            machine["noSSH"] = True
        machines.append(machine)
    tabs = [
        {"id": "incident", "kind": "http-port", "name": "Incident", "machine": "ops-01", "number": 8080, "access": "public"},
        {"id": "kibana", "kind": "http-port", "name": "Kibana", "machine": "ops-01", "number": 5602, "access": "public"},
        {"id": "terminal", "kind": "terminal", "name": "Terminal", "machine": "desk-01"},
        {"id": "ide", "kind": "ide", "name": "IDE", "machine": "desk-01"},
    ]
    if debug:
        tabs.append({"id": "ops-terminal", "kind": "terminal", "name": "ops-01", "machine": "ops-01"})
    who = ["owner"] if debug else ["anyone"]
    manifest = {
        "kind": "playground", "name": name, "base": "flexbox", "title": "Kibana Quest",
        "description": "A small shop is in trouble. Use Kibana to find the cause, then repair it in 30 minutes.",
        "categories": ["linux", "kubernetes", "observability"],
        "markdown": "The Incident tab opens first. Wait there while the lab prepares. When the incident appears, use Kibana and the runbooks in the IDE to fix the problem.",
        "playground": {
            "networks": [{"name": "local", "subnet": "172.16.0.0/24"}],
            "machines": machines, "tabs": tabs,
            "initTasks": {"wait_for_incident": {
                "name": "wait_for_incident", "machine": "ops-01", "init": True,
                "user": "root", "timeout_seconds": 600,
                "run": "#!/bin/bash\ncurl -fsS -m 3 http://127.0.0.1:8080/healthz >/dev/null\n",
            }},
            "accessControl": {"canList": who, "canRead": who, "canStart": who},
        },
    }
    if kind:
        if not debug or kind not in {"lock", "client", "release", "deep_error", "slow_query", "retries"}:
            raise ValueError("incident overrides are for debug sessions only")
        manifest["playground"]["startupFiles"] = [{
            "path": "/etc/quest/kind.env", "content": f"QUEST_KIND={kind}\n", "mode": "600",
            "owner": "root", "machines": ["ops-01"],
        }]
    return manifest


def release_snapshots(directory):
    return [(int(match.group(1)), path) for path in directory.glob("v*.yaml")
            if (match := re.fullmatch(r"v([0-9]+)\.yaml", path.name))]


def published_name(directory=ROOT / "playground"):
    current = directory / "manifest.yaml"
    if not current.exists():
        snapshots = release_snapshots(directory)
        if not snapshots:
            return None
        current = max(snapshots)[1]
    return yaml.safe_load(current.read_text())["name"]


def current_name():
    return published_name() or "kibana-quest"


def next_release_tag(directory=ROOT / "playground"):
    versions = [version for version, _ in release_snapshots(directory)]
    current = directory / "manifest.yaml"
    if current.exists():
        machines = yaml.safe_load(current.read_text())["playground"]["machines"]
        sources = {machine["name"]: machine["drives"][0]["source"] for machine in machines}
        if set(sources) != {row[0] for row in VMS}:
            raise ValueError(f"{current} does not contain the five Quest machines")
        current_versions = set()
        for name, target, *_ in VMS:
            prefix = f"oci://{REGISTRY}/kibana-quest-{target}-rootfs:"
            match = re.fullmatch(re.escape(prefix) + r"v([0-9]+)@sha256:[0-9a-f]{64}", sources[name])
            if not match:
                raise ValueError(f"{current} has an unpinned or invalid image for {name}")
            current_versions.add(int(match.group(1)))
        if len(current_versions) != 1:
            raise ValueError(f"{current} has mixed release versions")
        versions.extend(current_versions)
    if not versions:
        raise ValueError("no published Quest version found in manifest.yaml or vN.yaml")
    return f"v{max(versions) + 1}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", default=current_name())
    parser.add_argument("--tag", default="dev")
    parser.add_argument("--digest", action="append", default=[], metavar="TARGET=SHA256")
    parser.add_argument("--debug", action="store_true")
    parser.add_argument("--output", type=Path, default=MANIFEST)
    args = parser.parse_args()
    digests = dict(pair.split("=", 1) for pair in args.digest)
    args.output.write_text(yaml.safe_dump(build(args.name, args.tag, digests, args.debug), sort_keys=False))


if __name__ == "__main__":
    main()
