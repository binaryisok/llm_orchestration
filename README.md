# llm_orchestration

Owns every model call: tutor chat and voice, question retrieval, answer-script grading. Source of truth: TotalEducationn/llm_orchestration (read-only).

Stack: Python 3.12 / FastAPI

See AGENTS.md for the rules agents follow here, and docs/plan.md for the milestone plan.

Use Python 3.12 and uv. Run `make check` to install locked dependencies
and run lint, formatting, strict type checks and tests. Start locally with
`uv run uvicorn app.main:app --ws-max-size 2600000`. GET /v1/health returns `{"status":"ok"}`.
Run `make smoke` with Docker to build and probe the production image.

Model routes and per-token rates in USD nanodollars live in models.yaml.
Supply the named environment variable at runtime. Provider tests use mock
HTTP transports. Review rates against the provider before deployment.

Use `Gateway.from_env(client)` with a dedicated httpx.AsyncClient and
consume `stream` inside contextlib.aclosing. Supply a trusted user ID and
a globally unique request ID. Set DAILY_LIMIT_NANOS in billionths of a USD
per user per UTC day and LEDGER_PATH to a persistent SQLite file. Mount
a named Docker volume at /data. Use one host and one shared ledger.

A request reserves the configured maximum before dispatch. Final provider
usage replaces the reservation at configured standard rates. Failed or
abandoned requests without confirmed usage retain the hold for that UTC day.
Reconcile against provider records before manually settling pending entries.
Request IDs cannot be reused. The ledger stores identifiers and counts,
without prompt or completion text. No public model routes are enabled yet.

## Private M3 integration

Every internal HTTP request and socket upgrade requires LLM_HMAC_SECRET shared
with the backend. Send X-Timestamp (Unix seconds within 60 seconds), X-Nonce
(fresh lowercase UUID), X-User-ID (canonical lowercase UUID from the authenticated
session) and X-Signature (lowercase hex HMAC-SHA256 over method,
path, timestamp, nonce, user ID and exact body joined by LF). Upgrades use GET and an
empty body. Redis must be available to reject replays across replicas.
Reject Authorization headers and token fields. Deploy the matching backend
signer with this change. It must derive the ID from the authenticated session.

The snapshot in app/contracts/openapi.json is from binaryisok/website_backend
at a9da1aba080e432e8949b57d437400679dc58535. It publishes health, auth and
worksheet jobs. The backend owns auth and worksheets.
The socket and grading
interfaces below are provisional. Keep them off public ingress until the
backend publishes their contracts. No question retrieval endpoint is available.

Run Docker for the integration suite. To run the service with these routes,
set ENABLE_PRIVATE_ROUTES=1,
ORCHESTRATION_DSN to a dedicated PostgreSQL database owned by this service,
and the ledger, budget and provider variables in .env.example. Startup applies
app/schema.sql and starts a worker. Use a single host, a persistent ledger
and session-mode PostgreSQL connections. Protect the database and backups as
student data. Events include transcripts and synthesized audio. Grading rows
contain scripts and phase outputs.

### Retention

With private routes enabled, the worker checks hourly for a daily purge.
PostgreSQL serializes runs across replicas. RETENTION_DAYS defaults to 90.
Only rows strictly older than the window expire. Transcript and TTS replay
events expire individually. Chat messages remain. Legacy events without a
creation timestamp start their window at migration. Grading jobs expire
with their scripts and phase outputs. The current API accepts text only.
The grading_pages table stores page bytes and OCR text in PostgreSQL and
expires them by page creation time. No external object store is configured.
Each run writes only its timestamp and counts to retention_audit in the
same transaction. Failed page deletions retry on the next hourly check.

### Tutor

Connect to /internal/v2/tutor. Send JSON text within five seconds.
The first frame has type auth, version 2,
conversation_id and optional integer last_event_id (default 0).
Expect ready with version and heartbeat_seconds followed by persisted
events after that cursor. One socket owns each user/conversation pair.
Retry close 1013 after the previous connection releases its lock.
Close 1008 covers malformed input, invalid cursors and authentication
or heartbeat failure. Reply to ping with pong within one interval.

Send type text with text or type voice with audio and include a unique
client_message_id on either. IDs use the backend idempotency key alphabet.
Audio is one utterance of up to 60 seconds of base64 mono signed 16-bit
little-endian PCM at 16 kHz. Output audio is 24 kHz PCM in the same encoding.
Transcription is followed by text deltas and sequential audio chunks.
Each event has type, event_id, client_message_id and data. Types are
transcript, delta, audio, done, error and interrupted. Store the latest
processed event_id for reconnect. Send interrupt with client_message_id
to cancel an active turn and discard buffered playback. A disconnected
unfinished generation ends with interrupted on resume. Resume replays output,
and each new prompt uses only the current turn. Duplicate submissions return
duplicate, changed payloads return conflict and overlapping turns return busy.
These acknowledgements and heartbeats are ephemeral.

### Grading

POST /internal/v1/grading with Idempotency-Key and
a JSON body like `{"script":"Question 1 ... Answer ..."}` (up to 8000 UTF-8
bytes). The 202 response contains id, kind grading and status. Poll
GET /internal/v1/grading/{id} with the same account for the verified text
result. A changed script under the same key returns 409.

Workers lock one row per phase with SKIP LOCKED and atomically checkpoint
locate, hunt, grade and verify. Connection loss releases the lock. Restart
resumes from the first missing output. If the ledger already recorded that
phase without a committed output, the job fails closed for manual billing
review. Provider and budget failures also end the job as failed.

## M4 hardening

Private mode also requires REDIS_URL. Use the same dedicated database, Redis,
USER_CONCURRENCY (default 2) and local /data volume on both replicas.
POST /internal/v1/chat with `{"text":"Explain gravity"}`
returns `{"text":"..."}`. Chat returns 429 on budget rejection. A slot
covers one tutor turn including audio or one grading phase.

Run `uv run --locked python -m app.evals` from the repo root. CI gates every
build on the same offline replay. Review rendered prompts in evals/golden.json
against app/prompts.py, update the simulated stream, expected output and usage
together when intended, and include the diff for review. Two synthetic cases
per prompt exercise the production stream decoder. The aggregate ceiling is
2,000,000 nanodollars at catalog rates. Replay incurs zero provider spend and
cannot measure live answer quality. See [load results](docs/load.md) and
[operations](docs/runbook.md).

## M5 release

Run `make release-check` with Docker Compose. Main publishes the tested image
to GHCR and smoke tests the digest. See [rollout and rollback](docs/runbook.md)
and the [changelog](CHANGELOG.md).

## Headless stack test

Run `scripts/e2e-stack.sh` with Docker Compose v2+, Bash, Git, OpenSSL and
GNU timeout. Set BACKEND_DIR to an existing website_backend checkout to
override the fresh default-branch clone. The nightly workflow runs at
03:23 UTC and also supports manual dispatch.

The runner builds both services, starts separate PostgreSQL instances,
Redis and MinIO, generates temporary credentials and runs a client inside
the orchestration container. A local HTTPS provider streams deterministic
SSE through the production model adapter. No paid API key is needed.
The runner removes its containers and volumes on exit. See
[backend findings](docs/integration-findings.md) for the public interrupt
and tracing limitations covered by the private socket checks.
