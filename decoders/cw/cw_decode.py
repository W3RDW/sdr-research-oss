#!/usr/bin/env python3
"""
Envelope-based Morse code decoder for SDR CW recordings.

Input:  8 kHz magnitude-envelope WAV files written by the unified SDR's CW
        slots (complex_to_mag output — raw amplitude, not a heterodyne tone).
Output: decoded text files in OUT_DIR.

Algorithm:
  1. Median-filter short blocks of WAV magnitudes and normalise to [0, 1].
  2. Threshold at THRESH_FRAC * peak → binary on/off stream.
  3. Collect runs of on/off samples; convert to millisecond durations.
  4. Estimate dit length from distribution of short on-runs.
  5. Decode dits/dahs and char/word gaps using standard 1:3:7 ratios
     with generous tolerance for QSB and variable sending speed.
"""
import json
import os
import re
import stat
import struct
import threading
import time
import wave
from pathlib import Path
from statistics import median
from uuid import uuid4

AUDIO_DIR    = "/data/audio/cw"
OUT_DIR      = "/data/text/cw"
MIN_FILE_AGE = float(os.getenv("MIN_FILE_AGE_SEC", "15"))
MIN_CW_CHARS = int(os.getenv("MIN_CW_CHARS", "2"))
THRESH_FRAC  = float(os.getenv("CW_THRESH_FRAC", "0.30"))
SLEEP_SEC    = 10

MORSE_TABLE = {
    ".-":"A",   "-...":"B", "-.-.":"C", "-..":"D",  ".":"E",
    "..-.":"F", "--.":"G",  "....":"H", "..":"I",   ".---":"J",
    "-.-":"K",  ".-..":"L", "--":"M",   "-.":"N",   "---":"O",
    ".--.":"P", "--.-":"Q", ".-.":"R",  "...":"S",  "-":"T",
    "..-":"U",  "...-":"V", ".--":"W",  "-..-":"X", "-.--":"Y",
    "--..":"Z",
    ".----":"1","..---":"2","...--":"3","....-":"4",".....":"5",
    "-....":"6","--...":"7","---..":"8","----.":"9","-----":"0",
    ".-.-.-":".", "--..--":",", "..--..":"?", ".----.":"'",
    "-.-.--":"!", "-..-.":"/", "-.--.-":")", ".-...":"&",
    "---...":":", "-.-.-.":";", "-...-":"=", ".-.-.":"+",
    "-....-":"-", "..--.-":"_", ".-..-.":'"', "...-..-":"$",
    ".--.-.":"@", "...---...":"SOS",
}

def load_samples(path):
    """Return a peak-normalised envelope and its effective sample rate."""
    with wave.open(os.fspath(path), "rb") as wf:
        n = wf.getnframes()
        nchan = wf.getnchannels()
        sampw = wf.getsampwidth()
        rate = wf.getframerate()
        raw = wf.readframes(n)

    if not n or rate <= 0 or len(raw) != n * nchan * sampw:
        raise wave.Error("empty or incomplete CW recording")

    # The recorder writes 16-bit PCM. For other PCM depths, only 8-bit
    # samples are unsigned. Retain the first channel as before.
    if sampw == 1:
        vals = [v - 128 for v in raw[::nchan]]
    elif sampw == 3:
        vals = [
            int.from_bytes(raw[i:i + 3], "little", signed=True)
            for i in range(0, len(raw), 3 * nchan)
        ]
    else:
        fmt = {2: "h", 4: "i"}[sampw]
        vals = struct.unpack(f"<{n * nchan}{fmt}", raw)[::nchan]

    # A single impulse can set the threshold above the entire signal, and
    # brief dips split dashes. A 2 ms median block is 1/10 of a 60 WPM dit.
    width = max(1, round(rate / 500))
    envelope = [
        median(map(abs, vals[i:i + width]))
        for i in range(0, len(vals) - width + 1, width)
    ]
    peak = max(envelope, default=0)
    if not peak:
        return [], rate / width
    return [v / peak for v in envelope], rate / width

def get_runs(samples, threshold, rate=8000):
    """Return (is_on, duration_ms) runs at the given sample rate."""
    if not samples:
        return []
    ms_per = 1000.0 / rate
    runs, curr, count = [], samples[0] >= threshold, 1
    for s in samples[1:]:
        on = s >= threshold
        if on == curr:
            count += 1
        else:
            runs.append((curr, count * ms_per))
            curr, count = on, 1
    runs.append((curr, count * ms_per))
    return runs

