"""Synthetic PCM and fake slowrx output only. No SDR or shared volumes."""

import importlib.util
import os
from pathlib import Path
import subprocess
import time
import wave

import numpy as np
from PIL import Image
import pytest


@pytest.fixture
def worker(tmp_path, monkeypatch):
    path = Path(__file__).resolve().parents[2] / "decoders/sstv/sstv-entrypoint.py"
    spec = importlib.util.spec_from_file_location("sstv_worker", path)
    module = importlib.util.module_from_spec(spec)
    for key in ("SSTV_SNAPSHOT_DIR", "SSTV_OUTPUT_DIR"):
        directory = tmp_path / key
        directory.mkdir()
        monkeypatch.setenv(key, str(directory))
    monkeypatch.setenv("EXTRA_SSTV_RANGES", "50300000:50310000:6m")
    monkeypatch.setenv("MIN_FILE_AGE_SEC_SSTV", "1")
    monkeypatch.setenv("MIN_FILE_AGE_SEC_VOICE", "8")
    monkeypatch.setenv("MAX_FILE_AGE_SEC", "172800")
    spec.loader.exec_module(module)
    return module


def write_capture(path, rate=48000, channels=1, silence=False, age=15):
    path.parent.mkdir(parents=True, exist_ok=True)
    # A weak leader tone and one full-scale squelch transient. The old
    # peak/RMS cutoff rejected this as noise.
    pcm = np.zeros(rate, dtype="<i2")
    if not silence:
        pcm[0] = 32767
        pcm[rate // 2:] = 700 * np.sin(2 * np.pi * 1900 * np.arange(rate // 2) / rate)
    if channels == 2:
        pcm = np.column_stack((pcm, np.zeros_like(pcm)))
    with wave.open(str(path), "wb") as wf:
        wf.setparams((channels, 2, rate, 0, "NONE", "not compressed"))
        wf.writeframes(pcm.tobytes())
    os.utime(path, (time.time() - age,) * 2)


@pytest.mark.parametrize(("freq", "rate", "channels", "stamp"), [
    (145800000, 48000, 1, "1700000000"),
    (144500000, 44100, 2, "1700000000123"),
    (14230000, 12000, 1, "1700000000"),
    (432100000, 44100, 1, "1700000000"),
])
def test_ingest_normalizes_audio_and_publishes_once(
    tmp_path, worker, monkeypatch, freq, rate, channels, stamp,
):
    src = tmp_path / "hf/audio/sstv" / f"{freq}_{stamp}_rx.wav"
    write_capture(src, rate, channels, age=2)
    dst = Path(worker.OUTPUT_DIR) / f"sstv_{freq}_1700000000.png"
    calls = []

    def slowrx(args, **kwargs):
        calls.append(args)
        assert args[:5] == ["slowrx-cli", "-v", "-r", "44100", "-o"]
        assert kwargs["timeout"] == 300
        with wave.open(args[-1], "rb") as wf:
            assert wf.getparams()[:4] == (1, 2, 44100, 44100)
            data = np.frombuffer(wf.readframes(44100), dtype="<i2")
            assert np.argmax(abs(np.fft.rfft(data))) == 1900
            assert data[-1000:].max() == pytest.approx(700 / channels, abs=3)
        assert not dst.exists()
        Image.new("RGB", (8, 6), "red").save(args[-2])
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(worker.subprocess, "run", slowrx)
    worker._scan_dir(str(src.parent))
    worker._seen.clear()  # process restart
    worker._scan_dir(str(src.parent))
    assert len(calls) == 1
    with Image.open(dst) as img:
        assert img.format == "PNG" and img.size == (8, 6)
    assert list(dst.parent.iterdir()) == [dst]
    assert not list(Path(worker._SNAPSHOT_DIR).iterdir())
    assert src.exists()


def test_frequencies_and_age_limits(tmp_path, worker, monkeypatch):
    for frequency in (7171000, 14230000, 21340000, 28680000, 50305000, 145803000):
        assert worker.classify(frequency)
    directory = tmp_path / "voice"
    for name, age in [
        ("145800000_1.wav", 15), ("145800000_2.wav", 1), ("145800000_3.wav", 200000),
        ("145825000_4.wav", 15), ("cw_432100000_5.wav", 15),
        ("145800000_6.wav.2m.part", 15), ("146520000_7.wav", 15),
    ]:
        write_capture(directory / name, age=age)
    calls = []
    monkeypatch.setattr(worker, "decode_wav", lambda src, *args: calls.append(Path(src).name))
    worker._scan_dir(str(directory))
    worker._scan_dir(str(directory))
    assert calls == ["145800000_1.wav"]


def test_retry_failed_or_changing_snapshot_and_survive_unlink(tmp_path, worker, monkeypatch):
    src = tmp_path / "voice/145800000_1700000000.wav"
    write_capture(src)
    copy = worker.shutil.copyfileobj
    calls = []

    def copy_and_change(source, target):
        copy(source, target)
        if not calls:
            calls.append("fault")
            raise OSError("temporary I/O fault")
        if len(calls) == 1:
            calls.append("grew")
            with src.open("ab") as f:
                f.write(b"more")
        else:
            src.unlink()

    monkeypatch.setattr(worker.shutil, "copyfileobj", copy_and_change)
    monkeypatch.setattr(worker, "decode_wav", lambda file, *args: calls.append(Path(file).read_bytes()))
    worker._scan_dir(str(src.parent))
    worker._scan_dir(str(src.parent))
    assert not worker._seen
    write_capture(src)
    expected = src.read_bytes()
    worker._scan_dir(str(src.parent))
    assert calls == ["fault", "grew", expected]
    assert not list(Path(worker._SNAPSHOT_DIR).iterdir())


def test_invalid_and_silent_audio_never_reach_decoder(worker, tmp_path, monkeypatch):
    src = tmp_path / "sstv/14230000_1700000000.wav"
    monkeypatch.setattr(worker.subprocess, "run", lambda *a, **kw: pytest.fail("unexpected decode"))
    write_capture(src, silence=True)
    assert not worker.decode_wav(str(src), 14230000, "20m")
    write_capture(src)
    src.write_bytes(src.read_bytes()[:-10])
    assert not worker.decode_wav(str(src), 14230000, "20m")
    src.write_bytes(b"invalid")
    assert not worker.decode_wav(str(src), 14230000, "20m")


def test_failed_publish_exposes_no_partial_png_and_retries(worker, tmp_path, monkeypatch):
    src = tmp_path / "sstv/145800000_1700000000.wav"
    write_capture(src)
    output = Path(worker.OUTPUT_DIR)

    def slowrx(args, **kwargs):
        Image.new("RGB", (4, 3)).save(args[-2])
        return subprocess.CompletedProcess(args, 0)

    def fail_publish(source, target):
        assert Path(source).is_file() and not list(output.glob("*.png"))
        raise OSError("temporary publish failure")

    monkeypatch.setattr(worker.subprocess, "run", slowrx)
    with monkeypatch.context() as patch:
        patch.setattr(worker.os, "replace", fail_publish)
        worker._scan_dir(str(src.parent))
    assert not worker._seen and not list(output.iterdir())
    worker._scan_dir(str(src.parent))
    assert (output / "sstv_145800000_1700000000.png").is_file()


@pytest.fixture
def hf(worker, monkeypatch):
    import sys
    from types import SimpleNamespace

    path = Path(worker.__file__).with_name("sstv-hf-entrypoint.py")
    monkeypatch.setitem(sys.modules, "sstv-entrypoint", worker)
    monkeypatch.setitem(sys.modules, "SoapySDR", SimpleNamespace(
        SOAPY_SDR_RX=1, SOAPY_SDR_CF32="CF32", SOAPY_SDR_TIMEOUT=-1,
    ))
    monkeypatch.setenv("HF_DWELL_SEC", "1")
    monkeypatch.setenv("HF_SAMPLE_RATE", "2048000")
    monkeypatch.setenv("HF_AUDIO_RATE", "16000")
    spec = importlib.util.spec_from_file_location("sstv_hf", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)
    return module


def test_hf_short_reads_preserve_phase_and_reject_lower_sideband(hf):
    from types import SimpleNamespace

    class Receiver:
        total = 0

        def readStream(self, stream, buffers, size, **kwargs):
            n = min(size, 31007)  # deliberately not a multiple of the decimation
            t = np.arange(self.total, self.total + n) / hf.SAMPLE_RATE
            buffers[0][:n] = (np.exp(2j * np.pi * 1900 * t)
                              + 3 * np.exp(-2j * np.pi * 1200 * t)
                              + 5 * np.exp(2j * np.pi * 17700 * t))
            self.total += n
            return SimpleNamespace(ret=n)

    rx = Receiver()
    iq = hf.capture_baseband(rx, object())
    assert rx.total == hf.SAMPLE_RATE
    assert iq.size == hf.AUDIO_RATE and iq.dtype == np.complex64
    audio = hf.usb_demod(iq)
    spectrum = abs(np.fft.rfft(audio))
    assert np.argmax(spectrum) == 1900
    assert spectrum[1900] > 1000 * max(spectrum[1200], spectrum[1700])
    assert spectrum[1900] == pytest.approx(0.5 * len(audio), rel=0.005)


@pytest.mark.parametrize("error", [-1, -4])
def test_hf_stall_or_error_closes_stream_without_partial_decode(hf, worker, monkeypatch, error):
    from types import SimpleNamespace

    closed = []
    rx = SimpleNamespace(
        setFrequency=lambda *args: None, setupStream=lambda *args: "stream",
        activateStream=lambda stream: 0, readStream=lambda *a, **k: SimpleNamespace(ret=error),
        deactivateStream=lambda stream: closed.append(("deactivate", stream)),
        closeStream=lambda stream: closed.append(("close", stream)),
    )
    ticks = iter((0, 1, 30))
    monkeypatch.setattr(hf.time, "monotonic", lambda: next(ticks))
    monkeypatch.setattr(worker, "decode_wav", lambda *a: pytest.fail("partial decode"))
    with pytest.raises(TimeoutError if error == -1 else RuntimeError):
        hf.collect_and_decode(rx, 14230000)
    assert closed == [("deactivate", "stream"), ("close", "stream")]


@pytest.mark.parametrize("outcome", ["timeout", "nonzero", "bad_bmp", "empty"])
def test_failed_decode_never_publishes_or_repeats_each_poll(worker, tmp_path, monkeypatch, outcome):
    src = tmp_path / "voice/145800000_1700000000.wav"
    write_capture(src)
    calls = []

    def slowrx(args, **kwargs):
        calls.append(args)
        if outcome == "timeout":
            raise subprocess.TimeoutExpired(args, kwargs["timeout"])
        if outcome == "nonzero":
            Image.new("RGB", (4, 3)).save(args[-2])
            return subprocess.CompletedProcess(args, 1)
        if outcome == "bad_bmp":
            Path(args[-2]).write_bytes(b"not a bitmap")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(worker.subprocess, "run", slowrx)
    worker._scan_dir(str(src.parent))
    worker._scan_dir(str(src.parent))
    assert len(calls) == 1
    assert not list(Path(worker.OUTPUT_DIR).iterdir())
    assert not list(Path(worker._SNAPSHOT_DIR).iterdir())
