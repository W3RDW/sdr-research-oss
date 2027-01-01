"""Regression coverage for preservation, filtering, and provenance without RF."""
import json
import os
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, literal, select
from sqlalchemy.dialects import postgresql

from app.routers import admin, aprs, files
from app.services import indexer
from app.services.transcript_status import CW_NO_DECODE, has_transcript_sql, transcript_status


@pytest.mark.parametrize("text,status", [(None, "pending"), (CW_NO_DECODE, "no"),
                                         ("[CW decode failed]", "no"), ("CQ TEST", "yes")])
def test_status_and_query_agree(text, status):
    assert transcript_status(SimpleNamespace(mode="cw", transcript=text)) == status
    with create_engine("sqlite://").connect() as connection:
        assert connection.scalar(select(has_transcript_sql(literal(text)))) == (status == "yes")


@pytest.mark.parametrize("result", [None, CW_NO_DECODE, "EIHSEI5H", "CQ TEST"])
def test_short_cw_survives_first_index_rescan_and_pending_sweep(tmp_path, monkeypatch, result):
    audio, texts = tmp_path / "cw", tmp_path / "text" / "cw"
    audio.mkdir()
    texts.mkdir(parents=True)
    wav = audio / f"cw_7030000_{int(time.time()) - 3600}.wav"
    wav.write_bytes(b"synthetic")
    os.utime(wav, (time.time() - 3600,) * 2)
    sidecar = texts / wav.with_suffix(".txt").name
    db = Mock()
    query = db.query.return_value.filter.return_value
    query.first.return_value = None
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer.settings, "text_base_path", str(texts.parent))
    monkeypatch.setattr(indexer.settings, "auto_delete_no_speech", True)
    monkeypatch.setattr(indexer, "_INITIAL_INDEX_LOOKBACK_SECONDS", 7200)
    monkeypatch.setattr(indexer, "_last_index_scan_ts", {})
    monkeypatch.setattr(indexer, "_last_pending_sweep_ts", 0)
    for fn in ("ensure_recordings_schema", "maybe_set_frequency_metadata", "update_search_vector",
               "check_alerts", "generate_ollama_tags"):
        monkeypatch.setattr(indexer, fn, Mock())
    monkeypatch.setattr(indexer, "compute_signal_db", lambda _: -40)
    monkeypatch.setattr(indexer, "get_audio_duration", lambda _: 1.2)
    monkeypatch.setattr(indexer.settings, "ollama_enabled", False)
    indexer.index_directory("cw", str(audio), str(texts), {"remaining": 0})
    rec = db.add.call_args.args[0]
    query.all.return_value = [rec]
    indexer._sweep_pending_transcripts({"remaining": 0}, {})
    assert rec.transcript is None
    if result:
        sidecar.write_text(result)
        indexer._sweep_pending_transcripts({"remaining": 0}, {})
        assert sidecar.read_text() == result
    query.first.return_value = rec
    indexer._last_index_scan_ts.clear()
    indexer.index_directory("cw", str(audio), str(texts), {"remaining": 0})
    assert rec.transcript == (CW_NO_DECODE if result == "EIHSEI5H" else result)
    assert wav.read_bytes() == b"synthetic"
    db.delete.assert_not_called()
    db.rollback.assert_not_called()
    indexer.generate_ollama_tags.assert_not_called()
    if result != "CQ TEST":
        indexer.update_search_vector.assert_not_called()


def test_prune_skips_io_failure(monkeypatch):
    db = Mock()
    rows = db.query.return_value.filter.return_value.order_by.return_value.limit
    rows.return_value = [(1, "test.wav", None, CW_NO_DECODE)]
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer, "ensure_recordings_schema", Mock())
    monkeypatch.setattr(indexer, "_prune_cursor_id", 0)
    monkeypatch.setattr(indexer, "os", SimpleNamespace(stat=Mock(side_effect=OSError("I/O"))))
    indexer.prune_missing_recordings()
    db.commit.assert_not_called()
    db.rollback.assert_not_called()


def test_filtered_delete_scope_and_count_guard():
    body = files.BulkDeleteFilteredRequest(tag="test", repeater="TEST", date_from="2026-01-01",
                                           expected_count=1)
    from sqlalchemy.orm import Session
    query = files._browse_scope(Session().query(files.Recording), None, None, body.tag, body.repeater)
    sql = str(query.statement.compile(dialect=postgresql.dialect()))
    assert "JOIN repeaters" in sql and "ILIKE" in sql and "recordings.mode !=" in sql
    db = Mock()
    q = db.query.return_value
    q.filter.return_value = q
    q.join.return_value = q
    q.all.return_value = [Mock(), Mock()]
    with pytest.raises(HTTPException) as err:
        files.bulk_delete_filtered_files(body, db)
    assert err.value.status_code == 409
    db.delete.assert_not_called()
    with pytest.raises(ValidationError):
        files.BulkDeleteFilteredRequest(mode="cw", unrecognized=True)
    with pytest.raises(HTTPException):
        files.bulk_delete_filtered_files(files.BulkDeleteFilteredRequest(transcript_pending=False), db)


