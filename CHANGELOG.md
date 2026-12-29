# Changelog

## M5 · 2026-12-29

- Publish tested images to GHCR by full main commit SHA and verify by digest.
- Deploy two private replicas with Docker Compose on one host. Smoke tests
  cover liveness, private chat authentication and shared ledger persistence.
- Document rollout, backup, verification and rollback in [the runbook](docs/runbook.md).

## M4 · 2026-12-29

- Added offline golden replay for tutor and four grading prompts with a
  simulated spend ceiling and a required CI dependency.
- Added bearer-authenticated private chat, per-user concurrency slots, Redis
  caches, request IDs, OpenTelemetry tracing and [k6 results](docs/load.md).
- Private mode now requires REDIS_URL. Keep both replicas on the same local
  ledger volume and set identical daily and concurrency limits.
