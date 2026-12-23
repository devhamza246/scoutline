#!/usr/bin/env bash
# Deploy scoutline on the server from the image CI built for a commit.
#   scripts/deploy-server.sh [FULL_SHA]    (default: current origin/main after a fast-forward)
# Pulls ghcr.io/devhamza246/scoutline-app:<sha> (needs `docker login ghcr.io` on this host) and starts the
# stack with --no-build. Any pull failure falls back to a local build of the same commit, so a deploy never depends
# on the registry. SCOUTLINE_IMAGE_MODE=build forces the local build. Both the image and docker-compose.yml come from
# the requested commit, whatever is checked out, so passing an older SHA is a rollback.
set -euo pipefail
cd "$(dirname -- "${BASH_SOURCE[0]}")/.."
sha="${1:-}"
if [[ -z "$sha" ]]; then
    git fetch origin main && git merge --ff-only FETCH_HEAD
    sha=$(git rev-parse HEAD)
fi
[[ "$sha" =~ ^[0-9a-f]{40}$ ]] || { echo "need a full 40-hex commit SHA" >&2; exit 2; }
git cat-file -e "$sha^{commit}" 2>/dev/null || git fetch origin main
file=$(mktemp)
trap 'rm -f "$file"' EXIT
git show "$sha:docker-compose.yml" > "$file"
image="ghcr.io/devhamza246/scoutline-app:$sha"
export SCOUTLINE_IMAGE_TAG="$sha"
compose=(docker compose --project-directory . -f "$file" --env-file .env)
if [[ "${SCOUTLINE_IMAGE_MODE:-pull}" != build ]] \
    && "${compose[@]}" pull --quiet api \
    && docker image inspect "$image" >/dev/null 2>&1; then
    echo "Deploying CI-built image for $sha"
else
    echo "CI image unavailable or disabled; building $sha locally" >&2
    git archive "$sha" | docker build -t "$image" -
fi
"${compose[@]}" up -d --no-build --wait
echo "Deployed scoutline ${sha:0:12}"
