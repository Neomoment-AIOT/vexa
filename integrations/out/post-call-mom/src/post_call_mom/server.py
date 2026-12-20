"""The webhook receiver that runs on the transcription host (laptop .6).

Vexa POSTs ``meeting.completed`` here (the user's ``webhook_url``). The receiver checks the
webhook.v1 HMAC (``sha256=hmac(secret, "<X-Webhook-Timestamp>." + body)``), answers 202 at once —
a 30-minute transcription must not hold Vexa's delivery open and trigger its retry — and hands the
envelope to ONE worker thread, so calls are transcribed one after another, never two models at once.

Configuration is environment only (see README): no secret is read from code or printed.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .hook import handle_event


def verify_signature(secret: str, ts, body: bytes, header) -> bool:
    if not secret or not ts or not header:
        return False
    want = "sha256=" + hmac.new(secret.encode(), str(ts).encode() + b"." + body,
                                hashlib.sha256).hexdigest()
    return hmac.compare_digest(want, str(header))


def card_sink_from_env(env=os.environ):
    """MOM_DB_DRY_RUN=1 prints the ops_items SQL instead of running it (no DSN needed)."""
    from .cards import DryRunCardSink, PostgresCardSink

    if env.get("MOM_DB_DRY_RUN", "").strip().lower() in ("1", "true", "yes"):
        return DryRunCardSink()
    return PostgresCardSink(env["OPS_ITEMS_DSN"])


def build_from_env(env=os.environ):
    from .ledger import Ledger
    from .pipeline import Pipeline
    from .router import FallbackRouter, routers_from_env
    from .transcribe import ChunkedTranscriber
    from .vexa_audio import VexaAudioSource

    root = Path(env.get("MOM_OUT_ROOT", r"C:\dev\_qa_share\vexa-mom"))
    sink = card_sink_from_env(env)
    pipe = Pipeline(
        audio_source=VexaAudioSource(base_url=env["VEXA_API_URL"], api_key=env["VEXA_API_KEY"]),
        transcriber=ChunkedTranscriber(chunk_seconds=int(env.get("MOM_CHUNK_SECONDS", "600"))),
        router=FallbackRouter(routers_from_env(env)),
        card_sink=sink,
        out_root=root,
    )
    return Ledger(root / "ledger.sqlite"), pipe, sink.has_card_for_meeting


def serve(host="0.0.0.0", port=8787, env=os.environ):
    for stream in (sys.stdout, sys.stderr):  # Urdu in a log line must not kill the worker
        stream.reconfigure(encoding="utf-8", errors="replace")
    secret = env["VEXA_WEBHOOK_SECRET"]
    ledger, pipe, prior_card = build_from_env(env)
    jobs: queue.Queue = queue.Queue()

    def worker():
        while True:
            envelope = jobs.get()
            try:
                print(json.dumps(handle_event(envelope, ledger=ledger, pipeline=pipe,
                                              prior_card=prior_card), default=str))
            except Exception:
                traceback.print_exc()

    threading.Thread(target=worker, daemon=True).start()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if not verify_signature(secret, self.headers.get("X-Webhook-Timestamp"), body,
                                    self.headers.get("X-Webhook-Signature")):
                self.send_response(401)
                self.end_headers()
                return
            try:
                envelope = json.loads(body)
            except ValueError:
                self.send_response(400)
                self.end_headers()
                return
            jobs.put(envelope)
            self.send_response(202)
            self.end_headers()

        def log_message(self, fmt, *args):  # no request lines (they carry no secret, but stay quiet)
            pass

    print(f"post-call-mom listening on {host}:{port}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    serve(port=int(os.environ.get("MOM_PORT", "8787")))
