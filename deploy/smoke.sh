#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export IMAGE="${1:-jee-models:latest}"
SMOKE_PASSWORD=$(openssl rand -hex 24)
export LLM_HMAC_SECRET=$(openssl rand -hex 32)
export SMOKE_PASSWORD OPENAI_API_KEY="$SMOKE_PASSWORD"
export ORCHESTRATION_DSN="postgresql://postgres:$SMOKE_PASSWORD@db/postgres"
export REDIS_URL=redis://cache DAILY_LIMIT_NANOS=1000000000 USER_CONCURRENCY=1
export PORT_A=0 PORT_B=0 OTEL_EXPORTER_OTLP_ENDPOINT=
project=smoke-$(openssl rand -hex 10)
stack() { docker compose -p "$project" -f compose.yaml -f smoke.yaml "$@"; }
export SMOKE_TMP
SMOKE_TMP=$(mktemp -d)
cleanup() { stack down -v || true; rm -rf "$SMOKE_TMP"; }
trap cleanup EXIT
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=provider \
  -addext subjectAltName=DNS:provider -keyout "$SMOKE_TMP/key" -out "$SMOKE_TMP/cert" 2>/dev/null
chmod 644 "$SMOKE_TMP/key"
sed "s|https://api.openai.com/|https://provider:8443/|g" ../models.yaml > "$SMOKE_TMP/models.yaml"
test "$(grep -c endpoint: "$SMOKE_TMP/models.yaml")" = "$(grep -c "endpoint: https://provider:8443/" "$SMOKE_TMP/models.yaml")"
stack up -d --wait --wait-timeout 90
for service in tutor-a tutor-b; do
  base="http://$(stack port "$service" 8000)"
  curl -fsS -H "x-request-id: $project-$service" "$base/v1/health" | grep -q '"status":"ok"'
  stack logs --no-color "$service" | grep -F "INFO request_id=$project-$service method=GET route=/v1/health outcome=200"
  code=$(curl -sS -o /dev/null -w '%{http_code}' -H 'Content-Type: application/json' \
    -d '{"text":"hello"}' "$base/internal/v1/chat")
  test "$code" = 401
done
stack exec -T tutor-a .venv/bin/python -c 'from app.ledger import Ledger; Ledger("/data/usage.sqlite",1).reserve("smoke","probe","test",1)'
stack exec -T tutor-b .venv/bin/python -c 'from app.ledger import Ledger; assert Ledger("/data/usage.sqlite",1).spent("smoke")==1'
# Exercise the image's transport limit before sending an auth frame.
stack exec -T tutor-a .venv/bin/python - <<'PY'
import hmac, os, time, uuid
from websockets.sync.client import connect
from websockets.exceptions import ConnectionClosedError

path = "/internal/v2/tutor"
owner=str(uuid.uuid4())
stamp, nonce = str(int(time.time())), str(uuid.uuid4())
payload = f"GET\n{path}\n{stamp}\n{nonce}\n{owner}\n".encode()
signature = hmac.digest(os.environ["LLM_HMAC_SECRET"].encode(), payload, "sha256").hex()
headers = {"X-User-ID": owner, "X-Timestamp": stamp, "X-Nonce": nonce, "X-Signature": signature}
with connect("ws://localhost:8000"+path, additional_headers=headers) as ws:
    try:
        ws.send("x"*2600001)
        ws.recv(timeout=5)
    except ConnectionClosedError as exc:
        assert exc.rcvd and exc.rcvd.code == 1009, exc
    else:
        raise AssertionError("oversized message reached auth")
PY
stack exec -T tutor-a .venv/bin/python - < smoke_client.py
