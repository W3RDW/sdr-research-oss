"""Exercise real recorder state transitions without opening radio hardware."""

import ast
from collections import deque
import json
import math
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import wave

import numpy as np
import pytest


@pytest.fixture
def capture(tmp_path):
    path = Path(__file__).resolve().parents[2] / "decoders/unified-sdr/unified_sdr.py"
    nodes = [n for n in ast.parse(path.read_text()).body
             if isinstance(n, (ast.ClassDef, ast.FunctionDef)) and n.name in
             ("SquelchRecorder", "BoundedDiagnosticRecorder", "AudioSpool", "remove_stale_parts")]
    block = type("Block", (), {"__init__": lambda self, **kwargs: None})
    scope = dict(
        AUDIO_SPOOL=None, np=np, gr=SimpleNamespace(sync_block=block), deque=deque, os=os,
        wave=wave, time=time, math=math, json=json, threading=threading,
        SQUELCH_OPEN=-40, SQUELCH_CLOSE=-45, TAIL_SEC=0.02,
        MIN_REC_SEC=0.05, MAX_REC_SEC=120, FM_PCM_GAIN=10 ** (-6 / 20),
        FM_PREROLL_SEC=0.35, NOISE_DISCARD_RMS_DB=-9,
        WX_CHANNELS=tuple(range(162400000, 162550001, 25000)),
        ACTIVE_AUDIO_RMS=0.001, CAPTURE_ID="test", CAPTURE_SOURCE="test-airspy",
        CAPTURE_DEVICE_SERIAL="test-serial", SAMPLE_RATE=6000000,
        AUDIO_RATE_FM=1000, DIAGNOSTIC_ROOT=str(tmp_path / "diagnostics"),
    )
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), scope)  # noqa: S102
    return SimpleNamespace(**scope)


def feed(rec, audio, gate):
    audio = np.asarray(audio, dtype=np.float32)
    rec.work([audio, np.full(len(audio), gate, dtype=np.float32)], [])


def test_preroll_retains_leadin_and_headroom_prevents_pcm_clipping(capture, tmp_path):
    rec = capture.SquelchRecorder(146610000, 1000, str(tmp_path), rf_gated=True)
    feed(rec, [0.05] * 100, 0)
    assert list(tmp_path.glob("*.wav*")) == []
    speech = np.full(100, 0.05, dtype=np.float32)
    speech[50] = 1.8
    feed(rec, speech, 1)
    rec.close_if_recording()
    path = next(tmp_path.glob("*.wav"))
    with wave.open(str(path)) as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    assert len(pcm) == 200
    assert np.allclose(pcm[:100] / 32767, 0.05 * rec.pcm_gain, atol=1 / 32767)
    assert pcm[150] / 32767 == pytest.approx(1.8 * rec.pcm_gain, abs=1 / 32767)
    assert np.max(abs(pcm)) < 32760
    metadata = json.loads(path.with_suffix(".capture.json").read_text())
    assert metadata["preroll_seconds"] == 0.1
    assert metadata["unscaled_active_rms_db"] == pytest.approx(
        10 * math.log10(float(np.mean(speech ** 2))), abs=0.001)


def test_headroom_and_quiet_preroll_do_not_defeat_noise_rejection(capture, tmp_path):
    rec = capture.SquelchRecorder(146610000, 1000, str(tmp_path), rf_gated=True)
    feed(rec, [0.001] * 350, 0)
    feed(rec, [0.5] * 100, 1)
    rec.close_if_recording()
    # Scaled audio would be -12 dB and pass a -9 dB threshold. Raw audio must fail.
    assert list(tmp_path.glob("*.wav*")) == []


def test_preroll_cannot_make_a_short_burst_meet_minimum_duration(capture, tmp_path):
    rec = capture.SquelchRecorder(146610000, 1000, str(tmp_path), rf_gated=True)
    feed(rec, [0.01] * 500, 0)
    assert rec._preroll_count == 350
    feed(rec, [0.1] * 10, 1)
    rec.close_if_recording()
    assert list(tmp_path.glob("*.wav*")) == []


