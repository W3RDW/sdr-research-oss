"""
Pure tests for unified-sdr peak routing.

These guard against the production failure mode where narrow/quiet FM
repeater carriers were assigned to CW slots and never reached Whisper.
"""

import importlib.util
from pathlib import Path


def _load_bandplan():
    repo_root = Path(__file__).resolve().parents[2]
    path = repo_root / "decoders" / "unified-sdr" / "bandplan.py"
    spec = importlib.util.spec_from_file_location("unified_sdr_bandplan", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


bandplan = _load_bandplan()


def _default_fm():
    return bandplan.parse_frequency_ranges(
        None, bandplan.DEFAULT_FM_RECORD_BANDS
    )


def _default_cw():
    return bandplan.parse_frequency_ranges(
        None, bandplan.DEFAULT_CW_RECORD_BANDS
    )


def _classify(freq_hz):
    return bandplan.classify_peak_for_recording(
        freq_hz,
        fm_record_bands=_default_fm(),
        cw_record_bands=_default_cw(),
        acars_min_hz=128_000_000,
        acars_max_hz=132_000_000,
    )


def test_narrow_repeater_voice_prefers_fm_over_cw():
    assert _classify(146_940_000) == "FM"
    assert _classify(147_345_000) == "FM"


def test_70cm_repeater_voice_is_recordable_fm():
    assert _classify(442_125_000) == "FM"
    assert _classify(446_000_000) == "FM"


def test_cw_is_limited_to_cw_subbands():
    assert _classify(144_050_000) == "CW"
    assert _classify(432_050_000) == "CW"
    assert _classify(144_200_000) is None


def test_pager_band_still_routes_to_fm_recorder_family():
    assert _classify(152_480_000) == "FM"


def test_empty_band_list_disables_that_recorder_family():
    fm = bandplan.parse_frequency_ranges("", bandplan.DEFAULT_FM_RECORD_BANDS)
    cw = bandplan.parse_frequency_ranges("", bandplan.DEFAULT_CW_RECORD_BANDS)
    assert fm == ()
    assert cw == ()
    assert bandplan.classify_peak_for_recording(
        146_940_000,
        fm_record_bands=fm,
        cw_record_bands=cw,
        acars_min_hz=128_000_000,
        acars_max_hz=132_000_000,
    ) is None


def test_frequency_match_uses_tolerance():
    assert bandplan.frequency_matches(146_940_000, 146_941_900, 2500) is True
    assert bandplan.frequency_matches(146_940_000, 146_943_000, 2500) is False
    assert bandplan.frequency_matches(None, 146_940_000, 2500) is False


def test_frequency_range_parser_accepts_mhz_shorthand():
    assert bandplan.parse_frequency_ranges("144.3MHz-148MHz,420-450", "") == (
        (144_300_000, 148_000_000),
        (420_000_000, 450_000_000),
    )


def test_calling_channel_sidebands_share_one_slot_without_moving_neighbors():
    tune = bandplan.fm_recording_frequency
    bands = ((29_500_000, 29_700_000), (51_000_000, 54_000_000), (146_000_000, 148_000_000))
    for channel in (29_600_000, 52_525_000, 146_520_000):
        # Successive peaks of one modulated test carrier, strongest first.
        targets = set()
        for offset in (1689, -6807, 7695, 0, -10000, 10000):
            targets.add(tune(channel + offset, bands, targets))
        assert targets == {channel}
        for offset in (-12500, -10001, 10001, 12500):
            assert tune(channel + offset, bands, targets) == channel + offset
        # A lone off-channel signal must not be mistaken for a sideband.
        assert tune(channel + 7695, bands, set()) == channel + 7695
    # Strongest and secondary peaks from a 6 MS/s synthetic FM fixture.
    first = tune(146_521_667, _default_fm(), set())
    assert first == tune(146_513_977, _default_fm(), {first}) == 146_520_000
    assert tune(146_941_689, _default_fm(), set()) == 146_941_689


def test_calling_channel_requires_peak_and_center_in_the_same_enabled_range():
    tune = bandplan.fm_recording_frequency
    assert tune(52_526_689, (), set()) is None
    assert tune(52_526_689, ((52_525_000, 52_525_000),), set()) is None
    assert tune(52_526_689, ((52_526_000, 52_530_000),), set()) == 52_526_689
    split = ((52_520_000, 52_525_000), (52_526_000, 52_530_000))
    assert tune(52_526_689, split, {52_525_000}) == 52_526_689
