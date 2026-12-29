#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export IMAGE="${1:-jee-models:latest}" BACKEND_URL=https://example.invalid
SMOKE_PASSWORD=$(openssl rand -hex 24)
export SMOKE_PASSWORD OPENAI_API_KEY="$SMOKE_PASSWORD"
export ORCHESTRATION_DSN="postgresql://postgres:$SMOKE_PASSWORD@db/postgres"
export REDIS_URL=redis://cache DAILY_LIMIT_NANOS=1 USER_CONCURRENCY=1
export PORT_A=0 PORT_B=0 OTEL_EXPORTER_OTLP_ENDPOINT=
project=smoke-$(openssl rand -hex 10)
stack() { docker compose -p "$project" -f compose.yaml -f smoke.yaml "$@"; }
trap 'stack down -v' EXIT
stack up -d --wait --wait-timeout 90
for service in tutor-a tutor-b; do
  base="http://$(stack port "$service" 8000)"
  curl -fsS "$base/v1/health" | grep -q '"status":"ok"'
  code=$(curl -sS -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' \
    -d '{"text":"hello"}' "$base/internal/v1/chat")
  test "$code" = 401
done
stack exec -T tutor-a .venv/bin/python -c 'from app.ledger import Ledger; Ledger("/data/usage.sqlite",1).reserve("smoke","probe","test",1)'
stack exec -T tutor-b .venv/bin/python -c 'from app.ledger import Ledger; assert Ledger("/data/usage.sqlite",1).spent("smoke")==1'
