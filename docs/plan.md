# JEE model orchestration
## Hardening status

1. Implemented shared per-account minute budgets and HTTP 429 retry hints.
2. Implemented one 4 KiB setup frame, 2,600,000-byte messages and shared socket slots.
3. Implemented explicit provider timeouts, jittered pre-acceptance retries and mapped errors for text and audio.
4. Pending operator documentation and final verification.

## M3 scope update

The requested M3 combines the tutor, voice and grading work originally
sequenced below as M3 through M5. See README for the pinned backend
revision and private interfaces pending upstream publication. The
remaining sections record the original plan.


Build a Python 3.12 FastAPI process. Keep model calls inside this service.
At planning time binaryisok/website_backend has no published contracts.
Only expose process liveness until upstream publishes its schemas. Pin their
revision before implementing shared routes, events, identities or errors.
Use versioned HTTP clients and never connect to another service's database.

## Delivery and commit order

Each numbered milestone below is one task and one commit on main, in order.
Include this plan in M0. Run locked dependency install, Ruff checks and format,
strict mypy and all pytest tests before each push. CI repeats these gates and
smokes the production image. Require passing checks before rollout.

### M0 · chore: bootstrap FastAPI service and continuous integration

- Deliver app assembly in app/main.py and GET /health in app/health.py.
  The probe checks process liveness without network access or credentials.
- pyproject.toml and uv.lock pin tooling and dependencies. Dockerfile runs
  as non-root. .dockerignore excludes local state. .env.example and README.md
  describe setup. .github/workflows/ci.yml runs on pushes and pull requests.
- tests/test_health.py checks status, body, generated OpenAPI and method
  rejection. Smoke the same probe on a running container.
- Risk of environment drift is controlled by using the same lock in both builds.

### M1 · feat: load model routes and stream OpenAI-compatible completions

- models.yaml owns every selectable model, endpoint, credential variable name,
  token limits and pricing. app/catalog.py validates routes at load time.
  app/provider.py streams text with final usage over HTTP using injected clients.
- tests/test_catalog.py rejects unknown routes, unsafe URLs and invalid rates.
  tests/test_provider.py exercises request shape, SSE framing, usage, transient
  retries, permanent errors, truncated streams and failures after first output.
- Risk of duplicate output requires bounded retries only before first text.
  Keep credentials out of exceptions and load them only when making a call.
  Review prices and provider capabilities before enabling traffic.

### M2 · feat: enforce user budgets with a durable usage ledger

- app/ledger.py owns a local SQLite file on a persistent volume for a single
  host. Atomically reserve worst-case spend per user and UTC day by unique
  request ID. Record usage, reconcile successful calls and retain conservative
  charges on interrupted or ambiguous calls. Use integer currency units.
  app/gateway.py wraps the adapter and enforces admission before dispatch.
- tests/test_ledger.py uses real temporary SQLite files with multiple connections
  for contention, replay, day rollover, restart and isolation. tests/test_gateway.py
  covers rejection before IO, success, failure, cancellation and pricing.
  Exercise persistence in the service container. No separate DB server or queue.
- Risk of stranded reservations requires operational review before release.
  Migrate to service-owned PostgreSQL before multi-host deployments and run
  migrations and concurrency tests against real PostgreSQL in CI.

### M3 · feat: deliver contracted tutor chat and question retrieval

- app/contracts/ pins website_backend schemas. app/routers/tutor.py handles
  authentication and contract mapping. app/tutor/pipeline.py combines context,
  question lookup through app/clients/questions.py and budgeted generation.
  Bind gateway lifetime and environment settings in app/main.py.
- tests/contracts/ validates OpenAPI, error envelopes and stream ordering.
  tests/tutor/ covers identity isolation, prompt limits, missing retrieval,
  disconnects and dependency timeouts with versioned HTTP doubles.
- Risk of prompt injection requires treating retrieved content as untrusted
  data and filtering by authorized student scope. Block release on schema drift.

### M4 · feat: support voice tutoring over the shared socket protocol

- app/routers/voice.py owns connection lifecycle. app/tutor/voice.py manages
  bounded audio buffers, interruption, transcription and synthesis through
  budgeted adapters in app/audio/. Extend models.yaml for audio rates.
- tests/voice/ replays protocol fixtures, malformed frames, reconnect,
  backpressure, cancellation and billing across audio and text stages.
- Risk of orphaned calls requires structured cancellation and timeouts.
  Exclude student recordings and transcripts from logs.

### M5 · feat: run durable four-phase answer-script grading

- app/jobs/store.py and migrations/ persist jobs, leases and phase outputs in
  owned PostgreSQL. app/jobs/worker.py resumes locate, hunt, grade, verify in
  order. app/jobs/phases/ keys outputs by job, input revision and phase.
  app/routers/grading.py implements upstream submission and status contracts.
- tests/jobs/ boots real PostgreSQL, checks migrations, concurrent claims,
  crash recovery at each boundary, duplicate delivery, budget exhaustion,
  verification disagreement and authorized status/error responses.
- Risk of duplicate paid work requires durable request IDs and reconciliation
  before retrying unknown outcomes. Keep scripts private and enforce retention.
