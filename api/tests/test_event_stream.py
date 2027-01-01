"""Offline checks for quiet, filtered and bursty recording streams."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

from app.routers import events


async def voice_stream(*, updates=False):
    request = Mock(is_disconnected=AsyncMock(return_value=False))
    response = await events.recordings_stream(
        request, mode="voice", include_updates=updates, frequency_min=None, frequency_max=None, callsign=None,
    )
    stream = response.body_iterator
    assert await asyncio.wait_for(anext(stream), 1) == ": connected\n\n"
    return stream


def test_filtered_burst_cannot_displace_voice_or_duplicate_playback(monkeypatch):
    monkeypatch.setattr(events, "_subscribers", [])

    async def exercise():
        scanner = await voice_stream()
        dashboard = await voice_stream(updates=True)
        try:
            for i in range(60):
                await events.broadcast_recording({"id": i, "mode": "cw"})
                await events.broadcast_recording({"id": i, "mode": "voice", "frequency_hz": 162425000})
            assert all(q.empty() for q in events._subscribers)
            voice = {"id": 61, "mode": "voice", "frequency_hz": 146520000}
            await events.broadcast_recording(voice)
            update = {**voice, "transcript_update": True}
            await events.broadcast_recording(update)
            for stream in (scanner, dashboard):
                assert await asyncio.wait_for(anext(stream), 1) == f"data: {json.dumps(voice)}\n\n"
            assert await asyncio.wait_for(anext(dashboard), 1) == f"data: {json.dumps(update)}\n\n"
            assert all(q.empty() for q in events._subscribers)
            for _ in range(55):
                await events.broadcast_recording(voice)
            assert all(q.qsize() == 50 for q in events._subscribers)
        finally:
            await scanner.aclose()
            await dashboard.aclose()
        assert not events._subscribers

    asyncio.run(exercise())


def test_other_modes_cannot_reset_the_idle_timer(monkeypatch):
    monkeypatch.setattr(events, "_subscribers", [])

    async def exercise():
        stream = await voice_stream()
        original_wait = asyncio.wait_for

        async def timeout_after_other_traffic(receive, timeout):
            assert timeout == 25
            await events.broadcast_recording({"id": 1, "mode": "aprs"})
            assert events._subscribers[0].empty()
            return await original_wait(receive, timeout=0.01)

        try:
            with monkeypatch.context() as patch:
                patch.setattr(events.asyncio, "wait_for", timeout_after_other_traffic)
                assert await original_wait(anext(stream), timeout=1) == ": keepalive\n\n"
        finally:
            await stream.aclose()
        assert not events._subscribers

    asyncio.run(exercise())
