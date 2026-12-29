# Orchestration operations

## Start and verify

Use Python 3.12 and run make check and make smoke. Inject settings from
.env.example via the secret manager. Keep private routes behind a trusted
gateway that terminates TLS, limits request sizes and strips untrusted trace
headers. Point BACKEND_URL at the backend origin. Use a dedicated PostgreSQL
database with session connections and DDL privileges for startup. Set a
dedicated Redis URL and restrict both stores to service clients. Start
`uv run --locked uvicorn app.main:app` and verify GET /v1/health returns
200 and status ok. This is liveness only. Verify a private chat without
Authorization returns 401 and a synthetic authorized turn returns text
before admitting traffic. Authorized turns incur spend.

## Diagnose

- Set OTEL_SERVICE_NAME and OTEL_EXPORTER_OTLP_ENDPOINT for OTLP HTTP.
  Search traces by request_id from X-Request-ID or the error body. HTTP and
  socket requests propagate W3C trace context and request IDs to HTTP clients.
  Grading phases use the durable job UUID. Never put personal data in IDs.
- For 429, inspect active turns and today's usage. Each user has a fixed
  number of nonblocking file locks. Closing a turn or process frees its slot.
  Never delete lock files while running. Busy jobs retry on worker polls.
  Inspect pending charges with the following read-only query.

```sql
SELECT request_id, day, reserved FROM usage WHERE amount IS NULL;
```

Reconcile provider usage before calling Ledger.settle with verified counts
and cost. Keep uncertain holds. Never reset a failed phase for blind retry.
For a growing queue check worker connectivity, PostgreSQL locks, provider
credentials, pricing and budget limits. Check free disk and connection counts.
A socket close 1013 means another session owns the conversation. Reconnect
with last_event_id after backoff. For 1011 inspect database availability.

Redis caches per-owner session turn digests and question-specific tutor
prompts for 300 seconds. Cache errors fall back to PostgreSQL and prompt
rendering. On restore clear the dedicated cache before restart. Protect
transcripts, scripts and backups as student data. Keep payloads out of logs.
Drain traffic and stop both replicas before taking coordinated PostgreSQL
and ledger backups or restoring them. Preserve the ledger volume, verify
ownership by UID 10001, reconcile intervening spend and test replay before
opening traffic. Keep one host with local file locking until ledger migration.

## Release and rollback

Every main push runs replay, repository checks, container probes and an
isolated two-replica smoke test before publishing
`ghcr.io/binaryisok/llm_orchestration:<full-commit-sha>`. CI pulls the
published image and repeats the deployment smoke by digest. Require the
eval and test checks in branch protection. Never promote a failed run.
Use `make release-check` locally with Docker Compose v2 or later.

1. Record the current IMAGE digest. Back up the ledger and PostgreSQL as
   above. Use one Docker host and a stable project name. Supply the private
   settings listed above from the environment. The manifest uses /data on
   a shared named volume and expects external PostgreSQL and Redis reachable
   from both containers. Authenticate Docker to GHCR with package read access.
2. Export IMAGE from the successful workflow summary. Check it on the target
   host and start the services with the following commands.

```sh
docker pull "$IMAGE"
bash deploy/smoke.sh "$IMAGE"
docker compose -p orchestration -f deploy/compose.yaml up -d --wait
docker compose -p orchestration -f deploy/compose.yaml ps
curl -fsS http://127.0.0.1:18080/v1/health
curl -fsS http://127.0.0.1:18081/v1/health
```

3. Verify authorized chat and reconnect across both ports with a test
   account. Configure the trusted host proxy to balance both loopback ports,
   support WebSocket upgrade and allow the heartbeat interval. Keep public
   ingress disabled pending upstream contracts.
4. On failure drain, restore the prior IMAGE value and repeat the Compose
   command and probes. Check schema compatibility before downgrade. M4 and
   M5 need no destructive migration. Never remove production volumes.
   The smoke script uses a unique project, random ports, disposable databases
   and a generated credential. Its cleanup deletes only that project's volumes.
