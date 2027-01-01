"""Synthetic dashboard snapshots, query budgets and duplicate request handling."""
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
import time

import pytest
from fastapi import Response
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from app.routers import files, stats


@pytest.fixture
def db_and_queries(monkeypatch):
    monkeypatch.setattr(stats, "_cache", {})
    engine = create_engine("sqlite://")
    stats.Repeater.__table__.create(engine)
    with Session(engine) as db:
        # Use a minimal projection to avoid PostgreSQL-only JSONB and TSVECTOR DDL.
        db.execute(text("""
            CREATE TABLE recordings (
                id INTEGER PRIMARY KEY, mode TEXT, frequency_hz REAL, timestamp DATETIME,
                duration_seconds REAL, transcript TEXT, ai_tags JSON, repeater_id INTEGER,
                frequency_label TEXT, signal_db REAL
            )
        """))
        statements = []

        @event.listens_for(engine, "before_cursor_execute")
        def record_select(conn, cursor, statement, params, context, executemany):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        yield db, statements
    engine.dispose()


def test_stats_query_budget_and_histograms(db_and_queries):
    db, statements = db_and_queries
    day = (datetime.now(UTC) - timedelta(days=1)).replace(
        hour=5, minute=0, second=0, microsecond=0, tzinfo=None,
    )
    previous = day - timedelta(days=1)
    db.execute(text("""
        INSERT INTO recordings
            (id, mode, frequency_hz, timestamp, duration_seconds, transcript, ai_tags,
             repeater_id, frequency_label)
        VALUES
            (1, 'voice', 146599900, :day, 1.25, 'test transmission', '["W1AW","APRS"]', 42, 'A'),
            (2, 'cw', 146600100, :day, NULL, '[no decodable cw]', NULL, NULL, 'B'),
            (3, 'voice', 146600000, :prev, 2, NULL, '["W1AW","APRS"]', NULL, NULL),
            (4, 'cw', 146600000, :old, 3, 'CQ TEST', NULL, NULL, NULL),
            (5, 'cw', 146600000, NULL, 1, '   ', NULL, NULL, NULL),
            (6, 'voice', 146600101, :outside, 2.25, NULL, NULL, NULL, NULL)
    """), {
        "day": str(day), "prev": str(previous), "old": str(day - timedelta(days=31)),
        "outside": str(day + timedelta(hours=1)),
    })

    result = stats.get_stats(Response(), db)
    assert len(statements) == 4
    assert result["total_recordings"] == 6
    assert result["by_mode"] == {"voice": 3, "cw": 3}
    assert {r["label"]: r["count"] for r in result["top_frequencies"] if r["label"]} == {"A": 1, "B": 1}
    assert result["top_frequencies"][0]["frequency_hz"] == 146600000
    assert result["top_frequencies"][0]["count"] == 3
    assert result["total_duration_seconds"] == 9.5
    assert result["with_transcript"] == 2
    assert result["without_transcript"] == 4
    assert result["matched_to_repeater"] == 1
    assert result["with_frequency_label"] == 2
    assert result["top_callsigns"] == [{"callsign": "W1AW", "count": 2}]
    assert result["daily_last_30"] == [
        {"date": str(day.date()), "count": 3},
        {"date": str(previous.date()), "count": 1},
    ]
    assert [row["count"] for row in result["by_hour"]] == [0] * 5 + [3, 1] + [0] * 17
    assert stats.get_stats(Response(), db) == result
    assert len(statements) == 4

    statements.clear()
    detail = stats._compute_frequency_stats(146600000, 100, db)
    assert len(statements) == 6
    assert detail["recordings_total"] == 5
    assert detail["by_mode"] == {"voice": 2, "cw": 3}
    assert detail["label"] == "A"
    assert [row["count"] for row in detail["daily_last_30"]] == [2, 1]
    assert [row["count"] for row in detail["by_hour"]] == [0] * 5 + [3] + [0] * 18
    assert detail["top_callsigns"] == result["top_callsigns"]
    assert [(row["id"], row["has_transcript"]) for row in detail["recent_recordings"]] == [
        (2, False), (1, True), (3, False), (4, True), (5, False),
    ]


