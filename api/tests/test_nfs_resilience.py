"""Transient network-share errors must not stop capture or transcription."""

import ast
import errno
import json
import os
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
CAPTURE = ROOT / "decoders/unified-sdr/unified_sdr.py"
VOICE = ROOT / "decoders/voice/transcribe.py"


def _load(path, *names, **scope):
    """Load functions only; the scripts need GNU Radio / Whisper to import."""
    tree = ast.parse(path.read_text())
    body = [n for n in tree.body
            if isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names]
    assert {n.name for n in body} == set(names)
    exec(compile(ast.Module(body=body, type_ignores=[]), str(path), "exec"), scope)  # noqa: S102
    return scope


def _fake_os(listdir):
    return SimpleNamespace(listdir=listdir, remove=os.remove, path=os.path)


def _remote_io_error():
    return OSError(errno.EIO, "Remote I/O error")


def test_capture_startup_retries_then_removes_only_its_own_parts(tmp_path):
    for name in ("a.wav.2m.part", "b.wav.hf.part", "c.wav"):
        (tmp_path / name).touch()
    listdir = Mock(side_effect=[_remote_io_error(), os.listdir(tmp_path)])
    clock = Mock()
    scope = _load(CAPTURE, "remove_stale_parts", os=_fake_os(listdir), time=clock)

    scope["remove_stale_parts"](str(tmp_path), ".2m.part", time.time() + 60)

    assert sorted(p.name for p in tmp_path.iterdir()) == ["b.wav.hf.part", "c.wav"]
    clock.sleep.assert_called_once()


def test_capture_startup_survives_unlistable_directory():
    listdir = Mock(side_effect=_remote_io_error())
    scope = _load(CAPTURE, "remove_stale_parts", os=_fake_os(listdir), time=Mock())

    scope["remove_stale_parts"]("/data/audio/voice", ".2m.part", 0)

    assert listdir.call_count == 3


def test_cleanup_keeps_files_this_run_is_still_writing(tmp_path):
    old, live = tmp_path / "old.wav.2m.part", tmp_path / "live.wav.2m.part"
    for path, mtime in ((old, 1000), (live, 3000)):
        path.touch()
        os.utime(path, (mtime, mtime))
    scope = _load(CAPTURE, "remove_stale_parts", os=os, time=Mock())

    scope["remove_stale_parts"](str(tmp_path), ".2m.part", 2000)

    assert [p.name for p in tmp_path.iterdir()] == ["live.wav.2m.part"]


def _status_writer(**overrides):
    scope = _load(CAPTURE, "write_json", "SharedStatusWriter",
                  threading=threading, json=json, os=os)
    scope.update(overrides)
    return scope["SharedStatusWriter"]()


def test_stalled_share_does_not_block_callers_and_keeps_only_newest():
    stalled, release, third = threading.Event(), threading.Event(), threading.Event()
    written = []

    def slow_write(path, payload, indent=None):
        stalled.set()
        assert release.wait(5)
        written.append(payload)
        if payload == 3:
            third.set()

    writer = _status_writer(write_json=slow_write)
    writer.start()
    writer.publish("/data/x.json", 1)
    assert stalled.wait(5)
    started = time.monotonic()
    writer.publish("/data/x.json", 2)
    writer.publish("/data/x.json", 3)
    assert time.monotonic() - started < 1
    release.set()
    assert third.wait(5)
    assert written == [1, 3]


def test_status_writer_survives_write_errors(tmp_path):
    writer = _status_writer()
    writer.start()
    writer.publish(str(tmp_path / "missing" / "x.json"), {})
    target = tmp_path / "ok.json"
    writer.publish(str(target), {"timestamp": 5})
    deadline = time.monotonic() + 5
    while not target.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert json.loads(target.read_text()) == {"timestamp": 5}
    assert writer.is_alive()


def test_capture_startup_does_not_wait_for_directory_listings():
    """Listing a busy share before capture starts outlasts the liveness probe."""
    module_level = [
        n for n in ast.parse(CAPTURE.read_text()).body
        if not isinstance(n, (ast.FunctionDef, ast.ClassDef))
    ]
    calls = [
        ast.unparse(n.func) for stmt in module_level for n in ast.walk(stmt)
        if isinstance(n, ast.Call)
    ]
    assert not {"os.listdir", "remove_stale_parts", "clean_up_after_crash"} & set(calls)
    main = next(n for n in ast.parse(CAPTURE.read_text()).body
                if isinstance(n, ast.FunctionDef) and n.name == "main")
    assert "threading.Thread(target=clean_up_after_crash, daemon=True).start()" in ast.unparse(main)


@pytest.mark.parametrize("failures,expected", [(0, 1), (1, 1), (3, 0)])
def test_voice_scan_rides_out_listing_errors(tmp_path, failures, expected):
    audio, texts = tmp_path / "voice", tmp_path / "text"
    audio.mkdir()
    texts.mkdir()
    (audio / f"146940000_{int(time.time())}.wav").write_bytes(b"x")
    remaining = {"n": failures}

    def listdir(path):
        if str(path) == str(audio) and remaining["n"]:
            remaining["n"] -= 1
            raise _remote_io_error()
        return os.listdir(path)

    fake_os = SimpleNamespace(listdir=listdir, path=os.path)
    clock = SimpleNamespace(time=time.time, sleep=Mock())
    scope = _load(VOICE, "list_dir", "iter_wav_candidates", os=fake_os, time=clock,
                  AUDIO_DIRS=(str(audio),), TEXT_DIR=str(texts), RETRY_SUFFIX=".retry",
                  _SCAN_WINDOW_SEC=7200)

    _, entries = scope["iter_wav_candidates"]()

    assert len(entries) == expected


def test_voice_scan_treats_missing_directory_as_empty_without_retrying(tmp_path):
    clock = Mock()
    scope = _load(VOICE, "list_dir", os=os, time=clock)
    assert scope["list_dir"](str(tmp_path / "absent")) == []
    clock.sleep.assert_not_called()


def test_staging_does_not_compete_with_publication_for_shared_directory_locks(tmp_path):
    cleanup = Mock()
    status = tmp_path / "detections"
    scope = _load(CAPTURE, "share_detections_dir", "clean_up_after_crash", os=os, AUDIO_SPOOL=object(),
                  DET_DIR=status, remove_stale_parts=cleanup)
    scope["clean_up_after_crash"]()
    assert status.is_dir()
    assert status.stat().st_mode & 0o7777 == 0o1777  # the API writes sat_windows.json as another user
    cleanup.assert_not_called()
