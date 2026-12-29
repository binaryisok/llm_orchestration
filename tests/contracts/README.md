The unmodified YAML comes from [website_backend at 5058db4](https://github.com/binaryisok/website_backend/blob/5058db43e26bbb4de50cc1d2eae633e45b41ef40/contracts/openapi.contract.yaml).
Refresh it together with the operation inventory in test_m3.py.

The service implements a private interface. Full public conformance would
require a versioned API migration. The tests check actual HTTP responses
against local OpenAPI and check shared constraints against the YAML.

* GET /v1/health shares status with /healthz and lacks version.
* POST /internal/v1/chat exchanges plain text. The test uses the tutor
  text constraint. Public tutor messages use parts and session IDs.
* POST /internal/v1/voice uses a private binary WAV body and JSON reply.
  The upstream YAML defines socket voice messages only.
* POST /internal/v1/grading and GET /internal/v1/grading/{id} share job ID
  and status constraints. Private jobs lack public timestamps and use a
  different kind. The YAML has no matching private submission operation.
* Legacy errors use the older pinned code vocabulary. Tests check those
  wire codes before translating them for public envelope validation.
  Chat 429, 502, 503 and 504 and private Redis 503 use the YAML vocabulary
  directly. The generated OpenAPI declares these responses by status.
* The internal socket uses conversation_id and integer event cursors.
  Its replay tests exercise the private protocol described in the root README.

The grading gate replays recorded provider chunks by exact prompt through
all four worker phases and compares final marks and corrections with separate
labels. Both fixed scripts are incorrect. This checks orchestration regressions,
not changes in live model behavior or credit for correct answers.
