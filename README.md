# llm_orchestration

Owns every model call: tutor chat and voice, question retrieval, answer-script grading. Source of truth: TotalEducationn/llm_orchestration (read-only).

Stack: Python 3.12 / FastAPI

See AGENTS.md for the rules agents follow here, and docs/plan.md for the milestone plan.

Use Python 3.12 and uv. Run `make check` to install locked dependencies
and run lint, formatting, strict type checks and tests. Start locally with
`uv run uvicorn app.main:app`. GET /health returns `{"status":"ok"}`.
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
