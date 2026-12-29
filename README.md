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
