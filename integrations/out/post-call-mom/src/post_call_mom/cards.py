"""The ops_items card the pipeline leaves behind — one per call, success or error.

ops_items columns: id text NOT NULL (no default — generated here), kind, project, title, owner,
status, links jsonb, source (all NOT NULL); due / next_follow_up / done_at stay NULL and
created_at / updated_at take their defaults. The card id is derived from the meeting alone
(``MOM-<meeting_id>-<yyyymmddHHMM>`` of the meeting's end, UTC), so a redelivered webhook computes
the same id and ``ON CONFLICT (id) DO NOTHING`` keeps it to one row.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

KIND = "decision"
PROJECT = "notetaker"
OWNER = "Claude"
STATUS = "IN_AUDIT"
SOURCE = "post-call-mom"


def source_ref(meeting_id) -> str:
    return f"vexa-meeting:{meeting_id}"


def _stamp(meeting: dict) -> str:
    for key in ("end_time", "start_time"):
        raw = meeting.get(key)
        if not raw:
            continue
        try:
            dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
        except ValueError:
            continue
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc)
        return dt.strftime("%Y%m%d%H%M")
    return datetime.now(timezone.utc).strftime("%Y%m%d%H%M")


def card_id(meeting: dict) -> str:
    return f"MOM-{meeting.get('id')}-{_stamp(meeting)}"


def _card(meeting: dict, title: str, nxt: str, url: str, transcript_path: str) -> dict:
    mid = meeting.get("id")
    return {
        "id": card_id(meeting), "kind": KIND, "project": PROJECT, "owner": OWNER,
        "status": STATUS, "title": title[:240], "source": SOURCE,
        "links": {"next": nxt[:1000], "url": url, "transcript_path": transcript_path,
                  "meeting_id": mid, "source_ref": source_ref(mid)},
    }


def success_card(meeting: dict, summary: str, mom_path, transcript_path) -> dict:
    title = ((meeting.get("data") or {}).get("name")) or meeting.get("native_meeting_id") or ""
    return _card(meeting, f"MoM draft — {title} (Vexa #{meeting.get('id')})", summary,
                 str(mom_path), str(transcript_path))


def error_card(meeting: dict, headline: str, detail: str, url: str = "",
               transcript_path: str = "") -> dict:
    return _card(meeting, f"[ERROR] {headline} — Vexa meeting {meeting.get('id')}", detail, url,
                 str(transcript_path))


INSERT_SQL = (
    "INSERT INTO ops_items (id, kind, project, title, owner, status, links, source) "
    "VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s) "
    "ON CONFLICT (id) DO NOTHING RETURNING id"
)

PRIOR_CARD_SQL = (
    "SELECT 1 FROM ops_items "
    "WHERE links->>'meeting_id' = %s OR links->>'source_ref' = %s LIMIT 1"
)


def insert_params(card: dict) -> tuple:
    return (card["id"], card["kind"], card["project"], card["title"], card["owner"],
            card["status"], json.dumps(card["links"], ensure_ascii=False), card["source"])


def prior_card_params(meeting_id) -> tuple:
    return (str(meeting_id), source_ref(meeting_id))


def _psycopg_connect(dsn: str):
    import psycopg  # the transcription host's venv only

    return psycopg.connect(dsn)


class PostgresCardSink:
    """One idempotent INSERT into ops_items. The DSN comes from the environment, never from code."""

    def __init__(self, dsn: str, connect=_psycopg_connect):
        self._dsn = dsn
        self._connect = connect

    def insert(self, card: dict):
        """The new row's id, or None when the card already exists (a retried delivery)."""
        with self._connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(INSERT_SQL, insert_params(card))
            row = cur.fetchone()
            return row[0] if row else None

    def has_card_for_meeting(self, meeting_id) -> bool:
        """True when any ops_items card (ours or another producer's) names this Vexa meeting."""
        with self._connect(self._dsn) as conn, conn.cursor() as cur:
            cur.execute(PRIOR_CARD_SQL, prior_card_params(meeting_id))
            return cur.fetchone() is not None


def _literal(value) -> str:
    if value is None:
        return "NULL"
    return "'" + str(value).replace("'", "''") + "'"


def render_sql(sql: str, params: tuple) -> str:
    parts = sql.split("%s")
    if len(parts) != len(params) + 1:
        raise ValueError("placeholder count does not match params")
    out = [parts[0]]
    for value, tail in zip(params, parts[1:]):
        out += [_literal(value), tail]
    return "".join(out)


class DryRunCardSink:
    """Prints the exact SQL instead of running it (MOM_DB_DRY_RUN=1). Touches no database."""

    def __init__(self, out=print):
        self._out = out

    def insert(self, card: dict):
        self._out(render_sql(INSERT_SQL, insert_params(card)) + ";")
        return None

    def has_card_for_meeting(self, meeting_id) -> bool:
        self._out("-- prior-card check (dry run, treated as no card): "
                  + render_sql(PRIOR_CARD_SQL, prior_card_params(meeting_id)) + ";")
        return False
