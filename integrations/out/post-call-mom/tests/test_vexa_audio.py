"""Audio fetch from the Vexa gateway: waits for the recording, then a clear no-audio error."""
import json

import pytest

from post_call_mom.errors import NoAudioError
from post_call_mom.vexa_audio import VexaAudioSource

KEY = "vx-DO-NOT-PRINT-abcdef"


class Clock:
    def __init__(self):
        self.t = 0.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def test_waits_then_raises_clear_no_audio_error(tmp_path):
    clock = Clock()
    calls = []

    def get(url, headers, timeout):
        calls.append(url)
        return 200, json.dumps({"recordings": []}).encode()

    src = VexaAudioSource(base_url="https://vexa.local", api_key=KEY, http_get=get,
                          wait_seconds=120, poll_seconds=30, sleep=clock.sleep, clock=clock.now)
    with pytest.raises(NoAudioError) as ei:
        src.fetch(42, tmp_path)
    assert "meeting 42 has no audio recording" in str(ei.value)
    assert KEY not in str(ei.value)
    assert len(calls) == 5  # first look + 4 polls inside the 120 s wait


def test_downloads_master_audio_when_present(tmp_path):
    def get(url, headers, timeout):
        assert headers["X-API-Key"] == KEY
        if "/recordings?meeting_id=42" in url:
            return 200, json.dumps({"recordings": [
                {"id": 7, "media_files": [{"id": 3, "type": "audio", "format": "webm"}]}]}).encode()
        if url.endswith("/recordings/7/master?type=audio"):
            return 200, json.dumps({"media_file_id": 3}).encode()
        if url.endswith("/recordings/7/media/3/download"):
            return 200, b"WEBMBYTES"
        raise AssertionError(url)

    path = VexaAudioSource(base_url="https://vexa.local/", api_key=KEY, http_get=get).fetch(42, tmp_path)
    assert path.name == "audio.webm"
    assert path.read_bytes() == b"WEBMBYTES"