def test_empty_stats_and_frequency_fast_path(db_and_queries):
    db, statements = db_and_queries
    result = stats.get_stats(Response(), db)
    assert result["total_recordings"] == result["with_transcript"] == result["without_transcript"] == 0
    assert result["total_duration_seconds"] == 0.0
    assert result["daily_last_30"] == []
    assert result["by_hour"] == [{"hour": h, "count": 0} for h in range(24)]
    statements.clear()
    detail = stats._compute_frequency_stats(146600000, 100, db)
    assert len(statements) == 1
    assert detail["recordings_total"] == 0
    assert detail["recent_recordings"] == []


def test_tag_counts_per_recording_are_consistent_for_json_and_jsonb():
    rows = [(["VE3ABC", " VE3ABC ", 1, None, "APRS"], 5), ('["VE3ABC","APRS"]', 2)]
    assert stats._count_grouped_tags(rows) == {"VE3ABC": 7, "APRS": 7}
    assert stats._count_grouped_tags(rows, callsigns_only=True) == {"VE3ABC": 7}


@pytest.mark.parametrize("fails", [False, True])
def test_shared_frequency_computation_and_retry(monkeypatch, fails):
    started, waiting, release = Event(), Event(), Event()
    calls = []

    class ObservedFuture(Future):
        def result(self, timeout=None):
            waiting.set()
            return super().result(timeout=5)

    def compute(frequency, tolerance, db):
        calls.append(tolerance)
        if tolerance == 100 and calls.count(100) == 1:
            started.set()
            assert release.wait(5)
            if fails:
                raise RuntimeError("query failed")
        return {"tolerance_hz": tolerance}

    def request(tolerance):
        return stats.get_frequency_stats(146600000, Response(), tolerance, None)

    monkeypatch.setattr(stats, "_frequency_cache", OrderedDict())
    monkeypatch.setattr(stats, "Future", ObservedFuture)
    monkeypatch.setattr(stats, "_compute_frequency_stats", compute)
    with ThreadPoolExecutor(max_workers=3) as workers:
        first = workers.submit(request, 100)
        try:
            assert started.wait(5)
            second = workers.submit(request, 100)
            assert waiting.wait(5)
            assert workers.submit(request, 200).result(timeout=5) == {"tolerance_hz": 200}
        finally:
            release.set()
        for task in (first, second):
            if fails:
                with pytest.raises(RuntimeError, match="query failed"):
                    task.result(timeout=5)
            else:
                assert task.result(timeout=5) == {"tolerance_hz": 100}
    assert not stats._frequency_inflight
    assert request(100) == {"tolerance_hz": 100}
    assert calls == ([100, 200, 100] if fails else [100, 200])


def test_stale_stats_and_tags_never_wait_for_the_refresh(db_and_queries, monkeypatch):
    db, statements = db_and_queries
    db.execute(text("""INSERT INTO recordings (id, mode, ai_tags) VALUES
        (1, 'voice', '["W1AW","APRS"]'), (2, 'voice', '["W1AW"]')"""))
    # Without a snapshot only the grouped tag query runs.
    assert files.list_tags(limit=1, db=db) == {"tags": [{"tag": "W1AW", "count": 2}]}
    assert len(statements) == 1 and "GROUP BY" in statements[0]

    first = stats.get_stats(Response(), db)
    started, release = Event(), Event()

    class Session_:
        def __enter__(self):
            started.set()
            assert release.wait(5)
            return db

        def __exit__(self, *_):
            return False

    monkeypatch.setattr(stats, "SessionLocal", Session_)
    monkeypatch.setattr(stats, "_compute_stats", lambda _: stats._cache.update(
        data={"total_recordings": 99}, ts=time.monotonic()))
    stats._cache["ts"] -= stats._CACHE_TTL
    statements.clear()
    try:
        assert stats.get_stats(Response(), db) is first
        assert started.wait(5)
        assert stats.get_stats(Response(), db) is first
        assert files.list_tags(limit=5, db=db)["tags"][0] == {"tag": "W1AW", "count": 2}
        assert statements == []
    finally:
        release.set()
    with stats._cache_lock:  # wait for the background refresh
        pass
    assert stats.get_stats(Response(), db) == {"total_recordings": 99}


def test_failed_refresh_keeps_the_snapshot_and_frees_the_lock(monkeypatch):
    monkeypatch.setattr(stats, "_cache", {"data": {"ok": 1}, "ts": 0.0})

    def broken():
        raise RuntimeError("database is down")

    monkeypatch.setattr(stats, "SessionLocal", broken)
    stats._refresh_snapshot()
    assert stats._cache["data"] == {"ok": 1}
    assert not stats._cache_lock.locked()
