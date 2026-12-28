"""The CW directory may stall while the speech worker publishes a result."""

import asyncio
import os
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import ANY, Mock

from sqlalchemy import JSON, MetaData, Text, create_engine
from sqlalchemy.orm import Session

from app.services import indexer


def test_stalled_cw_listing_does_not_block_recent_voice_or_spawn_more_reads(tmp_path, monkeypatch):
    # SQLite needs local placeholder types for the PostgreSQL-only columns.
    table = indexer.Recording.__table__.to_metadata(MetaData())
    table.c.ai_tags.type = JSON()
    table.c.search_vector.type = Text()
    engine = create_engine("sqlite://")
    table.create(engine)
    monkeypatch.setattr(indexer, "SessionLocal", lambda: Session(engine))
    monkeypatch.setattr(indexer, "_last_pending_sweep_ts", 123)
    monkeypatch.setattr(indexer, "maybe_set_ai_tags", Mock())
    monkeypatch.setattr(indexer, "check_alerts", Mock())
    update = Mock()
    monkeypatch.setattr(indexer, "update_search_vector", update)
    now = datetime.now(timezone.utc).replace(tzinfo=None)

    with Session(engine) as db:
        for i in range(68):
            # One CW, one expired, one already complete, then 65 pending.
            db.add(indexer.Recording(
                id=i + 1, mode="cw" if i == 0 else "voice", created_at=now, updated_at=now,
                timestamp=now - (timedelta(hours=3) if i == 1 else timedelta(seconds=i)),
                audio_path=str(tmp_path / f"{i}.wav"), text_path=str(tmp_path / f"{i}.txt"),
                frequency_hz=162475000, transcript="done" if i == 2 else None,
            ))
        db.commit()

    for i in (0, 1, 2, 3, 67):
        (tmp_path / f"{i}.txt").write_text("synthetic bulletin")
    # An incomplete file must not trigger destructive cleanup in this path.
    (tmp_path / "4.wav").touch()
    release = threading.Event()
    started = threading.Event()

    def slow_listing(_):
        started.set()
        assert release.wait(5)
        return ["cw_7030000_1700000000.wav"]

    listing = Mock(side_effect=slow_listing)
    monkeypatch.setattr(indexer, "os", SimpleNamespace(listdir=listing, path=os.path, sep=os.sep))

    async def exercise():
        cw = indexer._CWListing("cw")
        try:
            assert await cw.poll(timeout=0.01) is None
            assert await asyncio.to_thread(started.wait, 1)
            assert await cw.poll(timeout=0.01) is None
            assert indexer.cw_listing_started._value.get() > 0
            indexer._sweep_pending_transcripts({}, {}, recent_voice=True)
            update.assert_called_once_with(ANY, 4, "synthetic bulletin")
            assert indexer._last_pending_sweep_ts == 123
            listing.assert_called_once_with("cw")
        finally:
            release.set()
        timestamp, names = await cw.poll(timeout=2)
        assert timestamp > 0 and names == ["cw_7030000_1700000000.wav"]
        assert cw.task is None and indexer.cw_listing_started._value.get() == 0

    asyncio.run(exercise())
    with Session(engine) as db:
        assert db.query(indexer.Recording).count() == 68
        assert db.get(indexer.Recording, 4).transcript == "synthetic bulletin"
        assert db.get(indexer.Recording, 5).transcript is None
        assert db.get(indexer.Recording, 68).transcript is None


def test_cw_listing_retries_io_error_without_advancing_scan(monkeypatch):
    listing = Mock(side_effect=[OSError("temporary"), []])
    monkeypatch.setattr(indexer, "os", SimpleNamespace(listdir=listing))
    monkeypatch.setattr(indexer, "_last_index_scan_ts", {"cw:cw": 100})

    async def exercise():
        cw = indexer._CWListing("cw")
        assert await cw.poll(timeout=2) is None
        assert indexer._last_index_scan_ts == {"cw:cw": 100}
        assert (await cw.poll(timeout=2))[1] == []
        assert listing.call_count == 2

    asyncio.run(exercise())


def test_delayed_listing_uses_start_time_so_late_cw_is_not_skipped(tmp_path, monkeypatch):
    audio = tmp_path / "cw"
    audio.mkdir()
    db = Mock()
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer, "ensure_recordings_schema", Mock())
    monkeypatch.setattr(indexer, "_last_index_scan_ts", {})
    monkeypatch.setattr(indexer, "_deferred_scans", {})
    monkeypatch.setattr(indexer, "_time", SimpleNamespace(time=lambda: 1700000900))
    args = ("cw", str(audio), str(tmp_path / "text"), {})
    wav = audio / "cw_7030000_1700000020.wav"
    wav.write_bytes(b"fixture")
    os.utime(wav, (1700000030, 1700000030))
    indexer.index_directory(*args, listing=(1700000000, []))
    db.query.assert_not_called()
    assert indexer._last_index_scan_ts["cw:cw"] == 1700000000
    monkeypatch.setattr(indexer, "maybe_set_frequency_metadata", Mock())
    monkeypatch.setattr(indexer, "maybe_set_ai_tags", Mock())
    monkeypatch.setattr(indexer, "check_alerts", Mock())
    db.query.return_value.filter.return_value.first.return_value = indexer.Recording(
        mode="cw", transcript="CQ TEST")
    indexer.index_directory(*args)
    db.query.assert_called_once_with(indexer.Recording)
    db.rollback.assert_not_called()
