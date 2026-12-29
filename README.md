# llm_orchestration

Runs the JEE tutor, voice turns and asynchronous answer-script grading.

Stack: Python 3.12 / FastAPI

See AGENTS.md for the rules agents follow here, and docs/plan.md for the milestone plan.

Use Python 3.12 and uv. Run `make check` to install locked dependencies
and run lint, formatting, strict type checks and tests. Start locally with
`uv run --locked python -m app.server`. GET /v1/health returns `{"status":"ok"}`.
Run `make smoke` with Docker to build and probe the production image.

Model routes and per-token rates in USD nanodollars live in models.yaml.
Supply the named environment variable at runtime. Provider tests use mock
HTTP transports. Review rates against the provider before deployment.

Use `Gateway.from_env(client)` with a dedicated httpx.AsyncClient and
select `gateway.for_tier(tier, "tutor")` before consuming its `stream` inside contextlib.aclosing. Supply a trusted user ID and
a globally unique request ID. Set DAILY_LIMIT_NANOS in billionths of a USD
per user per UTC day and LEDGER_PATH to a persistent SQLite file. Mount
a named Docker volume at /data. Use one host and one shared ledger.

A request reserves the configured maximum before dispatch. Final provider
usage replaces the reservation at configured standard rates. Failed or
abandoned requests without confirmed usage retain the hold for that UTC day.
Reconcile against provider records before manually settling pending entries.
Request IDs cannot be reused. The ledger stores identifiers and counts,
without prompt or completion text. No public model routes are enabled yet.

## API surface

Health, metrics and the FastAPI documentation routes are mounted by default.
Set `ENABLE_PRIVATE_ROUTES=1` to mount the signed internal operations.

| Method and path | Success | Input and output |
|---|---|---|
| GET `/metrics` | 200 | Unsigned Prometheus exposition for private scrapers |
| GET `/v1/health` | 200 | Process liveness, `{"status":"ok"}`. No dependency checks |
| POST `/internal/v1/chat` | 200 | JSON `text` in and JSON `text` out |
| POST `/internal/v1/voice` | 200 | Binary WAV in, JSON transcript, text, PCM and retention out |
| GET `/internal/v1/usage` | 200 | Empty body, current account minute totals |
| POST `/internal/v1/grading` | 202 | JSON script and Idempotency-Key, job state |
| GET `/internal/v1/grading/{id}` | 200 | Owner-scoped job by UUID, result on success |
| WebSocket `/internal/v2/tutor` | 101 | Signed upgrade, JSON text frames, event replay |

