"""Clips that open before one index scan and close after it must be indexed."""

import os

import pytest


@pytest.fixture
def scan(monkeypatch, tmp_path):
    """Run index_directory and report the clips that reach the database lookup."""
    from app.services import indexer

    now = 1_800_000_000
    seen = []

    class _Query:
        def filter(self, *_):
            return self

        def first(self):
            raise _Reached

    class _Reached(Exception):
        pass

    class _Session:
        def query(self, *_):
            return _Query()

        def expunge_all(self):
            pass

        def rollback(self):
            pass

        def close(self):
            pass

    monkeypatch.setattr(indexer, "SessionLocal", _Session)
    monkeypatch.setattr(indexer, "ensure_recordings_schema", lambda _db: None)
    monkeypatch.setattr(indexer._time, "time", lambda: now)
    real_parse = indexer.parse_voice_filename

    def parse(filename):
        seen.append(filename)
        return real_parse(filename)

    monkeypatch.setattr(indexer, "parse_voice_filename", parse)

    def run(opened_ago, closed_ago, last_scan_ago):
        audio = tmp_path / "voice"
        audio.mkdir(exist_ok=True)
        wav = audio / f"146940000_{now - opened_ago}.wav"
        wav.write_bytes(b"x")
        os.utime(wav, (now - closed_ago, now - closed_ago))
        monkeypatch.setattr(indexer, "_last_index_scan_ts", {"voice:voice": now - last_scan_ago})
        indexer.index_directory("voice", str(audio), str(tmp_path / "text"), {})
        return seen == [wav.name]

    return run


@pytest.mark.parametrize("opened,closed,last_scan,expected", [
    (10, 5, 40, True),     # opened and closed since the last scan
    (50, 35, 40, True),    # 15 s clip that straddled the last scan
    (155, 35, 40, True),   # full 120 s recording that straddled the last scan
    (60, 45, 40, False),   # closed before the last scan: already handled
    (900, 5, 40, False),   # old recording merely touched: still prefiltered
])
def test_straddling_clip_reaches_indexing(scan, opened, closed, last_scan, expected):
    assert scan(opened, closed, last_scan) is expected
