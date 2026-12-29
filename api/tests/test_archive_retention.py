"""Expiry selection and bounded reads with synthetic recording metadata."""
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import JSON, MetaData, Text, create_engine, event, inspect
from sqlalchemy.orm import Session

from app.services import indexer


@pytest.fixture
def archive():
    engine = create_engine("sqlite://")
    table = indexer.Recording.__table__.to_metadata(MetaData())
    table.c.ai_tags.type = JSON()
    table.c.search_vector.type = Text()
    table.create(engine)
    with Session(engine) as db:
        yield db
    engine.dispose()


@pytest.mark.parametrize("days", [{}, {"cw": 30, "aprs": 180, "unknown": 10}])
def test_streamed_candidates_match_existing_expiry_policy(archive, days):
    now = datetime(2026, 12, 29)
    default = now - timedelta(days=90)
    cutoffs = {mode: now - timedelta(days=n) for mode, n in days.items()}
    expected = set()
    for mode in ("cw", "aprs", "voice", "unknown", None, ""):
        cutoff = cutoffs.get(mode or "unknown", default)
        for delta in (-1, 0, 1, None):
            stamp = cutoff + timedelta(microseconds=delta) if delta is not None else None
            row = indexer.Recording(mode=mode, timestamp=stamp, transcript="fixture",
                                    created_at=now, updated_at=now)
            archive.add(row)
            archive.flush()
            if stamp is not None and stamp < cutoff:
                expected.add(row.id)
    archive.commit()
    archive.expunge_all()
    rows = list(indexer._retention_candidates(archive, default, cutoffs))
    assert {r.id for r in rows} == expected
    for row in rows:
        assert {"transcript", "search_vector", "ai_tags"}.issubset(inspect(row).unloaded)
        assert not {"mode", "timestamp", "audio_path", "text_path", "waveform_cached",
                    "spectrogram_cached"}.intersection(inspect(row).unloaded)


def test_multiple_batches_preserve_overrides_and_commit_once(archive, monkeypatch):
    now = datetime.now()
    monkeypatch.setattr(indexer, "SessionLocal", lambda: archive)
    monkeypatch.setattr(indexer, "_RETENTION_BATCH_SIZE", 3)
    monkeypatch.setattr(indexer, "_RETENTION_MODE_DAYS", {"cw": 30, "aprs": 180, "voice": 0})
    monkeypatch.setattr(indexer.settings, "retention_days", 90)
    unlink = Mock()
    monkeypatch.setattr(indexer, "unlink_artifact", unlink)
    for i in range(8):
        archive.add(indexer.Recording(mode="cw", timestamp=now - timedelta(days=45), created_at=now, updated_at=now,
                                      audio_path=f"fixture-{i}.wav"))
    for mode, age in [("aprs", 120), ("voice", 45), ("cw", 1)]:
        archive.add(indexer.Recording(mode=mode, timestamp=now - timedelta(days=age), created_at=now, updated_at=now,
                                      audio_path="keep.wav"))
    archive.commit()
    commits, batches = [], []
    event.listen(archive, "after_commit", lambda session: commits.append(True))
    event.listen(archive, "before_flush", lambda session, *_: batches.append(len(session.deleted)))
    indexer._run_auto_retention()
    assert commits == [True] and batches == [3, 3, 2]
    assert {c.args[0] for c in unlink.call_args_list} == {f"fixture-{i}.wav" for i in range(8)}
    assert archive.query(indexer.Recording).count() == 3


def test_disabled_retention_does_not_query(monkeypatch):
    monkeypatch.setattr(indexer.settings, "retention_days", 0)
    session = Mock()
    monkeypatch.setattr(indexer, "SessionLocal", session)
    indexer._run_auto_retention()
    session.assert_not_called()