def estimate_dit_ms(runs):
    on_durs = sorted(d for is_on, d in runs if is_on and d > 5)
    if len(on_durs) < 3:
        return None
    # The shorter half can include dashes (CQ has five dashes and only three
    # dots). Separate the two duration clusters instead of averaging them.
    dot, dash = on_durs[0], on_durs[-1]
    for _ in range(8):
        boundary = (dot + dash) / 2
        short = [d for d in on_durs if d <= boundary]
        long = [d for d in on_durs if d > boundary]
        if not short or not long:
            break
        dot, dash = sum(short) / len(short), sum(long) / len(long)
    dit = dot if dash >= dot * 1.8 else sum(on_durs) / len(on_durs)
    # Outside the supported 4-60 WPM range, crackles must not be coerced into
    # human Morse timing. Live interference produced 5-8 ms key fragments.
    return dit if 20.0 <= dit <= 300.0 else None

def decode_runs(runs, dit_ms):
    DAH_THRESH  = dit_ms * 2.0
    CHAR_THRESH = dit_ms * 2.5
    WORD_THRESH = dit_ms * 6.0
    chars, cur, need_space = [], [], False
    for is_on, dur in runs:
        if is_on:
            if need_space:
                chars.append(" ")
                need_space = False
            cur.append("." if dur < DAH_THRESH else "-")
        else:
            if dur >= WORD_THRESH:
                code = "".join(cur)
                if code in MORSE_TABLE:
                    chars.append(MORSE_TABLE[code])
                cur, need_space = [], True
            elif dur >= CHAR_THRESH:
                code = "".join(cur)
                if code in MORSE_TABLE:
                    chars.append(MORSE_TABLE[code])
                cur = []
    if cur:
        code = "".join(cur)
        if code in MORSE_TABLE:
            chars.append(MORSE_TABLE[code])
    return "".join(chars).strip()

def decode_file(wav_path):
    samples, rate = load_samples(wav_path)
    if not samples:
        return None
    runs   = get_runs(samples, THRESH_FRAC, rate)
    dit_ms = estimate_dit_ms(runs)
    if dit_ms is None:
        return None
    text  = decode_runs(runs, dit_ms)
    alnum = sum(1 for c in text if c.isalnum())
    return text if alnum >= MIN_CW_CHARS else None

def process_file(wav, out):
    before = wav.stat(follow_symlinks=False)
    if not stat.S_ISREG(before.st_mode):
        return False
    if time.time() - before.st_mtime < MIN_FILE_AGE:
        return
    try:
        cached = out.stat()
    except FileNotFoundError:
        pass
    else:
        # The API touches a CW WAV to request a fresh decode.
        if cached.st_size and cached.st_mtime_ns >= before.st_mtime_ns:
            return True

    # Only a completed decode may publish a negative result. Read or write
    # errors leave the file eligible for the next scan.
    text = decode_file(wav)
    result = "[no decodable cw]" if text is None else text
    tmp = out.with_suffix(f".{uuid4().hex}.tmp")
    try:
        tmp.write_text(result + "\n", encoding="utf-8")
        after = wav.stat()
        if (
            not os.path.samestat(before, after)
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
        ):
            print(f"Recording changed during decode, retrying {wav.name}", flush=True)
            return
        os.replace(tmp, out)
    finally:
        tmp.unlink(missing_ok=True)
    print(f"Completed CW decode (characters={len(text or '')})", flush=True)
    return True


_recheck_offset = 0
_RECHECK_BATCH = 64
_RECENT_SECONDS = 3600
# Keep a bounded cache of confirmed recent results. They still participate
# in rotating checks for manual retries, without two stats per file per poll.
_checked = {}
_CACHE_LIMIT = 4096


def _recent(name, cutoff):
    # Names from the receiver end in an epoch. Check other producers and
    # synthetic fixtures normally when the capture time is unknown.
    try:
        return int(name.rsplit("_", 1)[1]) >= cutoff
    except (IndexError, ValueError):
        return True


_active = set()
_claim = threading.Lock()


def _try_decode(name, out_dir):
    # A slow directory walk must not hold up delivery notifications. Only
    # one thread may decode or publish a given file, including a manual retry.
    with _claim:
        if name in _active:
            return
        _active.add(name)
    try:
        _decode_claimed(name, out_dir)
    finally:
        with _claim:
            _active.remove(name)


