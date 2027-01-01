"""Archive pagination and callsign reads against synthetic data only."""
from datetime import datetime
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.database import get_db
from app.models import CallsignInfo, Recording, Repeater
from app.routers import files


@pytest.fixture
def archive():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    CallsignInfo.__table__.create(engine)
    Repeater.__table__.create(engine)
    app = FastAPI()
    app.include_router(files.router)
    with Session(engine) as db:
        # SQLite substitutes TEXT for PostgreSQL-specific column types.
        columns = ", ".join(
            f"{col.name} {col.type if col.name not in ('ai_tags', 'search_vector') else 'TEXT'}"
            for col in Recording.__table__.columns
        )
        db.execute(text(f"CREATE TABLE recordings ({columns})"))
        db.add(CallsignInfo(callsign="N0TEST", name="Base"))
        db.add(Repeater(id=1, callsign="N0RPT"))
        for i, mode, transcript, seconds in [
            (1, "aprs", "n0test-8", None),
            (2, "voice", "CQ n 0-t.e\ns T 8!", 1.24),
            (3, "voice", "N0TEST8/p", 3.0),
            (4, "voice", "N0TEST", 10),
            (5, "voice", "N0TESTX8", 15),
            (6, "voice", None, 20),
            (7, "voice", "N0TEST-8", 5),
        ]:
            timestamp = datetime(2026, 1, min(i, 3))
            db.add(Recording(
                id=i, mode=mode, transcript=transcript, duration_seconds=seconds,
                timestamp=timestamp, created_at=timestamp, updated_at=timestamp, filename=f"{i}.wav",
                frequency_hz=162425000 if i == 7 else 146520000, repeater_id=1,
            ))
        db.commit()
        statements = []

        @event.listens_for(engine, "before_cursor_execute")
        def observe(conn, cursor, statement, params, context, executemany):
            if statement.startswith("SELECT"):
                statements.append(statement)

        app.dependency_overrides[get_db] = lambda: db
        yield TestClient(app), db, statements
    engine.dispose()


def fail_query(db, match, message="canceling statement due to statement timeout"):
    class Canceled(Exception):
        pgcode = "57014"

    @event.listens_for(db.get_bind(), "before_cursor_execute")
    def cancel(conn, cursor, statement, params, context, executemany):
        if match in statement:
            raise OperationalError(statement, params, Canceled(message))


def test_callsign_uses_one_exact_aggregate_and_prefers_ssid_operator(archive):
    client, db, statements = archive
    result = client.get("/callsign/n0test-8").json()
    # All-time stats include APRS and weather. Only the operator lookup drops the SSID.
    assert result["operator"]["name"] == "Base"
    assert result["total_recordings"] == 4
    assert result["first_heard"] == "2026-01-01T00:00:00"
    assert result["last_heard"] == "2026-01-03T00:00:00"
    assert result["total_airtime_seconds"] == 9.2
    aggregates = [s for s in statements if "FROM recordings" in s]
    assert len(aggregates) == 1
    assert all(f"{fn}(" in aggregates[0] for fn in ("count", "min", "max", "sum"))
    db.add(CallsignInfo(callsign="N0TEST-8", name="Exact"))
    db.commit()
    assert client.get("/callsign/N0TEST-8").json()["operator"]["name"] == "Exact"
    empty = client.get("/callsign/N0TEST-9").json()
    assert empty["total_recordings"] == 0 and empty["total_airtime_seconds"] == 0
    assert empty["first_heard"] is None and empty["last_heard"] is None


@pytest.mark.parametrize("page, ids, has_more, selects", [
    (1, [3, 2], True, 2),
    (2, [1], False, 1),
    (3, [], False, 2),  # An empty later page cannot establish a total.
])
def test_browse_counts_only_when_needed_and_preserves_scope(archive, page, ids, has_more, selects):
    client, _, statements = archive
    data = client.get("/browse", params={"callsign": "n0test-8", "limit": 2, "page": page}).json()
    assert [item["id"] for item in data["items"]] == ids
    assert data["total"] == 3 and data["has_more"] is has_more
    assert len(statements) == selects
    assert "LIMIT" in statements[0] and "count(" not in statements[0]
    if selects == 2:
        assert "count(" in statements[1] and "ORDER BY" not in statements[1]


def test_exactly_full_last_page_skips_count(archive):
    client, _, statements = archive
    data = client.get("/browse?callsign=N0TEST-8&mode=voice&limit=2").json()
    assert data["total"] == 2 and not data["has_more"]
    assert len(statements) == 1


def test_browse_and_filtered_delete_preview_still_agree(archive):
    client, _, _ = archive
    filters = {"callsign": "N0test-8", "repeater": "rpt", "duration_min": 1}
    data = client.get("/browse", params={**filters, "limit": 1}).json()
    preview = client.post("/bulk-delete-browse", json={**filters, "dry_run": True}).json()
    assert data["total"] == preview["matched"] == 2
    assert preview["deleted"] == 0


def test_count_timeout_keeps_filtered_page_and_lookahead_without_refetch(archive):
    client, db, statements = archive
    fail_query(db, "count(")
    response = client.get("/browse", params={
        "mode": "voice", "callsign": "N0TEST-8", "repeater": "rpt",
        "limit": 1, "include_preview": True,
    })
    assert response.status_code == 200 and "no-store" in response.headers["cache-control"]
    data = response.json()
    assert data["total"] is None and data["has_more"]
    assert [item["id"] for item in data["items"]] == [3]
    assert data["items"][0]["transcript_preview"] == "N0TEST8/p"
    assert len(statements) == 2 and all("JOIN repeaters" in s for s in statements)
    assert not db.in_transaction()


@pytest.mark.parametrize("path", ["/browse", "/browse?include_total=false", "/callsign/N0TEST"])
def test_required_query_timeout_is_retryable_and_never_an_empty_success(archive, path):
    client, db, _ = archive
    fail_query(db, "FROM recordings")
    response = client.get(path)
    assert response.status_code == 503 and int(response.headers["retry-after"]) > 0
    assert not db.in_transaction()


def test_explicit_cancellation_is_not_swallowed_as_a_count_timeout(archive):
    client, db, _ = archive
    fail_query(db, "count(", "canceling statement due to user request")
    with pytest.raises(OperationalError, match="user request"):
        client.get("/browse?limit=1")


def test_callsign_pattern_is_bounded(archive):
    client, _, statements = archive
    assert client.get("/callsign/" + "X" * 21).status_code == 422
    assert not any("FROM recordings" in s for s in statements)


def test_postgres_timeouts_are_transaction_local_with_a_shorter_count_budget():
    db = Mock()
    db.get_bind.return_value.dialect.name = "postgresql"
    for optional, timeout in [(False, "6s"), (True, "1s")]:
        assert files._archive_read(db, lambda: 42, optional_count=optional) == 42
        sql, params = db.execute.call_args.args
        assert "set_config('statement_timeout', :timeout, true)" in str(sql)
        assert params == {"timeout": timeout}
    db.commit.assert_not_called()
