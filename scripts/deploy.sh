#!/usr/bin/env bash
# Deploy exactly the committed HEAD (git archive) to the EC2 host, then rebuild and restart.
set -euo pipefail
HOST=${HOST:-ubuntu@3.6.85.55}
DIR=/home/ubuntu/night-watch
cd "$(git rev-parse --show-toplevel)"
SHA=$(git rev-parse HEAD)
[ -n "${ALLOW_DIRTY:-}" ] || [ -z "$(git status --porcelain -- src pyproject.toml uv.lock Dockerfile docker-compose.yml Caddyfile)" ] || { echo "Uncommitted changes in deployed files; commit first." >&2; exit 1; }
ssh "$HOST" "mkdir -p $DIR/data"
git archive --format=tar HEAD | ssh "$HOST" "tar -x -C $DIR"
scp -q .env.prod "$HOST:$DIR/.env"
ssh "$HOST" "cd $DIR && echo $SHA > DEPLOYED_SHA && docker compose up -d --build && docker image prune -f >/dev/null"
echo "Deployed $SHA"
