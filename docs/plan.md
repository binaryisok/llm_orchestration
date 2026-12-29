# JEE model orchestration

## Release verification · 2026-12-29

At 177d612, make check and a second full pytest run each passed 81 tests
with zero failures, skips or xfails. No flake reproduced. Both emitted one
Starlette TestClient deprecation warning about httpx. Offline replay, Ruff
and strict mypy passed.

After voice and standalone smoke changes, `make release-check` passed
**86 tests, 0 failures, 0 skipped, 0 xfailed**, with the same one warning.
The local release check includes the offline model replay (1,425,000
simulated nanodollars), Ruff, strict mypy, Docker image health, ledger
persistence and the isolated two-replica smoke.

The drain, metrics and routing changes passed `make release-check` with 96 tests,
including SIGTERM against a live server mid-stream, Prometheus exposition,
signed tier tampering, fallback and durable grading selection.

## Delivered on main

1. `80a0acf` records two complete baseline runs with real PostgreSQL and
   Redis containers and temporary SQLite ledgers.
2. `a7f1278` adds [signed WAV uploads](../README.md#private-voice-upload)
   and UTC creation and expiry tags on HTTP replies and socket audio and
   transcript events. Replays preserve event age. Tests cover a 60-second
   file, malformed or oversized input, budget rejection, invalid provider
   data, expiry, replay and the generated API contract.
3. `a5b1165` adds [make service-smoke](../README.md#standalone-service-smoke)
   to the release gate. It runs without a backend checkout or paid key.
   CI checks the built image and repeats the smoke on the GHCR digest.
4. The README and signing guide describe the service at this revision.
   Compare generated OpenAPI and the pinned [contract inventory](../tests/contracts/README.md)
   when changing a route. Keep internal operations off public ingress.
5. `f67b940` adds [SIGTERM drain](../README.md#graceful-drain) via
   `python -m app.server`. Stop admissions and grading polling, checkpoint
   active turns as interrupted, close with 1012 and reason `Service restarting`,
   and allow three seconds for socket cleanup plus four for pending requests.
   The watchdog exits at nine seconds.
6. `72cec3f` exposes [per-process metrics](../README.md#prometheus-metrics)
   for outcomes, latency histograms, active provider streams, provider
   failures and ledger denials. Restrict unsigned scrapes to private ingress.
7. `f27d923` adds [account model routing](../README.md#account-model-routing).
   Signed `X-Model-Tier` selects ordered allowlists in models.yaml. Omission
   uses free. Plus prefers advanced tutoring and pro also prefers advanced
   grading. Fall back only within the configured chain before dispatch when
   a credential is absent. Reject unknown or exhausted tiers with
   `no_allowed_model`. Check all voice routes up front and persist grading
   tiers for worker retries.

## Interface and limits

| Route | Request | Result |
|---|---|---|
| GET /metrics | Unsigned, private network | 200 Prometheus exposition |
| GET /v1/health | Unsigned | 200 status ok |
| POST /internal/v1/chat | Nonblank text up to 6,000 characters | 200 text |
| POST /internal/v1/voice | audio/wav, mono PCM16, 16 kHz, 1–960,000 samples | 200 transcript, text, base64 PCM16 at 24 kHz, retention |
| GET /internal/v1/usage | Empty body | 200 current minute counts, limits and reset time |
| POST /internal/v1/grading | Idempotency-Key, nonblank script up to 8,000 UTF-8 bytes | 202 grading job |
| GET /internal/v1/grading/{id} | Owner and job UUID | 200 job and verified result if available |
| WS /internal/v2/tutor | Signed upgrade, JSON auth, text or base64 PCM16 | 101 then ready, replay and live events |

[HMAC verification](internal-auth.md) covers every internal request. The
60-second clock tolerance uses a 121-second global nonce reservation.
Internal bodies are capped at 131,072 bytes or 1,924,096 on the voice path.
The [socket](../README.md#tutor) allows a 4,096-byte setup within five
seconds and 2,600,000-byte frames thereafter. Close codes include 1008 for
policy violations, 1009 for size, 1011 for internal failure, 1012 for restart and 1013 for
capacity or conversation contention.

[HTTP errors](../README.md#http-errors) use BAD_REQUEST (400, 405),
UNAUTHORIZED (401), no_allowed_model (403), NOT_FOUND (404), CONFLICT (409), PAYLOAD_TOO_LARGE
(413), UNSUPPORTED_MEDIA_TYPE (415), rate_limited (429), INTERNAL_ERROR
(499, 500), upstream_unavailable (502), service_unavailable (503) and
upstream_timeout (504). Provider retries stop after three attempts and
never replay an accepted response. Tutor turns have 180 seconds and each
grading phase has 120 seconds.

[Account limits](../README.md#account-limits) default to 60 calls and
100,000 text tokens per fixed UTC minute, two concurrent calls or turns
and two sockets. Set the daily nanodollar limit explicitly. Reserve spend
before dispatch and reconcile ambiguous charges manually. The current
catalog reserves 10,240 text tokens for tutoring and 34,304 for grading.
See [models.yaml](../models.yaml) for model selection and pricing.

## Remaining work and rollout constraints

- Keep replicas on one host with a shared SQLite volume, Redis and an
  orchestration-owned PostgreSQL database. Move the ledger and locks to
  shared infrastructure before scaling across hosts.
- Coordinate the private tier signature with the backend before enabling
  the optional advanced key. Existing signed calls stay on the default tier.
- Align private routes with the backend before public rollout. Question
  retrieval, page upload, OCR and end-user deletion are absent. The
  separate nightly stack covers backend integration.
- Enforce retention on backend copies. The service checks hourly for a
  daily purge of transcripts, audio, scripts and pages older than the
  configured window (90 days by default). Text deltas and ledger entries
  remain. See [retention](../README.md#retention).
- Review provider rates, live voice quality and billing before rollout.
  Tests use synthetic responses. Follow the [runbook](runbook.md) for
  image promotion and rollback.
