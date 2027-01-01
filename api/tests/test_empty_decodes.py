"""Only completed empty voice and Morse results may be discarded."""
import asyncio
import os
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock

import pytest
from sqlalchemy import JSON, MetaData, Text, create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Recording
from app.services import empty_decodes as cleanup
from app.services.transcript_status import CW_NO_DECODE

EMPTY = "[no speech detected]"


@pytest.fixture
def archive(monkeypatch, tmp_path):
    engine = create_engine("sqlite://")
    table = Recording.__table__.to_metadata(MetaData())
    table.c.ai_tags.type = JSON()
    table.c.search_vector.type = Text()
    table.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(cleanup, "SessionLocal", factory)
    for name in ("audio_base_path", "text_base_path", "cache_path"):
        monkeypatch.setattr(cleanup.settings, name, str(tmp_path / name))
    monkeypatch.setattr(cleanup.settings, "auto_delete_empty_decodes", True)
    with factory() as db:
        yield db
    engine.dispose()


def add(db, key, mode="voice", marker=EMPTY, *, hz=146520000, age=3600, source=None):
    stamp = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(seconds=age)
    name = ("cw_" if mode == "cw" else "") + f"{hz}_{key}.wav"
    wav = Path(cleanup.settings.audio_base_path, mode, name)
    txt = Path(cleanup.settings.text_base_path, mode, name).with_suffix(".txt")
    wav.parent.mkdir(parents=True, exist_ok=True)
    txt.parent.mkdir(parents=True, exist_ok=True)
    wav.write_bytes(b"fixture")
    if marker:
        txt.write_text(marker + "\n")
    rec = Recording(id=key, filename=name, mode=mode, frequency_hz=hz, timestamp=stamp,
                    created_at=stamp, updated_at=stamp, source_sdr=source,
                    audio_path=str(wav), text_path=str(txt), transcript=marker)
    db.add(rec)
    db.commit()
    return wav, txt


def keys(db):
    return {key for key, in db.query(Recording.id)}


@pytest.mark.parametrize("mode,marker", [
    ("voice", " \t[NO SPEECH DETECTED]\n"), ("voice", "[blank_audio]"), ("cw", CW_NO_DECODE),
])
def test_removes_only_owned_files_and_row(archive, mode, marker):
    wav, txt = add(archive, 1, mode, marker)
    rec = archive.get(Recording, 1)
    cache = Path(cleanup.settings.cache_path)
    rec.waveform_cached = str(cache / "waveforms/1.json")
    rec.spectrogram_cached = str(cache / "spectrograms/1.png")
    owned = [wav, wav.with_suffix(".capture.json"), wav.with_suffix(".eas.checked"),
             txt, txt.with_suffix(".asr.json"), Path(rec.waveform_cached), Path(rec.spectrogram_cached)]
    for path in owned:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    other = [txt.parent.parent / "eas" / txt.name, cache / "waveforms/2.json",
             txt.parent.parent / "aprs" / txt.name, cache / "sstv/image.png"]
    for path in other:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"keep")
    archive.commit()
    assert cleanup._candidates() == ([1], None)
    cleanup._delete_batch([1, 1])
    assert not keys(archive)
    assert not any(path.exists() for path in owned)
    assert all(path.read_bytes() == b"keep" for path in other)


@pytest.mark.parametrize("mode,marker", [
    ("aprs", EMPTY), ("aprs", CW_NO_DECODE), ("aprs", "APRS_DECODE_FAILED"),
    ("sstv", EMPTY), ("eas", EMPTY), ("pager", EMPTY), ("voice", CW_NO_DECODE),
    ("voice", "Thank you."), ("voice", "before [no speech detected]"), ("voice", None),
    ("voice", ""), ("voice", "[no transcribable audio]"), ("cw", "[cw decode failed]"),
    ("voice", "[unconfirmed speech]"),
    ("voice", "[recording too long for auto-transcribe]"), ("cw", EMPTY), ("cw", "CQ TEST"),
])
def test_other_modes_phrases_pending_and_failures_survive(archive, mode, marker):
    wav, _ = add(archive, 1, mode, marker)
    assert cleanup._candidates() == ([], None)
    cleanup._delete_batch([1])  # stale selection must also be harmless
    assert keys(archive) == {1} and wav.exists()


