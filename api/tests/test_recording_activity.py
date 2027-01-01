"""Recording reads with a station clock and synthetic clips, no RF or archive."""
import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, Mock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app import main
from app.database import get_db
from app.models import Recording
from app.routers import files
from app.services import indexer


@pytest.fixture
def activity(monkeypatch):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    queries = []
    now = datetime(2026, 12, 29, 5, 30, tzinfo=UTC)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(files, "datetime", Clock)
    with Session(engine) as db:
        # PostgreSQL-only JSONB and TSVECTOR are read as strings in this fixture.
        cols = ", ".join(f"{col.name} {col.type if col.name not in ('ai_tags', 'search_vector') else 'TEXT'}"
                         for col in Recording.__table__.columns)
        db.execute(text(f"CREATE TABLE recordings ({cols})"))

        @event.listens_for(engine, "before_cursor_execute")
        def observe(conn, cursor, statement, params, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                queries.append(statement)

        def add(i, minutes, mode="voice", transcript=None, audio=True, source=None, hz=None):
            db.add(Recording(id=i, filename=f"{i}.wav", mode=mode, transcript=transcript,
                             created_at=now, updated_at=now,
                             source_sdr=source, frequency_hz=hz, audio_path=f"/audio/{i}.wav" if audio else None,
                             timestamp=now.replace(tzinfo=None) - timedelta(minutes=minutes)))
            db.commit()

        main.app.dependency_overrides[get_db] = lambda: db
        try:
            yield TestClient(main.app), add, queries
        finally:
            main.app.dependency_overrides.pop(get_db)
    engine.dispose()


def test_station_day_and_separate_recent_feeds(activity):
    client, add, queries = activity
    add(1, 31, transcript="previous day")
    add(2, 30, transcript="synthetic   voice\n" + "x" * 200)
    add(3, 20, transcript="[no speech detected]", source="rtl-hf", hz=162425000)
    add(4, 10, source="airspy-2m", hz=146520000)
    add(5, 4, mode="sstv", transcript="image")
    add(6, 3, mode="aprs", transcript="packet", audio=False)
    add(7, 2, transcript="missing audio", audio=False)
    add(8, 1, transcript="Thank you for watching.")
    add(9, 24 * 60 + 1, transcript="outside recent")
    add(10, -1, transcript="future")
    for i in range(11, 31):
        add(i, 1, mode="cw", transcript="[no decodable cw]")
    data = client.get("/api/v1/files/recent?tz=America/New_York").json()
    assert len(queries) == 4
    assert all("recordings.timestamp >=" in q and "recordings.timestamp <=" in q for q in queries)
    by_mode = [q for q in queries if " LIMIT " in q]
    assert len(by_mode) == 2
    assert all("recordings.mode = " in q and "recordings.mode IN" not in q for q in by_mode)
    assert data["date"] == "2026-12-29" and data["total"] == 23
    assert data["by_mode"] == {"cw": 20, "voice": 3} and data["pending"] == 1
    assert data["by_source"]["rtl-hf"] == {"voice": 0, "weather": 1, "cw": 0}
    assert data["by_source"]["airspy-2m"]["voice"] == 1 and data["weather"] == 1
    feeds = data["feeds"]
    assert [r["id"] for r in feeds["text"]] == [2, 1]
    assert feeds["text"][0]["transcript_preview"].startswith("synthetic voice x")
    assert len(feeds["text"][0]["transcript_preview"]) == 181
    assert "transcript" not in feeds["text"][0]
    assert len(feeds["cw"]) == 15
    assert feeds["cw"][0]["transcript_reason"] == "No decodable CW"
    assert all("transcript_preview" not in r for r in feeds["cw"])
    assert [r["transcript_status"] for r in feeds["voice"]] == ["no", "pending", "yes", "yes"]
    assert 3 not in [r["id"] for r in feeds["voice"]]
    assert client.get("/api/v1/files/recent?tz=bad-zone").status_code == 422


def test_text_feed_surfaces_amateur_audio_beyond_weather_and_filtered_results(activity):
    client, add, _ = activity
    add(1, 60, transcript="synthetic test", hz=146520000)
    for i in range(2, 34):
        add(i, i, transcript="Thank you for watching.", hz=146520000)
        add(i + 100, i, transcript="weather sample", hz=162425000)
    result = client.get("/api/v1/files/recent")
    assert "no-store" in result.headers["cache-control"]
    readings = result.json()["feeds"]["text"]
    assert [row["id"] for row in readings] == [1]
    assert len(result.json()["feeds"]["voice"]) == 15
    assert all(row["frequency_hz"] == 146520000 for row in result.json()["feeds"]["voice"])


def test_browse_whole_day_preview_and_count_free_pagination(activity):
    client, add, queries = activity
    add(1, 31)
    add(2, 30, transcript="test preview")
    add(3, 5, mode="cw")
    add(4, 0, mode="sstv")
    add(5, -1410)
    path = "/api/v1/files/browse"
    params = dict(date_tz="America/New_York", date_from="2026-12-29", date_to="2026-12-29", audio_only=True)
    page = client.get(path, params=params).json()
    assert page["total"] == 2 and not page["has_more"]
    assert [r["id"] for r in page["items"]] == [3, 2]
    assert "transcript_preview" not in page["items"][1]
    assert client.post("/api/v1/files/bulk-delete-browse", json={**params, "dry_run": True}).json() == {
        "matched": 2, "deleted": 0,
    }
    queries.clear()
    params.update(include_preview=True, include_total=False, limit=1)
    first = client.get(path, params=params).json()
    second = client.get(path, params={**params, "page": 2}).json()
    assert len(queries) == 2 and all("count(" not in q for q in queries)
    assert first["total"] is None and first["has_more"] and first["items"][0]["id"] == 3
    assert not second["has_more"] and second["items"][0]["transcript_preview"] == "test preview"
    assert client.get("/api/v1/files/2").json()["transcript"] == "test preview"


@pytest.mark.parametrize("mode", ["cw", "voice", "sstv"])
def test_single_mode_audio_queries_keep_their_scope(activity, mode):
    client, add, queries = activity
    add(1, 4, mode="cw")
    add(2, 3, mode="voice")
    add(3, 2, mode="sstv")
    add(4, 1, mode=mode, audio=False)
    add(5, 1, mode=mode, transcript="complete")
    params = dict(mode=mode, audio_only=True, transcript_pending=True,
                  date_from="2026-12-29", date_to="2026-12-29", date_tz="UTC")
    result = client.get("/api/v1/files/browse", params=params).json()
    expected = {"voice": [2], "cw": [1], "sstv": []}[mode]
    assert [item["id"] for item in result["items"]] == expected
    assert result["total"] == len(expected)
    if mode in ("cw", "voice"):
        assert all("recordings.mode IN" not in query for query in queries)
    assert client.post("/api/v1/files/bulk-delete-browse", json={**params, "dry_run": True}).json() == {
        "matched": len(expected), "deleted": 0,
    }


@pytest.mark.parametrize("day,hours", [("2026-03-08", 23), ("2026-11-01", 25)])
def test_station_clock_on_dst_transition(day, hours):
    date = datetime.fromisoformat(day).date()
    tz = files._zone("America/New_York")
    assert files._day_start(date + timedelta(days=1), tz) - files._day_start(date, tz) == timedelta(hours=hours)


def test_schema_setup_is_startup_only(monkeypatch, tmp_path):
    db = Mock()
    db.query.return_value.filter.return_value.order_by.return_value.limit.return_value = []
    monkeypatch.setattr(main, "engine", MagicMock())
    monkeypatch.setattr(main.Base.metadata, "create_all", Mock())
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer, "_last_index_scan_ts", {})
    monkeypatch.setattr(indexer, "_last_aprs_scan_ts", 0)
    monkeypatch.setattr(indexer, "_hfdl_ts", [0])
    monkeypatch.setattr(indexer, "_sstv_ts", [0])
    setup = Mock()
    monkeypatch.setattr(main, "ensure_recordings_schema", setup)
    monkeypatch.setattr(indexer, "ensure_recordings_schema", setup)

    async def worker():
        await asyncio.sleep(60)

    async def exercise():
        async with main.lifespan(main.app):
            setup.assert_called_once()
            for _ in range(2):
                indexer.index_directory("voice", str(tmp_path), str(tmp_path), {})
                indexer.index_aprs_directory(str(tmp_path))
                indexer.index_hfdl_directory(str(tmp_path))
                indexer.index_sstv_directory(str(tmp_path))
                indexer._index_text_only_directory("eas", str(tmp_path), [0], "EAS_NO_ALERT")
                indexer.prune_missing_recordings()
            setup.assert_called_once()
            db.execute.assert_not_called()
            db.rollback.assert_not_called()

    monkeypatch.setattr(main, "run_indexer", worker)
    monkeypatch.setattr(main, "run_repeater_sync", worker)
    asyncio.run(exercise())


