"""Fetch a finished call's audio from Vexa through the public gateway.

GET /recordings?meeting_id=<id>            → the meeting's recordings (newest first)
GET /recordings/<rid>/master?type=audio    → stitches the chunks into one master, names its media file
GET /recordings/<rid>/media/<mf>/download  → the bytes

``meeting.completed`` can land before the last chunk is uploaded (``recording.ready`` is a separate
event), so the fetch waits a bounded time for an audio media file before declaring there is none.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from .errors import NoAudioError

_EXT = {"webm": ".webm", "wav": ".wav", "ogg": ".ogg", "mp3": ".mp3", "m4a": ".m4a", "flac": ".flac"}


def _urllib_get(url: str, headers: dict, timeout: float):
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


class VexaAudioSource:
    def __init__(self, *, base_url: str, api_key: str, http_get=_urllib_get,
                 wait_seconds: float = 600, poll_seconds: float = 30, sleep=time.sleep,
                 clock=time.monotonic):
        self._base = base_url.rstrip("/")
        self.__key = api_key
        self._get = http_get
        self._wait = wait_seconds
        self._poll = poll_seconds
        self._sleep = sleep
        self._clock = clock

    def __repr__(self):
        return f"VexaAudioSource(base={self._base!r}, key=***)"

    def _json(self, path: str):
        status, raw = self._get(self._base + path, {"X-API-Key": self.__key}, 60)
        if status == 404:
            return None
        if status != 200:
            raise NoAudioError(f"Vexa answered HTTP {status} on {path.split('?')[0]}")
        return json.loads(raw)

    def _audio_recording(self, meeting_id):
        page = self._json(f"/recordings?meeting_id={meeting_id}&limit=20") or {}
        for rec in page.get("recordings", []):
            for mf in rec.get("media_files") or []:
                if mf.get("type") == "audio":
                    return rec, mf
        return None, None

    def fetch(self, meeting_id, dest_dir) -> Path:
        deadline = self._clock() + self._wait
        rec, mf = self._audio_recording(meeting_id)
        while rec is None and self._clock() < deadline:
            self._sleep(self._poll)
            rec, mf = self._audio_recording(meeting_id)
        if rec is None:
            raise NoAudioError(
                f"meeting {meeting_id} has no audio recording in Vexa after waiting "
                f"{int(self._wait)} s (was recording enabled for this bot?)")

        master = self._json(f"/recordings/{rec['id']}/master?type=audio") or {}
        media_id = master.get("media_file_id") or mf.get("id")
        status, data = self._get(f"{self._base}/recordings/{rec['id']}/media/{media_id}/download",
                                 {"X-API-Key": self.__key}, 600)
        if status != 200 or not data:
            raise NoAudioError(f"meeting {meeting_id}: audio download failed (HTTP {status})")
        path = Path(dest_dir) / f"audio{_EXT.get(str(mf.get('format', '')).lower(), '.webm')}"
        path.write_bytes(data)
        return path
