"""Long audio is transcribed in bounded chunks with correct absolute timestamps."""
import threading
import time

import pytest

from post_call_mom.transcribe import (
    ChunkedTranscriber,
    plan_chunks,
    transcription_timeout_seconds,
)

SR = 16000


def test_plan_chunks_covers_whole_audio_with_overlap():
    total = 45 * 60 * SR  # 45-minute call
    chunks = plan_chunks(total, SR, chunk_seconds=600, overlap_seconds=2)

    assert chunks[0][0] == 0
    assert chunks[-1][1] == total
    assert len(chunks) == 5
    for (s0, e0), (s1, e1) in zip(chunks, chunks[1:]):
        assert e0 - s1 == 2 * SR  # 2 s overlap so a word on the boundary is not cut
        assert e0 - s0 <= 600 * SR


def test_short_audio_is_one_chunk():
    assert plan_chunks(30 * SR, SR, chunk_seconds=600, overlap_seconds=2) == [(0, 30 * SR)]


def test_empty_audio_has_no_chunks():
    assert plan_chunks(0, SR) == []


class _Seg:
    def __init__(self, start, end, text):
        self.start, self.end, self.text = start, end, text


class _Info:
    language = "ur"
    language_probability = 0.9


class FakeModel:
    """Returns one segment at 1 s and one right at the end of each chunk."""

    def __init__(self):
        self.calls = []

    def transcribe(self, audio, **kw):
        self.calls.append((len(audio), kw))
        dur = len(audio) / SR
        return iter([_Seg(1.0, 3.0, f"start{len(self.calls)}"),
                     _Seg(dur - 1.5, dur - 0.5, f"tail{len(self.calls)}")]), _Info()


def test_chunked_transcriber_offsets_and_dedupes_overlap(tmp_path):
    total = 25 * 60 * SR
    model = FakeModel()
    tx = ChunkedTranscriber(model_factory=lambda: model,
                            decode=lambda path: [0] * total,
                            sample_rate=SR, chunk_seconds=600, overlap_seconds=2)

    segs = tx.transcribe(tmp_path / "a.webm")

    assert len(model.calls) == 3
    # language auto (Urdu + English mixed) — never forced
    assert all(kw["language"] is None and kw["task"] == "transcribe" for _, kw in model.calls)
    starts = [s.start for s in segs]
    assert starts == sorted(starts)
    assert segs[0].start == 1.0
    # chunk 2 starts at 598 s → its first segment is at 599 s absolute
    assert any(abs(s.start - 599.0) < 1e-6 and s.text == "start2" for s in segs)
    # a segment that starts inside the overlap already covered by the previous chunk is dropped once
    texts = [s.text for s in segs]
    assert len(texts) == len(set(texts))
    assert segs[-1].end <= total / SR


def test_model_is_loaded_once_for_many_chunks(tmp_path):
    loads = []
    model = FakeModel()

    def factory():
        loads.append(1)
        return model

    tx = ChunkedTranscriber(model_factory=factory, decode=lambda p: [0] * (35 * 60 * SR),
                            sample_rate=SR, chunk_seconds=600)
    tx.transcribe(tmp_path / "a.webm")
    tx.transcribe(tmp_path / "b.webm")
    assert len(loads) == 1


def test_transcription_timeout_scales_with_audio_length(tmp_path):
    # Short calls hit the 900s floor: max(900, ceil(audio_s * 3 + 300))
    assert transcription_timeout_seconds(0) == 900
    assert transcription_timeout_seconds(60) == 900
    assert transcription_timeout_seconds(200) == 900
    # Just above floor rounds up with ceil
    assert transcription_timeout_seconds(200.1) == 901
    # 60-minute call (3600s): ceil(3600 * 3 + 300) = 11100s
    assert transcription_timeout_seconds(3600) == 11100

    # Exceeding the scaled timeout (3900s for 1200s audio) between chunks raises TimeoutError
    ticks = iter([0.0, 0.0, 3901.0])
    tx = ChunkedTranscriber(
        model_factory=lambda: FakeModel(),
        decode=lambda p: [0] * (20 * 60 * SR),
        sample_rate=SR,
        chunk_seconds=600,
        monotonic=lambda: next(ticks),
    )
    with pytest.raises(TimeoutError):
        tx.transcribe(tmp_path / "long.webm")


def test_transcriber_serializes_concurrent_calls(tmp_path):
    active = 0
    max_active = 0
    guard = threading.Lock()
    entered_first = threading.Event()

    class SlowModel:
        def transcribe(self, audio, **kw):
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
            entered_first.set()
            time.sleep(0.05)
            with guard:
                active -= 1
            return iter([_Seg(0.5, 1.0, "ok")]), _Info()

    tx = ChunkedTranscriber(
        model_factory=lambda: SlowModel(),
        decode=lambda p: [0] * (10 * SR),
        sample_rate=SR,
        chunk_seconds=600,
    )
    results = []

    def run(name):
        results.append(tx.transcribe(tmp_path / name))

    t1 = threading.Thread(target=run, args=("a.webm",))
    t2 = threading.Thread(target=run, args=("b.webm",))
    t1.start()
    entered_first.wait(timeout=2.0)
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(results) == 2
    assert max_active == 1
