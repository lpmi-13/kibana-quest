#!/usr/bin/env bash
# Manual release only. Requires the guide release gate and a tested incident.
set -euo pipefail
cd "$(dirname "$0")/.."
tag="${1:?pass a new immutable tag, such as v1}"
registry=ghcr.io/lpmi-13
targets=(desk app-server app-agent data ops)
make images TAG="$tag" REGISTRY="$registry"
anonymous="$(mktemp -d)"
next="$(mktemp --suffix=.yaml)"
trap 'rm -rf "$anonymous" "$next"' EXIT
digests=()
for target in "${targets[@]}"; do
  image="$registry/kibana-quest-$target-rootfs:$tag"
  docker push "$image"
  digest="$(DOCKER_CONFIG="$anonymous" docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$image")"
  digests+=(--digest "$target=$digest")
done
uv run python playground/render_manifest.py --tag "$tag" "${digests[@]}" --output "$next"
if [[ -f playground/manifest.yaml ]]; then
  name="$(uv run python -c 'import yaml; print(yaml.safe_load(open("playground/manifest.yaml"))["name"])')"
  labctl playground update "$name" -f "$next"
  cp "$next" playground/manifest.yaml
else
  name="$(labctl playground create kibana-quest --base flexbox -f "$next" --quiet)"
  uv run python playground/render_manifest.py --name "$name" --tag "$tag" "${digests[@]}"
fi
echo "published $name ($tag)"
