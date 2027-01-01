"""Exercise retuning without requiring a local GNU Radio installation."""

import ast
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock


def test_retune_drops_stale_channels_and_frames_before_resuming_fixed_monitor():
    path = Path(__file__).resolve().parents[2] / "decoders/unified-sdr/unified_sdr.py"
    tree = ast.parse(path.read_text())
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "UnifiedSDR"
    )
    method = next(
        n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == "retune"
    )
    scope = {"time": time, "RF_SETTLE_SEC": 0.3, "DWELL_CENTER": 146000000,
             "FIXED_MONITOR_ENABLED": True}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), scope)  # noqa: S102 - trusted repository AST
    events = Mock()
    tb = SimpleNamespace(
        _tune_lock=threading.RLock(),
        _state_lock=threading.Lock(),
        rec_fixed=events.fixed,
        deactivate_all_dynamic=events.clear,
        src=events.source,
        fft_sink=events.fft,
        fixed_sq_state={"floor": -60},
        fixed_freq=144390000,
    )
    scope["retune"](tb, 162000000)
    assert tb.current_center_hz == 162000000
    assert tb.settle_until > time.time()
    assert tb.fixed_sq_state == {}
    events.fixed.activate.assert_not_called()
    assert [c[0] for c in events.mock_calls] == [
        "fixed.deactivate",
        "clear",
        "source.set_center_freq",
        "fft.reset",
    ]
    scope["retune"](tb, 146000000)
    events.fixed.activate.assert_called_once_with(144390000)
    events.fixed.set_inhibit.assert_called_once_with(0.3)
    assert events.clear.call_count == 2


def test_detected_carrier_uses_spectral_noise_instead_of_signal_as_floor():
    path = Path(__file__).resolve().parents[2] / "decoders/unified-sdr/unified_sdr.py"
    tree = ast.parse(path.read_text())
    cls = next(
        n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "UnifiedSDR"
    )
    method = next(
        n
        for n in cls.body
        if isinstance(n, ast.FunctionDef) and n.name == "_assign_fm_slot"
    )
    scope = {
        "time": time,
        "frequency_matches": lambda a, b, c: a == b,
        "DYN_SLOT_FREQ_TOLERANCE_HZ": 2500,
        "route_voice_dir": lambda f: "/voice",
        "AUTO_SQUELCH": True,
        "AUTO_SQUELCH_MARGIN_DB": 6,
        "AUTO_SQUELCH_MIN_DB": -85,
        "AUTO_SQUELCH_MAX_DB": -25,
        "os": __import__("os"),
    }
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), scope)  # noqa: S102 - trusted repository AST
    slot = {
        "freq": None,
        "idx": 0,
        "xlate": Mock(),
        "recorder": Mock(),
        "rf_squelch": Mock(),
        "sq_state": {},
    }
    tb = SimpleNamespace(dyn_fm=[slot], get_center_hz=lambda: 162000000)
    scope["_assign_fm_slot"](tb, 162550000, -70)
    assert not slot["priority"]
    assert slot["freq"] == 162550000
    assert slot["sq_state"]["floor"] == -70
    slot["rf_squelch"].set_threshold.assert_called_once_with(-64)
    slot["xlate"].set_center_freq.assert_called_once_with(550000)


def test_persistent_detection_cannot_reserve_an_idle_slot_forever():
    path = Path(__file__).resolve().parents[2] / "decoders/unified-sdr/unified_sdr.py"
    cls = next(n for n in ast.parse(path.read_text()).body
               if isinstance(n, ast.ClassDef) and n.name == "UnifiedSDR")
    method = next(n for n in cls.body
                  if isinstance(n, ast.FunctionDef) and n.name == "_evict_stale_slot")
    scope = {"time": SimpleNamespace(time=lambda: 1000), "SLOT_RECYCLE_SEC": 300,
             "SquelchRecorder": SimpleNamespace(RECORDING=1)}
    exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), "exec"), scope)  # noqa: S102
    slot = {"freq": 146001000, "assigned_at": 999, "idx": 0,
            "recorder": SimpleNamespace(state=0, idle_since=100)}
    active = {"freq": 146520000, "assigned_at": 100, "idx": 1,
              "recorder": SimpleNamespace(state=1, idle_since=100)}
    tb = SimpleNamespace(_free_fm_slot=Mock())
    priority = {"freq": 146880000, "priority": True, "idx": 2,
                "recorder": SimpleNamespace(state=0, idle_since=0)}
    assert scope["_evict_stale_slot"](tb, [active, priority], "FM") is None
    assert scope["_evict_stale_slot"](tb, [active, priority, slot], "FM") is slot
    tb._free_fm_slot.assert_called_once_with(slot)


