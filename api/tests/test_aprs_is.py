"""Offline APRS-IS checks. No server, webhook, or received packets."""

import asyncio
from datetime import datetime
from unittest.mock import MagicMock, Mock

import pytest

from app.routers import aprs, events
from app.services import aprs_is


@pytest.fixture
def storage(monkeypatch):
    db = MagicMock()
    db.query.return_value.filter.return_value.first.return_value = None

    def flush():
        db.add.call_args.args[0].id = 23

    db.flush.side_effect = flush
    monkeypatch.setattr(aprs_is, "SessionLocal", lambda: db)
    monkeypatch.setattr(aprs_is, "check_alerts", Mock())
    monkeypatch.setattr(aprs_is, "aprs_is_packets_indexed", Mock())
    return db


STAMP = datetime(2026, 1, 1)
SAMPLE = "TEST>APRS:!0100.00N/00200.00E>synthetic\x00tail\x00"


def test_internet_packet_preserves_nul_positions_and_only_notifies_aprs(storage, monkeypatch):
    async def exercise():
        queue = asyncio.Queue()
        monkeypatch.setattr(events, "_subscribers", [queue])
        assert await aprs_is._ingest_packet(SAMPLE, STAMP)
        storage.commit.assert_called_once()
        storage.close.assert_called_once()
        aprs_is.aprs_is_packets_indexed.inc.assert_called_once()
        row = storage.add.call_args.args[0]
        assert row.transcript.replace("\u2400", "\x00") == SAMPLE
        assert "\x00" not in row.transcript
        assert aprs._parse_packet(row.transcript)["latitude"] == 1.0
        assert row.source_sdr == "aprs-is" and row.frequency_hz is None
        assert row.audio_path is None

        event = queue.get_nowait()
        assert queue.empty()
        assert event["id"] == 23 and event["source_sdr"] == "aprs-is"
        assert event["frequency_hz"] is None and event["timestamp"] == STAMP.isoformat()
        assert not {"transcript", "callsign_tags", "ai_tags", "filename", "packet"} & event.keys()
        assert events._matches_filters(event, "aprs", None, None, None)
        for mode in (None, "voice", "cw"):
            assert not events._matches_filters(event, mode, None, None, None)
        assert not events._matches_filters(event, "aprs", 144000000, None, None)
        assert events._matches_filters({"source_sdr": "rf", "mode": "aprs"}, None, None, None, None)

    asyncio.run(exercise())


def test_invalid_duplicate_or_failed_import_never_emits_an_event(storage, monkeypatch, capsys):
    async def exercise():
        queue = asyncio.Queue()
        monkeypatch.setattr(events, "_subscribers", [queue])
        assert not await aprs_is._ingest_packet("invalid", STAMP)
        storage.query.return_value.filter.return_value.first.return_value = (23,)
        assert not await aprs_is._ingest_packet(SAMPLE, STAMP)
        storage.add.assert_not_called()
        storage.query.return_value.filter.return_value.first.return_value = None
        storage.commit.side_effect = ValueError("synthetic payload")
        assert not await aprs_is._ingest_packet(SAMPLE, STAMP)
        storage.rollback.assert_called_once()
        assert queue.empty()
        aprs_is.aprs_is_packets_indexed.inc.assert_not_called()

    asyncio.run(exercise())
    log = capsys.readouterr().out
    assert "ValueError" in log and "synthetic" not in log