def _decode_claimed(name, out_dir):
    try:
        complete = process_file(Path(AUDIO_DIR) / (name + ".wav"), out_dir / (name + ".txt"))
        with _claim:
            if complete:
                if len(_checked) >= _CACHE_LIMIT and name not in _checked:
                    _checked.pop(next(iter(_checked)))
                _checked[name] = True
            else:
                _checked.pop(name, None)
        mark_progress()
    except Exception as exc:
        with _claim:
            _checked.pop(name, None)
        print(f"Retrying {name}.wav next scan: {type(exc).__name__}", flush=True)


def scan_once():
    global _recheck_offset
    out_dir = Path(OUT_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    # A text directory may have far more entries than the surviving audio.
    # Never enumerate it. process_file checks just the matching sidecar.
    # Stream recent WAVs even if the next NFS directory page stalls. Bound
    # historical stat calls and rotate through old files for delayed delivery,
    # missing transcripts and explicit re-decodes. Keep memory use bounded.
    cutoff = time.time() - _RECENT_SECONDS
    older = 0
    batch = []
    with os.scandir(AUDIO_DIR) as entries:
        for index, entry in enumerate(entries, 1):
            if index % 64 == 0:
                mark_progress()
            if not entry.name.endswith(".wav"):
                continue
            name = entry.name[:-4]
            if name not in _checked and _recent(name, cutoff):
                _try_decode(name, out_dir)
            else:
                if older >= _recheck_offset and len(batch) < _RECHECK_BATCH:
                    batch.append(name)
                older += 1
    for name in batch:
        _try_decode(name, out_dir)
    _recheck_offset += len(batch)
    if _recheck_offset >= older:
        _recheck_offset = 0


def _cw_announcements(directory, sources, now):
    """Read bounded hints for finalized clips. A missing source requires archive fallback."""
    names = []
    healthy = bool(sources)
    for source in sources:
        try:
            with (Path(directory) / f"sdr_heartbeat_{source}.json").open("rb") as stream:
                beat = json.loads(stream.read(8192))
            if (not isinstance(beat, dict) or beat.get("capture_id") != source
                    or not isinstance(beat.get("recent_cw"), list)
                    or not 0 <= now - float(beat["timestamp"]) <= 60):
                healthy = False
                continue
            for name in reversed(beat["recent_cw"][-96:]):
                if isinstance(name, str) and re.fullmatch(r"cw_[0-9]{1,10}_[0-9]{10}\.wav", name):
                    names.append(name)
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            healthy = False
    return list(dict.fromkeys(names)), healthy


def _scan_announced(sources):
    names, healthy = _cw_announcements("/data/detections", sources, time.time())
    out = Path(OUT_DIR)
    for filename in names:
        name = filename[:-4]
        if name not in _checked:
            _try_decode(name, out)
    return healthy


def _archive_scan():
    try:
        scan_once()
    except Exception as exc:
        print(f"CW archive scan deferred: {type(exc).__name__} errno={getattr(exc, 'errno', None)}", flush=True)


def mark_progress():
    """Publish loop progress locally even on quiet bands."""
    path = os.getenv("WORKER_HEARTBEAT_PATH")
    if path and time.monotonic() - getattr(mark_progress, "last", -60) >= 10:
        mark_progress.last = time.monotonic()
        with open(path, "w") as f:
            f.write(str(time.time()))


class ArchiveReader:
    """Use direct delivery hints while an archive walk runs or cools down."""
    def __init__(self):
        self.started = time.monotonic()
        self.finished = None
        self.thread = None

    def poll(self, fresh):
        now = time.monotonic()
        if self.thread is not None:
            if self.thread.is_alive():
                return
            self.finished = now
            self.thread = None
        if self.finished is None:
            if fresh and now - self.started < 300:
                return
        elif now - self.finished < (1800 if fresh else 60):
            return
        self.thread = threading.Thread(target=_archive_scan, daemon=True)
        self.thread.start()


def main():
    print(f"CW decoder started — watching {AUDIO_DIR}", flush=True)
    sources = [s for s in os.getenv("CW_CAPTURE_IDS", "").split(",")
               if re.fullmatch(r"[A-Za-z0-9_-]+", s)]
    archive = ArchiveReader()
    next_check = 0.0
    while True:
        try:
            if not sources:
                scan_once()
            else:
                # A local heartbeat must not hide a broken output mount.
                if time.monotonic() >= next_check:
                    Path(OUT_DIR).mkdir(parents=True, exist_ok=True)
                    Path(OUT_DIR).stat()
                    next_check = time.monotonic() + 60
                archive.poll(_scan_announced(sources))
            mark_progress()
        except Exception as exc:
            print(f"Loop error: {exc}", flush=True)
        time.sleep(5 if sources else SLEEP_SEC)


if __name__ == "__main__":
    main()