def test_weather_is_opt_in_before_pagination_and_filtered_delete(activity):
    client, add, _ = activity
    for key, hz in enumerate(range(162400000, 162550001, 25000), 1):
        add(key, key, transcript="weather", hz=hz)
    add(8, 8, hz=162397000)
    add(9, 9, transcript="weather", hz=162553000)
    add(10, 10, transcript="other channel", hz=162412500)
    add(11, 11, transcript="unknown frequency")
    add(12, 12, mode="eas", transcript="alert", hz=162400000, audio=False)
    add(13, 13, mode="aprs", transcript="packet", hz=162400000, audio=False)
    add(14, 14, mode="cw", transcript="CQ", hz=162400000)

    recent = client.get("/api/v1/files/recent").json()
    assert recent["weather"] == 9 and recent["pending"] == 0
    assert recent["total"] == 3 and recent["by_mode"] == {"voice": 2, "cw": 1}
    assert [r["id"] for r in recent["feeds"]["text"]] == [10, 11, 14]

    def browse(**params):
        result = client.get("/api/v1/files/browse", params=params)
        assert result.status_code == 200
        data = result.json()
        return [r["id"] for r in data["items"]], data["total"], data["has_more"]

    assert browse() == ([10, 11, 12, 14], 4, False)
    assert browse(mode="voice", limit=1, has_transcript=True) == ([10], 2, True)
    assert browse(mode="voice", page=2, limit=1, include_total=False) == ([11], None, False)
    assert browse(mode="aprs") == ([13], 1, False)
    assert browse(mode="eas") == ([12], 1, False)
    assert browse(weather_only=True) == (list(range(1, 10)), 9, False)
    assert browse(weather_only=True, mode="voice", has_transcript=True, limit=3) == ([1, 2, 3], 8, True)
    assert browse(weather_only=True, mode="eas") == ([], 0, False)
    assert client.post("/api/v1/files/bulk-delete-browse", json={"mode": "voice", "dry_run": True}).json() == {
        "matched": 2, "deleted": 0,
    }
    assert client.get("/api/v1/files/1").json()["transcript"] == "weather"