def test_satellite_prediction_io_does_not_hold_tuning_lock(tmp_path):
    import json

    path = Path(__file__).resolve().parents[2] / "decoders/unified-sdr/unified_sdr.py"
    cls = next(n for n in ast.parse(path.read_text()).body
               if isinstance(n, ast.ClassDef) and n.name == "SatWindowMonitor")
    lock = threading.Lock()
    reads = []

    def read_windows(path):
        assert not lock.locked()
        reads.append(path)
        return open(path)

    scope = dict(time=time, threading=threading, os=__import__("os"), json=json,
                 DET_DIR=str(tmp_path), open=read_windows)
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(path), "exec"), scope)
    monitor = scope["SatWindowMonitor"](SimpleNamespace(_tune_lock=lock, settle_until=0))
    monitor._apply_windows = lambda data: reads.append(lock.locked())
    (tmp_path / "sat_windows.json").write_text("{}")
    monitor._tick()
    assert reads == [monitor.WINDOWS_PATH, True]


def test_weather_selection_requires_an_allowed_carrier_and_uses_exact_channel():
    import numpy as np

    path = Path(__file__).resolve().parents[2] / "decoders/unified-sdr/unified_sdr.py"
    fn = next(n for n in ast.parse(path.read_text()).body
              if isinstance(n, ast.FunctionDef) and n.name == "weather_channel")
    channels = tuple(range(162400000, 162550001, 25000))
    scope = dict(np=np, WX_CHANNELS=channels, SAMPLE_RATE=2400000,
                 in_frequency_ranges=lambda ch, bands: ch in bands, FM_RECORD_BANDS=channels)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), "exec"), scope)
    select = scope["weather_channel"]
    center = 162707500
    bins = center + np.arange(-8192, 8192) * 2400000 / 16384
    frame = np.ones(len(bins))
    assert select(bins, frame, center) is None
    for i, ch in enumerate(channels):
        frame[abs(bins - ch - 3500) < 500] = 100 * (i + 1)
        assert select(bins, frame, center) == ch
    scope["FM_RECORD_BANDS"] = channels[:-1]
    assert select(bins, frame, center) == channels[-2]
    scope["FM_RECORD_BANDS"] = []
    assert select(bins, frame, center) is None


def test_scan_plan_targets_one_receiver_and_cannot_change_storage(tmp_path):
    import json
    import os

    import pytest

    path = Path(__file__).resolve().parents[2] / "decoders/unified-sdr/unified_sdr.py"
    fn = next(n for n in ast.parse(path.read_text()).body
              if isinstance(n, ast.FunctionDef) and n.name == "load_scan_plan")
    scope = dict(os=os, json=json)
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(path), "exec"), scope)
    load = scope["load_scan_plan"]
    assert load(tmp_path, "70cm") == {}
    file = tmp_path / "scan-plan.json"
    plan = {"SCAN_CENTERS": [162707500], "SCAN_DURATIONS_SEC": {"162707500": 30},
            "DWELL_SEC": 20, "PRIORITY_FM_HZ": [147090000],
            "FM_NOTCH_OFFSETS_HZ": {"147090000": [4600, 6050, 7500]}}
    file.write_text(json.dumps({"70cm": plan}))
    assert load(tmp_path, "70cm") == plan
    assert load(tmp_path, "2m") == {}
    for invalid in [{"VOICE_DIR": "/tmp"}, {"SCAN_CENTERS": [1294.5]},
                    {"DWELL_CENTER_HZ": -5}, {"PRIORITY_FM_HZ": [146.52]},
                    {"SSB_DIALS": {"7650000": [7268000, "AM"]}}, {"VOICE_FILTER": "false"},
                    {"SSB_SEARCH": "false"},
                    {"DWELL_SEC": 0}, {"DWELL_SEC": True}, {"DWELL_SEC": 3601},
                    {"FM_NOTCH_OFFSETS_HZ": {"147090000": [4600]}},
                    {**plan, "FM_NOTCH_OFFSETS_HZ": {"147090000": [300]}},
                    {**plan, "FM_NOTCH_OFFSETS_HZ": {"147090000": [4600, 4601]}},
                    {"FFT_INTERVAL": 0}, {"SCAN_DURATIONS_SEC": {"2": 30}}]:
        file.write_text(json.dumps({"70cm": invalid}))
        with pytest.raises(ValueError):
            load(tmp_path, "70cm")


