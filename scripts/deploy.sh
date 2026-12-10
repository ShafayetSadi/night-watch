#!/usr/bin/env bash
# Deploy exactly the committed HEAD (git archive) to the EC2 host, then rebuild and restart.
set -euo pipefail
HOST=${HOST:-ubuntu@3.6.85.55}
DIR=/home/ubuntu/night-watch
cd "$(git rev-parse --show-toplevel)"
SHA=$(git rev-parse HEAD)
[ -n "${ALLOW_DIRTY:-}" ] || [ -z "$(git status --porcelain -- src pyproject.toml uv.lock Dockerfile docker-compose.yml Caddyfile)" ] || { echo "Uncommitted changes in deployed files; commit first." >&2; exit 1; }
ssh "$HOST" "mkdir -p $DIR/data && rm -rf $DIR/src"
git archive --format=tar HEAD | ssh "$HOST" "tar -x -C $DIR"
scp -q .env.prod "$HOST:$DIR/.env"
ssh "$HOST" "chmod 600 $DIR/.env && cd $DIR && echo $SHA > DEPLOYED_SHA && docker compose up -d --build && (docker compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile || true) && docker image prune -f >/dev/null"
ssh "$HOST" "cd $DIR && for i in \$(seq 1 15); do if docker compose exec -T app python -c \"import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3).read().decode())\" 2>/dev/null; then exit 0; fi; sleep 1; done; exit 1"
echo "Deployed $SHA"
