"""The ops_items card the pipeline leaves behind — one per call, success or error."""
from __future__ import annotations

import json

OWNER = "Suhail"
KIND = "decision"
STATUS = "IN_AUDIT"


def _card(title: str, nxt: str, url: str, meeting_id) -> dict:
    return {
        "kind": KIND, "owner": OWNER, "status": STATUS, "title": title[:240],
        "links": {"next": nxt[:1000], "url": url},
        "source": "vexa-post-call-mom", "source_ref": f"vexa-meeting:{meeting_id}",
    }


def success_card(meeting: dict, summary: str, mom_path) -> dict:
    title = ((meeting.get("data") or {}).get("name")) or meeting.get("native_meeting_id") or ""
    return _card(f"MoM draft — {title} (Vexa #{meeting.get('id')})", summary, str(mom_path),
                 meeting.get("id"))


def error_card(meeting: dict, headline: str, detail: str, url: str = "") -> dict:
    return _card(f"[ERROR] {headline} — Vexa meeting {meeting.get('id')}", detail, url,
                 meeting.get("id"))


class PostgresCardSink:
    """INSERT one row into ops_items. The DSN comes from the environment, never from code."""

    SQL = ("INSERT INTO ops_items (kind, title, owner, status, links, source, source_ref) "
           "VALUES (%s, %s, %s, %s, %s::jsonb, %s, %s) RETURNING id")

    def __init__(self, dsn: str):
        self._dsn = dsn

    def insert(self, card: dict):
        import psycopg  # the transcription host's venv only

        with psycopg.connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(self.SQL, (card["kind"], card["title"], card["owner"], card["status"],
                                   json.dumps(card["links"]), card["source"], card["source_ref"]))
            return cur.fetchone()[0]