FastAPI also serves GET `/openapi.json`, `/docs`, `/docs/oauth2-redirect` and
`/redoc` without signatures. Restrict these at ingress. OpenAPI covers HTTP.
The [socket protocol](#tutor) is documented separately.

### HTTP errors

Errors carry `code`, `message`, `details` and `request_id`. Match the code
case exactly. The response includes X-Request-ID. Invalid or absent request
IDs are replaced by a UUID. The optional incoming ID and grading key each
accept 1–128 characters matching `[A-Za-z0-9._:-]` per character.

| HTTP | Code | Meaning |
|---|---|---|
| 400 | `BAD_REQUEST` | Invalid schema, WAV data, identifier or prompt size |
| 401 | `UNAUTHORIZED` | Invalid, missing or replayed signature, or Authorization header |
| 403 | `no_allowed_model` | Tier has no usable candidate for a required route |
| 404 | `NOT_FOUND` | Unknown path or no grading job for this account |
| 405 | `BAD_REQUEST` | Unsupported method |
| 409 | `CONFLICT` | Grading key reused with changed script or tier |
| 413 | `PAYLOAD_TOO_LARGE` | Internal HTTP body exceeds byte cap, checked before signature |
| 415 | `UNSUPPORTED_MEDIA_TYPE` | Voice upload lacks audio/wav |
| 429 | `rate_limited` | Account limit, with Retry-After in seconds |
| 499 | `INTERNAL_ERROR` | Chat or voice client disconnected, normally visible only in logs |
| 500 | `INTERNAL_ERROR` | Unhandled service failure |
| 502 | `upstream_unavailable` | Provider rejection or invalid output |
| 503 | `service_unavailable` | Process draining, nonce store or provider unavailable |
| 504 | `upstream_timeout` | Provider or turn timeout |

### Private integration

Every internal HTTP request and socket upgrade requires LLM_HMAC_SECRET shared
with the backend. Send X-Timestamp (Unix seconds within 60 seconds), X-Nonce
(fresh lowercase UUID), X-User-ID (canonical lowercase UUID from the authenticated
session) and X-Signature (lowercase hex HMAC-SHA256 over method,
path, timestamp, nonce, user ID and exact body joined by LF). When sending
X-Model-Tier, prepend the version and tier as described in the
[signing guide](docs/internal-auth.md). Upgrades use GET and an
empty body. Redis must be available to reject replays across replicas.
Omit Authorization headers and extra JSON fields. The body cap is 131,072
bytes except on the voice path. Each valid nonce is reserved for 121 seconds.
Deploy the matching backend
signer with this change. It must derive the ID from the authenticated session.
See [signing details](docs/internal-auth.md). The independent signing tests in
`tests/test_signing_contract.py` exercise grading and socket requests with
real Redis, including both 60-second boundaries and nonce replay. The
nightly stack exercises the backend checkout against this service.

The snapshot in app/contracts/openapi.json is from binaryisok/website_backend
at a9da1aba080e432e8949b57d437400679dc58535. It publishes health, auth and
worksheet jobs. The backend owns auth and worksheets.
The [newer YAML contract](tests/contracts/README.md) is pinned separately.
The internal interfaces are provisional. Keep them off public ingress until the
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
PostgreSQL serializes runs across replicas. RETENTION_DAYS must be positive and defaults to 90.
Only rows strictly older than the window expire. Transcript and TTS replay
events expire individually. Socket text deltas remain. Legacy events without a
creation timestamp start their window at migration. Grading jobs expire
with their scripts and phase outputs. Grading accepts text only.
The grading_pages table stores page bytes and OCR text in PostgreSQL and
expires them by page creation time. No external object store is configured.
Each run writes only its timestamp and counts to retention_audit in the
same transaction. Failed page deletions retry on the next hourly check.

### Private voice upload

Send a signed POST to `/internal/v1/voice` with `Content-Type: audio/wav`.
Sign the exact binary WAV body. Supply mono 16-bit PCM at 16 kHz, from one
sample to 60 seconds, at most 1,924,096 bytes including headers. HTTP 200
returns JSON with `transcript`, tutor `text`, `audio` (base64 mono signed
16-bit little-endian PCM), `sample_rate_hz` (24000) and `retention`.
The response is no-store. Decode audio once and play it without a WAV header.
The combined reply is capped at 12,000,000 decoded bytes. Use the tutor
socket for incremental playback.

Both the HTTP reply and each socket transcript or audio event carry
`retention.created_at` and `retention.expires_at` as ISO 8601 UTC strings.
Expire backend copies by this deadline. Replays use the original event
creation time and configured retention window. HTTP voice content stays
in memory and bypasses prompt caching. Only socket events support replay.

### Tutor

Connect to /internal/v2/tutor with a signed upgrade. The server verifies
HMAC before accepting. Send one JSON text setup message within five seconds,
at most 4,096 UTF-8 bytes. A ping or invalid first message ends setup.
Subsequent messages may use up to 2,600,000 UTF-8 bytes each. Close 1009
means oversized input. Keep the Uvicorn transport cap shown above to bound
buffering before the application sees a complete message.

The first frame has type auth, version 2,
conversation_id and optional integer last_event_id (default 0).
Expect ready with version and heartbeat_seconds followed by persisted
events after that cursor. One socket owns each user/conversation pair.
Retry close 1013 after the previous connection releases its lock.
Close 1008 covers malformed input, invalid cursors and authentication
or heartbeat failure. Reply to ping with pong within one interval.

Send type text with text or type voice with audio and include a unique
client_message_id on either. Conversation and message IDs follow the
same 1–128 character rule as grading
keys. A cursor must be an integer from zero through 2^63 − 1. Nonzero cursors
must still exist for that account and conversation. The heartbeat interval is
20 seconds and sends time out after 10 seconds. A database or runtime failure
can close the socket with 1011. Rejection before upgrade can appear as HTTP
403 to a network client.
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
These acknowledgements and heartbeats are ephemeral. Error data can also
be `generation_failed` for invalid audio or an unclassified generation error.
The base64 input field accepts 4–2,560,000 characters. The current catalog
caps transcripts at 4,096 UTF-8 bytes and each synthesis call at 4,096
input characters and 12,000,000 output bytes.

### Grading

POST /internal/v1/grading with Idempotency-Key and
a JSON body like `{"script":"Question 1 ... Answer ..."}` (up to 8000 UTF-8
bytes). The 202 response contains id, kind grading and status. Poll
GET /internal/v1/grading/{id} with the same account for the verified text
result. A changed script or tier under the same key returns 409.
Scripts must be nonblank and contain no NUL. The job moves from `queued`
to `running` and then `succeeded` or `failed`. A failure can occur in the
first phase. Only a verified job includes `result`. Each phase output must
be nonblank, NUL-free and at most 6,000 UTF-8 bytes.

Workers lock one row per phase with SKIP LOCKED and atomically checkpoint
locate, hunt, grade and verify. Connection loss releases the lock. Restart
resumes from the first missing output. If the ledger already recorded that
phase without a committed output, the job fails closed for manual billing
review. Provider and budget failures also end the job as failed.

## Account model routing

The backend derives `X-Model-Tier` from the authenticated account and signs
it with the user ID on each POST or socket upgrade. Strip client-supplied
values. See the [versioned signing example](docs/internal-auth.md).
The pinned backend contract lists plan IDs but does not define this private
header. Coordinate signer rollout before enabling advanced models. Existing
signatures without a tier use the catalog default, currently `free`. A socket
keeps the signed tier until reconnect. Grading stores the tier at submission
and resolves it for each phase. Older jobs with a null tier use the default.

[models.yaml](models.yaml) defines ordered candidates for each operation.
The current chains are shown in priority order.

| Tier | Chat and voice tutor | Grading |
|---|---|---|
| free | tutor | grading |
| plus | advanced_tutor → tutor | grading |
| pro | advanced_tutor → tutor | advanced_grading → grading |

The baseline aliases use GPT-5.4 mini with `OPENAI_API_KEY`. Advanced
aliases use [GPT-5.4](https://developers.openai.com/api/docs/models/gpt-5.4)
and require `OPENAI_ADVANCED_API_KEY`. Each tier permits the same
`transcribe` and `speak` aliases. Selection takes the first listed model
with a nonblank credential. Voice checks all three routes before transcription.
An unknown tier, missing route, empty list or exhausted chain returns HTTP
403 or a terminal socket error with data `no_allowed_model` before any
provider call or budget reservation. A phase that loses access fails the job.
Malformed, duplicated or tampered tier headers fail authentication.

The selected model determines limits, reservation and settlement. Budget
rejections, provider failures and partial responses never trigger a model
switch. Transport retries stay on the selected model.

## Runtime limits and operations

### Graceful drain

Use the image entry point or `uv run --locked python -m app.server`
(one process per replica, `PORT` defaults to 8000). Running Uvicorn directly
bypasses the drain handler. Allow at least 10 seconds before forced shutdown.

On SIGTERM the process rejects new HTTP work with 503 while the listener
closes, stops taking new turns and stops polling for grading work. It allows
up to three seconds for socket cleanup. Active turns cancel generation,
persist an `interrupted` event unless already terminal, then close with
1012 and reason `Service restarting`. Reconnect with the last processed
event ID. If cleanup was cut short, resume marks unfinished turns interrupted.
Uvicorn then gives outstanding requests up to four seconds to finish before
cancelling them. Grading retains committed phases. Unconfirmed charges keep
their holds. A nine-second watchdog forces exit with status 1 if shutdown hangs.

### Prometheus metrics

Scrape unsigned `GET /metrics` on each replica over the private network.
Block public ingress. The endpoint is omitted from OpenAPI and its own
traffic is excluded. Counters reset on restart. Labels omit account IDs,
request IDs, prompts and raw paths.

| Series | Meaning |
|---|---|
| `llm_requests_total{protocol,outcome}` | Completed HTTP requests by status and socket sessions by close code, accepted disconnect or failure |
| `llm_request_duration_seconds` | Histogram by protocol including the full socket lifetime |
| `llm_active_streams` | Provider calls in progress, including connection and retry time |
| `llm_provider_errors_total{code}` | Terminal provider errors after retries |
| `llm_budget_rejections_total{metric}` | Daily spend, minute request or token limits and concurrency denials |

For fleet HTTP p95 latency in seconds, use
`histogram_quantile(0.95, sum by (le) (rate(llm_request_duration_seconds_bucket{protocol="http"}[5m])))`.


Private mode also requires REDIS_URL. Both replicas must share the dedicated
database, Redis, local /data volume and limit settings. SQLite transactions
and file locks coordinate processes on **one host**. Deploy all replicas
together. Separate hosts or volumes would give accounts independent limits.

### Account limits

| Environment variable | Default | Per authenticated account |
|---|---:|---|
| USER_REQUESTS_PER_MINUTE | 60 | Model calls admitted in a fixed UTC minute |
| USER_TOKENS_PER_MINUTE | 100000 | Text input and output tokens in that minute |
| DAILY_LIMIT_NANOS | Required | Spend in USD nanodollars per UTC day |
| USER_CONCURRENCY | 2 | Simultaneous tutor turns including audio, chat calls and grading phases combined |
| USER_STREAM_LIMIT | 2 | Open tutor sockets including setup, replay and idle time |

Set integer values. Concurrency and socket limits must be positive. A zero
budget blocks calls consuming that resource. Each grading phase, transcription,
text completion and speech synthesis call counts as one logical request.
Transport retries share its reservation. Audio uses seconds or characters
for cost and consumes no text tokens. A voice turn may hit a limit partway
through. The separate socket limit returns close 1013 on saturation.

Text admission holds the route's maximum input plus maximum output from
models.yaml, currently 10,240 tokens for tutor and 34,304 for grading.
A lower minute budget blocks that route even for a short prompt. Reported
usage replaces the hold in its original minute. Interrupted calls retain
the token hold until rollover. Fixed windows allow bursts across boundaries.
Startup adds the admissions table to existing ledgers. Counting starts on
deployment and prior daily charges remain in force.

Chat and socket text accept 1–6,000 characters including at least one
non-whitespace character. The complete JSON-escaped prompt plus 32 bytes
must fit 8,192 UTF-8 bytes for tutoring or 32,768 for grading. Text output
limits are 2,048 and 1,536 tokens respectively.

POST /internal/v1/chat with `{"text":"Explain gravity"}` returns
`{"text":"..."}`. Account rejection returns HTTP 429 with `rate_limited`,
the request ID, and `details.metric` set to `requests_per_minute`,
`tokens_per_minute`, `daily_nanos` or `concurrency`. Retry-After gives
seconds to the next minute or UTC midnight, or one second for busy slots.
Sign retries with a new nonce. Socket turns report a terminal error with
`data` set to `rate_limited`. Grading admission happens asynchronously
per phase. Busy phases wait and exhausted budgets fail the job.

### Account usage

Send a signed `GET /internal/v1/usage` with an empty body and a fresh nonce.
The verified X-User-ID selects the account. No account parameter is needed.
A successful response has HTTP 200 and `Cache-Control: no-store`.

```json
{"requests":2,"tokens":19,"request_limit":60,"token_limit":100000,"resets_at":1800000060}
```

The counts and limits apply to the current fixed UTC minute. `resets_at`
is the next minute boundary in Unix seconds. The limiter includes pending
text reservations in `tokens`, so this number can fall after settlement.
Audio calls count toward `requests` only. Reading usage consumes no model
budget. For daily cost reconciliation use the persistent usage ledger.

### Abandoned streams

When HTTP chat or voice receives a disconnect, it cancels generation and waits for
the provider stream to close. Access logs can show 499 for that request.
A tutor socket disconnect cancels its active turn. A matching interrupt
keeps the socket open. Cancellation releases the concurrency slot. The
provider may charge for work already dispatched, so calls without final
usage retain their reservations.

### Provider failures

Text, transcription and speech calls have 5-second pool and connection
timeouts, a 15-second write timeout and a 30-second read inactivity timeout.
The whole tutor turn, upload generation or chat has 180 seconds and a grading phase has 120.
Up to three attempts cover connection failures, pool timeouts and provider
HTTP 408, 429, 500, 502, 503 and 504. Delays use uniform jitter from zero to
100 ms then zero to 200 ms. Read or write failures and HTTP 200 responses
are never replayed. Check billing before retrying an ambiguous failure.

| Chat and voice HTTP | Code and socket error data | Cause |
|---|---|---|
| 502 | `upstream_unavailable` | Connection failure, invalid or incomplete output, other provider rejection |
| 503 | `service_unavailable` | Credential lost after selection or exhausted provider 429 or 503 |
| 504 | `upstream_timeout` | Timeout or exhausted provider 408 or 504 |

These responses and account limits use the lower-case codes in the
[pinned backend contract](tests/contracts/README.md). Private HTTP nonce
verification also returns 503 when Redis is unavailable. Other legacy
errors retain the older uppercase vocabulary. The generated private
OpenAPI describes the status-specific envelopes. Provider bodies stay
out of errors. Tests use simulated providers and real Redis and PostgreSQL.

### Offline evaluation

`python -m app.evals` runs two offline checks and makes no network calls.

**Tutor evaluation harness** ([app/tutor_eval.py](app/tutor_eval.py)). The
fixed cases in [evals/tutor_cases.json](evals/tutor_cases.json) cover free
fall, mole concept, the product rule, a standard limit, Newton's second law
and a prompt-injection attempt. For each case the harness renders the
reviewed tutor prompt and calls the production adapter (`provider.stream`)
for the tier's first tutor candidate in models.yaml. An in-process fake
provider answers with recorded SSE chunks and usage. It rejects any request
whose endpoint, model, prompt or placeholder credential differs from what the
tier should send. Real keys are never used: the harness sets the model's key
variable to `offline-eval` for the run and then restores it.

```sh
uv run --offline --no-sync python -m app.evals                      # default tier, eval-report.json
uv run --offline --no-sync python -m app.evals --tier plus --report /tmp/plus.json
uv run --offline --no-sync python -m app.evals --cases my_cases.json
```

The JSON report records the tier, model key and name, tutor prompt version
and, per case, the answer, any adapter error, total and first-token latency
in milliseconds, input and output tokens, and four rubric checks: answered,
includes every `must_include` term, contains no `must_not_include` term, and
stays within `max_output_tokens`. Term matching ignores case. The summary has
pass and fail counts, p50, p95 and max latency, first-token p50, token totals
and simulated nanodollars at catalog rates. The run fails if any case fails
or if the file's `prompt_version` differs from the current tutor prompt.
In that case the report is still written and the command exits nonzero.
Latency covers local rendering, the adapter and the fake transport only, so
use it to catch regressions in this service, not to estimate provider speed.
To add a case, append an entry with `id`, `input`, `chunks`, `usage` and
`rubric`. When the tutor prompt version changes, review every case and bump
`prompt_version` in the file.

**Prompt replay.** Run `uv run --locked python -m app.evals` from the repo root. CI gates every
build on both checks and uploads eval-report.json as an artifact. Review rendered prompts in evals/golden.json
against app/prompts.py, update the simulated stream, expected output and usage
together when intended, and include the diff for review. Two synthetic cases
per prompt exercise the production stream decoder. The aggregate ceiling is
2,000,000 nanodollars at catalog rates. Replay incurs zero provider spend and
cannot measure live answer quality. See [load results](docs/load.md) and
[operations](docs/runbook.md).

## Known gaps

- No question retrieval, public tutor API, scanned-script upload or OCR route.
  HTTP chat and voice are single turns without idempotency or replay.
- The backend must enforce expiry on its copies. The service has no user
  deletion endpoint. Purging socket audio and transcripts leaves text
  deltas, turn digests and billing records. A purged cursor requires a new
  replay from zero or a surviving cursor.
- The ledger and locks require one host. Ambiguous charges require manual
  review. The standalone smoke verifies the provider protocol with synthetic
  data. It does not measure live transcription, speech quality or billing.

## Release

Run `make release-check` with Docker Compose. Main publishes the tested image
to GHCR and smoke tests the digest. See [rollout and rollback](docs/runbook.md)
and the [changelog](CHANGELOG.md).

## Standalone service smoke

Run `make service-smoke` from the repository root with Docker Compose v2+,
Make, Bash, curl and OpenSSL. CI runs it through `make release-check` and
repeats `bash deploy/smoke.sh IMAGE` against the published image digest.
The script starts two replicas on random loopback ports, PostgreSQL, Redis
and a local HTTPS provider with disposable credentials. No backend checkout
or paid API key is needed. It checks health and trace IDs, unsigned denial,
ledger sharing, oversized socket rejection, signed chat, WAV transcription
and synthesis, usage and a four-phase grading result. Look for
`Signed chat, voice, usage and grading passed` and exit code zero. The exit
trap removes the Compose stack, volumes and temporary certificate material.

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
