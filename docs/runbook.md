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