def test_aprs_excluded_even_if_misclassified(archive):
    wav1, _ = add(archive, 1, hz=144390000)
    wav2, _ = add(archive, 2, "cw", CW_NO_DECODE, hz=145825000)
    wav3, _ = add(archive, 3, source="aprs-is")
    wav4, _ = add(archive, 4)
    archive.get(Recording, 1).frequency_hz = None  # filename still protects APRS
    archive.get(Recording, 4).frequency_hz = 144390000
    wav5, _ = add(archive, 5)
    archive.get(Recording, 5).frequency_label = "APRS"
    archive.commit()
    cleanup._delete_batch([1, 2, 3, 4, 5])
    assert keys(archive) == {1, 2, 3, 4, 5}
    assert all(path.exists() for path in (wav1, wav2, wav3, wav4, wav5))


def test_late_success_retry_error_and_new_captures(archive):
    _, text = add(archive, 1)
    text.write_text("synthetic example")
    wav, text = add(archive, 2)
    (text.parent / (wav.name + ".retry")).touch()
    _, text = add(archive, 3, "cw", CW_NO_DECODE)
    text.write_text("[cw decode failed]")
    assert cleanup.decoded_text("cw", "[cw decode failed]") == "[cw decode failed]"
    wav, text = add(archive, 4, "cw", CW_NO_DECODE)
    os.utime(wav, (text.stat().st_mtime + 10,) * 2)
    add(archive, 5, age=5)
    add(archive, 6)
    ids, _ = cleanup._candidates()
    assert ids == [6, 4, 3, 2, 1]
    archive.get(Recording, 6).transcript = "late edit"
    archive.commit()
    cleanup._delete_batch(ids + [5])
    assert keys(archive) == set(range(1, 7))
    assert all(Path(r.audio_path).exists() for r in archive.query(Recording))


def test_weather_waits_for_independent_scan(archive):
    wav, _ = add(archive, 1, hz=162400000)
    add(archive, 2, hz=162400000, age=90000)
    cleanup._delete_batch([1, 2])
    assert keys(archive) == {1}
    wav.with_suffix(".eas.checked").touch()
    cleanup._delete_batch([1])
    assert not keys(archive)


def test_no_paths_outside_expected_directories(archive, tmp_path):
    outside = tmp_path / "keep"
    outside.write_text(EMPTY)
    for key in range(1, 5):
        wav, txt = add(archive, key)
        rec = archive.get(Recording, key)
        if key == 1:
            rec.audio_path = str(tmp_path / wav.name)
        if key == 2:
            rec.text_path = str(outside)
        if key == 3:
            txt.unlink()
            txt.symlink_to(outside)
        if key == 4:
            rec.waveform_cached = str(outside)
        archive.commit()
    cleanup._delete_batch([1, 2, 3, 4])
    assert keys(archive) == {1, 2, 3}
    assert outside.read_text() == EMPTY


def test_storage_failure_leaves_retry_and_allows_progress(archive, monkeypatch):
    wav, txt = add(archive, 1)
    add(archive, 2)
    original = cleanup.unlink_artifact

    def fail_one(path):
        if path == str(txt):
            raise OSError("simulated storage failure")
        original(path)

    monkeypatch.setattr(cleanup, "unlink_artifact", fail_one)
    cleanup._delete_batch([1, 2])
    assert keys(archive) == {1} and not wav.exists() and txt.exists()
    monkeypatch.setattr(cleanup, "unlink_artifact", original)
    cleanup._delete_batch([1])
    assert not keys(archive) and not txt.exists()


