#!/usr/bin/env bash
# Manual release only. Promote tested development images without rebuilding them.
set -euo pipefail
cd "$(dirname "$0")/.."
tag="${1:?pass an immutable version tag, such as v2}"
source_tag="${2:-dev}"
if [[ ! "$tag" =~ ^v[0-9]+$ || "$source_tag" == "$tag" ]]; then
  echo "pass a new vN tag and a different tested source tag" >&2
  exit 2
fi
registry=ghcr.io/lpmi-13
targets=(desk app-server app-agent data ops)
anonymous="$(mktemp -d)"
next="$(mktemp --suffix=.yaml)"
trap 'rm -rf "$anonymous" "$next"' EXIT
digests=()
for target in "${targets[@]}"; do
  source="$registry/kibana-quest-$target-rootfs:$source_tag"
  image="$registry/kibana-quest-$target-rootfs:$tag"
  source_digest="$(DOCKER_CONFIG="$anonymous" docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$source")"
  if existing="$(DOCKER_CONFIG="$anonymous" docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$image" 2>/dev/null)"; then
    if [[ "$existing" != "$source_digest" ]]; then
      echo "$image already exists with a different digest" >&2
      exit 1
    fi
  else
    docker pull "$registry/kibana-quest-$target-rootfs@$source_digest"
    docker tag "$registry/kibana-quest-$target-rootfs@$source_digest" "$image"
    docker push "$image"
  fi
  digest="$(DOCKER_CONFIG="$anonymous" docker buildx imagetools inspect --format '{{.Manifest.Digest}}' "$image")"
  if [[ "$digest" != "$source_digest" ]]; then
    echo "$image did not retain the tested digest" >&2
    exit 1
  fi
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