def test_only_weather_is_quiet_and_neighbors_stay_in_their_feed(activity):
    client, add, _ = activity
    add(1, 10, transcript="forecast", hz=162525000)
    data = client.get("/api/v1/files/recent").json()
    assert data["total"] == 0 and data["weather"] == 1
    assert data["feeds"] == {"voice": [], "cw": [], "text": []}
    add(2, 9, transcript="general", hz=146520000)
    add(3, 8, transcript="broadcast", hz=162475000)
    add(4, 7, transcript="other")
    assert client.get("/api/v1/files/2/neighbors").json() == {"prev_id": None, "next_id": 4}
    assert client.get("/api/v1/files/3/neighbors").json() == {"prev_id": 1, "next_id": None}
    add(5, 6, hz=162480000)
    add(6, 5, hz=162475000)
    assert client.get("/api/v1/files/5/related").json()["items"] == []
    assert [r["id"] for r in client.get("/api/v1/files/3/related").json()["items"]] == [6]


def test_live_stream_separates_weather_but_allows_scanner_opt_in():
    from app.routers.events import _matches_filters

    def accepts(mode, frequency, include=False):
        return _matches_filters({"mode": mode, "frequency_hz": frequency}, None, None, None, None, include)

    assert not accepts("voice", 162550000)
    assert accepts("voice", 162550000, True)
    assert accepts("voice", None) and accepts("voice", 162412500)
    assert accepts("aprs", 162550000) and accepts("eas", 162550000)


