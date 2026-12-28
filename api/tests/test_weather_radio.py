"""Public weather radio samples, using only synthetic metadata."""
import asyncio
from pathlib import Path
import time
from unittest.mock import Mock

import pytest

from app.services import indexer
from app.services.known_freqs import classify_frequency_group
from app.services.tagging import parse_ai_tags
from app.services.transcription import unlink_artifact

TEST_HEADER = "EAS: ZCZC-WXR-RWT-000000+0015-0011200-TEST    -"


@pytest.mark.parametrize("hz", range(162400000, 162550001, 25000))
def test_weather_audio_survives_no_speech(monkeypatch, hz):
    monkeypatch.setattr(indexer.settings, "auto_delete_no_speech", True)
    assert indexer.is_weather_frequency_hz(hz)
    assert not indexer.should_auto_delete_no_speech("[no speech detected]", hz)
    assert not indexer.should_auto_delete_click_burst("voice", 5, hz, "absent.wav")
    assert not indexer.is_weather_frequency_hz(hz + 12500)
    assert classify_frequency_group(hz) == "emergency"


def test_higher_amateur_fm_windows():
    for hz in (927500000, 1294500000):
        assert classify_frequency_group(hz) == "ham"
    assert classify_frequency_group(1090000000) != "ham"


@pytest.mark.parametrize("text", ["EAS_NO_ALERT", "EAS: NNNN", "EAS: ZCZC-WXR-TOR-",
                                  TEST_HEADER.replace("0011200", "3671200"), "unrelated"])
def test_reject_non_headers(text):
    assert not indexer.same_headers(text)


@pytest.mark.parametrize("voice_first", [False, True])
@pytest.mark.parametrize("code", ["RWT", "TOR"])
def test_weather_and_same_coexist_and_events_have_ids(tmp_path, monkeypatch, voice_first, code):
    records = {}
    db = Mock()

    def add(record):
        assert record.filename not in records
        records[record.filename] = record

    def flush():
        for i, record in enumerate(records.values(), 1):
            record.id = i

    db.add.side_effect = add
    db.flush.side_effect = flush
    db.query.return_value.filter.side_effect = lambda clause: Mock(
        first=lambda: records.get(clause.right.value))
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer, "_last_index_scan_ts", {})
    monkeypatch.setattr(indexer, "_deferred_scans", {})
    monkeypatch.setattr(indexer, "_eas_ts", [0.0])
    for name in ("ensure_recordings_schema", "update_search_vector", "maybe_set_frequency_metadata"):
        monkeypatch.setattr(indexer, name, Mock())
    for name in ("get_audio_duration", "compute_signal_db"):
        monkeypatch.setattr(indexer, name, lambda _: 10.)
    monkeypatch.setattr(indexer, "detect_cw_from_audio", lambda _: pytest.fail("weather is not CW"))
    monkeypatch.setattr(indexer.settings, "auto_delete_no_speech", True)
    alerts = []
    monkeypatch.setattr(indexer, "check_alerts", lambda r, db: alerts.append(r.id))
    voice = tmp_path / "voice"
    eas = tmp_path / "eas"
    voice.mkdir()
    eas.mkdir()
    stem = f"162550000_{int(time.time())}"
    wav = voice / (stem + ".wav")
    wav.write_bytes(b"fixture")
    (voice / (stem + ".txt")).write_text("[no speech detected]")
    (eas / (stem + ".txt")).write_text((TEST_HEADER.replace("RWT", code) + "\n") * 3)
    (eas / ("162400000_" + stem.split("_")[1] + ".txt")).write_text("EAS_NO_ALERT")

    async def scan():
        from app.routers import events
        queue = asyncio.Queue()
        events._subscribers.append(queue)
        try:
            for run_voice in [voice_first, not voice_first]:
                if run_voice:
                    await asyncio.to_thread(indexer.index_directory, "voice", str(voice), str(voice),
                                            {}, event_loop=asyncio.get_running_loop())
                else:
                    indexer.index_eas_directory(str(eas))
            event = await asyncio.wait_for(queue.get(), timeout=1.)
            assert event["transcript_status"] == "no"
        finally:
            events._subscribers.remove(queue)

    asyncio.run(scan())
    indexer.index_eas_directory(str(eas))
    assert wav.exists() and len(records) == 2
    audio = records[wav.name]
    assert audio.mode == "voice" and "weather_radio" in parse_ai_tags(audio.ai_tags)
    header = records[f"eas_{stem}.txt"]
    assert header.mode == "eas" and header.audio_path is None
    assert header.transcript == TEST_HEADER.replace("RWT", code)
    assert ("same_test" in parse_ai_tags(header.ai_tags)) == (code == "RWT")
    assert alerts == ([] if code == "RWT" else [header.id])
    db.rollback.assert_not_called()


def test_weather_scan_marker_expires_with_wav(tmp_path):
    wav = Path(tmp_path, "example.wav")
    marker = wav.with_suffix(".eas.checked")
    wav.touch()
    marker.touch()
    unlink_artifact(str(wav))
    assert not marker.exists()


def test_unreadable_wav_is_deferred_instead_of_deleted(tmp_path, monkeypatch):
    voice = tmp_path / "voice"
    voice.mkdir()
    wav = voice / f"146520000_{int(time.time())}.wav"
    wav.write_bytes(b"incomplete")
    db = Mock()
    db.query.return_value.filter.return_value.first.return_value = None
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer, "_last_index_scan_ts", {})
    monkeypatch.setattr(indexer, "_deferred_scans", {})
    monkeypatch.setattr(indexer, "ensure_recordings_schema", Mock())
    indexer.index_directory("voice", str(voice), str(voice), {})
    assert wav.exists()
    assert wav.name in indexer._deferred_scans["voice:voice"]
    db.add.assert_not_called()


def test_header_links_only_to_matching_retained_voice():
    from app.routers.files import get_file

    db = Mock()
    query = db.query.return_value.filter.return_value
    query.first.return_value = indexer.Recording(
        id=1, filename="eas_162550000_1800000000.txt", mode="eas",
        frequency_hz=162550000, transcript=TEST_HEADER)
    query.scalar.return_value = 9
    data = get_file(1, db)
    assert data["has_audio"] is False and data["source_audio_id"] == 9
    assert db.query.return_value.filter.call_args.args[0].right.value == "162550000_1800000000.wav"
    query.scalar.return_value = None
    assert get_file(1, db)["source_audio_id"] is None