def test_bounded_archive_pages_cross_aprs_gaps_and_accept_new_results(archive, monkeypatch):
    monkeypatch.setattr(cleanup, "_PAGE", 2)
    for key in (1, 2, 5):
        add(archive, key, age=86400 * key)
    for key in (3, 4):
        archive.add(Recording(id=key, mode="aprs", transcript=EMPTY, source_sdr="aprs-is"))
    archive.commit()
    ids, before = cleanup._candidates()
    assert (ids, before) == ([5], 4)
    cleanup._delete_batch(ids)
    add(archive, 6, "cw", CW_NO_DECODE)
    assert cleanup._candidates()[0] == [6]
    assert cleanup._candidates(before) == ([2], 2)
    assert cleanup._candidates(2) == ([1], None)
    cleanup._delete_batch([1, 2, 6])
    assert keys(archive) == {3, 4}


def test_disabled_worker_does_no_io(monkeypatch):
    monkeypatch.setattr(cleanup.settings, "auto_delete_empty_decodes", False)
    session = Mock()
    monkeypatch.setattr(cleanup, "SessionLocal", session)
    asyncio.run(cleanup.run_empty_decode_cleanup())
    session.assert_not_called()


def test_missing_result_and_failed_wav_unlink_are_retried(archive, monkeypatch):
    wav, txt = add(archive, 1)
    txt.unlink()
    cleanup._delete_batch([1])
    assert wav.exists() and keys(archive) == {1}
    txt.write_text(EMPTY)
    with monkeypatch.context() as patch:
        patch.setattr(cleanup, "unlink_artifact", Mock(side_effect=PermissionError))
        cleanup._delete_batch([1])
    assert wav.exists() and txt.exists() and keys(archive) == {1}
    cleanup._delete_batch([1])
    assert not wav.exists() and not txt.exists() and not keys(archive)


def test_worker_interleaves_recent_results_with_archive(monkeypatch, tmp_path):
    monkeypatch.setattr(cleanup.settings, "auto_delete_empty_decodes", True)
    monkeypatch.setattr(cleanup, "_BATCH", 2)
    pages = Mock(side_effect=[([8, 7, 6, 5], 5), ([11, 10], 9), ([4, 3], None)])
    monkeypatch.setattr(cleanup, "_candidates", pages)
    batches = []
    def collect(batch):
        batches.append(batch)
        return Counter()

    monkeypatch.setattr(cleanup, "_delete_batch", collect)
    monkeypatch.setenv("EMPTY_DECODE_HEARTBEAT_PATH", str(tmp_path / "heartbeat"))

    async def tick(seconds):
        assert seconds == 1
        if len(batches) == 4:
            cleanup.settings.auto_delete_empty_decodes = False

    from types import SimpleNamespace
    monkeypatch.setattr(cleanup, "time", SimpleNamespace(monotonic=Mock(side_effect=[0, 30, 31, 32])))
    monkeypatch.setattr(cleanup, "asyncio", SimpleNamespace(sleep=tick, to_thread=asyncio.to_thread))
    asyncio.run(cleanup.run_empty_decode_cleanup())
    assert batches == [[8, 7], [11, 6], [10, 5], [4, 3]]
    assert pages.call_args.args == (5,)
    assert (tmp_path / "heartbeat").exists()


def test_bulk_retry_protects_recording_before_cleanup(archive):
    from app.routers.admin import bulk_retranscribe

    wav, txt = add(archive, 1)
    add(archive, 2, "aprs")
    selected, _ = cleanup._candidates()
    result = bulk_retranscribe(db=archive, user="fixture")
    assert result["cleared"] == result["retry_queued"] == 1
    cleanup._delete_batch(selected)
    assert keys(archive) == {1, 2} and wav.exists() and not txt.exists()
    assert archive.get(Recording, 1).transcript is None
    assert (txt.parent / (wav.name + ".retry")).exists()
