import os
import subprocess
import importlib.util
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("publish_manifest", ROOT / "playground/render_manifest.py")
manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest)
DIGESTS = {target: "sha256:" + "a" * 64
           for target in ("desk", "app-server", "app-agent", "data", "ops")}


def write_manifest(path, tag):
    path.write_text(yaml.safe_dump(manifest.build("quest-test", tag, DIGESTS)))


def test_publish_version_advances_latest_pinned_release(tmp_path):
    write_manifest(tmp_path / "v5.yaml", "v5")
    assert manifest.next_release_tag(tmp_path) == "v6"
    assert manifest.published_name(tmp_path) == "quest-test"
    write_manifest(tmp_path / "manifest.yaml", "v6")
    assert manifest.next_release_tag(tmp_path) == "v7"


def test_publish_version_rejects_mixed_manifest_tags(tmp_path):
    current = manifest.build("quest-test", "v5", DIGESTS)
    current["playground"]["machines"][1]["drives"][0]["source"] = (
        current["playground"]["machines"][1]["drives"][0]["source"].replace(":v5@", ":v6@")
    )
    (tmp_path / "manifest.yaml").write_text(yaml.safe_dump(current))
    with pytest.raises(ValueError, match="mixed release versions"):
        manifest.next_release_tag(tmp_path)


def test_publish_without_tag_selects_next_release_before_docker(tmp_path):
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\nexit 66\n")
    docker.chmod(0o755)
    result = subprocess.run(
        ["bash", "playground/publish.sh"], cwd=ROOT, text=True, capture_output=True,
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"}, check=False,
    )
    assert result.returncode == 66
    assert f"Publishing {manifest.next_release_tag()} from tested dev images" in result.stdout
