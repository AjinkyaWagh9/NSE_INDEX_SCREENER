#!/usr/bin/env bash
# Usage (run by SSM as root): /opt/indices/deploy.sh <full-image-uri> <ecr-registry>
#
# Pulls the image, restarts only the app, waits until a container created from that image is
# healthy, then starts/refreshes Caddy. If the pull fails or the new app is not healthy within
# ~2 minutes, .env is restored to the previous image, the app is restarted on it and the script
# exits 1.
#
# Files in DEPLOY_DIR (default /opt/indices):
#   .env             APP_IMAGE= is rewritten here; AWS_REGION= is read from here.
#   .deploy.lock     flock target so two deploys never overlap.
#   .previous_image  written after a successful deploy: the image that was live before it.
#                    Manual rollback: ./deploy.sh "$(cat .previous_image)" <ecr-registry>
#
# Exit codes: 0 deployed and healthy, 1 failed (rolled back when possible), 2 bad usage.
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "Usage: $0 <full-image-uri> <ecr-registry>" >&2
  exit 2
fi
IMAGE="$1"
REGISTRY="$2"
DIR="${DEPLOY_DIR:-/opt/indices}"
cd "$DIR"

exec 9>"$DIR/.deploy.lock"
flock -n 9 || { echo "another deploy is running" >&2; exit 1; }

REGION="$(grep '^AWS_REGION=' .env | tail -n 1 | cut -d= -f2- || true)"
REGION="${REGION:-ap-south-1}"
PREV="$(grep '^APP_IMAGE=' .env | tail -n 1 | cut -d= -f2- || true)"

# Rewrites APP_IMAGE in .env (appending the line if missing). Writes through a temp file and
# copies back with cat so .env keeps its owner and mode (works with GNU and BSD sed).
set_image() {
  local tmp
  tmp="$(mktemp "$DIR/.env.XXXXXX")"
  if grep -q '^APP_IMAGE=' .env; then
    sed "s|^APP_IMAGE=.*|APP_IMAGE=$1|" .env > "$tmp"
  else
    cat .env > "$tmp"
    if [ -s "$tmp" ] && [ -n "$(tail -c 1 "$tmp")" ]; then echo >> "$tmp"; fi
    printf 'APP_IMAGE=%s\n' "$1" >> "$tmp"
  fi
  cat "$tmp" > .env
  rm -f "$tmp"
}

rollback() {
  echo "Deploy of ${IMAGE} failed" >&2
  docker compose logs --tail=80 app >&2 || true
  if [ -n "${PREV}" ] && [[ "${PREV}" != "<"* ]]; then
    echo "Rolling back to ${PREV}" >&2
    set_image "${PREV}"
    docker compose up -d --no-deps app || true
  else
    echo "No previous image to roll back to; leaving ${IMAGE} in .env" >&2
  fi
}

aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$REGISTRY"

set_image "${IMAGE}"
if ! docker compose pull app; then
  rollback
  exit 1
fi
# Start only the app: a full `up` would block on Caddy's depends_on: service_healthy and
# exit non-zero before we get a chance to roll back.
docker compose up -d --no-deps --remove-orphans app || true

for _ in $(seq 1 30); do
  CID="$(docker compose ps -q app 2>/dev/null || true)"
  STATUS=""
  RUNNING=""
  if [ -n "$CID" ]; then
    STATUS="$(docker inspect -f '{{.State.Health.Status}}' "$CID" 2>/dev/null || true)"
    RUNNING="$(docker inspect -f '{{.Config.Image}}' "$CID" 2>/dev/null || true)"
  fi
  # A failed `up` leaves the old container running and healthy; only the new image counts.
  if [ "$STATUS" = "healthy" ] && [ "$RUNNING" = "$IMAGE" ]; then
    if ! docker compose up -d; then
      rollback
      exit 1
    fi
    echo "Deployed and healthy: ${IMAGE}"
    echo "${PREV}" > .previous_image
    docker image prune -f >/dev/null || true
    exit 0
  fi
  sleep 4
done

echo "App did not become healthy within 120 s" >&2
rollback
exit 1
