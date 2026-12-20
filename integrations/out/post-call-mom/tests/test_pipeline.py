"""Happy path, no-audio error card, router retry then error card."""
from conftest import completed_envelope


def _meeting():
    return completed_envelope()["data"]["meeting"]


def test_happy_path_writes_files_and_one_decision_card(fakes):
    pipe, audio, tx, router, sink = fakes()

    result = pipe.run(_meeting())

    assert result["status"] == "ok"
    out_dir = result["out_dir"]
    transcript = (out_dir / "transcript.txt").read_text(encoding="utf-8")
    mom = (out_dir / "mom.md").read_text(encoding="utf-8")
    assert "[00:00] السلام علیکم" in transcript
    assert "## Attendees" in mom and "Suhail" in mom
    assert "## Decisions" in mom and "Use large-v3" in mom
    assert "| Wire the webhook | Ali | 2026-12-24 |" in mom

    assert len(sink.cards) == 1
    card = sink.cards[0]
    assert card["kind"] == "decision"
    assert card["owner"] == "Claude"
    assert card["status"] == "IN_AUDIT"
    assert card["links"]["next"].startswith("Team agreed to ship")
    assert card["links"]["url"] == str(out_dir / "mom.md")
    assert card["links"]["transcript_path"] == str(out_dir / "transcript.txt")
    assert card["links"]["meeting_id"] == 11367


def test_no_audio_gives_clear_error_card_and_no_llm_call(fakes):
    pipe, audio, tx, router, sink = fakes(missing_audio=True)

    result = pipe.run(_meeting())

    assert result["status"] == "error"
    assert tx.calls == []
    assert router.calls == 0
    assert len(sink.cards) == 1
    card = sink.cards[0]
    assert card["kind"] == "decision"
    assert card["owner"] == "Claude"
    assert card["status"] == "IN_AUDIT"
    assert card["title"].startswith("[ERROR] No audio")
    assert "11367" in card["title"]
    assert "no audio recording" in card["links"]["next"]


def test_router_failure_retries_then_succeeds(fakes):
    pipe, audio, tx, router, sink = fakes(router_fail_times=2, attempts=3)

    result = pipe.run(_meeting())

    assert result["status"] == "ok"
    assert router.calls == 3
    assert sink.cards[0]["title"].startswith("MoM")


def test_router_failure_exhausts_retries_then_error_card_keeps_transcript(fakes):
    pipe, audio, tx, router, sink = fakes(router_fail_times=99, attempts=3)

    result = pipe.run(_meeting())

    assert result["status"] == "error"
    assert router.calls == 3
    assert len(sink.cards) == 1
    card = sink.cards[0]
    assert card["title"].startswith("[ERROR] Minutes generation failed")
    assert "3 attempts" in card["links"]["next"]
    # the 30-minute transcription is not thrown away: the card points at it for a re-run
    assert card["links"]["url"].endswith("transcript.txt")
    assert (result["out_dir"] / "transcript.txt").exists()
    assert not (result["out_dir"] / "mom.md").exists()


def test_unparseable_router_reply_is_retried(fakes):
    pipe, audio, tx, router, sink = fakes()
    router.reply = "sorry, I cannot"

    result = pipe.run(_meeting())

    assert result["status"] == "error"
    assert router.calls == 3
    assert sink.cards[0]["title"].startswith("[ERROR] Minutes generation failed")