def test_retune_discards_leadin_from_previous_frequency(capture, tmp_path):
    rec = capture.SquelchRecorder(146610000, 1000, str(tmp_path), rf_gated=True)
    feed(rec, [0.2] * 100, 0)
    rec.deactivate()
    rec.activate(146520000)
    feed(rec, [0.1] * 100, 1)
    rec.close_if_recording()
    path = next(tmp_path.glob("*.wav"))
    with wave.open(str(path)) as w:
        assert w.getnframes() == 100
    assert json.loads(path.with_suffix(".capture.json").read_text())["preroll_seconds"] == 0


def test_diagnostic_is_capped_and_preserves_closed_gate_audio(capture):
    rec = capture.BoundedDiagnosticRecorder(146610000, lambda: True)
    directory = Path(rec.directory)
    (directory / "request.json").write_text(json.dumps(
        {"frequency_hz": 146610000, "duration_seconds": 600}))
    audio = np.full(1000, 0.5, dtype=np.float32)
    power = np.full(1000, 1e-8, dtype=np.float32)
    for _ in range(31):
        rec.work([audio, power, np.zeros(1000, dtype=np.float32)], [])
    assert rec.wf is None
    path = next(directory.glob("*.wav"))
    with wave.open(str(path)) as w:
        assert w.getnframes() == 30000
        assert max(np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")) > 0
    meta = json.loads(Path(str(path) + ".json").read_text())
    assert meta["duration_seconds"] == 30
    assert meta["rf_mean_dbfs"] == pytest.approx(-80)
    assert meta["rf_gate_open_fraction"] == 0
    assert meta["before_squelch"]


def test_diagnostic_does_not_mislabel_retuned_audio(capture):
    tuned = [True]
    rec = capture.BoundedDiagnosticRecorder(146610000, lambda: tuned[0])
    directory = Path(rec.directory)
    (directory / "request.json").write_text(json.dumps(
        {"frequency_hz": 146610000, "duration_seconds": 10}))
    items = [np.ones(100, dtype=np.float32)] * 3
    rec.work(items, [])
    tuned[0] = False
    rec.work(items, [])
    path = next(directory.glob("*.wav.json"))
    meta = json.loads(path.read_text())
    assert meta["reason"] == "retuned"
    assert meta["duration_seconds"] == 0.1


@pytest.mark.parametrize("frequency,duration", [(146520000, 10), (146610000, -1),
                                               (146610000, "nan")])
def test_diagnostic_rejects_wrong_frequency_and_invalid_duration(capture, frequency, duration):
    rec = capture.BoundedDiagnosticRecorder(146610000, lambda: True)
    directory = Path(rec.directory)
    (directory / "request.json").write_text(json.dumps(
        {"frequency_hz": frequency, "duration_seconds": duration}))
    rec.work([np.ones(100, dtype=np.float32)] * 3, [])
    assert rec.wf is None
    assert not list(directory.glob("*.wav*"))


@pytest.mark.parametrize("keyed,keep", [(False, False), (True, True)])
def test_only_steady_unkeyed_cw_is_rejected(capture, tmp_path, keyed, keep):
    rec = capture.SquelchRecorder(7030000, 8000, str(tmp_path), is_cw=True)
    audio = np.full(32000, 0.15)
    if keyed:
        audio[12004:12164] = 0  # 20 ms key-up at 60 WPM
    for block in np.array_split(audio, 31):
        feed(rec, block, 1)
    rec.close_if_recording()
    assert bool(list(tmp_path.glob("*.wav"))) == keep
    assert bool(list(tmp_path.glob("*.capture.json"))) == keep
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.parametrize("freq,tone,keep", [
    (145800000, True, True), (144500000, True, True), (145800000, False, False),
    (145825000, True, True), (146610000, True, True),
])
def test_sstv_classification_only_on_target_channels(capture, tmp_path, freq, tone, keep):
    rec = capture.SquelchRecorder(freq, 48000, str(tmp_path), rf_gated=True)
    audio = (np.sin(2 * np.pi * 1900 * np.arange(48000) / 48000) * 0.7
             if tone else np.random.default_rng(3).normal(0, 0.5, 48000))
    for block in np.array_split(audio, 17):
        feed(rec, block, 1)
    rec.close_if_recording()
    assert bool(list(tmp_path.glob("*.wav"))) == keep
    if keep:
        is_sstv = freq in (145800000, 144500000)
        assert rec.max_samples == (300 if is_sstv else 120) * 48000
        assert json.loads(next(tmp_path.glob("*.capture.json")).read_text())["sstv_candidate"] is is_sstv


def test_spool_retries_copy_survives_restart_and_bounds_storage(capture, tmp_path, monkeypatch):
    import shutil

    root = str(tmp_path / "local")
    dest = str(tmp_path / "share" / "voice")
    spool = capture.AudioSpool(root, [dest], 500000)
    monkeypatch.setitem(capture.SquelchRecorder._open_wav.__globals__, "AUDIO_SPOOL", spool)
    rec = capture.SquelchRecorder(146610000, 1000, dest, rf_gated=True)
    feed(rec, [0.1] * 100, 1)
    rec.close_if_recording()
    local = next(Path(root).rglob("*.wav"))
    assert not Path(dest).exists()
    assert spool.reserved == 0
    assert spool.reserve(dest, spool.limit) is None
    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copyfile", lambda *_: (_ for _ in ()).throw(OSError("slow mount")))
        spool.drain_once(dest)
    assert local.exists()
    assert not list(Path(dest).glob("*.wav"))
    recovered = capture.AudioSpool(root, [dest], 500000)
    recovered.drain_once(dest)
    assert not local.exists()
    final = next(Path(dest).glob("*.wav"))
    assert final.with_suffix(".capture.json").exists()
    with wave.open(str(final)) as f:
        assert f.getnframes() == 100


def test_blocked_cw_publication_leaves_voice_independent(capture, tmp_path, monkeypatch):
    cw, voice = (str(tmp_path / "share" / d) for d in ("cw", "voice"))
    # Use the actual worker targets for one pass, without leaving daemons running.
    monkeypatch.setattr(capture.AudioSpool, "run", capture.AudioSpool.drain_once)
    spool = capture.AudioSpool(str(tmp_path / "stage"), [cw, voice], 500000)
    assert {worker.name for worker in spool.workers} == {"AudioSpool-cw", "AudioSpool-voice"}
    for dest in (cw, voice):
        path = Path(spool.paths[dest]) / "test.wav"
        path.write_bytes(b"fixture")
        path.with_suffix(".capture.json").write_text("{}")
    blocked, release, published = (threading.Event() for _ in range(3))
    deliver = spool.deliver

    def controlled_delivery(local, dest):
        if dest == cw:
            blocked.set()
            assert release.wait(5)
        else:
            assert blocked.wait(5)
        deliver(local, dest)
        if dest == voice:
            published.set()

    monkeypatch.setattr(spool, "deliver", controlled_delivery)
    spool.start()
    try:
        assert published.wait(3)
        assert (Path(voice) / "test.wav").read_bytes() == b"fixture"
        assert (Path(voice) / "test.capture.json").is_file()
        assert not (Path(cw) / "test.wav").exists()
        assert spool.reserve(voice, spool.limit) is None  # CW still counts.
    finally:
        release.set()
        for worker in spool.workers:
            worker.join(3)
    assert (Path(cw) / "test.wav").read_bytes() == b"fixture"
    assert not list((tmp_path / "stage").rglob("*.wav"))
    assert spool.reserve(voice, spool.limit) == spool.paths[voice]


def test_spool_saturation_does_not_block_or_publish_partial_files(capture, tmp_path, monkeypatch):
    dest = str(tmp_path / "share" / "voice")
    spool = capture.AudioSpool(str(tmp_path / "local"), [dest], 10)
    monkeypatch.setitem(capture.SquelchRecorder._open_wav.__globals__, "AUDIO_SPOOL", spool)
    rec = capture.SquelchRecorder(146610000, 1000, dest, rf_gated=True)
    feed(rec, [0.1] * 100, 1)
    assert rec.state == rec.IDLE and rec.wf is None
    assert not list(tmp_path.rglob("*.wav*"))


@pytest.mark.parametrize("deviation", [3000, 4000])
def test_loud_band_limited_fm_is_preserved(capture, tmp_path, deviation):
    rec = capture.SquelchRecorder(146610000, 48000, str(tmp_path), rf_gated=True)
    t = np.arange(48000) / 48000
    audio = (deviation / 5000) * np.sin(2 * np.pi * 850 * t)
    for block in np.array_split(audio, 31):
        feed(rec, block, 1)
    rec.close_if_recording()
    meta = json.loads(next(tmp_path.glob("*.capture.json")).read_text())
    assert meta["unscaled_active_rms_db"] >= -9
    assert meta["voice_band_fraction"] > 0.95
    assert meta["active_seconds"] == 1


@pytest.mark.parametrize("frequency", [*range(162400000, 162550001, 25000), 162412500, 146610000])
def test_only_weather_channels_keep_loud_non_speech_for_same(capture, tmp_path, frequency):
    rec = capture.SquelchRecorder(frequency, 48000, str(tmp_path), rf_gated=True)
    feed(rec, np.random.default_rng(3).normal(0, 0.61, 48000), 1)
    rec.close_if_recording()
    keep = frequency in capture.WX_CHANNELS
    assert bool(list(tmp_path.glob("*.wav"))) is keep
    assert bool(list(tmp_path.glob("*.capture.json"))) is keep
    if keep:
        meta = json.loads(next(tmp_path.glob("*.capture.json")).read_text())
        assert meta["voice_band_fraction"] == 0
        assert meta["unscaled_active_rms_db"] > -5
        assert meta["active_seconds"] == 1


@pytest.mark.parametrize("length,gate", [(480, 1), (48000, 0)])
def test_weather_still_requires_squelch_and_minimum_duration(capture, tmp_path, length, gate):
    rec = capture.SquelchRecorder(162475000, 48000, str(tmp_path), rf_gated=True)
    feed(rec, np.full(length, 0.61), gate)
    rec.close_if_recording()
    assert not list(tmp_path.glob("*.wav*"))


def test_broadband_noise_and_gate_tail_are_not_voice(capture, tmp_path):
    for duration in [0.01, 1.0]:
        rec = capture.SquelchRecorder(146610000, 48000, str(tmp_path), rf_gated=True,
                                      min_seconds=0.5, tail_seconds=1.5)
        noise = np.random.default_rng(4).normal(0, 0.5, int(duration * 48000))
        feed(rec, noise if duration == 1 else noise * 0.1, 1)
        for _ in range(16):
            feed(rec, np.zeros(4800), 0)
        assert rec.state == rec.IDLE
        assert not list(tmp_path.glob("*.wav*"))


def test_fm_audio_filters_hiss_after_measuring_raw_modulation(capture, tmp_path):
    rec = capture.SquelchRecorder(146520000, 48000, str(tmp_path), rf_gated=True)
    rec.voice_filter = True
    time_axis = np.arange(48000) / 48000
    mixed = 0.12 * np.sin(2 * np.pi * 1000 * time_axis) + 0.08 * np.sin(2 * np.pi * 9000 * time_axis)
    for part in np.array_split(mixed, 67):
        feed(rec, part, 1)
    rec.close_if_recording()
    path = next(tmp_path.glob("*.wav"))
    with wave.open(str(path)) as f:
        assert f.getnframes() == 48000
        power = np.abs(np.fft.rfft(np.frombuffer(f.readframes(48000), dtype="<i2")))
    assert power[1000] > 100 * power[9000]
    meta = json.loads(path.with_suffix(".capture.json").read_text())
    assert meta["unscaled_active_rms_db"] == pytest.approx(10 * math.log10(np.mean(mixed**2)), abs=0.001)


@pytest.mark.parametrize("hz,keep", [(146520000, False), (144390000, True),
                                     (144500000, True), (145825000, True), (162550000, True)])
def test_fm_filter_rejects_quiet_static_but_bypasses_data_and_alerts(capture, tmp_path, hz, keep):
    rec = capture.SquelchRecorder(hz, 48000, str(tmp_path), rf_gated=True)
    rec.voice_filter = True
    samples = np.random.default_rng(10).normal(0, 0.09, 48000).astype(np.float32)
    feed(rec, samples, 1)
    rec.close_if_recording()
    assert bool(list(tmp_path.glob("*.wav"))) == keep
    if keep:
        with wave.open(str(next(tmp_path.glob("*.wav")))) as f:
            pcm = np.frombuffer(f.readframes(48000), dtype="<i2")
        assert np.max(abs(pcm / 32767 - samples * rec.pcm_gain)) < 0.00004


def test_single_spike_does_not_turn_a_continuous_carrier_into_morse(capture, tmp_path):
    rec = capture.SquelchRecorder(7030000, 8000, str(tmp_path), is_cw=True)
    samples = np.full(32000, 0.08)
    samples[8000:8080] = 0.25
    feed(rec, samples, 1)
    rec.close_if_recording()
    assert not list(tmp_path.glob("*.wav"))


def test_cw_announced_only_after_atomic_publication(capture, tmp_path, monkeypatch):
    dest = str(tmp_path / "share" / "cw")
    spool = capture.AudioSpool(str(tmp_path / "stage"), [dest], 500000)
    wav = Path(spool.paths[dest]) / "cw_7030000_1700000000.wav"
    wav.write_bytes(b"fixture")
    wav.with_suffix(".capture.json").write_text("{}")
    replace = os.replace

    def unavailable(src, dst):
        if str(dst).endswith(".wav"):
            raise OSError("temporary")
        replace(src, dst)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", unavailable)
        spool.drain_once(dest)
    assert not spool.recent_cw
    spool.drain_once(dest)
    assert list(spool.recent_cw) == [wav.name]
    assert (Path(dest) / wav.name).exists()


@pytest.mark.parametrize("kind", ["voice", "hiss", "tone", "outside"])
def test_hiss_above_audio_band_does_not_mask_changing_fm_modulation(capture, tmp_path, kind):
    channel = 149000000 if kind == "outside" else 146880000
    rec = capture.SquelchRecorder(channel, 48000, str(tmp_path), rf_gated=True)
    rec.voice_filter = True
    t = np.arange(48000) / 48000
    # Add rising discriminator hiss above 8 kHz. The raw full-band test
    # alone sees less than 55% in the voice band even when speech is clear.
    noise = np.random.default_rng(27).normal(0, 0.08, len(t))
    noise = np.diff(noise, prepend=0)
    pitch = 700 if kind == "tone" else 700 + (np.arange(len(t)) // 4800 % 4) * 400
    if kind != "hiss":
        noise += 0.060 * np.sin(2 * np.pi * t * pitch)
    for block in np.array_split(noise, 49):
        feed(rec, block, 1)
    rec.close_if_recording()
    assert bool(list(tmp_path.glob("*.wav"))) is (kind == "voice")
    assert rec.voice_outcomes == {
        "queued": int(kind == "voice"), "noise": int(kind in ("hiss", "tone")), "short": 0, "failed": 0,
    }
    if kind == "voice":
        meta = json.loads(next(tmp_path.glob("*.capture.json")).read_text())
        assert meta["weak_fm_candidate"]
        assert meta["voice_band_fraction"] < 0.03


def test_guard_releases_only_sustained_noise(capture, tmp_path):
    rec = capture.SquelchRecorder(146880000, 48000, str(tmp_path), rf_gated=True)
    rec.voice_filter = True
    assert not rec.sustained_fm_noise()
    feed(rec, np.random.default_rng(7).normal(0, 0.1, 48000 * 7), 1)
    assert rec.sustained_fm_noise()
    rec.close_if_recording()
    assert not rec.sustained_fm_noise()


@pytest.mark.parametrize("gain,voice,release", [(1, False, False), (12, False, True), (12, True, False)])
def test_guard_distinguishes_overrange_hiss_from_voice(capture, tmp_path, gain, voice, release):
    rec = capture.SquelchRecorder(146110000, 48000, str(tmp_path), rf_gated=True)
    rec.voice_filter = True
    t = np.arange(48000 * 7) / 48000
    hiss = np.diff(np.random.default_rng(27).normal(0, 0.08, len(t)), prepend=0)
    pitch = 700 + (np.arange(len(t)) // 4800 % 4) * 400
    samples = hiss + (0.30 if voice else 0.060) * np.sin(2 * np.pi * t * pitch)
    feed(rec, samples * gain, 1)
    assert rec._weak_frames > rec._fm_frames * 0.03
    assert rec.sustained_fm_noise() is release
    rec.close_if_recording()
    assert bool(list(tmp_path.glob("*.wav"))) is not release