def test_machine_status_requires_real_heartbeat(monkeypatch):
    monkeypatch.setattr(admin, "_SDR_HEALTH_CACHE", {})
    monkeypatch.setattr(admin, "_read_heartbeat", lambda band: (time.time() - 360, None) if band == "hf-rtl" else None)
    monkeypatch.setattr(admin, "_newest_recording_mtime", lambda **kw: time.time() - 360)
    assert admin.get_sdr_health("hf-rtl")["source"] == "heartbeat"
    assert admin.get_sdr_health("2m")["source"] == "recording"


def test_only_public_voice_counts_leave_the_heartbeat(tmp_path, monkeypatch):
    path = tmp_path / "sdr_heartbeat_hf-rtl.json"
    monkeypatch.setattr(admin, "_SDR_HEARTBEAT_FILES", {"hf-rtl": path})
    monkeypatch.setattr(admin, "_SDR_HEALTH_CACHE", {})
    counts = {"queued": 2, "short": 4, "noise": 18, "failed": 0}
    beat = {"timestamp": time.time(), "capture_id": "hf-rtl", "recent_cw": ["internal.wav"],
            "voice_attempts": {**counts, "extra": "internal"}}
    path.write_text(json.dumps(beat))
    health = admin.get_sdr_health("hf-rtl")
    assert health["healthy"] and health["voice_attempts"] == counts
    assert "internal" not in json.dumps(health)
    assert "voice_attempts" not in admin.get_sdr_health()
    for invalid in [None, {}, {**counts, "queued": -5}, {**counts, "noise": True}]:
        admin._SDR_HEALTH_CACHE.clear()
        path.write_text(json.dumps({**beat, "voice_attempts": invalid}))
        health = admin.get_sdr_health("hf-rtl")
        assert health["healthy"] and "voice_attempts" not in health


def test_llm_thinking_and_invalid_json_are_not_tags(monkeypatch):
    import io
    monkeypatch.setattr(indexer.settings, "ollama_enabled", True)
    monkeypatch.setattr(indexer.settings, "ollama_url", "http://localhost")
    monkeypatch.setattr(indexer, "_ollama_circuit_open_until", 0)
    for body in ({"thinking": "ignore this"}, {"response": "untrusted output"}):
        monkeypatch.setattr(indexer.request, "urlopen", lambda *a, **kw: io.BytesIO(json.dumps(body).encode()))
        assert indexer.generate_ollama_tags("synthetic test") == ([], True)


def test_aprs_coordinates_must_be_a_sender_report():
    assert aprs._parse_position("!1230.00S/04515.00E>") == (-12.5, 45.25)
    assert aprs._parse_position(">status !1230.00S/04515.00E>") is None
    assert aprs._parse_position("!1260.00S/04515.00E>") is None


def test_yield_does_not_skip_a_clip_after_the_watermark_moves(tmp_path, monkeypatch):
    from pathlib import Path

    audio = tmp_path / "cw"
    audio.mkdir()
    now = int(time.time())
    for epoch in (now - 600, now - 601):
        wav = audio / f"cw_7030000_{epoch}.wav"
        wav.write_bytes(b"test")
        os.utime(wav, (epoch, epoch))
    db = Mock()
    q = db.query.return_value.filter.return_value
    q.first.return_value = SimpleNamespace(mode="cw", transcript=CW_NO_DECODE, ai_tags=[])
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer, "ensure_recordings_schema", Mock())
    monkeypatch.setattr(indexer, "maybe_set_frequency_metadata", Mock())
    monkeypatch.setattr(indexer, "_INDEX_TIME_BUDGET_SEC", -1)
    monkeypatch.setattr(indexer, "_INITIAL_INDEX_LOOKBACK_SECONDS", 7200)
    monkeypatch.setattr(indexer, "_deferred_scans", {})
    monkeypatch.setattr(indexer, "_last_index_scan_ts", {})
    for delta in (0, 3600):
        monkeypatch.setattr(indexer, "_time", SimpleNamespace(time=lambda: now + delta))
        indexer.index_directory("cw", str(audio), str(tmp_path / "text"), {})
    assert q.first.call_count == 2
    assert not indexer._deferred_scans["cw:cw"]
    db.rollback.assert_not_called()
    assert len(list(Path(audio).glob("*.wav"))) == 2
