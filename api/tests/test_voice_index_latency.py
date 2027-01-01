"""The CW directory may stall while the speech worker publishes a result."""

import asyncio
import os
import threading
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import ANY, Mock

from sqlalchemy import JSON, MetaData, Text, create_engine
from sqlalchemy.orm import Session

from app.services import indexer


def test_catch_up_keeps_a_turn_for_live_audio_and_older_retries():
    waiting = {"old_100.wav": 1, "retry_300.wav": 2, "old_200.wav": 1, "gone.wav": 1}
    names = ["live_410.wav", "old_100.wav", "old_200.wav", "live_420.wav", "retry_300.wav"]
    assert indexer._ordered_wavs(names, waiting) == [
        "old_200.wav", "live_420.wav", "old_100.wav", "live_410.wav", "retry_300.wav",
    ]
    waiting.update({"live_410.wav": 3, "live_420.wav": 3})
    assert indexer._ordered_wavs(names, waiting) == [
        "old_200.wav", "live_420.wav", "old_100.wav", "live_410.wav", "retry_300.wav",
    ]
    assert indexer._ordered_wavs(names, {}) == [
        "live_420.wav", "live_410.wav", "retry_300.wav", "old_200.wav", "old_100.wav",
    ]


def test_compiled_tone_filter_matches_scalar_recurrence():
    import numpy as np

    rng = np.random.default_rng(25)
    for rate in (8000, 44100, 48000):
        size = int(rate * 0.04)
        chunk = rng.normal(0, 0.3, size).astype(np.float32)
        for freq in indexer._DTMF_ROWS + indexer._DTMF_COLS:
            k = int(0.5 + size * freq / rate)
            coeff = 2 * np.cos(2 * np.pi * k / size)
            a = b = 0.0
            for x in chunk:
                a, b = b, float(x) + coeff * b - a
            expected = a**2 + b**2 - coeff * a * b
            np.testing.assert_allclose(indexer._goertzel_power(chunk, freq, rate), expected, rtol=1e-9)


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
        return nullcontext([SimpleNamespace(name="cw_7030000_1700000000.wav")])

    listing = Mock(side_effect=slow_listing)
    monkeypatch.setattr(indexer, "os", SimpleNamespace(scandir=listing, path=os.path, sep=os.sep))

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
    listing = Mock(side_effect=[OSError("temporary"), nullcontext([])])
    monkeypatch.setattr(indexer, "os", SimpleNamespace(scandir=listing))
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


def test_cw_ready_entries_do_not_wait_for_end_of_directory_or_block_voice(monkeypatch):
    now = int(time.time())
    names = [f"cw_7030000_{now - i}.wav" for i in range(300)]
    old = f"cw_7030000_{now - 7200}.wav"
    release_read = threading.Event()
    release_batch = threading.Event()
    batch_started = threading.Event()
    reader_blocked = threading.Event()

    def entries():
        for name in [old, names[0] + ".part", "other.capture.json", *names]:
            yield SimpleNamespace(name=name)
        reader_blocked.set()
        assert release_read.wait(5)
        yield SimpleNamespace(name="cw_7030000.wav")

    def index(**kw):
        if kw["partial"]:
            batch_started.set()
            assert release_batch.wait(5)

    work = Mock(side_effect=index)
    listing = Mock(return_value=nullcontext(entries()))
    monkeypatch.setattr(indexer, "os", SimpleNamespace(scandir=listing))
    monkeypatch.setattr(indexer, "index_directory", work)

    async def exercise():
        cw = indexer._CWListing("cw")
        args = "text", {"remaining": 3}, {"remaining": 2}
        try:
            await cw.index_ready(*args)
            assert reader_blocked.is_set()
            assert await asyncio.to_thread(batch_started.wait, 2)
            assert work.call_args.kwargs["listing"][1] == names[:32]
            assert work.call_args.kwargs["ollama_budget"]["remaining"] == 0
            assert cw.recent.qsize() == 256 - 32
            # Two independent stalls cannot tie up the next voice cycle.
            await asyncio.wait_for(cw.index_ready(*args), timeout=0.2)
            assert work.call_count == 1
            release_read.set()
            await asyncio.wait_for(cw.task, timeout=2)
            await asyncio.wait_for(cw.index_ready(*args), timeout=0.2)
            assert work.call_count == 1
            release_batch.set()
            await asyncio.wait_for(cw.batch, timeout=2)
            await cw.index_ready(*args)
            assert cw.batch is None and cw.task is None
            assert work.call_count == 2
            assert not work.call_args.kwargs["partial"]
            assert work.call_args.kwargs["listing"][1] == [old, *names, "cw_7030000.wav"]
            assert work.call_args.kwargs["ollama_budget"] is args[1]
            listing.assert_called_once_with("cw")
        finally:
            release_read.set()
            release_batch.set()

    asyncio.run(exercise())


