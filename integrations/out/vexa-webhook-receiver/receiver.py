"""Lightweight standalone Vexa webhook.v1 receiver.

Verifies the webhook.v1 HMAC-SHA256 signature and inserts one idempotent row
into Postgres ``work_queue`` for downstream MoM processing on laptop .6.
Reads NO audio, runs NO model, and never logs secrets or transcripts.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping

WEBHOOK_PATHS = frozenset({"/webhook", "/webhook/vexa"})
HEALTH_PATH = "/health"

MANDATORY_SECRET_LINE = (
    "MANDATORY: Print key names and sha256[:8] only. "
    "Never print a value, a URL with credentials, or a password."
)

INSERT_WORK_QUEUE_SQL = """
INSERT INTO work_queue (
    job_id,
    track,
    stage,
    harness,
    target_branch,
    priority,
    title,
    source_ref,
    artifacts_path
)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (job_id) DO NOTHING
RETURNING job_id
""".strip()

_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")


@dataclass(frozen=True)
class WorkQueueRow:
    job_id: str
    track: str
    stage: str
    harness: str
    target_branch: str
    priority: int
    title: str
    source_ref: str
    artifacts_path: str


def verify_webhook_signature(
    secret: str | None,
    timestamp: str | None,
    raw_body: bytes,
    signature_header: str | None,
) -> bool:
    """Verify webhook.v1 HMAC-SHA256: sha256=hmac(secret, '<X-Webhook-Timestamp>.' + raw_body)."""
    if not secret or not timestamp or not signature_header:
        return False
    expected = "sha256=" + hmac.new(
        secret.encode("utf-8"),
        str(timestamp).encode("utf-8") + b"." + raw_body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, str(signature_header))


def sanitize_meeting_id(raw_id: Any) -> str:
    """Return a safe non-empty slug for meeting_id, or empty string if invalid."""
    if raw_id is None or isinstance(raw_id, bool):
        return ""
    if not isinstance(raw_id, (str, int)):
        return ""
    text = str(raw_id).strip()
    if not text:
        return ""
    slug = _SLUG_RE.sub("-", text).strip("-")
    return slug[:96]


def extract_meeting_id(payload: Mapping[str, Any]) -> str:
    """Extract meeting_id from a webhook.v1 envelope (data.meeting.id) or flat fallback."""
    data = payload.get("data")
    if isinstance(data, Mapping):
        meeting = data.get("meeting")
        if isinstance(meeting, Mapping) and "id" in meeting:
            return sanitize_meeting_id(meeting.get("id"))
        if "meeting_id" in data:
            return sanitize_meeting_id(data.get("meeting_id"))
    if "meeting_id" in payload:
        return sanitize_meeting_id(payload.get("meeting_id"))
    return ""


def build_work_queue_row(meeting_id: str, payload: Mapping[str, Any]) -> WorkQueueRow:
    """Construct the idempotent work_queue row for a verified Vexa webhook."""
    job_id = f"VEXA-MOM-{meeting_id}"
    event_type = str(payload.get("event_type") or "meeting.completed").strip()
    event_id = str(payload.get("event_id") or "").strip()
    meta_suffix = f" (event_type={event_type}" + (f", event_id={event_id})" if event_id else ")")
    artifacts_path = (
        f"Generate post-call MoM for Vexa meeting {meeting_id}{meta_suffix}. "
        f"{MANDATORY_SECRET_LINE}"
    )
    return WorkQueueRow(
        job_id=job_id,
        track="vexa",
        stage="queued",
        harness="antigravity",
        target_branch="dev",
        priority=10,
        title=f"Vexa MoM {meeting_id} [worker:laptop-192.168.100.6] [engine:antigravity]",
        source_ref=f"vexa-webhook:{meeting_id}",
        artifacts_path=artifacts_path,
    )


def make_postgres_inserter(database_url: str) -> Callable[[WorkQueueRow], bool]:
    """Return a repository function that inserts a WorkQueueRow into Postgres.

    Returns True when a new row was inserted, False when ON CONFLICT DO NOTHING
    skipped a duplicate job_id.
    """
    def _insert(row: WorkQueueRow) -> bool:
        import psycopg  # lazy import so tests require no DB driver

        with psycopg.connect(database_url, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    INSERT_WORK_QUEUE_SQL,
                    (
                        row.job_id,
                        row.track,
                        row.stage,
                        row.harness,
                        row.target_branch,
                        row.priority,
                        row.title,
                        row.source_ref,
                        row.artifacts_path,
                    ),
                )
                return cur.fetchone() is not None

    return _insert


def handle_webhook_request(
    raw_body: bytes,
    headers: Mapping[str, str],
    *,
    env: Mapping[str, str] | None = None,
    insert_row: Callable[[WorkQueueRow], bool],
) -> tuple[int, dict[str, Any]]:
    """Pure request handler for POST /webhook (and /webhook/vexa)."""
    active_env = os.environ if env is None else env
    secret = active_env.get("VEXA_WEBHOOK_SECRET", "")
    if not secret:
        return 401, {"error": "webhook secret not configured"}

    lower_headers = {k.lower(): v for k, v in headers.items()}
    ts = lower_headers.get("x-webhook-timestamp")
    sig = lower_headers.get("x-webhook-signature")
    if not verify_webhook_signature(secret, ts, raw_body, sig):
        return 401, {"error": "invalid webhook signature"}

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return 400, {"error": "malformed json payload"}

    if not isinstance(payload, Mapping):
        return 400, {"error": "payload must be a json object"}

    meeting_id = extract_meeting_id(payload)
    if not meeting_id:
        return 400, {"error": "missing or malformed meeting_id"}

    row = build_work_queue_row(meeting_id, payload)
    inserted = insert_row(row)
    return 202, {
        "status": "accepted",
        "duplicate": not inserted,
        "job_id": row.job_id,
    }


def create_server(
    host: str = "0.0.0.0",
    port: int = 8788,
    *,
    env: Mapping[str, str] | None = None,
    insert_row: Callable[[WorkQueueRow], bool] | None = None,
) -> ThreadingHTTPServer:
    """Create a ThreadingHTTPServer wired to handle_webhook_request."""
    active_env = os.environ if env is None else env
    inserter = insert_row
    if inserter is None:
        db_url = active_env.get("DATABASE_URL", "")
        if not db_url:
            raise RuntimeError("DATABASE_URL environment variable is required")
        inserter = make_postgres_inserter(db_url)

    class WebhookHandler(BaseHTTPRequestHandler):
        def _send_json(self, status_code: int, body: dict[str, Any]) -> None:
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == HEALTH_PATH:
                self._send_json(200, {"status": "ok"})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:
            path = self.path.split("?", 1)[0]
            if path not in WEBHOOK_PATHS:
                self._send_json(404, {"error": "not found"})
                return
            content_length = int(self.headers.get("Content-Length") or 0)
            raw_body = self.rfile.read(content_length)
            status_code, body = handle_webhook_request(
                raw_body,
                dict(self.headers.items()),
                env=active_env,
                insert_row=inserter,
            )
            self._send_json(status_code, body)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            # Never log raw request details or headers.
            return

    return ThreadingHTTPServer((host, port), WebhookHandler)


if __name__ == "__main__":  # pragma: no cover
    listen_host = os.environ.get("HOST", "0.0.0.0")
    listen_port = int(os.environ.get("PORT", "8788"))
    server = create_server(listen_host, listen_port)
    print(f"vexa-webhook-receiver listening on {listen_host}:{listen_port}", flush=True)
    server.serve_forever()
