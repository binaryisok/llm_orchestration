# Signing internal requests

With private routes enabled, every path under `/internal/` requires a signature.
Omit `Authorization`. Send each of these headers exactly once.

| Header | Value |
| --- | --- |
| `x-timestamp` | Unix seconds, 1–12 ASCII decimal digits, within 60 seconds of server time |
| `x-nonce` | Fresh lowercase hyphenated UUID for every attempt, including retries |
| `x-user-id` | User's lowercase hyphenated UUID |
| `x-signature` | Lowercase hexadecimal HMAC-SHA256 computed below |

Use the literal UTF-8 bytes of the shared environment value. The signing string
is a UTF-8 prefix followed by the exact transmitted HTTP body bytes.

```python
import hmac
import os


def sign(method, path, timestamp, nonce, user_id, body):
    prefix = f"{method}\n{path}\n{timestamp}\n{nonce}\n{user_id}\n".encode("utf-8")
    key = os.environ["LLM_HMAC_SECRET"].encode("utf-8")
    return hmac.digest(key, prefix + body, "sha256").hex()
```

Use the uppercase method and the decoded ASGI route path including the leading
slash, excluding the mount root, origin and query string. Preserve trailing
slashes. Each separator is one LF byte. Keep the LF after the user ID even
for an empty body. Serialize JSON once and send those same bytes without
adding a newline. HTTP bodies are limited to 131072 bytes except on
`/internal/v1/voice`, which allows 1924096 bytes. Sign the raw WAV bytes
including the header. For a WebSocket
handshake sign `GET` and an empty body.

The service reserves each valid nonce globally for 121 seconds. Invalid or
replayed credentials return HTTP 401, oversized bodies 413 and an unavailable
nonce store 503. WebSocket authentication failures close with code 1008.

An optional `x-request-id` is excluded from the signature. Use 1–128 ASCII
letters, digits or characters from `._:-`. Missing or invalid IDs are replaced
with a UUID. HTTP response headers and JSON error bodies carry the effective ID.
