# Changelog

## v1.0.0 · 2026-12-29

### M5 · 2026-12-29

- Promote the tested commit image to the Git version tag, pull it back and
  verify its digest and two-replica deployment. Use single-platform manifests.

- Publish tested images to GHCR by full main commit SHA and verify by digest.
- Deploy two private replicas with Docker Compose on one host. Smoke tests
  cover liveness, private chat authentication and shared ledger persistence.
- Document rollout, backup, verification and rollback in [the runbook](docs/runbook.md).

### M4 · 2026-12-29

- Added offline golden replay for tutor and four grading prompts with a
  simulated spend ceiling and a required CI dependency.
- Added bearer-authenticated private chat, per-user concurrency slots, Redis
  caches, request IDs, OpenTelemetry tracing and [k6 results](docs/load.md).
- Private mode now requires REDIS_URL. Keep both replicas on the same local
  ledger volume and set identical daily and concurrency limits.

### M3

- Pinned the backend OpenAPI snapshot and added backend identity checks,
  resumable tutor sockets, interruptible transcription and audio playback.
- Added private idempotent grading submissions and status polling. PostgreSQL
  workers checkpoint locate, hunt, grade and verify and stop on uncertain spend.
- Kept tutor and grading interfaces private pending upstream contracts.
  Question retrieval is still unavailable.

### M2

- Added shared SQLite usage accounting, daily UTC budgets, unique request
  reservations and settlement from confirmed provider usage. Uncertain
  outcomes retain their reservation.

### M1

- Added validated model routing, token limits and pricing in models.yaml,
  runtime credentials and OpenAI-compatible streaming with usage reporting
  and bounded retries before the first text.

### M0 and repository setup

- Established the service brief, contributor rules and delivery plan.
- Bootstrapped Python 3.12 FastAPI with credential-free liveness, locked
  dependencies, environment template, non-root Docker image and CI for
  linting, formatting, typing, tests and container smoke checks.
