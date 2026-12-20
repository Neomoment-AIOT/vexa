"""Long audio is transcribed in bounded chunks with correct absolute timestamps."""
from post_call_mom.transcribe import ChunkedTranscriber, plan_chunks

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
