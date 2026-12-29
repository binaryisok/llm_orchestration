# Stack run against website_backend

Reproduced on 2026-12-29 with binaryisok/website_backend
`b5a73b11d3200ca798a41da1c6a2c15e7809a26a`. Both open issues belong
to **website_backend**. Run `scripts/e2e-stack.sh` to reproduce against
the current default branch or set BACKEND_DIR to a checkout of this SHA.

## Public interrupt arrives too late and fails validation

Authenticate on /v1/tutor and send a text turn with client_message_id
`first`. Immediately after the first delta send
`{"type":"interrupt","client_message_id":"first"}`. The client receives
another delta, done, then error BAD_REQUEST. The error path requests
close 4400. Reconnecting after the first event replays the second delta
and done.

In src/tutor/transport.ts the message promise chain waits for the entire
turn in src/tutor/session.ts. In src/tutor/protocol.ts the client union
also excludes interrupt. The gateway needs an interrupt control path
during generation, forwarding in src/clients/tutor.ts and a durable
interrupted terminal in the published protocol and persistence layer.
The nightly test explicitly checks the current rejection. Update that
expectation to interrupted and its replay when the contract ships.

## Public upgrade loses X-Request-ID

Send X-Request-ID on the /v1/tutor handshake. In the observed run
`9c0adccb-6418-4d10-b763-29d21595f99a` became
`1495b0c5-1013-40a8-8102-ff7d0470c723` at the HTTPS provider.
src/tutor/transport.ts does not pass the header to session and
src/clients/tutor.ts sends only signing headers on the upstream upgrade.
Validate or generate an ID at ingress, return it on the upgrade and
forward it on each private handshake. Then require equality in the public
probe too.

## Passing paths

On /internal/v2/tutor the supplied request ID, upgrade response header,
provider's recorded X-Request-ID and first streamed delta all matched
`134b22a5-c178-4243-b55b-16ce3b6ebcc3`. The test provider echoes the
received header as content solely for this assertion. Production answers
do not contain trace metadata. Interrupt stopped a delayed stream, the
cursor replayed interrupted, and a new turn completed on the resumed socket.

Public evaluation `79c98ef6-3818-4519-b076-a5e952ed73b7` returned
`1/1 correct` after locate, hunt, grade and verify. The backend worker
used its own job credential. MinIO passed its live probe. These text
interfaces do not transfer objects to MinIO.