def test_priority_recorders_cannot_be_disabled_by_noise_guard():
    import numpy as np

    path = Path(__file__).resolve().parents[2] / "decoders/unified-sdr/unified_sdr.py"
    cls = next(n for n in ast.parse(path.read_text()).body
               if isinstance(n, ast.ClassDef) and n.name == "FFTDetector")
    clock = Mock()
    clock.time.return_value = 1000
    scope = dict(threading=threading, time=clock, NOISE_GUARD_ROLLOVERS=3, NOISE_GUARD_COOLDOWN_SEC=1800,
                 np=np, ENERGY_THRESH=10, DYN_SLOT_FREQ_TOLERANCE_HZ=7500,
                 fm_data_channel=lambda f: f == 144390000)
    exec(compile(ast.Module(body=[cls], type_ignores=[]), str(path), "exec"), scope)
    tb = Mock(dyn_cw=[], dyn_acars=[])
    protected = dict(freq=146880000, priority=True, recorder=Mock(consecutive_rollovers=3))
    noise = dict(freq=146110000, priority=False, recorder=Mock(consecutive_rollovers=0))
    noise["recorder"].sustained_fm_noise.return_value = True
    tb.dyn_fm = [protected, noise]
    detector = scope["FFTDetector"](tb, None)
    freq = noise["freq"]
    bins = freq + np.arange(-20000, 20000, 150)
    snr = np.where(abs(bins - freq) < 500, 23.0, 0.0)
    for wait in (15, 60, 180, 300, 300):
        detector._noise_guard(bins, snr)
        assert set(detector.fm_hiss) == {freq}
        assert not detector._is_blocklisted(freq)  # never apply FM hiss history to CW
        assert detector._fm_waiting(freq, freq, 25)
        assert detector._fm_waiting(freq + 8100, freq + 8100, 12)
        assert not detector._fm_waiting(freq + 12500, freq + 12500, 12)
        clock.time.return_value += wait
        assert not detector._fm_waiting(freq, freq, 25)
    assert tb._free_fm_slot.call_count == 5
    tb._free_fm_slot.reset_mock()
    detector._noise_guard(bins, snr)
    tb._free_fm_slot.assert_called_once_with(noise)
    assert not detector._fm_waiting(freq, freq, 30)
    assert not detector.fm_hiss
    detector._noise_guard(bins, snr)
    assert not detector._fm_waiting(freq + 4000, freq + 4000, 19)
    assert not detector.fm_hiss
    detector._noise_guard(bins, snr)
    tb.dyn_fm = [protected]
    clock.time.return_value += 901
    detector._noise_guard(bins, snr)
    assert not detector.fm_hiss
    detector.fm_hiss[144388000] = (3, 5000, 4800, (bins, snr))
    assert not detector._fm_waiting(144390000, 144390000, 11)


def test_search_sideband_is_limited_to_phone_and_avoids_priority_targets():
    import numpy as np

    path = Path(__file__).resolve().parents[2] / "decoders/unified-sdr/unified_sdr.py"
    nodes = [n for n in ast.parse(path.read_text()).body
             if (isinstance(n, ast.FunctionDef) and n.name == "find_sideband")
             or (isinstance(n, ast.Assign) and n.targets[0].id == "PHONE_WINDOWS")]
    scope = {"np": np}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), "exec"), scope)
    select = scope["find_sideband"]
    for center, dial, sign in [(7650000, 7230000, -1), (14600000, 14250000, 1),
                               (18650000, 18140000, 1), (21650000, 21300000, 1),
                               (25050000, 24950000, 1), (50507500, 50125000, 1)]:
        freqs = center + np.arange(-8192, 8192) * 2400000 / 16384
        frame = np.ones(len(freqs))
        assert select(center, freqs, frame, None) is None
        frame[abs(freqs - dial) < 350] = 50000
        assert select(center, freqs, frame, None) is None
        frame[:] = 1
        audio = (freqs - dial) * sign
        frame[(audio > 280) & (audio < 2970)] = 20
        expected = (dial, "USB" if sign == 1 else "LSB")
        assert select(center, freqs, frame, None) == expected
        assert select(center, freqs, frame, expected) is None
        assert select(center, freqs, frame, None, frame * 0.1) is None
        prior = np.ones_like(frame)
        prior[(audio > 10280) & (audio < 12970)] = 100
        assert select(center, freqs, frame + prior - 1, None, prior) == expected
    for center in (162707500, 10600000, 52507500):
        freqs = center + np.arange(-8192, 8192) * 2400000 / 16384
        frame = np.where(abs(freqs - center - 52000) < 1250, 1e6, 1.0)
        assert select(center, freqs, frame, None) is None
