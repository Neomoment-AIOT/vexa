"""Once-per-call claim ledger.

Vexa delivers ``meeting.completed`` at least once (webhook.v1: retries, restart replays, and a
second producer can each re-emit it). The claim is keyed on the MEETING, not only the event_id:
one call → one transcription → one card. SQLite's primary key makes the claim atomic across
threads and processes on the transcription host.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path


class Ledger:
    def __init__(self, path):
        self._path = str(path)
        Path(self._path).parent.mkdir(parents=True, exist_ok=True)
        # Switching journal mode does not wait on the busy timeout, so two ledgers opened at the
        # same moment retry briefly instead of failing with "database is locked".
        for attempt in range(100):
            try:
                with self._connect() as db:
                    db.execute("PRAGMA journal_mode=WAL")
                    db.execute("CREATE TABLE IF NOT EXISTS claims "
                               "(key TEXT PRIMARY KEY, claimed_at REAL)")
                break
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) or attempt == 99:
                    raise
                time.sleep(0.05)

    def _connect(self):
        return sqlite3.connect(self._path, timeout=30, isolation_level=None)

    def claim(self, key: str) -> bool:
        """True exactly once per key, for whichever caller gets there first."""
        db = self._connect()
        try:
            db.execute("INSERT INTO claims (key, claimed_at) VALUES (?, ?)", (key, time.time()))
            return True
        except sqlite3.IntegrityError:
            return False
        finally:
            db.close()
