"""TDD/BDD pytest suite for vexa-webhook-receiver (Given/When/Then)."""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

import receiver
from receiver import (
    INSERT_WORK_QUEUE_SQL,
    MANDATORY_SECRET_LINE,
    WorkQueueRow,
    create_server,
)

TEST_SECRET = "unit-test-webhook-secret"
TEST_TS = "1734760000"


def _sign(secret: str, ts: str, body: bytes) -> str:
    digest = hmac.new(
        secret.encode("utf-8"),
        ts.encode("utf-8") + b"." + body,
        hashlib.sha256,
    ).hexdigest()
    return f"sha256={digest}"


class InMemoryWorkQueue:
    """Idempotent in-memory work_queue stand-in mirroring ON CONFLICT (job_id) DO NOTHING."""

    def __init__(self) -> None:
        self.rows: dict[str, WorkQueueRow] = {}

    def insert(self, row: WorkQueueRow) -> bool:
        if row.job_id in self.rows:
            return False
        self.rows[row.job_id] = row
        return True


@pytest.fixture()
def live_server():
    queue = InMemoryWorkQueue()
    env = {"VEXA_WEBHOOK_SECRET": TEST_SECRET}
    server = create_server("127.0.0.1", 0, env=env, insert_row=queue.insert)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{port}", queue, env
    server.shutdown()
    server.server_close()


def _http_request(
    url: str,
    *,
    method: str = "GET",
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def test_given_health_endpoint_when_get_health_then_http_200(live_server):
    base_url, _, _ = live_server
    status, data = _http_request(f"{base_url}/health", method="GET")
    assert status == 200
    assert data == {"status": "ok"}


def test_given_valid_hmac_and_new_meeting_id_when_post_webhook_then_http_202_and_one_row_inserted(
    live_server,
):
    base_url, queue, _ = live_server
    envelope = {
        "event_id": "evt_abc123",
        "event_type": "meeting.completed",
        "data": {"meeting": {"id": "mtg_42"}},
    }
    raw_body = json.dumps(envelope).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": TEST_TS,
        "X-Webhook-Signature": _sign(TEST_SECRET, TEST_TS, raw_body),
    }

    status, data = _http_request(
        f"{base_url}/webhook", method="POST", body=raw_body, headers=headers
    )

    assert status == 202
    assert data == {
        "status": "accepted",
        "duplicate": False,
        "job_id": "VEXA-MOM-mtg_42",
    }
    assert len(queue.rows) == 1
    row = queue.rows["VEXA-MOM-mtg_42"]
    assert row.track == "vexa"
    assert row.stage == "queued"
    assert row.harness == "antigravity"
    assert row.target_branch == "dev"
    assert row.priority == 10
    assert "[worker:laptop-192.168.100.6]" in row.title
    assert "[engine:antigravity]" in row.title
    assert row.source_ref == "vexa-webhook:mtg_42"
    assert MANDATORY_SECRET_LINE in row.artifacts_path
    assert "ON CONFLICT (job_id) DO NOTHING" in INSERT_WORK_QUEUE_SQL


def test_given_duplicate_webhook_for_same_meeting_id_when_post_webhook_again_then_http_202_and_zero_new_rows(
    live_server,
):
    base_url, queue, _ = live_server
    envelope = {
        "event_id": "evt_dup1",
        "event_type": "meeting.completed",
        "data": {"meeting": {"id": "mtg_99"}},
    }
    raw_body = json.dumps(envelope).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": TEST_TS,
        "X-Webhook-Signature": _sign(TEST_SECRET, TEST_TS, raw_body),
    }

    status1, data1 = _http_request(
        f"{base_url}/webhook/vexa", method="POST", body=raw_body, headers=headers
    )
    status2, data2 = _http_request(
        f"{base_url}/webhook/vexa", method="POST", body=raw_body, headers=headers
    )

    assert status1 == 202 and data1["duplicate"] is False
    assert status2 == 202 and data2["duplicate"] is True
    assert data2["job_id"] == "VEXA-MOM-mtg_99"
    assert len(queue.rows) == 1


