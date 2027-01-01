"""Exercise the CW worker with local, synthetic envelope recordings only."""

import importlib.util
import os
import struct
import wave
from pathlib import Path

import pytest


@pytest.fixture
def worker(tmp_path):
    path = Path(__file__).resolve().parents[2] / "decoders/cw/cw_decode.py"
    spec = importlib.util.spec_from_file_location("cw_worker", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.AUDIO_DIR = tmp_path / "audio"
    module.AUDIO_DIR.mkdir()
    module.OUT_DIR = tmp_path / "text"
    module.MIN_FILE_AGE = 0
    module.MIN_CW_CHARS = 2
    module.THRESH_FRAC = 0.30
    return module


def write_wav(path, values, rate=8000):
    with wave.open(str(path), "wb") as wav:
        wav.setparams((1, 2, rate, 0, "NONE", "NONE"))
        wav.writeframes(struct.pack(f"<{len(values)}h", *values))


def cq(rate=8000, dit_ms=60):
    unit = rate * dit_ms // 1000
    values = []
    for letter in ("-.-.", "--.-"):
        for element in letter:
            values.extend([2000] * (unit if element == "." else 3 * unit))
            values.extend([0] * unit)
        values.extend([0] * (2 * unit))
    return values


@pytest.mark.parametrize("rate,dit_ms", [(8000, 20), (8000, 60), (48000, 60)])
def test_recovers_weak_keying_with_spikes_and_dropouts(worker, rate, dit_ms):
    path = worker.AUDIO_DIR / "test.wav"
    values = cq(rate, dit_ms)
    values[rate // 100] = 0  # Brief dropout in the first dash.
    values[3 * rate * dit_ms // 1000 + 10] = 32767  # Impulse during the gap.
    write_wav(path, values, rate)
    assert worker.decode_file(str(path)) == "CQ"


@pytest.mark.parametrize("damage", ["empty", "truncated", "io"])
def test_incomplete_read_stays_pending_until_retry(worker, monkeypatch, damage):
    path = worker.AUDIO_DIR / "test.wav"
    out = worker.OUT_DIR / "test.txt"
    write_wav(path, cq())
    with monkeypatch.context() as patch:
        if damage == "empty":
            write_wav(path, [])
        elif damage == "truncated":
            path.write_bytes(path.read_bytes()[:-20])
        else:
            def fail_read(_path):
                raise OSError("synthetic read failure")

            patch.setattr(worker, "load_samples", fail_read)
        worker.scan_once()
        assert not out.exists()
    write_wav(path, cq())
    worker.scan_once()
    assert out.read_text() == "CQ\n"


def test_no_decode_cached_until_audio_is_touched(worker, monkeypatch):
    path = worker.AUDIO_DIR / "test.wav"
    out = worker.OUT_DIR / "test.txt"
    write_wav(path, [0] * 8000)
    worker.scan_once()
    assert out.read_text() == "[no decodable cw]\n"
    calls = []
    monkeypatch.setattr(worker, "decode_file", lambda wav: calls.append(wav) or "CQ")
    worker.scan_once()
    assert not calls
    # The API queues CW retries by touching the WAV.
    os.utime(out, (1, 1))
    path.touch()
    worker.scan_once()
    assert len(calls) == 1
    assert out.read_text() == "CQ\n"


def test_replacement_during_decode_does_not_cache_old_result(worker, monkeypatch):
    path = worker.AUDIO_DIR / "test.wav"
    write_wav(path, [0] * 8000)

    def replace_recording(_path):
        write_wav(path, cq())
        return None

    with monkeypatch.context() as patch:
        patch.setattr(worker, "decode_file", replace_recording)
        worker.scan_once()
        assert not (worker.OUT_DIR / "test.txt").exists()
    worker.scan_once()
    assert (worker.OUT_DIR / "test.txt").read_text() == "CQ\n"


def test_publish_failure_does_not_starve_other_files(worker, monkeypatch):
    for name in ("a.wav", "b.wav"):
        write_wav(worker.AUDIO_DIR / name, cq())
    replace = os.replace

    def fail_first(src, dst):
        if Path(dst).name == "a.txt":
            raise OSError("synthetic publish failure")
        replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", fail_first)
        worker.scan_once()
        assert list(worker.OUT_DIR.iterdir()) == [worker.OUT_DIR / "b.txt"]
        assert (worker.OUT_DIR / "b.txt").read_text() == "CQ\n"
    worker.scan_once()
    assert (worker.OUT_DIR / "a.txt").read_text() == "CQ\n"


def test_short_crackles_do_not_turn_into_dits(worker):
    path = worker.AUDIO_DIR / "test.wav"
    write_wav(path, cq(8000, 7))
    assert worker.decode_file(path) is None


@pytest.mark.parametrize("width", [1, 2, 3, 4])
def test_first_channel_pcm_depths(worker, width):
    path = worker.AUDIO_DIR / "stereo.wav"
    with wave.open(str(path), "wb") as wav:
        wav.setparams((2, width, 8000, 0, "NONE", "NONE"))
        on = (1 << (8 * width - 2)) + (128 if width == 1 else 0)
        off = 128 if width == 1 else 0
        frames = {
            key: (level.to_bytes(width, "little") + on.to_bytes(width, "little"))
            for key, level in [(True, on), (False, off)]
        }
        wav.writeframes(b"".join(frames[bool(v)] for v in cq()))
    assert worker.decode_file(path) == "CQ"


def test_minimum_age_and_empty_transcript_do_not_prevent_retry(worker):
    path = worker.AUDIO_DIR / "test.wav"
    out = worker.OUT_DIR / "test.txt"
    write_wav(path, cq())
    worker.MIN_FILE_AGE = 15
    worker.scan_once()
    assert not out.exists()
    out.touch()
    os.utime(path, (1, 1))
    worker.scan_once()
    assert out.read_text() == "CQ\n"


def test_recent_wave_is_processed_before_next_page_without_listing_text(worker, monkeypatch):
    import time

    path = worker.AUDIO_DIR / f"cw_7030000_{int(time.time())}.wav"
    write_wav(path, cq())
    output = worker.OUT_DIR / (path.stem + ".txt")
    scandir = os.scandir

    class DelayedPage:
        def __enter__(self):
            return self.entries()

        def entries(self):
            with scandir(worker.AUDIO_DIR) as directory:
                yield next(directory)
            assert output.read_text() == "CQ\n"
            raise OSError("simulated second page failure")

        def __exit__(self, *_):
            return False

    def only_audio(directory):
        assert Path(directory) == worker.AUDIO_DIR
        return DelayedPage()

    with monkeypatch.context() as patch:
        patch.setattr(os, "listdir", lambda *_: pytest.fail("unexpected full listing"))
        patch.setattr(os, "scandir", only_audio)
        with pytest.raises(OSError, match="second page"):
            worker.scan_once()
    worker.scan_once()
    assert output.read_text() == "CQ\n"


def test_history_rotates_in_bounded_batches_and_rechecks_touched_wavs(worker, monkeypatch):
    import time

    paths = [worker.AUDIO_DIR / f"cw_7030000_{int(time.time())-7200-i}.wav" for i in range(5)]
    for path in paths:
        write_wav(path, cq())
    monkeypatch.setattr(worker, "_RECHECK_BATCH", 2)
    for count in (2, 4, 5):
        worker.scan_once()
        assert len(list(worker.OUT_DIR.glob("*.txt"))) == count
    # A deleted result and an older sidecar must both be revisited.
    paths[0].with_suffix(".part").touch()
    (worker.OUT_DIR / (paths[0].stem + ".txt")).unlink()
    stale = worker.OUT_DIR / (paths[1].stem + ".txt")
    stale.write_text("stale")
    os.utime(stale, (1, 1))
    for _ in range(3):
        worker.scan_once()
    assert all((worker.OUT_DIR / (p.stem + ".txt")).read_text() == "CQ\n" for p in paths)


def test_recent_results_join_rotation_but_new_files_skip_the_queue(worker, monkeypatch):
    import time

    epoch = int(time.time())
    for i in range(5):
        write_wav(worker.AUDIO_DIR / f"cw_7030000_{epoch-i}.wav", cq())
    monkeypatch.setattr(worker, "_RECHECK_BATCH", 1)
    worker.scan_once()
    calls = []
    original = worker.process_file

    def watch(wav, out):
        calls.append(wav.name)
        return original(wav, out)

    monkeypatch.setattr(worker, "process_file", watch)
    latest = worker.AUDIO_DIR / f"cw_7030000_{epoch+1}.wav"
    write_wav(latest, cq())
    worker.scan_once()
    assert calls[0] == latest.name
    assert len(calls) == 2
    assert (worker.OUT_DIR / (latest.stem + ".txt")).exists()


def test_skip_symlink_and_non_regular_wavs(worker):
    path = worker.AUDIO_DIR.parent / "other.wav"
    write_wav(path, cq())
    (worker.AUDIO_DIR / "linked.wav").symlink_to(path)
    (worker.AUDIO_DIR / "nested.wav").mkdir()
    worker.scan_once()
    assert not list(worker.OUT_DIR.iterdir())


def test_live_hints_require_fresh_heartbeat_and_plain_cw_basename(worker, tmp_path):
    import json

    from app.services.indexer import _cw_announcements

    valid = "cw_7030000_1700000000.wav"
    beat = {"capture_id": "hf", "timestamp": 1700000000, "recent_cw": [
        "../" + valid, valid, valid + ".part", valid, None, "123.wav", "/tmp/" + valid]}
    source = tmp_path / "sdr_heartbeat_hf.json"
    for load in (worker._cw_announcements, _cw_announcements):
        source.write_text(json.dumps(beat))
        assert load(tmp_path, ["hf"], 1700000001) == ([valid], True)
        assert load(tmp_path, ["hf", "missing"], 1700000001) == ([valid], False)
        assert load(tmp_path, ["hf"], 1700000099) == ([], False)
        source.write_text("{")
        assert load(tmp_path, ["hf"], 1700000001) == ([], False)


def test_announced_clip_decodes_during_stalled_archive(worker, monkeypatch):
    import threading

    path = worker.AUDIO_DIR / "cw_7030000_1700000000.wav"
    write_wav(path, cq())
    started = threading.Event()
    resume = threading.Event()

    def stalled(*_):
        started.set()
        assert resume.wait(5)
        raise OSError("remote I/O failure")

    monkeypatch.setattr(worker, "_cw_announcements", lambda *_: ([path.name], True))
    monkeypatch.setattr(worker.os, "scandir", stalled)
    thread = threading.Thread(target=worker._archive_scan)
    thread.start()
    try:
        assert started.wait(2)
        assert worker._scan_announced(["hf"])
        assert (worker.OUT_DIR / (path.stem + ".txt")).read_text() == "CQ\n"
    finally:
        resume.set()
        thread.join(2)


def test_archive_cannot_claim_live_decode_twice(worker, monkeypatch):
    name = "cw_7030000_1700000000"
    calls = []

    def reenter(key, folder):
        calls.append(key)
        worker._try_decode(key, folder)

    monkeypatch.setattr(worker, "_decode_claimed", reenter)
    worker._try_decode(name, worker.OUT_DIR)
    assert calls == [name]
    assert not worker._active


def test_archive_wait_starts_after_slow_reader_finishes(worker, monkeypatch):
    from unittest.mock import Mock

    clock = Mock()
    clock.monotonic.return_value = 10
    monkeypatch.setattr(worker, "time", clock)
    threads = Mock()
    monkeypatch.setattr(worker, "threading", threads)
    reader = worker.ArchiveReader()
    reader.poll(True)
    threads.Thread.assert_not_called()
    clock.monotonic.return_value = 310
    reader.poll(True)
    thread = threads.Thread.return_value
    thread.start.assert_called_once()
    thread.is_alive.return_value = True
    clock.monotonic.return_value = 3000
    reader.poll(True)
    thread.is_alive.return_value = False
    reader.poll(True)
    clock.monotonic.return_value = 3100
    reader.poll(True)
    thread.start.assert_called_once()
    reader.poll(False)
    assert thread.start.call_count == 2
