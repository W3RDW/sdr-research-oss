#!/usr/bin/env python3
"""SSTV decoder — watches WAV files from one or more capture pipelines and
decodes SSTV transmissions to PNG images.

The dedicated SSTV inbox can be on either the main or HF volume. The
legacy voice inbox is shared with the API cleanup job. Take a private
snapshot before decoding and publish only complete PNGs, named
sstv_{freq_hz}_{capture_epoch_seconds}.png for the API indexer.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import time
import wave
from math import gcd
from pathlib import Path
from stat import S_ISREG

import numpy as np
from PIL import Image, UnidentifiedImageError
from scipy.signal import resample_poly

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

# Comma-separated list of directories to watch. Defaults preserve the old
# single-dir AUDIO_DIR if AUDIO_DIRS is not set.
AUDIO_DIRS = [
    d.strip()
    for d in os.getenv(
        "AUDIO_DIRS",
        os.getenv("AUDIO_DIR", "/data/audio/sstv,/data/audio/voice"),
    ).split(",")
    if d.strip()
]

OUTPUT_DIR  = os.getenv("SSTV_OUTPUT_DIR", "/data/images/sstv")
POLL_SEC    = int(os.getenv("POLL_INTERVAL_SEC", "5"))

# Unified SDR renames finished .part files. Some other producers still
# copy in place. Apply the same age rule on a nested HF volume.
DEFAULT_MIN_AGE = int(os.getenv("MIN_FILE_AGE_SEC", "8"))
DIR_MIN_AGE: dict[str, int] = {
    "sstv": int(os.getenv("MIN_FILE_AGE_SEC_SSTV", "1")),
    "voice": int(os.getenv("MIN_FILE_AGE_SEC_VOICE", os.getenv("MIN_FILE_AGE_SEC", "0"))),
}

# Skip files older than this at scan time. Without a cutoff, every restart
# re-tries the full on-disk backlog (tens of thousands of voice WAVs), which
# re-invokes slowrx-cli on files that already failed once and drives the pod
# OOM. 0 disables the cutoff.
MAX_FILE_AGE_SEC = int(os.getenv("MAX_FILE_AGE_SEC", "172800"))  # 48h

# Keep the ISS passband clear of the adjacent 145.825 MHz APRS channel.
# HF WAV producers use exact dial frequencies, independent of mount point.
SSTV_RANGES: list[tuple[int, int, str]] = [
    (144_475_000, 144_525_000, "2m"),
    (145_790_000, 145_810_000, "ISS"),
    (432_075_000, 432_125_000, "70cm"),
    (7_171_000, 7_171_000, "40m"),
    (14_230_000, 14_230_000, "20m"),
    (21_340_000, 21_340_000, "15m"),
    (28_680_000, 28_680_000, "10m"),
]

# Extra ranges from env: "lo:hi:label,lo:hi:label,..."
_extra_raw = os.getenv("EXTRA_SSTV_RANGES", "").strip()
if _extra_raw:
    for entry in _extra_raw.split(","):
        parts = entry.strip().split(":")
        if len(parts) == 3:
            try:
                SSTV_RANGES.append((int(parts[0]), int(parts[1]), parts[2]))
            except ValueError:
                pass


# Recognize replacement files even when copy2 preserves their mtime.
_seen: dict[str, tuple[int, int, int]] = {}
_CAPTURE = re.compile(r"(\d+)_(\d+)(?:_.*)?\.wav", re.IGNORECASE)

# Snapshots dir — sstv-decoder copies candidate WAVs here before processing
# so it can win the race against the voice cleanup pipeline.
_SNAPSHOT_DIR = os.getenv("SSTV_SNAPSHOT_DIR", "/tmp/sstv-snapshots")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def classify(freq_hz: int) -> str | None:
    for lo, hi, label in SSTV_RANGES:
        if lo <= freq_hz <= hi:
            return label
    return None


def bmp_to_png(bmp_path: str, png_path: str) -> None:
    # Rename on the output volume. The indexer globs *.png while we write.
    with tempfile.TemporaryDirectory(dir=OUTPUT_DIR) as staging:
        partial = os.path.join(staging, "result.png")
        with Image.open(bmp_path) as img:
            img.save(partial, "PNG")
        os.replace(partial, png_path)


SLOWRX_RATE = 44100


def _prepare_audio(src: str, dst: str) -> str | None:
    """Validate producer PCM and provide mono int16 at slowrx's sample rate."""
    with wave.open(src, "rb") as wf:
        channels = wf.getnchannels()
        rate = wf.getframerate()
        frames = wf.getnframes()
        if wf.getsampwidth() != 2 or channels not in (1, 2) or rate <= 0:
            raise ValueError("expected mono/stereo PCM16")
        raw = wf.readframes(frames)
        if len(raw) != frames * channels * 2:
            raise ValueError("truncated PCM data")

    data = np.frombuffer(raw, dtype="<i2")
    if channels == 2:
        data = data.reshape(-1, 2).mean(axis=1, dtype=np.float32)
    # A squelch pop, a long quiet lead-in or a weak signal can all produce
    # high peak/RMS. Only discard silence/DC here. Let slowrx validate VIS.
    if not data.size or data.min() == data.max():
        return None
    if channels == 1 and rate == SLOWRX_RATE:
        return src
    if rate != SLOWRX_RATE:
        g = gcd(rate, SLOWRX_RATE)
        data = resample_poly(data.astype(np.float32, copy=False), SLOWRX_RATE // g, rate // g)
    with wave.open(dst, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SLOWRX_RATE)
        wf.writeframes(np.clip(data, -32768, 32767).astype("<i2").tobytes())
    return dst


def decode_wav(wav_path: str, freq_hz: int, label: str) -> bool:
    """Return True if this capture has a complete indexed-format PNG."""
    name = os.path.basename(wav_path)
    match = _CAPTURE.fullmatch(name)
    timestamp = int(match[2]) if match else int(os.path.getmtime(wav_path))
    if timestamp >= 1_000_000_000_000:
        timestamp //= 1000
    dst = os.path.join(OUTPUT_DIR, f"sstv_{freq_hz}_{timestamp}.png")
    if os.path.isfile(dst):
        return True

    with tempfile.TemporaryDirectory() as tmp:
        try:
            decode_input = _prepare_audio(wav_path, os.path.join(tmp, "resampled.wav"))
        except (wave.Error, EOFError, ValueError) as exc:
            print(f"[SSTV] Invalid WAV {name}: {exc}", flush=True)
            return False
        if decode_input is None:
            return False

        bmp_path = os.path.join(tmp, "result.bmp")
        try:
            result = subprocess.run(
                ["slowrx-cli", "-v", "-r", str(SLOWRX_RATE),
                 "-o", bmp_path, decode_input],
                check=False, capture_output=True, text=True, errors="replace", timeout=300,
            )
        except subprocess.TimeoutExpired:
            print(f"[SSTV] Timeout decoding {os.path.basename(wav_path)}", flush=True)
            return False

        if result.returncode or not os.path.exists(bmp_path):
            stderr_snip = (result.stderr or "").strip()[:120]
            stdout_snip = (result.stdout or "").strip()[:120]
            print(
                f"[SSTV] No image decoded from {os.path.basename(wav_path)} "
                f"({stderr_snip or stdout_snip or 'no slowrx output'})",
                flush=True,
            )
            return False

        try:
            bmp_to_png(bmp_path, dst)
        except UnidentifiedImageError as exc:
            print(f"[SSTV] Invalid BMP for {name}: {exc}", flush=True)
            return False
        print(f"[SSTV] Decoded {label} image → {os.path.basename(dst)}", flush=True)
        return True


def _identity(st: os.stat_result) -> tuple[int, int, int]:
    return st.st_ino, st.st_size, st.st_mtime_ns


def _scan_dir(directory: str) -> None:
    directory = os.path.normpath(directory)
    min_age = DIR_MIN_AGE.get(Path(directory).name, DEFAULT_MIN_AGE)
    try:
        entries = os.listdir(directory)
    except FileNotFoundError:
        return
    except OSError as exc:
        print(f"[SSTV] Cannot list {directory}: {exc}", flush=True)
        return

    # Remove vanished captures only after a successful listing. Ageing
    # entries out sooner than MAX_FILE_AGE_SEC re-decodes the same backlog.
    if len(_seen) >= 5000:
        present = set(entries)
        for cached in list(_seen):
            if os.path.dirname(cached) == directory and os.path.basename(cached) not in present:
                del _seen[cached]

    for fname in entries:
        match = _CAPTURE.fullmatch(fname)
        if not match:
            continue
        freq_hz = int(match[1])
        label = classify(freq_hz)
        if not label:
            continue

        path = os.path.join(directory, fname)
        try:
            st = os.stat(path, follow_symlinks=False)
            identity = _identity(st)
            if not S_ISREG(st.st_mode) or _seen.get(path) == identity:
                continue
            age = time.time() - st.st_mtime
            if age < min_age or (MAX_FILE_AGE_SEC and age > MAX_FILE_AGE_SEC):
                continue

            # Open once so voice cleanup can unlink the source during the copy.
            # Retry growing files and transient storage failures next poll.
            with tempfile.TemporaryDirectory(dir=_SNAPSHOT_DIR) as tmp:
                snapshot = os.path.join(tmp, fname)
                with open(path, "rb") as src, open(snapshot, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                    if dst.tell() != st.st_size or _identity(os.fstat(src.fileno())) != identity:
                        continue
                decode_wav(snapshot, freq_hz, label)
                _seen[path] = identity
                mark_progress()
        except FileNotFoundError as exc:
            if exc.filename != path:
                print(f"[SSTV] Error on {fname}: {exc}", flush=True)
        except Exception as exc:  # Isolate a bad capture from other files and inboxes.
            print(f"[SSTV] Error on {fname}: {exc}", flush=True)


# ---------------------------------------------------------------------------
# Main loop
# ---------------------------------------------------------------------------

def mark_progress():
    """Publish loop progress locally even on quiet bands."""
    path = os.getenv("WORKER_HEARTBEAT_PATH")
    if path and time.monotonic() - getattr(mark_progress, "last", -60) >= 10:
        mark_progress.last = time.monotonic()
        with open(path, "w") as f:
            f.write(str(time.time()))


def main() -> None:
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    os.makedirs(_SNAPSHOT_DIR, exist_ok=True)
    ranges_str = ", ".join(
        f"{lo/1e6:.3f}–{hi/1e6:.3f} MHz ({lbl})" for lo, hi, lbl in SSTV_RANGES
    )
    print("[SSTV] decoder started", flush=True)
    print(f"[SSTV] Watching: {AUDIO_DIRS}", flush=True)
    print(f"[SSTV] Ranges:   {ranges_str}", flush=True)
    print(f"[SSTV] Output:   {OUTPUT_DIR}", flush=True)

    while True:
        for d in AUDIO_DIRS:
            _scan_dir(d)
        mark_progress()
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    main()