def test_given_bad_hmac_signature_when_post_webhook_then_http_401_and_zero_rows_inserted(
    live_server,
):
    base_url, queue, _ = live_server
    raw_body = json.dumps({"data": {"meeting": {"id": "mtg_bad"}}}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": TEST_TS,
        "X-Webhook-Signature": "sha256=deadbeef",
    }

    status, data = _http_request(
        f"{base_url}/webhook", method="POST", body=raw_body, headers=headers
    )

    assert status == 401
    assert "error" in data
    assert len(queue.rows) == 0


def test_given_missing_signature_header_when_post_webhook_then_http_401_and_zero_rows_inserted(
    live_server,
):
    base_url, queue, _ = live_server
    raw_body = json.dumps({"data": {"meeting": {"id": "mtg_nosig"}}}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": TEST_TS,
    }

    status, data = _http_request(
        f"{base_url}/webhook", method="POST", body=raw_body, headers=headers
    )

    assert status == 401
    assert "error" in data
    assert len(queue.rows) == 0


def test_given_missing_webhook_secret_env_when_post_webhook_then_fail_closed_401_and_zero_rows_inserted():
    queue = InMemoryWorkQueue()
    server = create_server("127.0.0.1", 0, env={}, insert_row=queue.insert)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        raw_body = json.dumps({"data": {"meeting": {"id": "mtg_nosecret"}}}).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "X-Webhook-Timestamp": TEST_TS,
            "X-Webhook-Signature": _sign("any", TEST_TS, raw_body),
        }
        status, data = _http_request(
            f"http://127.0.0.1:{port}/webhook",
            method="POST",
            body=raw_body,
            headers=headers,
        )
        assert status == 401
        assert "error" in data
        assert len(queue.rows) == 0
    finally:
        server.shutdown()
        server.server_close()


def test_given_missing_meeting_id_when_post_webhook_then_http_400_and_zero_rows_inserted(
    live_server,
):
    base_url, queue, _ = live_server
    raw_body = json.dumps({"event_type": "meeting.completed", "data": {}}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": TEST_TS,
        "X-Webhook-Signature": _sign(TEST_SECRET, TEST_TS, raw_body),
    }

    status, data = _http_request(
        f"{base_url}/webhook", method="POST", body=raw_body, headers=headers
    )

    assert status == 400
    assert "error" in data
    assert len(queue.rows) == 0


def test_given_malformed_json_when_post_webhook_then_http_400_and_zero_rows_inserted(
    live_server,
):
    base_url, queue, _ = live_server
    raw_body = b"{not-valid-json"
    headers = {
        "Content-Type": "application/json",
        "X-Webhook-Timestamp": TEST_TS,
        "X-Webhook-Signature": _sign(TEST_SECRET, TEST_TS, raw_body),
    }

    status, data = _http_request(
        f"{base_url}/webhook", method="POST", body=raw_body, headers=headers
    )

    assert status == 400
    assert "error" in data
    assert len(queue.rows) == 0


def test_given_unknown_path_when_get_or_post_then_http_404(live_server):
    base_url, _, _ = live_server
    get_status, _ = _http_request(f"{base_url}/unknown", method="GET")
    post_status, _ = _http_request(f"{base_url}/unknown", method="POST", body=b"{}")
    assert get_status == 404
    assert post_status == 404


def test_given_flat_meeting_id_when_extract_meeting_id_then_sanitized_slug():
    assert receiver.extract_meeting_id({"meeting_id": "  abc/123!  "}) == "abc-123"
    assert receiver.extract_meeting_id({"data": {"meeting_id": 555}}) == "555"
    assert receiver.sanitize_meeting_id(True) == ""
    assert receiver.sanitize_meeting_id("   ") == ""
