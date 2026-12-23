"""Transient network-share errors must not stop capture or transcription."""

import ast
import errno
import os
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
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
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

    scope["remove_stale_parts"](str(tmp_path), ".2m.part")

    assert sorted(p.name for p in tmp_path.iterdir()) == ["b.wav.hf.part", "c.wav"]
    clock.sleep.assert_called_once()


def test_capture_startup_survives_unlistable_directory():
    listdir = Mock(side_effect=_remote_io_error())
    scope = _load(CAPTURE, "remove_stale_parts", os=_fake_os(listdir), time=Mock())

    scope["remove_stale_parts"]("/data/audio/voice", ".2m.part")

    assert listdir.call_count == 3


def test_capture_startup_never_lists_a_directory_unguarded():
    """The original crash was a bare module-level os.listdir."""
    module_level = [
        n for n in ast.parse(CAPTURE.read_text()).body
        if not isinstance(n, (ast.FunctionDef, ast.ClassDef))
    ]
    calls = [
        ast.unparse(n.func) for stmt in module_level for n in ast.walk(stmt)
        if isinstance(n, ast.Call)
    ]
    assert "remove_stale_parts" in calls
    assert "os.listdir" not in calls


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
