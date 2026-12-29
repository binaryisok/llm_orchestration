# JEE model orchestration
## Release verification · 2026-12-29

At 177d612, make check and a second full pytest run each passed 81 tests
with zero failures, skips or xfails. No flake reproduced. Both emitted one
Starlette TestClient deprecation warning about httpx. Offline replay, Ruff
and strict mypy passed.

## Hardening status

Completed on main, 2026-12-29. See [account limits](../README.md#account-limits)
and [provider failures](../README.md#provider-failures) for deployment settings.

1. `dbc64bd` adds atomic request and token budgets to the daily ledger,
   with HTTP 429, metric and Retry-After. Tests cover settlement, rollover,
   replica visibility, isolation and signed chat responses.
2. `9dedeff` limits sockets per account across processes and permits one
   4 KiB setup frame after HMAC verification. Subsequent messages have a
   2,600,000-byte cap. Tests cover boundaries, rejection and slot release.
3. `0166bc3` shares explicit timeouts, bounded jittered retries and error
   codes across text and audio. Tests cover provider failures, terminal
   socket events, contract envelopes and interrupted output.
4. Updated operator, contract and benchmark documentation.

## Follow-up verification and usage reporting

1. `145035b` exercises the shared transport over loopback HTTP. A stalled
   200 times out without replay. Repeated 502 responses stop at three calls.
2. `b6a685c` monitors HTTP chat disconnects. Tests check provider closure,
   slot release and retained spend on disconnect and task cancellation.
3. `10743a1` pins the backend signing format independently of the test
   client helper, including raw UTF-8 bytes, empty GET bodies, header
   cardinality, timestamp boundaries and replay rejection. Run the nightly
   stack to check compatibility with the actual backend signer.
4. `739a11d` exposes [account usage](../README.md#account-usage) from the
   admission query. Tests cover signed access, isolation, pending holds,
   settlement and rollover.
5. The README documents signing, disconnects and usage. Run `make check`
   (81 tests) and require green CI release and image smoke checks.

Keep replicas on one shared local volume with identical settings. The
fixed minute counters start at deployment. Review route maxima before
lowering budgets and reconcile ambiguous charges manually. Provider tests
use HTTP doubles and a loopback server. No live billing or multi-host rollout is covered.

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