def test_unconfirmed_speech_remains_playable_without_preview_or_indexed_words(activity):
    client, add, _ = activity
    add(1, 3, transcript="[unconfirmed speech]", hz=14325000)
    data = client.get("/api/v1/files/recent").json()
    assert data["pending"] == 0 and data["feeds"]["text"] == []
    recent, = data["feeds"]["voice"]
    assert "transcript_preview" not in recent
    assert client.get("/api/v1/files/browse?has_transcript=true").json()["items"] == []
    player = client.get("/api/v1/files/1").json()
    for row in (player, recent):
        assert row["transcript_status"] == "no" and row["has_audio"]
        assert row["transcript_reason"] == "Speech unconfirmed. Audio available for review."
    assert player["transcript"] is None


def test_pending_result_reaches_only_opted_in_listeners_with_amateur_metadata(monkeypatch, tmp_path):
    from app.routers import events

    now = datetime.now(UTC).replace(tzinfo=None)
    db = Mock()
    pending = db.query.return_value.filter.return_value.filter.return_value.order_by.return_value.limit.return_value
    clips = []
    for i, (freq, age, words) in enumerate([
        (14325000, 45, "Synthetic tornado report"),
        (14325000, 39, "[unconfirmed speech]"),
        (14325000, 3900, "Old fixture"),
        (162550000, 31, "Synthetic forecast"),
    ]):
        path = tmp_path / f"{i}.txt"
        path.write_text(words)
        clips.append(Recording(id=i+1, mode="voice", frequency_hz=freq, text_path=str(path),
                               timestamp=now - timedelta(seconds=age)))
    pending.all.return_value = clips
    monkeypatch.setattr(indexer, "SessionLocal", lambda: db)
    monkeypatch.setattr(indexer.settings, "ollama_enabled", False)
    monkeypatch.setattr(indexer, "check_alerts", Mock())
    monkeypatch.setattr(indexer, "update_search_vector", Mock())
    monkeypatch.setattr(indexer, "generate_ollama_tags", Mock(side_effect=AssertionError("No model budget")))

    async def exercise():
        queue = asyncio.Queue()
        monkeypatch.setattr(events, "_subscribers", [queue])
        await asyncio.to_thread(indexer._sweep_pending_transcripts, {"remaining": 0}, {"remaining": 0},
                                recent_voice=True, event_loop=asyncio.get_running_loop())
        event = await asyncio.wait_for(queue.get(), timeout=1)
        assert queue.empty()
        assert event["id"] == 1 and event["transcript_status"] == "yes"
        assert event["transcript_update"] and "transcript" not in event
        assert "emergency" in event["ai_tags"]
        assert not events._matches_filters(event, None, None, None, None, include_weather=True)
        assert events._matches_filters(event, "voice", None, None, None, include_updates=True)
        assert not events._matches_filters(event, "cw", None, None, None, include_updates=True)
        assert not events._matches_filters(event, None, 144000000, None, None, include_updates=True)
        db.rollback.assert_not_called()
        indexer.generate_ollama_tags.assert_not_called()

    asyncio.run(exercise())
