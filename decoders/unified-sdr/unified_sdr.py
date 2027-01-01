#!/usr/bin/env python3
"""
Unified SDR flowgraph — single rtl_tcp connection serving FFT detection,
fixed voice monitor, dynamic FM channels, and dynamic CW channels.
"""
import os, sys, json, time, wave, struct, threading, math
from collections import deque
from functools import lru_cache
import numpy as np
from gnuradio import gr, blocks, filter, analog, fft
from bandplan import (
    DEFAULT_CW_RECORD_BANDS,
    DEFAULT_FM_RECORD_BANDS,
    classify_peak_for_recording,
    fm_recording_frequency,
    frequency_matches,
    in_frequency_ranges,
    parse_frequency_ranges,
)

# ---------------------------------------------------------------------------
# Configuration (all overridable via environment)
# ---------------------------------------------------------------------------
CAPTURE_ID = os.getenv("CAPTURE_ID", "default").strip() or "default"


def load_scan_plan(directory, capture_id):
    """Read only tuning settings from a mounted plan on process startup."""
    try:
        with open(os.path.join(directory, "scan-plan.json")) as f:
            plan = json.load(f).get(capture_id, {})
    except FileNotFoundError:
        return {}
    allowed = {"SCAN_CENTERS", "SCAN_DURATIONS_SEC", "FM_RECORD_BANDS_HZ", "DWELL_SEC",
               "FM_NOTCH_OFFSETS_HZ",
               "FFT_INTERVAL", "SLOT_RECYCLE_SEC", "AUTO_SQUELCH_MARGIN_DB",
               "DWELL_CENTER_HZ", "PRIORITY_FM_HZ", "SSB_DIALS", "VOICE_FILTER", "SSB_SEARCH"}
    if not isinstance(plan, dict) or plan.keys() - allowed:
        raise ValueError(f"Invalid scan plan keys for {capture_id}")
    centers = plan.get("SCAN_CENTERS", [])
    if not isinstance(centers, list) or any(type(c) is not int or not 0 < c < 2**32 for c in centers):
        raise ValueError("Scan centers must be integer Hz")
    dwell = plan.get("DWELL_CENTER_HZ", 1)
    if type(dwell) is not int or not 0 < dwell < 2**32:
        raise ValueError("Invalid primary center")
    seconds = plan.get("DWELL_SEC", 60)
    if type(seconds) not in (int, float) or not 0 < seconds <= 3600:
        raise ValueError("Invalid primary dwell")
    if type(plan.get("VOICE_FILTER", False)) is not bool:
        raise ValueError("VOICE_FILTER must be a boolean")
    if type(plan.get("SSB_SEARCH", False)) is not bool:
        raise ValueError("SSB_SEARCH must be a boolean")
    priority = plan.get("PRIORITY_FM_HZ", [])
    if not isinstance(priority, list) or any(type(f) is not int or f <= 0 for f in priority):
        raise ValueError("Priority channels must be integer Hz")
    notches = plan.get("FM_NOTCH_OFFSETS_HZ", {})
    if not isinstance(notches, dict):
        raise ValueError("Expected a map of FM channels to signed offsets")
    for channel, offsets in notches.items():
        if (channel not in {str(f) for f in priority} or not isinstance(offsets, list)
                or not 1 <= len(offsets) <= 4
                or any(type(x) is not int or not 4000 <= abs(x) <= 9500 for x in offsets)
                or any(abs(x - y) < 1000 for i, x in enumerate(offsets) for y in offsets[:i])):
            raise ValueError("Invalid priority FM notch offsets")
    dials = plan.get("SSB_DIALS", {})
    if not isinstance(dials, dict):
        raise ValueError("Expected one SSB dial per center")
    for center, spec in dials.items():
        if (not center.isdecimal() or not isinstance(spec, list) or len(spec) != 2
                or type(spec[0]) is not int or spec[1] not in ("LSB", "USB")):
            raise ValueError("Expected [dial Hz, LSB or USB]")
    durations = plan.get("SCAN_DURATIONS_SEC", {})
    if not isinstance(durations, dict) or any(
            int(c) not in centers or not 0 < float(t) <= 3600 for c, t in durations.items()):
        raise ValueError("Invalid dwell override")
    for key in ("FFT_INTERVAL", "SLOT_RECYCLE_SEC", "AUTO_SQUELCH_MARGIN_DB"):
        if key in plan and not 0 < float(plan[key]) <= 3600:
            raise ValueError(f"Invalid {key}")
    return plan


# A projected plan can change without replacing a pod and losing staged
# audio. Legacy deployments without a plan continue using environment values.
SCAN_PLAN = load_scan_plan(os.path.dirname(os.path.abspath(__file__)), CAPTURE_ID) if "__file__" in globals() else {}


def scan_setting(key, default=None):
    return SCAN_PLAN.get(key, os.getenv(key, default))


RTL_TCP_HOST   = os.getenv("RTL_TCP_HOST", "rtl-tcp.sdr-research.svc.cluster.local")
_rtl_port_raw  = os.getenv("RTL_TCP_PORT", "1234")  # k8s injects "tcp://IP:PORT"; extract just the port
RTL_TCP_PORT   = int(_rtl_port_raw.rsplit(":", 1)[-1].strip("/"))
# If set, overrides the rtl_tcp device string entirely (e.g. SoapyRemote for Airspy):
#   soapy=0,remote=airspy-soapy.sdr-research.svc.cluster.local:55132,driver=airspy
OSMOSDR_ARGS   = os.getenv("OSMOSDR_ARGS", "")
SAMPLE_RATE    = int(os.getenv("SAMPLE_RATE", "2400000"))
DWELL_CENTER   = int(scan_setting("DWELL_CENTER_HZ", "146000000"))
SCAN_CENTERS   = SCAN_PLAN["SCAN_CENTERS"] if "SCAN_CENTERS" in SCAN_PLAN else json.loads(os.getenv("SCAN_CENTERS", "[]"))
DWELL_SEC      = float(scan_setting("DWELL_SEC", "60"))
SCAN_SEC       = float(os.getenv("SCAN_SEC", "5"))
SCAN_DURATIONS = SCAN_PLAN.get("SCAN_DURATIONS_SEC", {})
WX_CHANNELS = tuple(range(162_400_000, 162_550_001, 25_000))

SQUELCH_OPEN   = float(os.getenv("SQUELCH_OPEN_DB", "-50"))
SQUELCH_CLOSE  = float(os.getenv("SQUELCH_CLOSE_DB", "-55"))
TAIL_SEC       = float(os.getenv("TAIL_SEC", "1.5"))
MIN_REC_SEC    = float(os.getenv("MIN_REC_SEC", "0.5"))
MAX_REC_SEC    = float(os.getenv("MAX_REC_SEC", "120"))
# Apply headroom only at FM PCM conversion; RF/noise decisions stay unscaled.
FM_PCM_GAIN    = 10 ** (-float(os.getenv("FM_HEADROOM_DB", "6")) / 20.0)
FM_PREROLL_SEC = max(0.0, min(float(os.getenv("FM_PREROLL_SEC", "0.35")), 2.0))
DIAGNOSTICS_ENABLED = os.getenv("DIAGNOSTICS_ENABLED", "false").lower() == "true"
DIAGNOSTIC_ROOT = "/data/diagnostics"
RF_SQUELCH_DB  = float(os.getenv("RF_SQUELCH_DB", "-50"))
# Adaptive RF squelch: track each channel's noise floor and hold the squelch
# threshold a fixed margin above it. Static thresholds have failed in both
# directions here (below the floor → records noise 24/7; above real traffic →
# records nothing), because the floor moves with gain, hardware, and band
# conditions. RF_SQUELCH_DB is the initial threshold until the first
# measurement. Set AUTO_SQUELCH=0 to keep a fixed threshold.
AUTO_SQUELCH            = os.getenv("AUTO_SQUELCH", "1") not in ("0", "false", "no")
AUTO_SQUELCH_MARGIN_DB  = float(scan_setting("AUTO_SQUELCH_MARGIN_DB", "6"))
AUTO_SQUELCH_INTERVAL   = float(os.getenv("AUTO_SQUELCH_INTERVAL_SEC", "2"))
# Floor estimate follows drops immediately, rises slowly (dB per interval) so a
# transmission does not drag the floor up; it never rises while recording.
AUTO_SQUELCH_RISE_DB    = float(os.getenv("AUTO_SQUELCH_RISE_DB", "0.1"))
AUTO_SQUELCH_MIN_DB     = float(os.getenv("AUTO_SQUELCH_MIN_DB", "-70"))
AUTO_SQUELCH_MAX_DB     = float(os.getenv("AUTO_SQUELCH_MAX_DB", "-25"))
AUTO_SQUELCH_LOG_SEC    = float(os.getenv("AUTO_SQUELCH_LOG_SEC", "60"))
# Demodulated FM noise is near full-scale while real voice averages ~-15 dB,
# but a squelch-gated file is mostly zeros, so the metric must be computed
# over ACTIVE samples only (a 33 s file of noise pops measured -11.5 dB whole
# -file vs -7.0 dB active). Discard any FM/AM recording whose active RMS
# lands at or above this. 100 disables.
NOISE_DISCARD_RMS_DB    = float(os.getenv("NOISE_DISCARD_RMS_DB", "-9"))
# Chunks below this RMS count as squelch-gated silence, not programme.
ACTIVE_AUDIO_RMS        = 10 ** (-60 / 20.0)

FFT_SIZE       = int(os.getenv("FFT_SIZE", "4096"))
FFT_INTERVAL   = float(scan_setting("FFT_INTERVAL", "1.0"))
ENERGY_THRESH  = float(os.getenv("ENERGY_THRESH_DB", "10"))

AUDIO_RATE_FM  = 48000
AUDIO_RATE_CW  = 8000
NBFM_DEV       = 5000
# Ham NBFM uses no de-emphasis. analog.nbfm_rx(tau=0) crashes in GNURadio 3.10.5 (ZeroDivisionError in fm_deemph).
# Use quadrature_demod_cf directly; gain = audio_rate / (2*pi*max_dev) normalises output to ±1 at max deviation.
NBFM_DEMOD_GAIN = AUDIO_RATE_FM / (2 * math.pi * NBFM_DEV)
PPM_CORRECTION = int(os.getenv("PPM_CORRECTION", "0")) # crystal PPM error; calibrate with: rtl_test -p 100
CW_BW          = 200
FM_BW_THRESH   = 5000   # >5 kHz -3dB bw → FM, else CW
FM_RECORD_BANDS = parse_frequency_ranges(
    scan_setting("FM_RECORD_BANDS_HZ"), DEFAULT_FM_RECORD_BANDS
)
CW_RECORD_BANDS = parse_frequency_ranges(
    os.getenv("CW_RECORD_BANDS_HZ"), DEFAULT_CW_RECORD_BANDS
)

NUM_DYN_FM     = int(os.getenv("NUM_DYN_FM", "8"))
NUM_DYN_CW     = int(os.getenv("NUM_DYN_CW", "4"))
# An FM signal's modulation sidebands must not consume separate receiver slots.
DYN_SLOT_FREQ_TOLERANCE_HZ = int(os.getenv("DYN_SLOT_FREQ_TOLERANCE_HZ", "7500"))
CW_SLOT_FREQ_TOLERANCE_HZ = int(os.getenv("CW_SLOT_FREQ_TOLERANCE_HZ", "250"))
SLOT_RECYCLE_SEC = float(scan_setting("SLOT_RECYCLE_SEC", "300"))
# Slots are pre-wired; deactivation does not mutate the GNU Radio graph.
# VHF airband ACARS (128-132 MHz) uses AM modulation — must use envelope detection,
# not NBFM. Intercept these frequencies before FM/CW slot routing.
ACARS_FREQ_MIN = 128_000_000
ACARS_FREQ_MAX = 132_000_000
ACARS_AUDIO_BW = 8000    # passband Hz; covers 1200/2400 Hz AFSK tones with headroom
NUM_DYN_ACARS  = int(os.getenv("NUM_DYN_ACARS", "0"))
# Time to suppress squelch-open after a retune, allowing the RTL-SDR PLL to settle.
# Without this, synthesizer noise during frequency switching triggers all squelch gates
# simultaneously, producing a cluster of fake ~2s recordings at every retune.
RF_SETTLE_SEC  = float(os.getenv("RF_SETTLE_SEC", "0.3"))
# Noise guard: a real transmission has squelch drops between overs, so a slot
# that hits N consecutive max-duration rollovers is recording a spur or an
# open-squelch noise floor, not traffic. Deactivate it and blocklist the
# frequency for a cooldown. 0 rollovers disables the guard.
NOISE_GUARD_ROLLOVERS    = int(os.getenv("NOISE_GUARD_ROLLOVERS", "3"))
NOISE_GUARD_COOLDOWN_SEC = float(os.getenv("NOISE_GUARD_COOLDOWN_SEC", "1800"))
FIXED_MONITOR_HZ = int(os.getenv("FIXED_MONITOR_HZ", "146520000"))

