#!/usr/bin/env bash
# Local single-machine demo: API + built site on 127.0.0.1:8700, peer on localhost:8701.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
PG="${AGENTTRUST_PG:-postgresql://postgres@127.0.0.1:5433}"
DB="${AGENTTRUST_DB:-agenttrust_dev}"
mkdir -p /tmp/at-logs
PYTHONPATH="$ROOT/packages/operation-core:$ROOT/services/agenttrust-api" \
AGENTTRUST_DSN="${PG/postgres@/agenttrust_app@}/$DB" AGENTTRUST_MIGRATE_DSN="$PG/$DB" \
AGENTTRUST_SECURE_COOKIES=0 AGENTTRUST_FAULTS=1 AGENTTRUST_ACTION_ORIGIN=http://127.0.0.1:8700 \
AGENTTRUST_STATIC_DIR="$ROOT/apps/agenttrust-web/dist" PORT=8700 \
  nohup python3 -m agenttrust_api > /tmp/at-logs/api.log 2>&1 &
nohup node "$ROOT/third_party/agentify-website/scripts/serve_site.mjs" "$ROOT/apps/agenttrust-peer/site" \
  --port 8701 --open-as localhost > /tmp/at-logs/peer.log 2>&1 &
sleep 2
curl -fsS http://127.0.0.1:8700/health/ready && echo
echo "AgentTrust: http://127.0.0.1:8700/   Peer: http://localhost:8701/"
