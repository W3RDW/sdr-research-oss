"""Exercise the real GNU Radio SSB path with local, synthetic complex samples."""

import sys
import tempfile
import wave
import json
from pathlib import Path

import numpy as np
from gnuradio import blocks, gr

source = Path(sys.argv[1])
sys.path.insert(0, str(source.parent))
rate = 240000

with tempfile.TemporaryDirectory() as directory:
    ns = {"__name__": "test_sideband"}
    exec(compile(source.read_text().replace('"/data/', '"' + directory + '/'),
                 str(source), "exec"), ns)
    ns.update(SAMPLE_RATE=rate, SCAN_PLAN={"SSB_DIALS": {
        "7300000": [7268000, "LSB"], "14250000": [14325000, "USB"]}})
    for center, sign, dial in ((7300000, -1, 7268000), (14250000, 1, 14325000)):
        for kind in ("noise", "carrier", "opposite", "speech"):
            tb = gr.top_block()
            n = 2 * rate
            rng = np.random.default_rng(45)
            t = np.arange(n) / rate
            # The keyed test sweeps four audio pitches. The other sideband
            # carries an even stronger interferer, which must be rejected.
            offset = dial - center
            samples = 0.001 * (rng.normal(size=n) + 1j * rng.normal(size=n))
            if kind in ("opposite", "speech"):
                samples += 0.15 * np.exp(2j * np.pi * (offset - sign * 900) * t)
            if kind in ("carrier", "speech"):
                pitch = 600 if kind == "carrier" else 600 + 400 * ((np.arange(n) // (rate // 4)) % 4)
                samples += 0.03 * np.exp(2j * np.pi * (offset + sign * pitch) * t)
            tb.src = blocks.vector_source_c(samples.astype(np.complex64).tolist(), False)
            monitor = ns["SidebandMonitor"](tb)
            bins = np.linspace(center - rate/2, center + rate/2, 4096, endpoint=False)
            monitor.arm(center, bins, np.full(len(bins), 2e-6), 1.0)
            assert monitor.armed
            monitor.rec.set_inhibit(0)  # offline source runs faster than real time
            tb.run()
            monitor.deactivate()
            assert not monitor.armed
            outputs = list(Path(directory, "audio/voice").glob("*.wav"))
            if kind != "speech":
                assert not outputs, (kind, outputs)
                continue
            assert len(outputs) == 1 and outputs[0].name.startswith(str(dial) + "_"), outputs
            meta = json.loads(outputs[0].with_suffix(".capture.json").read_text())
            assert meta["modulation"] == ("USB" if sign == 1 else "LSB")
            assert not meta["sstv_candidate"]
            with wave.open(str(outputs[0])) as w:
                assert w.getframerate() == 8000
                pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
            for i, expected in enumerate((600, 1000, 1400, 1800)):
                frame = pcm[2000*i + 500:2000*i + 1500]
                spectrum = np.abs(np.fft.rfft(frame * np.hanning(len(frame))))
                assert abs(spectrum.argmax() * 8 - expected) <= 8
                assert spectrum.max() > 100 * spectrum[112:114].max()
            outputs[0].unlink()
            print("PASS", meta["modulation"], "pitch, opposite sideband, noise and steady carrier")