VOICE_DIR      = "/data/audio/voice"
CW_DIR         = "/data/audio/cw"
PAGER_DIR      = "/data/audio/pager"
DET_DIR        = "/data/detections"
HEARTBEAT_PATH = os.path.join(DET_DIR, f"sdr_heartbeat_{CAPTURE_ID}.json")
# Health probes read this pod-local copy, so slow shared storage alone cannot get
# a working receiver killed. /dev/shm is memory-backed.
LOCAL_HEARTBEAT_PATH = os.getenv("LOCAL_HEARTBEAT_PATH", "/dev/shm/sdr_heartbeat.json")
PROCESS_START  = time.time()
CAPTURE_SOURCE = os.getenv("CAPTURE_SOURCE", CAPTURE_ID)
CAPTURE_DEVICE_SERIAL = os.getenv("CAPTURE_DEVICE_SERIAL", "")
FIXED_MONITOR_ENABLED = os.getenv("FIXED_MONITOR_ENABLED", "true").lower() == "true"


def priority_channels(center):
    # Keep complete FM passbands inside the usable span and clear of the LO.
    return tuple(f for f in SCAN_PLAN.get("PRIORITY_FM_HZ", ())
                 if 10_000 < abs(f - center) < SAMPLE_RATE * 0.45 - 10_000
                 and not (FIXED_MONITOR_ENABLED and center == DWELL_CENTER
                          and abs(f - FIXED_MONITOR_HZ) <= DYN_SLOT_FREQ_TOLERANCE_HZ))


# Opt-in US amateur phone windows. Stop below the 10 m FM allocation.
PHONE_WINDOWS = (
    (3_600_000, 4_000_000), (7_125_000, 7_300_000),
    (14_150_000, 14_350_000), (18_110_000, 18_168_000),
    (21_200_000, 21_450_000), (24_930_000, 24_990_000),
    (28_300_000, 29_500_000), (50_100_000, 50_300_000),
)


def fm_data_channel(freq):
    return (144_370_000 <= freq <= 144_410_000 or 144_490_000 <= freq <= 144_510_000
            or 145_790_000 <= freq <= 145_845_000 or freq in WX_CHANNELS)


def validate_channels():
    centers = [DWELL_CENTER, *SCAN_CENTERS]
    if "DWELL_SEC" in SCAN_PLAN and DWELL_SEC <= RF_SETTLE_SEC:
        raise ValueError("Primary dwell must exceed receiver settling time")
    if any(fm_data_channel(int(f)) for f in SCAN_PLAN.get("FM_NOTCH_OFFSETS_HZ", {})):
        raise ValueError("Notches are for priority FM voice only")
    for center in centers:
        channels = priority_channels(center)
        if len(channels) > NUM_DYN_FM:
            raise ValueError("Priority channels exceed available FM slots")
        for i, f in enumerate(channels):
            if any(abs(f - other) <= DYN_SLOT_FREQ_TOLERANCE_HZ for other in channels[:i]):
                raise ValueError("Overlapping priority channels")
    for f in SCAN_PLAN.get("PRIORITY_FM_HZ", ()):
        if (not in_frequency_ranges(f, FM_RECORD_BANDS) or f in WX_CHANNELS
                or not any(f in priority_channels(c) for c in centers)):
            raise ValueError("Priority channel outside enabled FM windows")
    # Require the entire selected sideband inside an amateur phone allocation.
    for center, (dial, mode) in SCAN_PLAN.get("SSB_DIALS", {}).items():
        edge = dial + (3000 if mode == "USB" else -3000)
        if (int(center) not in centers or not 5000 < abs(dial - int(center)) < SAMPLE_RATE * 0.45 - 5000
                or not any(lo <= min(dial, edge) and max(dial, edge) <= hi for lo, hi in PHONE_WINDOWS)):
            raise ValueError("SSB dial outside amateur phone windows")


def remove_stale_parts(directory, suffix, before, attempts=3, delay_sec=0.5):
    """Delete in-progress files last written before `before`; never stop capture.

    Listing a network share can fail transiently (e.g. EREMOTEIO on the first
    NFS readdir after an idle period) and succeed on an immediate retry.
    """
    for attempt in range(1, attempts + 1):
        try:
            names = os.listdir(directory)
            break
        except OSError as exc:
            print(f"Stale-file scan of {directory} failed "
                  f"({attempt}/{attempts}): {exc}", flush=True)
            if attempt == attempts:
                return
            time.sleep(delay_sec)
    for name in names:
        if name.endswith(suffix):
            path = os.path.join(directory, name)
            try:
                if os.path.getmtime(path) < before:
                    os.remove(path)
            except OSError:
                pass


def share_detections_dir():
    """Let the API, which runs as another user, write sat_windows.json here."""
    os.makedirs(DET_DIR, exist_ok=True)
    try:
        os.chmod(DET_DIR, 0o1777)
    except OSError as exc:
        print(f"[STATUS] Cannot open detections to the API: {type(exc).__name__}", flush=True)


def clean_up_after_crash():
    """Clear this capture's own orphaned in-progress files from a prior crash.

    Runs in the background: listing a large directory on a busy share can take
    minutes, and doing it before capture started got the pod killed by its
    liveness probe every time. The suffix is capture-scoped so parallel captures
    never touch each other's files, and the age limit (with a minute's allowance
    for clock skew) protects files this run is still writing.
    """
    if AUDIO_SPOOL is not None:
        # Staged recordings already clean their own local parts at startup.
        # On NFS a long readdir can block a rename in the same directory,
        # including the publisher's first WAV. Retries overwrite their own
        # remote part by exact name. Never walk the archive for these.
        try:
            share_detections_dir()
        except OSError as exc:
            print(f"[STATUS] Cannot prepare detections: {type(exc).__name__}", flush=True)
        return
    for directory in (DET_DIR, VOICE_DIR, CW_DIR, PAGER_DIR):
        try:
            os.makedirs(directory, exist_ok=True)
        except OSError:
            continue
        remove_stale_parts(directory, f".{CAPTURE_ID}.part", PROCESS_START - 60)


def write_json(path, payload, indent=None):
    """Replace a JSON file atomically."""
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(payload, f, indent=indent)
    os.replace(tmp, path)


class SharedStatusWriter(threading.Thread):
    """Write status files to shared storage without blocking the caller.

    Only the newest payload per file is kept, so a stalled share delays updates
    instead of queueing them or stopping the detector and health threads.
    """

    def __init__(self):
        super().__init__(daemon=True, name="SharedStatusWriter")
        self._pending = {}
        self._wake = threading.Condition()

    def publish(self, path, payload):
        with self._wake:
            self._pending[path] = payload
            self._wake.notify()

    def run(self):
        while True:
            with self._wake:
                while not self._pending:
                    self._wake.wait()
                batch, self._pending = self._pending, {}
            for path, payload in batch.items():
                try:
                    write_json(path, payload, indent=2)
                except Exception as e:
                    print(f"[STATUS] Write error: {e}", flush=True)


class AudioSpool:
    """Stage complete clips locally, then publish metadata before the shared WAV.

    The directory survives container restarts within a pod. Never wait for
    network I/O under the recorder or tuning locks. New captures are refused
    when full, without evicting clips waiting for delivery.
    """

    def __init__(self, root, destinations, limit):
        self.limit = limit
        self.lock = threading.Lock()
        self.reserved = 0
        self.recent_cw = deque(maxlen=96)
        self.paths = {dest: os.path.join(root, os.path.basename(dest)) for dest in destinations}
        for folder in self.paths.values():
            os.makedirs(folder, exist_ok=True)
            # No live recorders yet. Never remove a finalized clip.
            remove_stale_parts(folder, f".{CAPTURE_ID}.part", time.time() + 1)
        # NFS can block a single directory for minutes. Keep one publisher
        # per destination, with a single shared reservation limit.
        self.workers = [
            threading.Thread(target=self.run, args=(dest,), daemon=True,
                             name=f"AudioSpool-{os.path.basename(dest)}")
            for dest in self.paths
        ]

    def start(self):
        for worker in self.workers:
            worker.start()

    def reserve(self, dest, size):
        with self.lock:
            used = 0
            for folder in self.paths.values():
                for entry in os.scandir(folder):
                    if entry.name.endswith(".wav"):
                        try:
                            used += entry.stat().st_size + 8192
                        except FileNotFoundError:
                            continue  # just delivered
            fs = os.statvfs(self.paths[dest])
            if (self.reserved + size + used > self.limit or
                    self.reserved + size > fs.f_bavail * fs.f_frsize):
                return None
            self.reserved += size
            return self.paths[dest]

    def release(self, size):
        with self.lock:
            self.reserved -= size

    def deliver(self, local, dest):
        import shutil
        final = os.path.join(dest, os.path.basename(local))
        metadata = local[:-4] + ".capture.json"
        sidecar = final[:-4] + ".capture.json"
        os.makedirs(dest, exist_ok=True)
        # A crash between publication and local cleanup may leave both copies.
        try:
            os.stat(final)
        except FileNotFoundError:
            tmp = final + f".{CAPTURE_ID}.part"
            shutil.copyfile(local, tmp)
            shutil.copyfile(metadata, sidecar + ".tmp")
            os.replace(sidecar + ".tmp", sidecar)
            os.replace(tmp, final)
        else:
            import filecmp
            if not (filecmp.cmp(local, final, shallow=False)
                    and filecmp.cmp(metadata, sidecar, shallow=False)):
                raise FileExistsError("Conflicting recording already exists")
        # Hint the decoder and indexer only after both files are visible.
        # The heartbeat writer lives outside the DSP and publication threads.
        if os.path.basename(dest) == "cw":
            with self.lock:
                self.recent_cw.append(os.path.basename(final))
        os.unlink(local)
        os.unlink(metadata)
        print(f"[SPOOL] Published {final}", flush=True)

    def drain_once(self, dest):
        folder = self.paths[dest]
        for name in sorted(os.listdir(folder)):
            if not name.endswith(".wav"):
                continue
            try:
                self.deliver(os.path.join(folder, name), dest)
            except OSError as exc:
                print(f"[SPOOL] Deferred {name}: {type(exc).__name__}", flush=True)
                break  # avoid hammering a failing mount

    def run(self, dest):
        while True:
            self.drain_once(dest)
            time.sleep(2)


AUDIO_SPOOL = None
SPOOL_ROOT = os.getenv("AUDIO_SPOOL_DIR", "")
if not SPOOL_ROOT:
    for d in (VOICE_DIR, CW_DIR, PAGER_DIR):
        os.makedirs(d, exist_ok=True)
    share_detections_dir()


# Frequency-based output routing — directs recordings to mode-specific
# subdirectories so downstream decoders process only relevant files.
_FREQ_ROUTE_TABLE = [
    # (low_hz, high_hz, directory)
    (150_000_000, 162_000_000, PAGER_DIR),   # VHF public safety / pager
]

def route_voice_dir(freq_hz):
    """Return the output directory for an FM voice recording based on frequency."""
    for low, high, out_dir in _FREQ_ROUTE_TABLE:
        if low <= freq_hz <= high:
            return out_dir
    return VOICE_DIR