def test_partial_cw_index_preserves_watermark_retries_and_late_transcripts(tmp_path, monkeypatch):
    audio, texts = tmp_path / "cw", tmp_path / "text"
    audio.mkdir()
    texts.mkdir()
    now = int(time.time())
    wav = audio / f"cw_7030000_{now - 20}.wav"
    wav.write_bytes(b"synthetic")
    db = Mock()
    result = db.query.return_value.filter.return_value
    result.first.return_value = None
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer, "_last_index_scan_ts", {"cw:cw": now - 100})
    older = f"cw_7031000_{now - 5000}.wav"
    monkeypatch.setattr(indexer, "_deferred_scans", {"cw:cw": {older: now - 6000}})
    monkeypatch.setattr(indexer, "compute_signal_db", lambda _: -40)
    monkeypatch.setattr(indexer, "get_audio_duration", lambda _: 1.2)
    monkeypatch.setattr(indexer.settings, "alert_webhook_url", "")
    for fn in ("ensure_recordings_schema", "maybe_set_frequency_metadata", "update_search_vector",
               "check_alerts", "maybe_set_ai_tags"):
        monkeypatch.setattr(indexer, fn, Mock())
    args = ("cw", str(audio), str(texts), {"remaining": 0})
    indexer.index_directory(*args, listing=(now, [wav.name]), partial=True)
    rec = db.add.call_args.args[0]
    assert rec.transcript is None
    assert indexer._deferred_scans == {"cw:cw": {older: now - 6000}}
    assert indexer._last_index_scan_ts == {"cw:cw": now - 100}
    (texts / wav.with_suffix(".txt").name).write_text("CQ TEST")
    result.first.return_value = rec
    indexer.index_directory(*args, listing=(now, [wav.name, older]))
    assert rec.transcript == "CQ TEST"
    assert indexer._last_index_scan_ts == {"cw:cw": now}
    assert not indexer._deferred_scans["cw:cw"]
    db.add.assert_called_once()
    indexer.update_search_vector.assert_called_once()
    db.rollback.assert_not_called()


def test_cw_announcements_survive_failed_listing_without_restarting_walk(tmp_path, monkeypatch):
    import json

    directory = tmp_path / "audio" / "cw"
    directory.mkdir(parents=True)
    status = tmp_path / "detections"
    status.mkdir()
    wav = "cw_7020000_1700000000.wav"
    (status / "sdr_heartbeat_hf.json").write_text(json.dumps(
        {"capture_id": "hf", "timestamp": time.time(), "recent_cw": [wav]}))
    listing = Mock(side_effect=OSError("remote I/O failure"))
    work, sweep = Mock(), Mock()
    monkeypatch.setattr(indexer._CWListing, "_read", listing)
    monkeypatch.setattr(indexer, "index_directory", work)
    monkeypatch.setattr(indexer, "_sweep_pending_transcripts", sweep)

    async def exercise():
        cw = indexer._CWListing(directory, ["hf"])
        cw.first_check = time.monotonic() - 1000
        await cw.index_ready("text", {}, {})
        await cw.batch
        assert work.call_args.kwargs["partial"]
        assert work.call_args.kwargs["listing"][1] == [wav]
        await cw.index_ready("text", {}, {})
        await cw.batch
        assert sweep.call_args.kwargs["recent_cw"]
        assert work.call_count == listing.call_count == 1

    asyncio.run(exercise())


