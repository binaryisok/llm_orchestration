#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export STACK_TMP
STACK_TMP=$(mktemp -d)
export COMPOSE_PROJECT_NAME="wave-$(openssl rand -hex 6)"
stack() { docker compose -f scripts/stack/compose.yaml "$@"; }
cleanup() {
  stack down -t 2 -v --remove-orphans || true
  docker image rm "$COMPOSE_PROJECT_NAME-llm" "$COMPOSE_PROJECT_NAME-backend" >/dev/null 2>&1 || true
  rm -rf "$STACK_TMP"
}
trap cleanup EXIT
for name in GRADING_IDENTITY_SECRET JWT_SECRET LLM_HMAC_SECRET OPENAI_API_KEY MINIO_ROOT_USER MINIO_ROOT_PASSWORD POSTGRES_PASSWORD; do
  export "$name=$(openssl rand -hex 32)"
done
if [[ -z ${BACKEND_DIR:-} ]]; then
  export BACKEND_DIR="$STACK_TMP/backend"
  git clone -q --depth 1 https://github.com/binaryisok/website_backend "$BACKEND_DIR"
fi
export BACKEND_DIR=$(realpath "$BACKEND_DIR")
git -C "$BACKEND_DIR" rev-parse HEAD
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=provider \
  -addext subjectAltName=DNS:provider -keyout "$STACK_TMP/key" -out "$STACK_TMP/cert" 2>/dev/null
chmod 644 "$STACK_TMP/key"
sed 's|https://api.openai.com/|https://provider:8443/|g' models.yaml > "$STACK_TMP/models.yaml"
stack build backend llm
stack up -d --wait --wait-timeout 90
timeout 120 docker compose -f scripts/stack/compose.yaml exec -T llm .venv/bin/python -u /session.py
