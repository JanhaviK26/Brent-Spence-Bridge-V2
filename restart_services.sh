#!/bin/bash
# Production stack for ucii2: Apache -> host :3001 -> nginx (static + /api)

set -e
cd "$(dirname "$0")"

# Use system dockerd (Docker Desktop socket often breaks with 500 errors).
export DOCKER_HOST="${DOCKER_HOST:-unix:///var/run/docker.sock}"
docker context use default >/dev/null 2>&1 || true

echo "=== 1. Build React for production (served by nginx) ==="
if command -v npm >/dev/null 2>&1; then
  npm run build
else
  echo "npm not found; building with Docker..."
  docker run --rm -v "$(pwd):/app" -w /app node:18-alpine sh -c "npm ci && npm run build"
fi

if [ ! -f build/index.html ]; then
  echo "ERROR: build/index.html missing — build failed"
  exit 1
fi

echo "=== 2. Restart Docker (backend + nginx on 127.0.0.1:3001) ==="
# --remove-orphans also stops the old mysql/adminer/ollama containers. Their
# named volumes are kept; remove them by hand if you no longer need the data.
docker compose down --remove-orphans 2>/dev/null || docker-compose down --remove-orphans 2>/dev/null || true
docker compose up -d --build --remove-orphans 2>/dev/null || docker-compose up -d --build --remove-orphans

echo "=== 3. Wait for services ==="
for i in $(seq 1 40); do
  if curl -sf http://localhost:3001/api/health >/dev/null 2>&1; then
    echo "OK  /api/health"
    break
  fi
  echo "waiting... ($i)"
  sleep 5
done

curl -sf http://localhost:3001/api/health && echo "" || {
  echo "FAIL /api/health — backend logs:"
  docker logs brent-backend --tail 40 2>/dev/null || true
}

HTTP=$(curl -sf -o /dev/null -w "%{http_code}" http://localhost:3001/ || echo "000")
echo "Frontend / -> HTTP $HTTP"

docker compose ps 2>/dev/null || docker-compose ps

echo ""
echo "Apache (ucii2) should proxy ONLY to:  http://127.0.0.1:3001"
