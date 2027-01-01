"""Only weather radio past its own limit may be removed."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import JSON, MetaData, Text, create_engine
from sqlalchemy.orm import sessionmaker

from app.models import Recording
from app.services import weather_retention as weather

NOW = datetime(2027, 1, 20, 12, tzinfo=timezone.utc)
WX = 162_475_000


@pytest.fixture
def archive(monkeypatch, tmp_path):
    engine = create_engine("sqlite://")
    table = Recording.__table__.to_metadata(MetaData())
    table.c.ai_tags.type = JSON()
    table.c.search_vector.type = Text()
    table.create(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(weather, "SessionLocal", factory)
    for name in ("audio_base_path", "text_base_path"):
        monkeypatch.setattr(weather.settings, name, str(tmp_path / name))
    monkeypatch.setattr(weather.settings, "weather_retention_days", 7)
    with factory() as db:
        yield db
    engine.dispose()


def add(db, hz, age, mode="voice", row=True):
    made = NOW - age
    stem = f"{'cw_' if mode == 'cw' else ''}{hz}_{int(made.timestamp())}"
    audio, text = Path(weather.settings.audio_base_path), Path(weather.settings.text_base_path)
    inbox = "voice" if mode == "eas" else mode
    paths = [audio / inbox / (stem + ext) for ext in (".wav", ".capture.json", ".eas.checked")]
    paths += [text / mode / (stem + ".txt"), text / mode / (stem + ".asr.json")]
    for path in paths:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
    if row:
        stamp = made.replace(tzinfo=None)
        db.add(Recording(filename=stem + ".wav", mode=mode, frequency_hz=hz, timestamp=stamp,
                         created_at=stamp, updated_at=stamp))
        db.commit()
    return paths


WEEK = timedelta(days=7)
MINUTE = timedelta(minutes=1)


@pytest.mark.parametrize("hz,mode", [(WX, "voice"), (162_400_000, "voice"), (162_550_000, "voice"), (WX, "eas")])
def test_weather_is_removed_after_a_week_and_not_before(archive, hz, mode):
    old = add(archive, hz, WEEK + MINUTE, mode)
    new = add(archive, hz, WEEK - MINUTE, mode)
    assert weather.remove_expired_weather(NOW) == (5, 1, 0)
    assert not any(p.exists() for p in old)
    assert all(p.exists() for p in new)
    assert archive.query(Recording).count() == 1
    assert weather.remove_expired_weather(NOW) == (0, 0, 0)


@pytest.mark.parametrize("hz,mode", [
    (146_520_000, "voice"), (161_975_000, "voice"), (162_707_500, "voice"), (14_026_807, "cw"),
    (144_390_000, "aprs"), (162_475_000, "cw"),
])
def test_everything_else_keeps_its_own_limit(archive, hz, mode):
    paths = add(archive, hz, timedelta(days=60), mode)
    assert weather.remove_expired_weather(NOW) == (0, 0, 0)
    assert all(p.exists() for p in paths)
    assert archive.query(Recording).count() == 1


def test_clips_without_a_row_and_off_channel_alerts_go_too(archive):
    unseen = add(archive, WX, timedelta(days=9), row=False)
    alert = add(archive, 162_570_117, timedelta(days=80), "eas")
    assert weather.remove_expired_weather(NOW)[1:] == (1, 0)
    assert not any(p.exists() for p in unseen + alert)


def test_a_file_that_cannot_be_removed_is_tried_again(archive, monkeypatch):
    paths = add(archive, WX, timedelta(days=9))
    unlink = os.unlink
    monkeypatch.setattr(weather.os, "unlink", lambda p: (_ for _ in ()).throw(PermissionError(p)))
    assert weather.remove_expired_weather(NOW) == (0, 1, 5)
    monkeypatch.setattr(weather.os, "unlink", unlink)
    assert weather.remove_expired_weather(NOW) == (5, 0, 0)
    assert not any(p.exists() for p in paths)


def test_links_and_other_names_are_left_alone(archive, tmp_path):
    folder = Path(weather.settings.audio_base_path, "voice")
    folder.mkdir(parents=True)
    target = tmp_path / "elsewhere.wav"
    target.write_text("keep")
    link = folder / f"{WX}_1700000000.wav"
    link.symlink_to(target)
    note = folder / "notes.txt"
    note.write_text("keep")
    assert weather.remove_expired_weather(NOW) == (0, 0, 0)
    assert link.is_symlink() and note.exists() and target.exists()


def test_off_by_default(archive, monkeypatch):
    monkeypatch.setattr(weather.settings, "weather_retention_days", 0)
    paths = add(archive, WX, timedelta(days=400))
    assert weather.remove_expired_weather(NOW) is None
    asyncio.run(weather.run_weather_retention())
    assert all(p.exists() for p in paths)
