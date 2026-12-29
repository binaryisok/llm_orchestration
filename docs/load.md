# Tutor load test · 2026-12-29

k6 v2.4.0 on Linux amd64 ran eight virtual users for 30 seconds. Each user
posted chat, opened a fresh socket, authenticated, sent one text turn, checked
the answer and done event, closed and paused 100 ms. Each route completed
1,653 times (54.62/s each). All 3,306 correctness checks passed.

| Measurement | p95 budget | median | p95 | maximum |
|---|---:|---:|---:|---:|
| HTTP chat duration | <150 ms | 9.75 ms | 41.88 ms | 235.53 ms |
| Socket connect through close | <250 ms | 26 ms | 57 ms | 376 ms |

These are orchestration budgets on loopback with two Uvicorn workers,
PostgreSQL 17, Redis 7 and a shared SQLite ledger. MockTransport returns
identity and one model delta locally. The run excludes real inference, audio,
external network delays and telemetry export. Repeated questions warm Redis.

Use disposable empty databases. The benchmark trusts synthetic identities
and writes events. Keep it on loopback. Set ORCHESTRATION_DSN, REDIS_URL and
LEDGER_PATH to isolated test resources and export the same disposable LLM_HMAC_SECRET in both shells.
The recorded runs predate per-minute budgets. For this isolated benchmark
only, set `USER_REQUESTS_PER_MINUTE=10000` in the server shell so repeated
requests by the same virtual user can measure latency without hitting 429.

```sh
uv run --locked uvicorn load.server:app --ws-max-size 2600000 --port 18181 --workers 2 --no-access-log
docker run --rm -e LLM_HMAC_SECRET -v "$PWD/load:/load:ro" --network host grafana/k6:2.4.0 run --quiet /load/tutor.js
```

## Chat alone

On 2026-12-29 the chat-only run measured **92.75 ms p95** against the
150 ms threshold. All 1,798 requests returned HTTP 200 and the expected
answer (59.72 requests/s, median 16.26 ms, maximum 1.19 s). This measures
k6 HTTP request duration with the same loopback setup and simulated
dependencies described above. The run overlapped local test activity.
Use the same server command and run the following in the second shell.

```sh
docker run --rm -e LLM_HMAC_SECRET -v "$PWD/load:/load:ro" --network host grafana/k6:2.4.0 run --quiet /load/chat.js
```
