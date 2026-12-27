#!/usr/bin/env python3
"""HF SSTV decoder — connects to RX888 via SoapyRemote, tunes to HF SSTV frequencies,
USB-demodulates the audio, and decodes images with slowrx-cli.

NOTE: The RX888 SoapyRemote server (rx888-soapy) only allows one client at a time.
Scale openwebrxplus to 0 before running this pod at replicas > 0:
  kubectl scale deploy openwebrxplus -n sdr-research --replicas=0
  kubectl scale deploy sstv-hf-decoder -n sdr-research --replicas=1

HF SSTV frequencies (USB mode):
  14.230 MHz — 20m (most active worldwide)
  21.340 MHz — 15m
  28.680 MHz — 10m
   7.171 MHz — 40m (less common)
"""

import os
import sys
import tempfile
import time
import wave
from importlib import import_module

import numpy as np
from scipy import signal as sp_signal

# ── Config ────────────────────────────────────────────────────────────────────
SOAPY_REMOTE  = os.getenv("SOAPY_REMOTE_RX888",
                           "rx888-soapy.sdr-research.svc.cluster.local:55132")
OUTPUT_DIR    = os.getenv("SSTV_OUTPUT_DIR", "/data/images/sstv")
SAMPLE_RATE   = int(os.getenv("HF_SAMPLE_RATE",   "2048000"))   # 2 MSPS from RX888
AUDIO_RATE    = int(os.getenv("HF_AUDIO_RATE",     "16000"))     # 2048000/128 = 16000 Hz
DWELL_SEC     = int(os.getenv("HF_DWELL_SEC",      "120"))       # seconds per frequency
GAIN          = float(os.getenv("HF_GAIN",          "20"))

HF_SSTV_FREQS: list[int] = [
    int(x) for x in
    os.getenv("HF_SSTV_FREQS",
              "14230000,21340000,28680000,7171000").split(",")
]


def capture_baseband(sdr, stream) -> np.ndarray:
    """Filter and decimate complex samples before buffering a full dwell."""
    import SoapySDR

    # Keep the filter state and sample phase across short reads. At 2.048
    # MS/s a 120 s dwell requires 1.83 GiB of CF32 before any FFT workspace.
    # At 16 kHz the same complex baseband fits in 15 MiB.
    if AUDIO_RATE <= 6000 or SAMPLE_RATE < AUDIO_RATE or SAMPLE_RATE % AUDIO_RATE:
        raise ValueError("HF_AUDIO_RATE must exceed 6000 and divide HF_SAMPLE_RATE")
    stride = SAMPLE_RATE // AUDIO_RATE
    sos = sp_signal.butter(8, 3000, fs=SAMPLE_RATE, output="sos")
    state = np.zeros((len(sos), 2), dtype=np.complex128)
    baseband = np.empty(AUDIO_RATE * DWELL_SEC, dtype=np.complex64)
    buf = np.empty(65536, dtype=np.complex64)
    total = 0
    written = 0
    target = SAMPLE_RATE * DWELL_SEC
    deadline = time.monotonic() + DWELL_SEC + 15
    while total < target:
        if time.monotonic() >= deadline:
            raise TimeoutError(f"HF capture stalled at {total}/{target} samples")
        result = sdr.readStream(stream, [buf], min(len(buf), target - total), timeoutUs=1_000_000)
        if result.ret == SoapySDR.SOAPY_SDR_TIMEOUT:
            continue
        if result.ret <= 0:
            raise RuntimeError(f"HF readStream failed: {result.ret}")
        filtered, state = sp_signal.sosfilt(sos, buf[:result.ret], zi=state)
        chunk = filtered[(-total) % stride::stride]
        baseband[written:written + len(chunk)] = chunk
        written += len(chunk)
        total += result.ret
    return baseband


def usb_demod(baseband: np.ndarray) -> np.ndarray:
    """Keep only the positive 300–3000 Hz sideband at audio sample rate."""
    spectrum = np.fft.fft(baseband)
    spectrum[:300 * len(baseband) // AUDIO_RATE] = 0
    spectrum[3000 * len(baseband) // AUDIO_RATE + 1:] = 0
    return np.fft.ifft(spectrum).real.astype(np.float32)


def write_wav(audio: np.ndarray, path: str, rate: int) -> None:
    # Normalise and write 16-bit PCM WAV
    peak = np.max(np.abs(audio))
    if peak > 0:
        audio = audio / peak * 0.9
    pcm = (audio * 32767).astype(np.int16)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm.tobytes())


def collect_and_decode(sdr, freq_hz: int) -> None:
    import SoapySDR

    print(f"[SSTV-HF] Tuning to {freq_hz/1e6:.3f} MHz for {DWELL_SEC}s", flush=True)
    sdr.setFrequency(SoapySDR.SOAPY_SDR_RX, 0, freq_hz)
    time.sleep(0.5)  # PLL settle

    started = int(time.time())
    rx_stream = sdr.setupStream(SoapySDR.SOAPY_SDR_RX, SoapySDR.SOAPY_SDR_CF32)
    try:
        status = sdr.activateStream(rx_stream)
        if status:
            raise RuntimeError(f"HF activateStream failed: {status}")
        try:
            baseband = capture_baseband(sdr, rx_stream)
        finally:
            sdr.deactivateStream(rx_stream)
    finally:
        sdr.closeStream(rx_stream)

    with tempfile.TemporaryDirectory() as tmp:
        wav_path = os.path.join(tmp, f"{freq_hz}_{started}.wav")
        write_wav(usb_demod(baseband), wav_path, AUDIO_RATE)
        # Both entrypoints ship together. Use the watcher's 44.1 kHz
        # conversion, timeout and atomic PNG publication for direct HF too.
        import_module("sstv-entrypoint").decode_wav(wav_path, freq_hz, "HF")


def main() -> None:
    try:
        import SoapySDR
    except ImportError:
        print("[SSTV-HF] python3-soapysdr not available — exiting", flush=True)
        sys.exit(1)

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    print("[SSTV-HF] HF SSTV decoder started", flush=True)
    print(f"[SSTV-HF] Remote: {SOAPY_REMOTE}", flush=True)
    print(f"[SSTV-HF] Freqs:  {[f'{f/1e6:.3f} MHz' for f in HF_SSTV_FREQS]}", flush=True)

    while True:
        try:
            sdr = SoapySDR.Device({
                "driver": "remote",
                "remote": f"tcp://{SOAPY_REMOTE}",
                "remote:driver": "SDDC",
            })
            sdr.setSampleRate(SoapySDR.SOAPY_SDR_RX, 0, SAMPLE_RATE)
            sdr.setGain(SoapySDR.SOAPY_SDR_RX, 0, GAIN)
            print(f"[SSTV-HF] Connected to {SOAPY_REMOTE}", flush=True)

            while True:
                for freq in HF_SSTV_FREQS:
                    collect_and_decode(sdr, freq)

        except KeyboardInterrupt:
            break
        except Exception as e:
            sdr = None  # Release the single-client device before reconnecting.
            print(f"[SSTV-HF] Error: {e} — retrying in 30s", flush=True)
            time.sleep(30)


if __name__ == "__main__":
    main()
