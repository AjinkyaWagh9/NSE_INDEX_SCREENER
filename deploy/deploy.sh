#!/usr/bin/env bash
# Usage (run by SSM as root): /opt/indices/deploy.sh <full-image-uri> <ecr-registry>
# Pulls the image, restarts the app, waits for health, rolls back automatically on failure.
set -euo pipefail
IMAGE="$1"
REGISTRY="$2"
DIR=/opt/indices
REGION="${AWS_REGION:-ap-south-1}"
cd "$DIR"

aws ecr get-login-password --region "$REGION" | docker login --username AWS --password-stdin "$REGISTRY"

PREV="$(grep '^APP_IMAGE=' .env | cut -d= -f2- || true)"
sed -i "s|^APP_IMAGE=.*|APP_IMAGE=${IMAGE}|" .env
docker compose pull app
docker compose up -d --remove-orphans

for _ in $(seq 1 30); do
  CID="$(docker compose ps -q app)"
  if [ -n "$CID" ] && [ "$(docker inspect -f '{{.State.Health.Status}}' "$CID")" = "healthy" ]; then
    echo "Deployed and healthy: ${IMAGE}"
    echo "${PREV}" > .previous_image
    docker image prune -f >/dev/null
    exit 0
  fi
  sleep 4
done

echo "App did not become healthy; rolling back to ${PREV}" >&2
docker compose logs --tail=80 app >&2 || true
if [ -n "${PREV}" ] && [[ "${PREV}" != "<"* ]]; then
  sed -i "s|^APP_IMAGE=.*|APP_IMAGE=${PREV}|" .env
  docker compose up -d
fi
exit 1