# ---------------------------------------------------------------------------
# SquelchRecorder — custom sync block that opens/closes WAV per transmission
# ---------------------------------------------------------------------------
class SquelchRecorder(gr.sync_block):
    """State-machine recorder: IDLE → RECORDING → IDLE based on RMS power."""

    IDLE, RECORDING = 0, 1

    def __init__(self, freq_hz, audio_rate, out_dir, is_cw=False,
                 open_db=SQUELCH_OPEN, close_db=SQUELCH_CLOSE,
                 tail_seconds=TAIL_SEC, min_seconds=MIN_REC_SEC,
                 max_seconds=MAX_REC_SEC, inhibited=False, rf_gated=False):
        gr.sync_block.__init__(self, name="SquelchRecorder",
                               in_sig=[np.float32] * (2 if rf_gated else 1), out_sig=None)
        self.freq_hz      = freq_hz
        self.audio_rate   = audio_rate
        self.out_dir      = out_dir
        self.is_cw        = is_cw
        self.rf_gated     = rf_gated
        self.sideband = None
        self.voice_filter = False
        # One writer per recorder. The health thread only reads the counters.
        self.voice_outcomes = dict(queued=0, noise=0, short=0, failed=0)
        self.pcm_gain     = FM_PCM_GAIN if rf_gated else 1.0
        self._preroll = deque()
        self._preroll_count = 0
        self._preroll_limit = int(FM_PREROLL_SEC * audio_rate) if rf_gated else 0
        self._preroll_written = 0
        self.open_thresh  = 10 ** (open_db / 20.0)
        self.close_thresh = 10 ** (close_db / 20.0)
        self.tail_samples = int(tail_seconds * audio_rate)
        self.min_samples  = int(min_seconds * audio_rate)
        self.max_samples  = int(max_seconds * audio_rate)
        self._normal_max = self.max_samples
        self._cw_guard = os.getenv("CW_STEADY_GUARD", "1") == "1"

        self.state         = self.IDLE
        self.idle_since    = time.time()
        self.wf            = None
        self.current_path  = None
        self.samples_written = 0
        self.tail_counter  = 0
        self._lock         = threading.Lock()
        self._inhibit_until = float('inf') if inhibited else 0.0
        # Consecutive max-duration rollovers; read by the noise guard.
        self.consecutive_rollovers = 0
        self._sumsq = 0.0
        self._nactive = 0

    def _open_wav(self):
        ts = int(time.time())
        prefix = "cw_" if self.is_cw else ""
        self._sstv = self.rf_gated and (
            144_490_000 <= self.freq_hz <= 144_510_000 or
            145_790_000 <= self.freq_hz < 145_805_000
        )
        self.max_samples = max(self._normal_max, 300 * self.audio_rate) if self._sstv else self._normal_max
        self._filtered = self.voice_filter and not self._sstv and self.freq_hz not in WX_CHANNELS and not (
            144_370_000 <= self.freq_hz <= 144_410_000 or 145_805_000 <= self.freq_hz <= 145_845_000)
        # Limit the weak-speech fallback and early slot release to amateur FM.
        self._amateur_fm = self._filtered and self.rf_gated and not self.sideband and any(
            lo <= self.freq_hz <= hi for lo, hi in (
                (29_500_000, 29_700_000), (51_000_000, 54_000_000),
                (144_300_000, 148_000_000), (222_000_000, 225_000_000),
                (433_000_000, 450_000_000), (902_000_000, 928_000_000),
                (1_240_000_000, 1_300_000_000)))
        directory = self.out_dir
        if AUDIO_SPOOL:
            self._reservation = 2 * (self.max_samples + self._preroll_limit + 65536) + 8192
            directory = AUDIO_SPOOL.reserve(directory, self._reservation)
            if directory is None:
                print("[SPOOL] Full, capture skipped for 5s", flush=True)
                self.set_full_backoff()
                return False
        path = os.path.join(directory, f"{prefix}{self.freq_hz}_{ts}.wav")
        # Write under a temp name and rename on close: the indexer and the
        # decoders glob *.wav, so they must never see an in-progress file —
        # indexing one that is later discarded leaves an orphan DB row whose
        # stream 404s in the UI.
        self._tmp_path = f"{path}.{CAPTURE_ID}.part"
        try:
            self.wf = wave.open(self._tmp_path, "wb")
        except OSError as exc:
            if AUDIO_SPOOL:
                AUDIO_SPOOL.release(self._reservation)
            print(f"[REC] Cannot open WAV: {type(exc).__name__}", flush=True)
            self.set_full_backoff()
            return False
        self.wf.setnchannels(1)
        self.wf.setsampwidth(2)
        self.wf.setframerate(self.audio_rate)
        self.samples_written = 0
        self._sumsq = 0.0
        self._nactive = 0
        self.current_path = path
        self._preroll_written = 0
        self._envelope = []
        self._speech_peaks = set()
        if self._filtered:
            # A short streaming low-pass for audible FM only. Keep quality
            # decisions on raw demodulation and leave data and alert paths alone.
            self._history = np.zeros(48, dtype=np.float32)
            taps = np.sinc(np.arange(-24, 25) * 7200 / self.audio_rate) * np.hamming(49)
            self._taps = (taps / taps.sum()).astype(np.float32)
        self._remainder = np.empty(0, dtype=np.float32)
        self._tone_frames = 0
        self._voice_frames = 0
        self._weak_frames = 0
        self._fm_frames = 0
        print(f"[REC] Opened {path}", flush=True)
        return True

    def _voice_outcome(self, outcome):
        if self._amateur_fm or self.sideband:
            self.voice_outcomes[outcome] += 1

    def set_full_backoff(self):
        self._voice_outcome("failed")
        self.state = self.IDLE
        self._inhibit_until = time.time() + 5
        self._clear_preroll()

    def _clear_preroll(self):
        self._preroll.clear()
        self._preroll_count = 0

    def _remember(self, samples):
        if not self._preroll_limit:
            return
        chunk = samples[-self._preroll_limit:].copy()
        self._preroll.append(chunk)
        self._preroll_count += len(chunk)
        while self._preroll_count > self._preroll_limit:
            excess = self._preroll_count - self._preroll_limit
            oldest = self._preroll.popleft()
            if len(oldest) > excess:
                self._preroll.appendleft(oldest[excess:])
                self._preroll_count -= excess
            else:
                self._preroll_count -= len(oldest)

    def _measure_modulation(self, samples):
        # Fixed 10 ms frames independent of scheduler chunk size. CW input
        # is already a magnitude envelope. Keep a single float per frame.
        width = max(1, self.audio_rate // 100)
        data = np.concatenate((self._remainder, samples))
        end = len(data) // width * width
        self._remainder = data[end:].copy()
        if not end:
            return
        frames = data[:end].reshape(-1, width)
        if self.is_cw:
            self._envelope.extend(np.mean(frames, axis=1))
        elif self.rf_gated:
            # Loud modulation and wideband hiss can have the same RMS.
            # Accumulate only gate-open audio, excluding preroll and tail.
            power = np.abs(np.fft.rfft(frames, axis=1)) ** 2
            total = power.sum(axis=1)
            voice = power[:, 3:36].sum(axis=1)  # 300–3500 Hz at 100 Hz/bin
            self._fm_frames += len(frames)
            self._voice_frames += int(np.count_nonzero(voice > 0.55 * total))
            if self._amateur_fm and self.audio_rate >= 16000:
                # An FM discriminator boosts high-frequency noise. Even weak
                # speech can still have well-defined peaks below 3.6 kHz.
                reference = power[:, :81].sum(axis=1)
                speech = power[:, 3:36]
                voiced = (voice > 0.55 * reference) & (speech.max(axis=1) > 0.12 * reference)
                self._weak_frames += int(np.count_nonzero(voiced))
                self._speech_peaks.update(speech[voiced].argmax(axis=1))
            if self.sideband:
                # Band-limited hiss also lies in the speech band. Require
                # changing spectral peaks, not a continuous whistle.
                bins = power[:, 3:31]
                peaked = bins.max(axis=1) > 0.25 * total
                self._speech_peaks.update(bins[peaked].argmax(axis=1))
                self._tone_frames += int(np.count_nonzero(peaked))
            if self._sstv:
                band = power[:, 11:24].sum(axis=1)
                self._tone_frames += int(np.count_nonzero(band > 0.7 * total))

    def sustained_fm_noise(self):
        # Let other channels use this dynamic slot after six seconds of
        # gate-open hiss. A protected channel never takes this path.
        with self._lock:
            if self.state != self.RECORDING or not self._amateur_fm or self._fm_frames < 600:
                return False
            # Above 0 dB active RMS the discriminator is already past
            # full deviation. Incidental low-frequency peaks in that hiss
            # cannot qualify for the weak-speech fallback on close.
            if self._nactive and self._sumsq >= self._nactive:
                return self._voice_frames < self._fm_frames * 0.03
            return (self._voice_frames < self._fm_frames * 0.01
                    and self._weak_frames < self._fm_frames * 0.03)

    def _steady_cw(self):
        if not self.is_cw or not self._cw_guard or len(self._envelope) < 310:
            return False
        # Reject only a continuous, nearly flat envelope. A single internal
        # 10 ms key-up gap, fading, or ambiguous short clip keeps the WAV.
        levels = np.asarray(self._envelope)
        active = np.flatnonzero(levels > self.close_thresh)
        if not len(active) or active[-1] - active[0] < 309:
            return False
        interior = levels[active[0] + 5:active[-1] - 4]
        # A single impulse or slow fade should not make an unkeyed
        # carrier look like Morse. Preserve even one real 20 ms key-up.
        typical = np.median(interior)
        return bool(typical > 0 and interior.min() > 0.35 * typical
                    and np.percentile(interior, 5) > 0.55 * typical)

    def _write_audio(self, samples):
        if self.is_cw and self._cw_guard:
            self._measure_modulation(samples)
        if self._filtered:
            data = np.concatenate((self._history, samples))
            samples = np.convolve(data, self._taps, mode="valid")
            self._history = data[-48:].copy()
        pcm = (np.clip(samples * self.pcm_gain, -1.0, 1.0) * 32767).astype(np.int16)
        self.wf.writeframes(pcm.tobytes())
        self.samples_written += len(samples)

    def _close_wav(self):
        if self.wf is None:
            return
        self.wf.close()
        min_active = min(self.min_samples, self.audio_rate // 4)
        if (self.samples_written - self._preroll_written < self.min_samples
                or (self.rf_gated and self._nactive < min_active)):
            try:
                os.remove(self._tmp_path)
                self._voice_outcome("short")
                print(f"[REC] Discarded short recording {self.current_path}", flush=True)
            except OSError:
                pass
        else:
            rms_db = 10.0 * math.log10(self._sumsq / self._nactive + 1e-30) \
                if self._nactive else -300.0
            voice_band = self._voice_frames >= max(25, self._fm_frames * 0.25)
            # A SAME header can arrive without a speech-like interval. Keep
            # RF-gated weather candidates for the dedicated decoder.
            weather = self.rf_gated and self.freq_hz in WX_CHANNELS
            weak_fm = (self._amateur_fm and rms_db < min(-9, NOISE_DISCARD_RMS_DB)
                       and self._weak_frames >= max(5, self._fm_frames * 0.10)
                       and len(self._speech_peaks) >= 3)
            no_modulation = (self._filtered and not weak_fm and self._fm_frames >= 25
                             and self._voice_frames < max(3, self._fm_frames * 0.03))
            unvoiced_ssb = self.sideband and (len(self._speech_peaks) < 3
                                              or self._tone_frames < max(10, self._fm_frames * 0.15))
            if (self._steady_cw() or no_modulation or unvoiced_ssb
                    or (not self.is_cw and not weather and rms_db >= NOISE_DISCARD_RMS_DB
                        and self._tone_frames < 50 and not voice_band)):
                try:
                    os.remove(self._tmp_path)
                    self._voice_outcome("noise")
                    print(f"[REC] Discarded noise recording {self.current_path} "
                          f"({self.samples_written / self.audio_rate:.1f}s, rms={rms_db:.1f} dB)", flush=True)
                except OSError:
                    pass
            else:
                try:
                    metadata_path = os.path.splitext(self.current_path)[0] + ".capture.json"
                    with open(metadata_path + ".tmp", "w") as metadata:
                        json.dump({"capture_id": CAPTURE_ID, "source_sdr": CAPTURE_SOURCE,
                                   "device_serial": CAPTURE_DEVICE_SERIAL,
                                   "frequency_hz": self.freq_hz, "sample_rate": SAMPLE_RATE,
                                   "pcm_gain": self.pcm_gain,
                                   "modulation": self.sideband or ("CW" if self.is_cw else "FM" if self.rf_gated else "AM"),
                                   "sstv_candidate": self._sstv and self._tone_frames >= 50,
                                   "preroll_seconds": self._preroll_written / self.audio_rate,
                                   "active_seconds": self._nactive / self.audio_rate,
                                   "weak_fm_candidate": weak_fm and not voice_band,
                                   "voice_band_fraction": self._voice_frames / max(1, self._fm_frames),
                                   "unscaled_active_rms_db": rms_db}, metadata)
                    os.replace(metadata_path + ".tmp", metadata_path)
                    os.rename(self._tmp_path, self.current_path)
                    self._voice_outcome("queued")
                    print(f"[REC] Closed {self.current_path} "
                          f"({self.samples_written / self.audio_rate:.1f}s, rms={rms_db:.1f} dB)", flush=True)
                except OSError as e:
                    self._voice_outcome("failed")
                    print(f"[REC] Rename failed for {self.current_path}: {e}", flush=True)
        if AUDIO_SPOOL:
            AUDIO_SPOOL.release(self._reservation)
        self.wf = None
        self.idle_since = time.time()

    def close_if_recording(self):
        """Force-close for retune."""
        with self._lock:
            if self.state == self.RECORDING:
                self._close_wav()
                self.state = self.IDLE

    def set_inhibit(self, duration_sec):
        """Suppress squelch-open for duration_sec (called after retune for PLL settling)."""
        with self._lock:
            self._inhibit_until = time.time() + duration_sec
            self._clear_preroll()

    def activate(self, freq_hz, out_dir=None, settle_sec=0.0):
        """Reconfigure and un-inhibit this recorder for a new frequency."""
        with self._lock:
            if self.state == self.RECORDING:
                self._close_wav()
                self.state = self.IDLE
            self.freq_hz = freq_hz
            self._clear_preroll()
            self.idle_since = time.time()
            if out_dir is not None:
                self.out_dir = out_dir
            self._inhibit_until = time.time() + settle_sec
            self.consecutive_rollovers = 0

    def deactivate(self):
        """Inhibit forever and close any open recording."""
        with self._lock:
            self._inhibit_until = float('inf')
            self._clear_preroll()
            if self.state == self.RECORDING:
                self._close_wav()
                self.state = self.IDLE

    def work(self, input_items, output_items):
        samples = input_items[0]
        # Some demodulators emit non-finite samples on a gate transition.
        # Never let a single invalid value poison RMS or the PCM conversion.
        if not np.isfinite(samples).all():
            samples = np.nan_to_num(samples, nan=0.0, posinf=0.0, neginf=0.0)
        n = len(samples)
        # The second input is RF power AFTER the RF gate. The audio input is
        # demodulated BEFORE that gate, preserving a bounded lead-in buffer.
        mask = input_items[1] > 0 if self.rf_gated else None
        measured = samples[mask] if self.rf_gated else samples
        rms = math.sqrt(float(np.mean(measured ** 2)) + 1e-30) if len(measured) else 0.0

        with self._lock:
            opened = False
            if self.state == self.IDLE:
                if time.time() < self._inhibit_until:
                    self._clear_preroll()
                    return n
                if rms > self.open_thresh and time.time() >= self._inhibit_until:
                    if not self._open_wav():
                        return n
                    for chunk in self._preroll:
                        self._write_audio(chunk)
                    self._preroll_written = self._preroll_count
                    self._clear_preroll()
                    self.state = self.RECORDING
                    self.tail_counter = 0
                    opened = True
                else:
                    self._remember(samples)
            elif self.state == self.RECORDING:
                if rms < self.close_thresh:
                    self.tail_counter += n
                    if self.tail_counter >= self.tail_samples:
                        self._close_wav()
                        self.state = self.IDLE
                        # A squelch-close means real inter-transmission silence.
                        self.consecutive_rollovers = 0
                        self._remember(samples)
                        return n
                else:
                    self.tail_counter = 0

            if self.state == self.RECORDING and self.wf is not None:
                # Keep the opening block's lead-in; silence closed-gate tails.
                audio = np.where(mask, samples, 0.0) if self.rf_gated and not opened else samples
                self._write_audio(audio)
                if rms > ACTIVE_AUDIO_RMS:
                    self._sumsq += rms * rms * len(measured)
                    self._nactive += len(measured)
                    if self.rf_gated:
                        self._measure_modulation(measured)
                # Roll over when the recording hits the max duration.
                if self.samples_written >= self.max_samples:
                    print(f"[REC] Max duration reached, rolling over {self.current_path}", flush=True)
                    self.consecutive_rollovers += 1
                    self._close_wav()
                    self._open_wav()

        return n

# ---------------------------------------------------------------------------
class BoundedDiagnosticRecorder(gr.sync_block):
    """On-request raw FM audio/RF measurements, outside indexed recordings.

    Only the existing fixed-channel graph feeds this sink; no device is opened.
    Requests use /data/diagnostics/<capture_id>/request.json and are capped at
    30 seconds. A request for another channel is rejected rather than mislabeled.
    """

    def __init__(self, freq_hz, is_tuned):
        gr.sync_block.__init__(self, name="BoundedDiagnosticRecorder",
                               in_sig=[np.float32] * 3, out_sig=None)
        self.freq_hz = freq_hz
        self.is_tuned = is_tuned
        self.directory = os.path.join(DIAGNOSTIC_ROOT, CAPTURE_ID)
        os.makedirs(self.directory, exist_ok=True)
        self.next_check = 0.0
        self.wf = None

    def _request(self):
        request_path = os.path.join(self.directory, "request.json")
        try:
            with open(request_path) as f:
                request = json.load(f)
            os.remove(request_path)
        except FileNotFoundError:
            return
        duration = float(request["duration_seconds"])
        if (int(request["frequency_hz"]) != self.freq_hz or
                not math.isfinite(duration) or duration <= 0 or not self.is_tuned()):
            raise ValueError("Diagnostic channel is not tuned or duration is invalid")
        self.path = os.path.join(self.directory, f"{self.freq_hz}_{time.time_ns()}.wav")
        self.wf = wave.open(self.path + ".part", "wb")
        self.wf.setnchannels(1)
        self.wf.setsampwidth(2)
        self.wf.setframerate(AUDIO_RATE_FM)
        self.remaining = max(1, int(min(duration, 30.0) * AUDIO_RATE_FM))
        self.total = 0
        self.rf_sum = 0.0
        self.rf_open = 0
        self.peak = 0.0
        print(f"[DIAG] Capturing before squelch: {self.path}", flush=True)

    def _finish(self, reason="complete"):
        self.wf.close()
        self.wf = None
        os.replace(self.path + ".part", self.path)
        metadata = {
            "frequency_hz": self.freq_hz, "capture_id": CAPTURE_ID,
            "source_sdr": CAPTURE_SOURCE, "device_serial": CAPTURE_DEVICE_SERIAL,
            "duration_seconds": self.total / AUDIO_RATE_FM,
            "pcm_gain": 0.125, "before_squelch": True, "reason": reason,
            "rf_mean_dbfs": 10 * math.log10(self.rf_sum / max(1, self.total) + 1e-30),
            "rf_gate_open_fraction": self.rf_open / max(1, self.total),
            "unscaled_audio_peak": self.peak,
        }
        with open(self.path + ".json.tmp", "w") as f:
            json.dump(metadata, f)
        os.replace(self.path + ".json.tmp", self.path + ".json")
        print(f"[DIAG] Finished {self.path}: {metadata}", flush=True)

    def work(self, input_items, output_items):
        audio, power, gate = input_items
        n = len(audio)
        now = time.monotonic()
        if self.wf is None and now >= self.next_check:
            self.next_check = now + 1.0
            try:
                self._request()
            except (OSError, ValueError, KeyError, TypeError) as e:
                print(f"[DIAG] Request rejected: {e}", flush=True)
        if self.wf is not None:
            if not self.is_tuned():
                self._finish("retuned")
                return n
            count = min(n, self.remaining)
            self.wf.writeframes((np.clip(audio[:count] * 0.125, -1, 1) * 32767).astype('<i2').tobytes())
            self.rf_sum += float(np.sum(power[:count]))
            self.rf_open += int(np.count_nonzero(gate[:count] > 0))
            self.peak = max(self.peak, float(np.max(np.abs(audio[:count]))))
            self.total += count
            self.remaining -= count
            if self.remaining == 0:
                self._finish()
        return n


# Channel filtering: decimate broadly before applying a narrow passband.
# ---------------------------------------------------------------------------


@lru_cache(maxsize=16)
def channel_filter_plan(sample_rate, output_rate, cutoff, transition, intermediate):
    if sample_rate > intermediate and sample_rate % intermediate == 0:
        first_decim = sample_rate // intermediate
        first_taps = filter.firdes.low_pass(
            1.0, sample_rate, intermediate / 4, intermediate / 4)
        second_decim = intermediate // output_rate
        second_taps = filter.firdes.low_pass(1.0, intermediate, cutoff, transition)
        # Equivalent input-rate FIR gives the exact white-noise power gain
        # used to seed adaptive squelch, including both stages' responses.
        expanded = np.zeros((len(second_taps) - 1) * first_decim + 1)
        expanded[::first_decim] = second_taps
        nfft = 1 << (len(first_taps) + len(expanded) - 2).bit_length()
        impulse = np.fft.irfft(
            np.fft.rfft(first_taps, nfft) * np.fft.rfft(expanded, nfft), nfft)
        noise_gain = float(np.dot(impulse, impulse))
    else:
        first_decim = int(sample_rate / output_rate)
        first_taps = filter.firdes.low_pass(1.0, sample_rate, cutoff, transition)
        second_decim, second_taps = 1, None
        noise_gain = sum(x*x for x in first_taps)
    return first_decim, first_taps, second_decim, second_taps, noise_gain


def fm_notch_taps(offsets):
    """Remove narrow lines on just the affected side of a complex FM channel."""
    if not offsets:
        return [1.0 + 0j]
    n = np.arange(-144, 145)
    low = np.sinc(700 * n / AUDIO_RATE_FM) * np.hamming(len(n))
    low /= low.sum()
    taps = (n == 0).astype(complex)
    for offset in offsets:
        taps -= low * np.exp(2j * np.pi * offset * n / AUDIO_RATE_FM)
    return taps.tolist()


class ChannelFilter(gr.hier_block2):
    def __init__(self, plan, offset, sample_rate):
        gr.hier_block2.__init__(self, "channel filter",
            gr.io_signature(1, 1, gr.sizeof_gr_complex),
            gr.io_signature(1, 1, gr.sizeof_gr_complex))
        first_decim, first_taps, second_decim, second_taps, _ = plan
        self.xlate = filter.freq_xlating_fir_filter_ccf(
            first_decim, first_taps, offset, sample_rate)
        if second_taps is None:
            self.connect(self, self.xlate, self)
        else:
            self.narrow = filter.fir_filter_ccf(second_decim, second_taps)
            self.connect(self, self.xlate, self.narrow, self)

    def set_center_freq(self, offset):
        self.xlate.set_center_freq(offset)


# ---------------------------------------------------------------------------
# Flowgraph
# ---------------------------------------------------------------------------
def find_sideband(center, freqs, frame, reserved, previous=None):
    """Estimate a voice dial from distributed energy on a 1 kHz tuning grid.

    A single strong carrier can leak into several FFT bins. Use separated
    parts of the speech band and compare both edges with nearby noise.
    The recorder still checks modulation before publishing an audio clip.
    """
    step = freqs[1] - freqs[0]
    if not 0 < step <= 200:
        return None
    span = (freqs[-1] - freqs[0] + step) * 0.45
    best, result = 0, None
    for lo, hi in PHONE_WINDOWS:
        if lo >= center + span or hi <= center - span:
            continue
        sign = -1 if lo < 10_000_000 else 1
        dials = np.arange(lo + (3000 if sign < 0 else 0),
                          hi + 1 - (3000 if sign > 0 else 0), 1000)
        offsets = np.abs(dials - center)
        keep = (offsets > 5000) & (offsets < span - 5000)
        if reserved:
            keep &= np.abs(dials - reserved[0]) >= 4000
        dials = dials[keep]
        if not len(dials):
            continue
        # Measure the channel every 200 Hz, excluding any single-bin spikes.
        bins = np.rint((dials[:, None] + sign * np.arange(-2600, 4801, 200)
                       - freqs[0]) / step).astype(int)
        samples = frame[bins]
        floor = np.maximum(np.median(samples[:, :12], axis=1),
                           np.median(samples[:, -9:], axis=1))
        voice = samples[:, 15:28]  # 400 through 2800 Hz
        ratio = voice / np.maximum(floor[:, None], 1e-24)
        # A voice-like distribution needs energy on both sides of 1.4 kHz.
        good = ((ratio[:, :5] > 3).sum(axis=1) >= 2) & ((ratio[:, 6:] > 3).sum(axis=1) >= 2)
        if previous is not None:
            # A stable wide spur can outscore a weaker speaker indefinitely.
            # Look for a rise across several voice bins relative to local
            # noise, so a common gain step doesn't look like modulation.
            prior = previous[bins]
            old_floor = np.maximum(np.median(prior[:, :12], axis=1),
                                   np.median(prior[:, -9:], axis=1))
            old_ratio = prior[:, 15:28] / np.maximum(old_floor[:, None], 1e-24)
            good &= ((ratio > 3) & (ratio > 3 * old_ratio)).sum(axis=1) >= 3
        score = np.where(good, np.minimum(ratio, 30).mean(axis=1), 0)
        idx = int(np.argmax(score))
        if score[idx] > max(best, 4):
            best = score[idx]
            result = (int(dials[idx]), "USB" if sign > 0 else "LSB")
    return result


class SidebandMonitor:
    """One pre-wired, receive-only amateur SSB channel per configured dwell."""
    def __init__(self, tb):
        self.rate = 8000
        # Translate the selected 300–3000 Hz sideband to DC for filtering,
        # then restore the signed offset before taking the real component.
        plan = channel_filter_plan(SAMPLE_RATE, self.rate, 1350, 300, 48000)
        self.noise_gain = plan[-1]
        self.channel = ChannelFilter(plan, 0, SAMPLE_RATE)
        self.restore = blocks.rotator_cc(0.0)
        self.gate = analog.pwr_squelch_cc(-25, 0.004, 4, False)
        self.rec = SquelchRecorder(0, self.rate, VOICE_DIR, inhibited=True, rf_gated=True)
        self.rec.pcm_gain = 1.0
        self.armed = False
        self.previous = None
        # The feed-forward AGC delays audio by its window length minus one.
        # Apply the same delay to the RF gate to preserve word endings.
        window = 160
        tb.connect(tb.src, self.channel, self.restore, analog.feedforward_agc_cc(window, 0.6),
                   blocks.complex_to_real(), (self.rec, 0))
        tb.connect(self.channel, self.gate, blocks.complex_to_mag_squared(),
                   blocks.delay(gr.sizeof_float, window - 1), (self.rec, 1))

    def deactivate(self):
        self.rec.deactivate()
        self.armed = False
        self.previous = None

    def search(self, center, freqs, frame, normalization):
        previous, self.previous = self.previous, frame
        if previous is None:
            return  # first settled frame after tuning is the reference
        if self.armed and (self.rec.state == self.rec.RECORDING or time.monotonic() < self.hold_until):
            return
        reserved = SCAN_PLAN.get("SSB_DIALS", {}).get(str(center))
        spec = find_sideband(center, freqs, frame, reserved, previous)
        if not spec:
            return
        if self.armed and spec != (self.rec.freq_hz, self.rec.sideband):
            self.deactivate()
        self.arm(center, freqs, frame, normalization, spec)
        self.hold_until = time.monotonic() + 3

    def arm(self, center, freqs, frame, normalization, spec=None):
        spec = spec or SCAN_PLAN.get("SSB_DIALS", {}).get(str(center))
        if not spec:
            return
        dial, mode = spec
        # Nearby bins measure band noise, including HF interference. Exclude
        # the whole target channel so a net already in progress can open it.
        delta = np.abs(freqs - dial)
        neighbors = frame[(delta > 5000) & (delta < 30000)]
        if len(neighbors) < 16:
            return
        noise = float(np.median(neighbors)) / normalization
        if not math.isfinite(noise) or noise <= 0:
            return
        threshold = max(-90, 10 * math.log10(noise * self.noise_gain) + 6)
        if self.armed:
            # Follow changes in the surrounding noise between transmissions.
            if self.rec.state == self.rec.IDLE:
                self.threshold = 0.75 * self.threshold + 0.25 * threshold
                self.gate.set_threshold(self.threshold)
            return
        self.threshold = threshold
        shift = 1650 if mode == "USB" else -1650
        self.channel.set_center_freq(dial + shift - center)
        self.restore.set_phase_inc(2 * math.pi * shift / self.rate)
        self.gate.set_threshold(threshold)
        self.rec.sideband = mode
        self.rec.activate(dial, settle_sec=0.1)
        self.armed = True
        print(f"[SSB] {mode} dial={dial} threshold={threshold:.1f} dB", flush=True)


class CaptureHealth:
    def __init__(self):
        self.started_at = time.monotonic()
        self.last_sample_at = self.started_at
        self.last_sample_timestamp = 0.0
        self._lock = threading.Lock()

    def mark_samples(self):
        with self._lock:
            self.last_sample_at = time.monotonic()
            self.last_sample_timestamp = time.time()

    def snapshot(self, workers, timeout_sec=45.0):
        with self._lock:
            age = time.monotonic() - self.last_sample_at
            timestamp = self.last_sample_timestamp
        failed = next((worker.name for worker in workers if not worker.is_alive()), None)
        error = f"{failed} stopped" if failed else None
        if age > timeout_sec:
            error = f"No fresh FFT samples for {age:.1f}s"
        return timestamp, age, error


class UnifiedSDR(gr.top_block):
    def __init__(self):
        gr.top_block.__init__(self, "Unified SDR")
        self._state_lock = threading.Lock()
        self._tune_lock = threading.RLock()
        self.settle_until = 0.0
        self._gr_lock = threading.Lock()  # serialise all connect()/disconnect() across threads
        self.current_center_hz = DWELL_CENTER
        self.capture_health = CaptureHealth()
        validate_channels()

        # --- Source ---
        self.src = blocks.null_source(gr.sizeof_gr_complex)
        try:
            _src_args = OSMOSDR_ARGS if OSMOSDR_ARGS else f"rtl_tcp={RTL_TCP_HOST}:{RTL_TCP_PORT}"
            if _src_args.startswith("rtl_tcp="):
                from rtl_tcp_source import RTLTCPSource
                host, port = _src_args.removeprefix("rtl_tcp=").rsplit(":", 1)
                self.src = RTLTCPSource(host, int(port))
            else:
                import osmosdr
                self.src = osmosdr.source(args=_src_args)
            self.src.set_sample_rate(SAMPLE_RATE)
            self.src.set_center_freq(DWELL_CENTER)
            self.src.set_gain_mode(False)
            self.src.set_gain(float(os.getenv("RF_GAIN", "30")))
            try:
                self.src.set_freq_corr(PPM_CORRECTION)
            except Exception:
                pass  # not supported by all backends (e.g. Airspy via SoapyRemote)
            print(f"[INIT] osmosdr.source({_src_args!r}) "
                  f"(gain={os.getenv('RF_GAIN','30')} dB, ppm={PPM_CORRECTION})", flush=True)
        except Exception as e:
            print(f"[INIT] osmosdr.source failed: {e}", flush=True)
            sys.exit(1)

        # --- FFT energy-detection path ---
        self.fft_window_power = sum(x*x for x in fft.window.blackmanharris(FFT_SIZE))
        self.fft_s2v = blocks.stream_to_vector(gr.sizeof_gr_complex, FFT_SIZE)
        self.fft     = fft.fft_vcc(FFT_SIZE, True,
                                    fft.window.blackmanharris(FFT_SIZE),
                                    True)
        self.fft_mag = blocks.complex_to_mag_squared(FFT_SIZE)
        self.fft_sink = blocks.vector_sink_f(FFT_SIZE)
        self.connect(self.src, self.fft_s2v, self.fft, self.fft_mag, self.fft_sink)

        # --- Fixed voice monitor ---
        self.fixed_freq = FIXED_MONITOR_HZ
        offset_fixed = self.fixed_freq - DWELL_CENTER
        fm_plan = channel_filter_plan(
            SAMPLE_RATE, AUDIO_RATE_FM, NBFM_DEV * 2, NBFM_DEV * 0.5, 240000)
        self.fm_noise_gain = fm_plan[-1]
        self.xlate_fixed = ChannelFilter(fm_plan, offset_fixed, SAMPLE_RATE)
        self.rf_squelch_fixed = analog.pwr_squelch_cc(
            RF_SQUELCH_DB, 0.001, 10, False)
        self.gate_fixed = blocks.complex_to_mag_squared(1)
        self.nbfm_fixed = analog.quadrature_demod_cf(NBFM_DEMOD_GAIN)
        self.dc_fixed = filter.dc_blocker_ff(128, True)
        self.rec_fixed = SquelchRecorder(
            self.fixed_freq, AUDIO_RATE_FM, route_voice_dir(self.fixed_freq),
            inhibited=not FIXED_MONITOR_ENABLED, rf_gated=True)
        self.connect(self.src, self.xlate_fixed, self.nbfm_fixed, self.dc_fixed,
                     (self.rec_fixed, 0))
        self.connect(self.xlate_fixed, self.rf_squelch_fixed, self.gate_fixed,
                     (self.rec_fixed, 1))
        if DIAGNOSTICS_ENABLED:
            self.diagnostic = BoundedDiagnosticRecorder(
                self.fixed_freq,
                lambda: self.get_center_hz() == DWELL_CENTER and time.time() >= self.settle_until)
            self.diagnostic_power = blocks.complex_to_mag_squared(1)
            self.connect(self.dc_fixed, (self.diagnostic, 0))
            self.connect(self.xlate_fixed, self.diagnostic_power, (self.diagnostic, 1))
            self.connect(self.gate_fixed, (self.diagnostic, 2))

        # --- RF power probe on fixed channel (feeds AutoSquelch) ---
        self.probe_fixed = analog.probe_avg_mag_sqrd_c(0, 0.001)
        self.connect(self.xlate_fixed, self.probe_fixed)
        self.fixed_sq_state = {}

        # --- Dynamic FM slots (pre-wired with inhibited recorders) ---
        self.dyn_fm = []
        for i in range(NUM_DYN_FM):
            xlate = ChannelFilter(fm_plan, 0, SAMPLE_RATE)
            rf_squelch = analog.pwr_squelch_cc(
                RF_SQUELCH_DB, 0.001, 10, False)
            gate = blocks.complex_to_mag_squared(1)
            nbfm = analog.quadrature_demod_cf(NBFM_DEMOD_GAIN)
            dc_block = filter.dc_blocker_ff(128, True)
            rec = SquelchRecorder(0, AUDIO_RATE_FM, VOICE_DIR, inhibited=True, rf_gated=True)
            probe = analog.probe_avg_mag_sqrd_c(0, 0.001)
            self.connect(self.src, xlate)
            notch = None
            if SCAN_PLAN.get("FM_NOTCH_OFFSETS_HZ"):
                notch = filter.fir_filter_ccc(1, fm_notch_taps([]))
                self.connect(xlate, notch)
            channel = notch if notch is not None else xlate
            self.connect(channel, nbfm, dc_block, (rec, 0))
            self.connect(channel, rf_squelch, gate, (rec, 1))
            self.connect(channel, probe)
            self.dyn_fm.append({
                "notch": notch,
                "xlate": xlate, "rf_squelch": rf_squelch,
                "nbfm": nbfm, "dc_block": dc_block, "gate": gate, "recorder": rec, "probe": probe,
                "sq_state": {},
                "freq": None, "assigned_at": None, "idx": i
            })

        # --- Dynamic CW slots (pre-wired with inhibited recorders) ---
        cw_plan = channel_filter_plan(
            SAMPLE_RATE, AUDIO_RATE_CW, CW_BW, 50, 48000)
        self.cw_noise_gain = cw_plan[-1]
        self.dyn_cw = []
        for i in range(NUM_DYN_CW):
            xlate = ChannelFilter(cw_plan, 0, SAMPLE_RATE)
            # CW slots need an RF gate just like FM: without one, every noise
            # blip in the CW subbands opens the envelope recorder and floods
            # the cw decoder with undecodable files.
            rf_squelch = analog.pwr_squelch_cc(
                RF_SQUELCH_DB, 0.001, 10, False)
            c2mag = blocks.complex_to_mag()
            rec = SquelchRecorder(0, AUDIO_RATE_CW, CW_DIR, is_cw=True, inhibited=True)
            probe = analog.probe_avg_mag_sqrd_c(0, 0.001)
            self.connect(self.src, xlate, rf_squelch, c2mag, rec)
            self.connect(xlate, probe)
            self.dyn_cw.append({
                "xlate": xlate, "rf_squelch": rf_squelch, "c2mag": c2mag,
                "recorder": rec, "probe": probe,
                "sq_state": {},
                "freq": None, "assigned_at": None, "idx": i
            })

        # --- Dynamic ACARS slots (AM envelope detection) ---
        # ACARS (128-132 MHz) uses AM modulation. complex_to_mag() does envelope
        # detection; dc_blocker_ff centres the signal for multimon-ng ACARS mode.
        decim_acars = int(SAMPLE_RATE / AUDIO_RATE_CW)  # 300× → 8 kHz output
        taps_acars  = filter.firdes.low_pass(1.0, SAMPLE_RATE,
                                             ACARS_AUDIO_BW, ACARS_AUDIO_BW * 0.25)
        self.dyn_acars = []
        for i in range(NUM_DYN_ACARS):
            xlate    = filter.freq_xlating_fir_filter_ccf(
                decim_acars, taps_acars, 0, SAMPLE_RATE)
            c2mag    = blocks.complex_to_mag()
            dc_block = filter.dc_blocker_ff(32, True)
            rec = SquelchRecorder(0, AUDIO_RATE_CW, VOICE_DIR, inhibited=True)
            self.connect(self.src, xlate, c2mag, dc_block, rec)
            self.dyn_acars.append({
                "xlate": xlate, "c2mag": c2mag, "dc_block": dc_block,
                "recorder": rec,
                "freq": None, "assigned_at": None, "idx": i
            })

        for rec in [self.rec_fixed, *(slot["recorder"] for slot in self.dyn_fm)]:
            rec.voice_filter = SCAN_PLAN.get("VOICE_FILTER", False)
        self.ssb = SidebandMonitor(self) if SCAN_PLAN.get("SSB_DIALS") else None
        self.ssb_search = SidebandMonitor(self) if SCAN_PLAN.get("SSB_SEARCH") else None
        self.all_recorders = (
            [m.rec for m in (self.ssb, self.ssb_search) if m] + [self.rec_fixed]
            + [s["recorder"] for s in self.dyn_fm]
            + [s["recorder"] for s in self.dyn_cw]
            + [s["recorder"] for s in self.dyn_acars]
        )

    # --- Dynamic channel management ---
    def _evict_stale_slot(self, slots, mode):
        """Evict the oldest idle slot. Returns the freed slot, or None."""
        now = time.time()
        best = None
        best_age = 0
        for slot in slots:
            if slot["freq"] is None or slot.get("priority"):
                continue
            rec = slot.get("recorder")
            # Only evict slots that are IDLE (not actively recording)
            if rec is not None and rec.state == SquelchRecorder.RECORDING:
                continue
            # A steady FFT spur refreshes assigned_at even when RF squelch
            # never opens. Recycle by actual recorder idleness, so those
            # detections cannot reserve every channel indefinitely.
            idle_since = getattr(rec, "idle_since", None)
            age = now - (idle_since if idle_since is not None else slot.get("assigned_at", now))
            if age > SLOT_RECYCLE_SEC and age > best_age:
                best = slot
                best_age = age
        if best is not None:
            print(f"[DYN] Recycling {mode} slot {best['idx']} "
                  f"({best['freq']/1e6:.4f} MHz, idle {best_age:.0f}s)",
                  flush=True)
            if mode == "FM":
                self._free_fm_slot(best)
            elif mode == "ACARS":
                self._free_acars_slot(best)
            else:
                self._free_cw_slot(best)
        return best

    def _free_fm_slot(self, slot):
        """Deactivate an FM slot's recorder (no graph changes)."""
        slot["recorder"].deactivate()
        slot["priority"] = False
        slot["freq"] = None
        slot["assigned_at"] = None

    def _free_cw_slot(self, slot):
        """Deactivate a CW slot's recorder (no graph changes)."""
        slot["recorder"].deactivate()
        slot["freq"] = None
        slot["assigned_at"] = None

    def _assign_fm_slot(self, freq_hz, noise_floor=None, priority=False):
        """Assign a detected FM frequency to an available dynamic slot."""
        for slot in self.dyn_fm:
            if frequency_matches(slot["freq"], freq_hz, DYN_SLOT_FREQ_TOLERANCE_HZ):
                if priority and slot["freq"] == freq_hz:
                    slot["priority"] = True
                slot["assigned_at"] = time.time()  # refresh
                return  # already assigned
        # Find a free slot, or evict the oldest idle one
        target = None
        for slot in self.dyn_fm:
            if slot["freq"] is None:
                target = slot
                break
        if target is None:
            target = self._evict_stale_slot(self.dyn_fm, "FM")
        if target is None:
            return  # all slots busy with active recordings
        offset = freq_hz - self.get_center_hz()
        out_dir = route_voice_dir(freq_hz)
        target["xlate"].set_center_freq(offset)
        if target.get("notch") is not None:
            offsets = SCAN_PLAN["FM_NOTCH_OFFSETS_HZ"].get(str(freq_hz)) if priority else None
            target["notch"].set_taps(fm_notch_taps(offsets))
            if offsets:
                print(f"[FM] {freq_hz} Hz notch offsets {offsets}", flush=True)
        target["priority"] = priority
        target["recorder"].activate(freq_hz, out_dir, settle_sec=0.05)
        target["sq_state"].clear()
        if AUTO_SQUELCH and noise_floor is not None:
            target["sq_state"]["floor"] = noise_floor
            threshold = min(max(noise_floor + AUTO_SQUELCH_MARGIN_DB,
                                AUTO_SQUELCH_MIN_DB), AUTO_SQUELCH_MAX_DB)
            target["rf_squelch"].set_threshold(threshold)
            target["sq_state"]["thr"] = threshold
        target["freq"] = freq_hz
        target["assigned_at"] = time.time()
        print(f"[DYN] FM slot {target['idx']} → {freq_hz/1e6:.4f} MHz ({os.path.basename(out_dir)})", flush=True)

    def _assign_cw_slot(self, freq_hz, noise_floor=None):
        """Assign a detected CW frequency to an available dynamic slot."""
        for slot in self.dyn_cw:
            if frequency_matches(slot["freq"], freq_hz, CW_SLOT_FREQ_TOLERANCE_HZ):
                slot["assigned_at"] = time.time()
                return
        target = None
        for slot in self.dyn_cw:
            if slot["freq"] is None:
                target = slot
                break
        if target is None:
            target = self._evict_stale_slot(self.dyn_cw, "CW")
        if target is None:
            return
        offset = freq_hz - self.get_center_hz()
        target["xlate"].set_center_freq(offset)
        target["recorder"].activate(freq_hz)
        target["sq_state"].clear()
        if AUTO_SQUELCH and noise_floor is not None:
            target["sq_state"]["floor"] = noise_floor
            threshold = min(max(noise_floor + AUTO_SQUELCH_MARGIN_DB,
                                AUTO_SQUELCH_MIN_DB), AUTO_SQUELCH_MAX_DB)
            target["rf_squelch"].set_threshold(threshold)
            target["sq_state"]["thr"] = threshold
        target["freq"] = freq_hz
        target["assigned_at"] = time.time()
        print(f"[DYN] CW slot {target['idx']} → {freq_hz/1e6:.4f} MHz", flush=True)

    def _free_acars_slot(self, slot):
        """Deactivate an ACARS slot's recorder (no graph changes)."""
        slot["recorder"].deactivate()
        slot["freq"] = None
        slot["assigned_at"] = None

    def _assign_acars_slot(self, freq_hz):
        """Assign a detected ACARS frequency to an AM-demodulation slot."""
        for slot in self.dyn_acars:
            if frequency_matches(slot["freq"], freq_hz, DYN_SLOT_FREQ_TOLERANCE_HZ):
                slot["assigned_at"] = time.time()
                return
        target = None
        for slot in self.dyn_acars:
            if slot["freq"] is None:
                target = slot
                break
        if target is None:
            target = self._evict_stale_slot(self.dyn_acars, "ACARS")
        if target is None:
            return
        offset = freq_hz - self.get_center_hz()
        out_dir = route_voice_dir(freq_hz)
        target["xlate"].set_center_freq(offset)
        target["recorder"].activate(freq_hz, out_dir)
        target["freq"] = freq_hz
        target["assigned_at"] = time.time()
        print(f"[DYN] ACARS slot {target['idx']} → {freq_hz/1e6:.4f} MHz (AM)", flush=True)

    def close_all_recordings(self):
        for r in self.all_recorders:
            r.close_if_recording()

    def deactivate_all_dynamic(self):
        """Deactivate all dynamic slots (used before retune)."""
        for monitor in (self.ssb, self.ssb_search):
            if monitor:
                monitor.deactivate()
        for slot in self.dyn_fm:
            if slot["freq"] is not None:
                self._free_fm_slot(slot)
        for slot in self.dyn_cw:
            if slot["freq"] is not None:
                self._free_cw_slot(slot)
        for slot in self.dyn_acars:
            if slot["freq"] is not None:
                self._free_acars_slot(slot)

    def inhibit_recordings(self, duration_sec):
        """Suppress squelch-open on all channels for duration_sec (PLL settle after retune)."""
        for r in self.all_recorders:
            r.set_inhibit(duration_sec)

    def clear_dynamic_slots(self):
        self.deactivate_all_dynamic()

    def get_center_hz(self):
        with self._state_lock:
            return self.current_center_hz

    def retune(self, center_hz):
        # Serialize slot assignment with tuning. Never carry a channel offset
        # or FFT frame from one band into another band's frequency labels.
        with self._tune_lock:
            self.rec_fixed.deactivate()
            self.deactivate_all_dynamic()
            self.src.set_center_freq(center_hz)
            with self._state_lock:
                self.current_center_hz = center_hz
            self.fft_sink.reset()
            self.settle_until = time.time() + RF_SETTLE_SEC
            self.fixed_sq_state.clear()
            if center_hz == DWELL_CENTER and FIXED_MONITOR_ENABLED:
                self.rec_fixed.activate(self.fixed_freq)
                self.rec_fixed.set_inhibit(RF_SETTLE_SEC)


# ---------------------------------------------------------------------------
# FFT energy detector (background thread)
# ---------------------------------------------------------------------------
def weather_channel(freqs, frame, center_hz):
    """Strongest allowed weather channel at least 4 dB above the FFT floor."""
    best = None
    minimum = float(np.median(frame)) * 10 ** 0.4
    for channel in WX_CHANNELS:
        offset = abs(channel - center_hz)
        if (offset < 10_000 or offset + 10_000 > SAMPLE_RATE * 0.45
                or not in_frequency_ranges(channel, FM_RECORD_BANDS)):
            continue
        lo, hi = np.searchsorted(freqs, [channel - 8_000, channel + 8_000])
        if hi <= lo:
            continue
        power = float(np.mean(frame[lo:hi]))
        if power > minimum:
            best, minimum = channel, power
    return best


class FFTDetector(threading.Thread):
    def __init__(self, tb, status_writer):
        super().__init__(daemon=True)
        self.tb = tb
        self.status_writer = status_writer
        self.detections = []
        # Keep the sustained hiss history separate from rollover protection.
        self.noise_blocklist = {}
        self.fm_hiss = {}

    def run(self):
        while True:
            time.sleep(FFT_INTERVAL)
            try:
                with self.tb._tune_lock:
                    if time.time() < self.tb.settle_until:
                        self.tb.fft_sink.reset()
                        continue
                    self._scan_fft()
            except Exception as e:
                print(f"[FFT] Error: {e}", flush=True)

    def _noise_guard(self, freqs, snr):
        """Free noisy slots and remember the nearby spectrum for early recovery."""
        if NOISE_GUARD_ROLLOVERS <= 0:
            return
        now = time.time()
        for f, expiry in list(self.noise_blocklist.items()):
            if now >= expiry:
                del self.noise_blocklist[f]
        for f, (_, forget, _, _) in list(self.fm_hiss.items()):
            if now >= forget:
                del self.fm_hiss[f]
        for slots, free in ((self.tb.dyn_fm, self.tb._free_fm_slot),
                            (self.tb.dyn_cw, self.tb._free_cw_slot),
                            (self.tb.dyn_acars, self.tb._free_acars_slot)):
            for slot in slots:
                freq = slot["freq"]
                if freq is None or slot.get("priority"):
                    continue
                if slots is self.tb.dyn_fm and slot["recorder"].sustained_fm_noise():
                    # Include sidebands inside the filter, leaving a distinct
                    # 12.5 kHz adjacent channel available for discovery.
                    key = self._hiss_key(freq)
                    count = self.fm_hiss[key][0] + 1 if key is not None else 1
                    if key is None:
                        key = freq
                    delay = min((15, 60, 180, 300)[min(count, 4) - 1], NOISE_GUARD_COOLDOWN_SEC)
                    left, right = np.searchsorted(freqs, [key - 10500, key + 10500])
                    reference = (freqs[left:right].copy(), snr[left:right].copy())
                    self.fm_hiss[key] = (count, now + 900, now + delay, reference)
                    print(f"[GUARD] FM hiss {key} Hz, retry in {delay:.0f}s or on a new peak", flush=True)
                    free(slot)
                    continue
                if slot["recorder"].consecutive_rollovers >= NOISE_GUARD_ROLLOVERS:
                    self.noise_blocklist[freq] = now + NOISE_GUARD_COOLDOWN_SEC
                    print(f"[GUARD] {freq/1e6:.4f} MHz produced "
                          f"{NOISE_GUARD_ROLLOVERS} consecutive max-duration recordings — "
                          f"blocklisted for {NOISE_GUARD_COOLDOWN_SEC:.0f}s", flush=True)
                    free(slot)

    def _is_blocklisted(self, freq_hz):
        return any(abs(freq_hz - f) <= DYN_SLOT_FREQ_TOLERANCE_HZ
                   for f in self.noise_blocklist)

    def _hiss_key(self, freq):
        return min((f for f in self.fm_hiss if abs(freq - f) <= 9500),
                   key=lambda f: abs(freq - f), default=None)

    def _fm_waiting(self, freq, peak, snr):
        if not self.fm_hiss or fm_data_channel(freq):
            return False
        key = self._hiss_key(freq)
        if key is None:
            return False
        _, _, retry, (bins, levels) = self.fm_hiss[key]
        nearby = levels[np.abs(bins - peak) <= 800]
        if len(nearby) and snr >= max(ENERGY_THRESH, float(nearby.max())) + 6:
            del self.fm_hiss[key]
            return False
        return time.time() < retry

    _fft_empty_count = 0

    def _scan_fft(self):
        data = self.tb.fft_sink.data()
        if len(data) < FFT_SIZE:
            self._fft_empty_count = getattr(self, '_fft_empty_count', 0) + 1
            if self._fft_empty_count % 30 == 1:
                print(f"[FFT] No data from sink (len={len(data)}, need={FFT_SIZE}), "
                      f"empty_count={self._fft_empty_count}", flush=True)
            return

        # Average recent frames: one noise realization has random tall bins
        # that otherwise occupy every slot before a real transmission begins.
        frame_count = min(16, len(data) // FFT_SIZE)
        frame = np.array(data[-FFT_SIZE * frame_count:]).reshape(frame_count, FFT_SIZE).mean(axis=0)
        self.tb.fft_sink.reset()
        self.tb.capture_health.mark_samples()

        power_db = 10.0 * np.log10(frame + 1e-30)
        # FFT bins are already shifted by fft_vcc with shift=True
        center_hz = self.tb.get_center_hz()
        freqs = np.linspace(
            center_hz - SAMPLE_RATE / 2,
            center_hz + SAMPLE_RATE / 2,
            FFT_SIZE, endpoint=False)

        # Use median noise floor as baseline; detect peaks above it
        noise_floor = float(np.median(power_db))
        self._noise_guard(freqs, power_db - noise_floor)
        threshold = noise_floor + ENERGY_THRESH
        above = power_db > threshold

        detections = []

        # Group contiguous bins above threshold
        regions = []
        in_region = False
        start = 0
        for i in range(FFT_SIZE):
            if above[i] and not in_region:
                start = i
                in_region = True
            elif not above[i] and in_region:
                regions.append((start, i))
                in_region = False
        if in_region:
            regions.append((start, FFT_SIZE))

        # Allocate scarce channels to the strongest peaks first.
        regions.sort(key=lambda region: float(np.max(power_db[region[0]:region[1]])),
                     reverse=True)
        # A detected carrier is signal, not the channel's noise floor. Convert
        # median FFT-bin power into filtered channel power (window + FIR gains).
        median_ratio = math.log(2) if frame_count == 1 else (1 - 1 / (9 * frame_count)) ** 3
        input_noise = float(np.median(frame)) / (self.tb.fft_window_power * median_ratio)
        fm_floor = 10 * math.log10(input_noise * self.tb.fm_noise_gain + 1e-30)
        cw_floor = 10 * math.log10(input_noise * self.tb.cw_noise_gain + 1e-30)
        # An already active fixed carrier must not become its own noise floor.
        if (AUTO_SQUELCH and FIXED_MONITOR_ENABLED and center_hz == DWELL_CENTER
                and "floor" not in self.tb.fixed_sq_state):
            threshold = min(max(fm_floor + AUTO_SQUELCH_MARGIN_DB,
                                AUTO_SQUELCH_MIN_DB), AUTO_SQUELCH_MAX_DB)
            self.tb.rf_squelch_fixed.set_threshold(threshold)
            self.tb.fixed_sq_state.update(floor=fm_floor, thr=threshold)

        # Pre-arm selected channels before ranking peaks. A continuously
        # occupied spectrum must not crowd out short calling or net traffic.
        for channel in priority_channels(center_hz):
            self.tb._assign_fm_slot(channel, fm_floor, priority=True)
        if self.tb.ssb:
            self.tb.ssb.arm(center_hz, freqs, frame, self.tb.fft_window_power * median_ratio)

        if self.tb.ssb_search:
            self.tb.ssb_search.search(center_hz, freqs, frame, self.tb.fft_window_power * median_ratio)

        # Resolve weather broadcasts on the actual channel raster, not an
        # individual modulation sideband. Hold one channel until the next
        # retune to bound storage and transcription work.
        if abs(center_hz - 162_475_000) < SAMPLE_RATE * 0.45:
            if not any(slot["freq"] in WX_CHANNELS for slot in self.tb.dyn_fm):
                channel = weather_channel(freqs, frame, center_hz)
                if channel is not None:
                    self.tb._assign_fm_slot(channel, fm_floor)
        fm_channels = set()
        for (s, e) in regions:
            peak_idx = s + np.argmax(power_db[s:e])
            peak_freq = freqs[peak_idx]
            peak_power = float(power_db[peak_idx])
            bw = float(freqs[min(e, FFT_SIZE - 1)] - freqs[s])
            # Zero-IF receivers produce a DC spike at the tuning center. Also
            # avoid filter rolloff at the outer 5 percent of the sampled span.
            offset = abs(peak_freq - center_hz)
            if offset < max(1000, 2 * SAMPLE_RATE / FFT_SIZE) or offset > 0.45 * SAMPLE_RATE:
                continue

            slot_mode = classify_peak_for_recording(
                peak_freq,
                fm_record_bands=FM_RECORD_BANDS,
                cw_record_bands=CW_RECORD_BANDS,
                acars_min_hz=ACARS_FREQ_MIN,
                acars_max_hz=ACARS_FREQ_MAX,
            )
            # Detection metadata still exposes the raw bandwidth guess for
            # peaks outside configured recording bands.
            mode = slot_mode or ("FM" if bw > FM_BW_THRESH else "CW")

            detections.append({
                "frequency_hz": float(peak_freq),
                "power_db": peak_power,
                "bandwidth_hz": bw,
                "mode": mode
            })

            # Assign to dynamic slot. Band-plan routing prevents quiet FM
            # repeater carriers from being misclassified into CW recorders.
            if self._is_blocklisted(peak_freq):
                continue
            if slot_mode == "ACARS":
                self.tb._assign_acars_slot(int(round(peak_freq)))
            elif slot_mode == "FM":
                if 162_390_000 <= peak_freq <= 162_560_000:
                    continue  # handled on the weather channel raster above
                # Keep the observed peak in detections. Tune the recorder to
                # the calling channel so both sidebands use a single slot.
                channel = fm_recording_frequency(peak_freq, FM_RECORD_BANDS, fm_channels)
                if channel is None or channel in fm_channels or self._is_blocklisted(channel):
                    continue
                if (FIXED_MONITOR_ENABLED and center_hz == DWELL_CENTER
                        and abs(channel - self.tb.fixed_freq) <= DYN_SLOT_FREQ_TOLERANCE_HZ):
                    continue
                if self._fm_waiting(channel, peak_freq, peak_power - noise_floor):
                    continue
                fm_channels.add(channel)
                # Seed the gate with the surrounding passband, excluding
                # the signal itself. Keep data and reserved paths independent.
                floor = fm_floor
                if not fm_data_channel(channel):
                    a, b, c, d = np.searchsorted(freqs, [channel - 40000, channel - 12000,
                                                         channel + 12000, channel + 40000])
                    neighbors = np.concatenate((power_db[a:b], power_db[c:d]))
                    if len(neighbors) >= 16:
                        floor += max(0.0, float(np.median(neighbors)) - noise_floor)
                self.tb._assign_fm_slot(channel, floor)
            elif slot_mode == "CW":
                # The noise floor on a wide HF sweep can vary substantially
                # across the passband. Reject broadband humps and avoid seeding
                # the narrow gate from a distant quiet part of the spectrum.
                local = power_db[max(0, peak_idx - 48):peak_idx + 49]
                nearby = float(np.median(local))
                if peak_power >= nearby + ENERGY_THRESH:
                    self.tb._assign_cw_slot(int(round(peak_freq)),
                                            cw_floor + max(0.0, nearby - noise_floor))

        self.detections = detections
        self._write_detections()

    def _write_detections(self):
        # Faster local polling must not multiply writes to the shared volume.
        now = time.monotonic()
        if now - getattr(self, "_last_publish", -1) < 1.0:
            return
        self._last_publish = now
        out = {
            "source": "unified_sdr",
            "capture_id": CAPTURE_ID,
            "source_sdr": CAPTURE_SOURCE,
            "device_serial": CAPTURE_DEVICE_SERIAL,
            "sample_rate": SAMPLE_RATE,
            "center_freq_hz": self.tb.get_center_hz(),
            "timestamp": time.time(),
            "detections": self.detections
        }
        self.status_writer.publish(
            os.path.join(DET_DIR, f"detections_{CAPTURE_ID}.json"), out)

# ---------------------------------------------------------------------------
# Scan scheduler (background thread)
# ---------------------------------------------------------------------------
class ScanScheduler(threading.Thread):
    def __init__(self, tb):
        super().__init__(daemon=True)
        self.tb = tb

    def run(self):
        while True:
            # Dwell on primary band
            time.sleep(DWELL_SEC)

            if not SCAN_CENTERS:
                continue

            # Scan secondary bands
            for center in SCAN_CENTERS:
                print(f"[SCAN] Retuning to {center/1e6:.1f} MHz", flush=True)
                self.tb.retune(center)
                time.sleep(float(SCAN_DURATIONS.get(str(center), SCAN_SEC)))

            print(f"[SCAN] Returning to {DWELL_CENTER/1e6:.1f} MHz", flush=True)
            self.tb.retune(DWELL_CENTER)

# ---------------------------------------------------------------------------
# Adaptive RF squelch (background thread)
# ---------------------------------------------------------------------------
class AutoSquelch(threading.Thread):
    """Hold each FM channel's RF squelch a fixed margin above its measured noise floor.

    The floor estimate follows level drops immediately and rises slowly
    (AUTO_SQUELCH_RISE_DB per interval) while the channel is idle; it never
    rises during a recording, so a long transmission cannot drag the
    threshold up into itself. A steady spur becomes its channel's "floor",
    which keeps the squelch shut on it — only power rising above the steady
    state opens the gate.
    """

    def __init__(self, tb):
        super().__init__(daemon=True)
        self.tb = tb
        self._last_log = 0.0

    def _update(self, name, probe, squelch, recorder, state):
        level = 10.0 * math.log10(probe.level() + 1e-30)
        floor = state.get("floor")
        if floor is None:
            # Establish the floor from a real settled measurement.  Starting
            # from a guessed, quieter floor can open every newly assigned
            # channel on receiver noise.  Because active recorders freeze
            # their floor, that false open then cannot self-correct until
            # several max-duration rollovers have elapsed.
            floor = level
        elif level < floor:
            floor = level
        elif (recorder.state != SquelchRecorder.RECORDING
              or recorder.consecutive_rollovers > 0):
            # Rise while idle — and also during a recording that has already
            # hit max duration: a carrier that never drops is a spur, and
            # keeping the floor frozen under it would deadlock the channel
            # open forever (the floor could never learn the spur level).
            floor = min(floor + AUTO_SQUELCH_RISE_DB, level)
        state["floor"] = floor
        thr = min(max(floor + AUTO_SQUELCH_MARGIN_DB, AUTO_SQUELCH_MIN_DB),
                  AUTO_SQUELCH_MAX_DB)
        if state.get("thr") != thr:
            squelch.set_threshold(thr)
            state["thr"] = thr
        return f"{name} lvl={level:.1f} floor={floor:.1f} thr={thr:.1f}"

    def run(self):
        time.sleep(5)  # let the flowgraph settle
        while True:
            try:
                with self.tb._tune_lock:
                    lines = []
                    if (FIXED_MONITOR_ENABLED and self.tb.get_center_hz() == DWELL_CENTER
                            and time.time() >= self.tb.settle_until and self.tb.fixed_sq_state):
                        lines.append(self._update(
                            f"{self.tb.fixed_freq/1e6:.4f}", self.tb.probe_fixed,
                            self.tb.rf_squelch_fixed, self.tb.rec_fixed,
                            self.tb.fixed_sq_state))
                    for slot in self.tb.dyn_fm + self.tb.dyn_cw:
                        if slot["freq"] is None:
                            continue
                        lines.append(self._update(
                            f"{slot['freq']/1e6:.4f}", slot["probe"],
                            slot["rf_squelch"], slot["recorder"],
                            slot["sq_state"]))
                    if time.time() - self._last_log >= AUTO_SQUELCH_LOG_SEC:
                        print(f"[SQL] {' | '.join(lines)}", flush=True)
                        self._last_log = time.time()
            except Exception as e:
                print(f"[SQL] Error: {e}", flush=True)
            time.sleep(AUTO_SQUELCH_INTERVAL)

# ---------------------------------------------------------------------------
# Satellite pass windows (background thread)
# ---------------------------------------------------------------------------
class SatWindowMonitor(threading.Thread):
    """Arm an FM slot on satellite downlinks during predicted passes.

    The API indexer writes /data/detections/sat_windows.json (sgp4 pass
    prediction). During an active window whose downlink falls inside this
    capture's span, keep a dynamic FM slot assigned to it — bypassing the
    FFT detector and band-plan routing, since a pass is expected signal.
    The adaptive squelch still gates actual recording, so a silent pass
    costs nothing.
    """

    WINDOWS_PATH = os.path.join(DET_DIR, "sat_windows.json")

    def __init__(self, tb):
        super().__init__(daemon=True)
        self.tb = tb
        self._active: set[int] = set()

    def _in_span(self, freq_hz: int) -> bool:
        center = self.tb.get_center_hz()
        return abs(freq_hz - center) < (SAMPLE_RATE / 2) * 0.95

    def run(self):
        time.sleep(10)
        while True:
            try:
                self._tick()
            except Exception as e:
                print(f"[SAT] Error: {e}", flush=True)
            time.sleep(30)

    def _tick(self):
        try:
            with open(self.WINDOWS_PATH) as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        # Never hold the tuning lock across a shared filesystem read.
        # A stalled prediction must not block FFT sampling or the scanner.
        with self.tb._tune_lock:
            if time.time() >= self.tb.settle_until:
                self._apply_windows(data)

    def _apply_windows(self, data):
        now = time.time()
        current: set[int] = set()
        for w in data.get("windows", []):
            freq = int(w.get("freq_hz", 0))
            if not freq or not self._in_span(freq) or not in_frequency_ranges(freq, FM_RECORD_BANDS):
                continue
            if w.get("start_epoch", 0) <= now <= w.get("end_epoch", 0):
                current.add(freq)
                if freq not in self._active:
                    print(f"[SAT] {w.get('satellite')} pass — arming "
                          f"{freq/1e6:.4f} MHz ({w.get('mode')}, "
                          f"max el {w.get('max_elevation')}°)", flush=True)
                # (Re)assign refreshes assigned_at so slot recycling never
                # takes the slot away mid-pass.
                self.tb._assign_fm_slot(freq)
        for freq in self._active - current:
            print(f"[SAT] pass over — releasing {freq/1e6:.4f} MHz", flush=True)
        self._active = current

# ---------------------------------------------------------------------------
# RF power monitor (background thread — logs noise floor for squelch tuning)
# ---------------------------------------------------------------------------
class RFPowerMonitor(threading.Thread):
    def __init__(self, tb, workers, status_writer):
        super().__init__(daemon=True)
        self.tb = tb
        self.workers = workers
        self.status_writer = status_writer

    def run(self):
        time.sleep(3)  # let flowgraph settle
        while True:
            try:
                sample_timestamp, sample_age, error = self.tb.capture_health.snapshot(self.workers)
                if error:
                    print(f"[HEALTH] {error}; exiting for receiver restart", flush=True)
                    # Only the local copy: touching the shared one could block
                    # this exit on a storage stall, and it goes stale by itself.
                    try:
                        os.remove(LOCAL_HEARTBEAT_PATH)
                    except FileNotFoundError:
                        pass
                    os._exit(1)
                heartbeat = {
                    "capture_id": CAPTURE_ID,
                    "timestamp": sample_timestamp,
                    "sample_age_sec": sample_age,
                    "center_freq_hz": self.tb.get_center_hz(),
                    "fixed_monitor_hz": self.tb.fixed_freq,
                }
                write_json(LOCAL_HEARTBEAT_PATH, heartbeat)
                if AUDIO_SPOOL:
                    heartbeat["voice_attempts"] = {
                        key: sum(rec.voice_outcomes[key] for rec in self.tb.all_recorders)
                        for key in ("queued", "short", "noise", "failed")
                    }
                    with AUDIO_SPOOL.lock:
                        heartbeat["recent_cw"] = list(AUDIO_SPOOL.recent_cw)
                self.status_writer.publish(HEARTBEAT_PATH, heartbeat)
                print(f"[HEARTBEAT] {CAPTURE_ID} center={self.tb.get_center_hz()/1e6:.3f} MHz", flush=True)
            except Exception as e:
                print(f"[HEARTBEAT] error: {e}", flush=True)
            time.sleep(5)

# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------
def main():
    global AUDIO_SPOOL
    if SPOOL_ROOT:
        AUDIO_SPOOL = AudioSpool(SPOOL_ROOT, (VOICE_DIR, CW_DIR, PAGER_DIR),
                                 int(os.getenv("AUDIO_SPOOL_MIB", "256")) * 1024**2)
        AUDIO_SPOOL.start()
    print("=" * 60, flush=True)
    print("  Unified SDR Flowgraph", flush=True)
    print(f"  Scan plan:       {sorted(SCAN_PLAN)}", flush=True)
    print(f"  Capture ID:      {CAPTURE_ID}", flush=True)
    print(f"  Primary center: {DWELL_CENTER/1e6:.3f} MHz", flush=True)
    print(f"  Sample rate:    {SAMPLE_RATE/1e6:.1f} MS/s", flush=True)
    print(f"  Fixed monitor:  {FIXED_MONITOR_HZ/1e6:.3f} MHz (NBFM)", flush=True)
    print(f"  Dynamic FM:     {NUM_DYN_FM} slots", flush=True)
    print(f"  Dynamic CW:     {NUM_DYN_CW} slots", flush=True)
    print(f"  Dynamic ACARS:  {NUM_DYN_ACARS} slots (AM envelope)", flush=True)
    print(f"  Slot tolerance: {DYN_SLOT_FREQ_TOLERANCE_HZ} Hz", flush=True)
    print(f"  FM bands:       {FM_RECORD_BANDS}", flush=True)
    print(f"  CW bands:       {CW_RECORD_BANDS}", flush=True)
    print(f"  RF squelch:     {RF_SQUELCH_DB} dB "
          f"({'auto: floor+' + str(AUTO_SQUELCH_MARGIN_DB) + ' dB' if AUTO_SQUELCH else 'static'})", flush=True)
    print(f"  Scan centers:   {[f'{c/1e6:.1f}' for c in SCAN_CENTERS]} MHz", flush=True)
    print("=" * 60, flush=True)

    # /dev/shm outlives a container restart, so drop the previous run's heartbeat.
    try:
        os.remove(LOCAL_HEARTBEAT_PATH)
    except FileNotFoundError:
        pass

    tb = UnifiedSDR()

    tb.start()
    print("[MAIN] Flowgraph running — starting detector threads", flush=True)

    threading.Thread(target=clean_up_after_crash, daemon=True).start()
    status_writer = SharedStatusWriter()
    status_writer.start()

    fft_det = FFTDetector(tb, status_writer)
    fft_det.start()

    scanner = ScanScheduler(tb)
    scanner.start()

    workers = [fft_det, scanner, status_writer]
    if AUDIO_SPOOL:
        workers.extend(AUDIO_SPOOL.workers)
    rf_mon = RFPowerMonitor(tb, workers, status_writer)
    rf_mon.start()

    if AUTO_SQUELCH:
        auto_squelch = AutoSquelch(tb)
        auto_squelch.start()

    sat_monitor = SatWindowMonitor(tb)
    sat_monitor.start()

    wait_for_capture(tb)


def wait_for_capture(tb):
    try:
        tb.wait()
    except KeyboardInterrupt:
        print("[MAIN] Shutting down...", flush=True)
        tb.stop()
        tb.wait()
    # A peer disconnect also ends the scheduler. Finalize usable clips
    # locally so the next container can publish them from the same spool.
    tb.close_all_recordings()


if __name__ == "__main__":
    try:
        main()
        print("[MAIN] Flowgraph exited; letting container restart", flush=True)
        sys.exit(1)
    except KeyboardInterrupt:
        print("[MAIN] Interrupted; exiting", flush=True)
    except Exception as e:
        print(f"[MAIN] Fatal error: {e}; exiting for container restart", flush=True)
        sys.exit(1)
