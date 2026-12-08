#!/usr/bin/env bash
# Manual release only. Promote tested development images without rebuilding them.
set -euo pipefail
cd "$(dirname "$0")/.."
if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: bash playground/publish.sh [vN [tested-source-tag]]"
  echo "Without vN, increment the latest pinned manifest or vN.yaml release."
  exit 0
fi
if (( $# > 2 )); then
  echo "usage: bash playground/publish.sh [vN [tested-source-tag]]" >&2
  exit 2
fi
tag="${1:-}"
if [[ -z "$tag" ]]; then
  tag="$(uv run python -c 'from playground.render_manifest import next_release_tag; print(next_release_tag())')"
fi
source_tag="${2:-dev}"
if [[ ! "$tag" =~ ^v[0-9]+$ || "$source_tag" == "$tag" ]]; then
  echo "pass a new vN tag and a different tested source tag" >&2
  exit 2
fi
snapshot="playground/$tag.yaml"
if [[ -e "$snapshot" ]]; then
  echo "$snapshot already exists; choose a new release version" >&2
  exit 2
fi
echo "Publishing $tag from tested $source_tag images"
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
name="$(uv run python -c 'from playground.render_manifest import published_name; print(published_name() or "")')"
if [[ -n "$name" ]]; then
  labctl playground update "$name" -f "$next"
else
  name="$(labctl playground create kibana-quest --base flexbox -f "$next" --quiet)"
  [[ -n "$name" ]] || { echo "labctl returned no playground name" >&2; exit 1; }
  uv run python playground/render_manifest.py --name "$name" --tag "$tag" "${digests[@]}" --output "$next"
fi
cp "$next" playground/manifest.yaml
cp "$next" "$snapshot"
echo "published $name ($tag)"
