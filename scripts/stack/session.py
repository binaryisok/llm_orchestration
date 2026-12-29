import hmac
import json
import os
import secrets
import time
from uuid import uuid4

import httpx
from websockets.sync.client import connect

api = httpx.Client(base_url="http://backend:3000/v1/")
provider = "https://provider:8443/calls"
for url in [
    "http://minio:9000/minio/health/live",
    provider,
    "http://localhost:8000/v1/health",
    "http://backend:3000/v1/health",
]:
    for _ in range(60):
        try:
            api.get(url, timeout=2).raise_for_status()
            break
        except httpx.HTTPError:
            time.sleep(0.5)
    else:
        raise RuntimeError(url)

token = (
    api.post(
        "auth/register",
        json={"email": f"{uuid4()}@example.org", "password": secrets.token_hex(20)},
    )
    .raise_for_status()
    .json()["access_token"]
)
api.headers["Authorization"] = f"Bearer {token}"
owner = api.get("auth/me").raise_for_status().json()["id"]
print("Authenticated")


def send(ws, **frame):
    ws.send(json.dumps(frame))


def receive(ws, expected):
    frame = json.loads(ws.recv(timeout=6))
    assert frame["type"] == expected, frame["type"]
    return frame


def upgrade_headers(private):
    if not private:
        return {}
    stamp, nonce = str(int(time.time())), str(uuid4())
    payload = f"GET\n/internal/v2/tutor\n{stamp}\n{nonce}\n{owner}\n".encode()
    signature = hmac.digest(
        os.environ["LLM_HMAC_SECRET"].encode(), payload, "sha256"
    ).hex()
    return {
        "X-User-ID": owner,
        "X-Timestamp": stamp,
        "X-Nonce": nonce,
        "X-Signature": signature,
    }


def session(private):
    url = (
        "ws://localhost:8000/internal/v2/tutor"
        if private
        else "ws://backend:3000/v1/tutor"
    )
    auth = {"type": "auth", "conversation_id": str(uuid4())}
    auth.update({"version": 2} if private else {"access_token": token})
    rid = str(uuid4())
    headers = {"X-Request-ID": rid, **upgrade_headers(private)}
    with connect(url, additional_headers=headers) as ws:
        send(ws, **auth)
        receive(ws, "ready")
        send(
            ws,
            type="text",
            client_message_id="first",
            text="interrupt me" if private else "2+2?",
        )
        first = receive(ws, "delta")
        observed = httpx.get(provider).raise_for_status().json()[-1]
        assert observed == ["tutor", first["data"]]
        if private:
            assert ws.response.headers["x-request-id"] == first["data"] == rid
            print("Private upgrade = provider header = streamed echo", rid)
            send(ws, type="interrupt", client_message_id="first")
            terminal = receive(ws, "interrupted")
        else:
            send(ws, type="interrupt", client_message_id="first")
            print(
                "Public upgrade",
                rid,
                "provider header and streamed echo",
                first["data"],
            )
            assert receive(ws, "delta")["data"] == "2+2 = 4"
            terminal = receive(ws, "done")
            error = receive(ws, "error")
            assert error["code"] == "BAD_REQUEST"
            print("Known backend gap: interrupt returned BAD_REQUEST after done")
    with connect(url, additional_headers=upgrade_headers(private)) as ws:
        send(ws, **auth, last_event_id=first["event_id"])
        receive(ws, "ready")
        if not private:
            assert receive(ws, "delta")["data"] == "2+2 = 4"
        assert receive(ws, terminal["type"]) == terminal
        print(url, terminal["type"], "replayed")
        if private:
            send(ws, type="text", client_message_id="next", text="2+2?")
            assert receive(ws, "delta")["client_message_id"] == "next"
            assert receive(ws, "delta")["data"] == "2+2 = 4"
            assert receive(ws, "done")["client_message_id"] == "next"


session(False)
session(True)
job = (
    api.post(
        "evaluations",
        headers={"Idempotency-Key": str(uuid4())},
        json={"script": "Q1: 2+2 = 4"},
    )
    .raise_for_status()
    .json()
)
for _ in range(60):
    job = api.get("evaluations/" + job["id"]).raise_for_status().json()
    if job["status"] in ("failed", "succeeded"):
        break
    time.sleep(0.5)
assert job["status"] == "succeeded", job["status"]
assert job["result"]["feedback"] == "1/1 correct"
calls = httpx.get(provider).raise_for_status().json()
assert [stage for stage, _ in calls] == [
    "tutor",
    "tutor",
    "tutor",
    "locate",
    "hunt",
    "grade",
    "verify",
]
assert len({rid for _, rid in calls[3:]}) == 1
print("Evaluation", job["id"], "locate hunt grade verify", job["result"]["feedback"])
