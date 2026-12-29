# Orchestration operations

## Start and verify

Use Python 3.12 and run make check and make smoke. Inject settings from
.env.example via the secret manager. Keep private routes behind a trusted
gateway that terminates TLS, limits request sizes and strips untrusted trace
headers. Use a dedicated PostgreSQL
database with session connections and DDL privileges for startup. Set a
dedicated Redis URL and restrict both stores to service clients. Start
`uv run --locked python -m app.server` and verify GET /v1/health returns
200 and status ok. This is liveness only. Verify a private chat without
a signature returns 401 and a synthetic authorized turn returns text
before admitting traffic. Authorized turns incur spend.

Scrape [metrics](../README.md#prometheus-metrics) separately on each private
replica. For restarts, remove one replica from rotation, send SIGTERM and
allow at least ten seconds for [drain](../README.md#graceful-drain).
Verify health and a signed turn before rotating the next replica.

## Logs and model configuration

Uvicorn writes access and error logs to stdout and stderr. Local runs show
them in the launching terminal. For Docker use the host logging driver or run
`docker compose -p orchestration -f deploy/compose.yaml logs --since 15m tutor-a tutor-b`.
Use request IDs to correlate traces. Avoid dumping environment variables,
authorization headers, scripts or audio into incident reports.

The repository root `models.yaml` ships as `/srv/models.yaml`. Check tutor,
grading, transcribe and speak routes for model, HTTPS endpoint, key variable
name, limits and unit prices. Never store key values there. Review provider
compatibility and billing units before changing a route. Run
`make release-check`, publish a new image and deploy by digest as below.

## Provider failure

1. Check both replicas, traces, provider status and quota. Distinguish local
   budget and concurrency rejection from upstream 429. For upstream 401/403
   verify key access and model permissions. For timeouts or 5xx check DNS,
   egress and the configured endpoint from the deployment network.
2. Text streaming makes up to three attempts for transient failures before
   first output. Never replay partial streams or uncertain paid jobs.
   Drain affected traffic during sustained failures. Roll back a bad route
   to the last verified image and reconcile holds as described below.
3. Confirm recovery with an authorized synthetic turn and verify ledger
   settlement before restoring traffic. Liveness alone cannot test a key.

## Rotate a provider key

Create a replacement with access to all configured routes. Update
`OPENAI_API_KEY` in the secret manager and refresh the deployment environment
without printing it. Keep the old key valid during normal rotation.
Drain tutor-a at the proxy, wait for active calls to finish, then run

```sh
docker compose -p orchestration -f deploy/compose.yaml up -d --no-deps --force-recreate --wait tutor-a
```

Probe port 18080 and run an authorized synthetic turn directly against it.
Return it to service and repeat for tutor-b on 18081. Revoke the old key
after verifying both. On failure restore the old secret and recreate the
affected replica. For suspected exposure revoke immediately, drain traffic
and use a fresh key for recovery.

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
After green main CI, push a version tag on that commit. Tag CI promotes
the SHA image, pulls the version tag, checks digest equality and runs the
same smoke test before GitHub release publication.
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