def test_healthy_cw_announcements_rotate_and_slow_scan_has_a_rest(monkeypatch):
    names = [f"cw_7030000_{1700000000 + i}.wav" for i in range(80)]
    hints = Mock(return_value=(names, True))
    clock = Mock()
    clock.monotonic.return_value = 10
    clock.time.return_value = 1700000100
    monkeypatch.setattr(indexer, "_cw_announcements", hints)
    monkeypatch.setattr(indexer, "_time", clock)
    walk = Mock(return_value=(1700000100, []))
    monkeypatch.setattr(indexer._CWListing, "_read", walk)

    async def exercise():
        cw = indexer._CWListing("cw", ["hf"])
        cw.hints = asyncio.get_running_loop().create_future()
        assert await cw.poll() is None
        cw.hints.set_result((names, True))
        for i in (0, 32, 64):
            batch = await cw._new_clips()
            assert batch[:16] == names[i:i+16]
            cw.announced.update((n, clock.monotonic()) for n in batch)
            assert await cw.poll() is None
            clock.monotonic.return_value += 90
        walk.assert_not_called()
        clock.monotonic.return_value = 1000
        assert await cw.poll(timeout=2)
        clock.monotonic.return_value = 2700
        assert await cw.poll() is None
        walk.assert_called_once()
        hints.return_value = ([], False)
        await cw._new_clips()
        assert await cw.poll(timeout=2)
        assert walk.call_count == 2

    asyncio.run(exercise())


def test_delayed_cw_announcement_bypasses_filename_cutoff_only_in_partial_batch(tmp_path, monkeypatch):
    audio = tmp_path / "cw"
    audio.mkdir()
    name = "cw_7030000_1700000000.wav"
    (audio / name).write_bytes(b"fixture")
    os.utime(audio / name, (1700005000, 1700005000))
    db = Mock()
    db.query.return_value.filter.return_value.first.return_value = indexer.Recording(mode="cw")
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer, "_last_index_scan_ts", {"cw:cw": 1700006000})
    monkeypatch.setattr(indexer, "_deferred_scans", {})
    args = ("cw", str(audio), str(tmp_path), {"remaining": 0})
    indexer.index_directory(*args, listing=(1700006010, [name]), partial=True)
    db.query.assert_called_once_with(indexer.Recording)
    indexer.index_directory(*args, listing=(1700006010, [name]))
    db.query.assert_called_once_with(indexer.Recording)
    db.rollback.assert_not_called()


def test_between_scans_checks_pending_voice_and_cw_with_no_extra_walk(monkeypatch):
    from unittest.mock import AsyncMock, call

    sweep = Mock()
    sleep = AsyncMock()
    clock = Mock(side_effect=[100, 115, 115, 118])
    walk = Mock(side_effect=AssertionError("Unexpected directory scan"))
    monkeypatch.setattr(indexer, "_time", SimpleNamespace(monotonic=clock))
    monkeypatch.setattr(indexer.asyncio, "sleep", sleep)
    monkeypatch.setattr(indexer._CWListing, "_read", walk)
    monkeypatch.setattr(indexer, "_sweep_pending_transcripts", sweep)

    async def exercise():
        cw = indexer._CWListing("cw", ["hf"])
        cw.batch = asyncio.get_running_loop().create_future()
        cw.batch.set_result(None)  # The last scan found another batch of WAVs.
        await indexer._between_scans(cw)
        await cw.batch
        assert cw.next_pending == 130
        assert cw.task is None

    asyncio.run(exercise())
    sleep.assert_has_awaits([call(15), call(12)])
    assert sweep.call_count == 2
    for flag in ("recent_voice", "recent_cw"):
        sweep.assert_any_call({"remaining": 0}, {"remaining": 0}, event_loop=ANY, **{flag: True})
    walk.assert_not_called()


def test_between_scans_keeps_single_stalled_cw_job_and_checks_voice(monkeypatch):
    from unittest.mock import AsyncMock

    sweep = Mock()
    monkeypatch.setattr(indexer.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(indexer, "_sweep_pending_transcripts", sweep)

    async def exercise():
        cw = indexer._CWListing("cw", ["hf"])
        blocked = cw.batch = asyncio.get_running_loop().create_future()
        await indexer._between_scans(cw)
        assert cw.batch is blocked and not blocked.done()
        blocked.cancel()

    asyncio.run(exercise())
    sweep.assert_called_once_with({"remaining": 0}, {"remaining": 0}, recent_voice=True, event_loop=ANY)
