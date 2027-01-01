"""Transcribe voice and pager WAVs with local Whisper or a local Nemotron adapter."""

import hashlib
import http.client
import io
import ipaddress
import json
import math
import os
import re
import socket
import ssl
import time
import uuid
import wave
from functools import lru_cache
from urllib.parse import urlsplit

AUDIO_DIRS = tuple(
    path.strip()
    for path in os.getenv(
        "TRANSCRIBE_AUDIO_DIRS",
        "/data/audio/voice,/data/audio/pager",
    ).split(",")
    if path.strip()
)
TEXT_DIR = "/data/text/voice"
# Existing adapter deployments only set TRANSCRIPTION_BASE_URL (ending in /v1).
BASE_URL = os.getenv("TRANSCRIPTION_BASE_URL", "").strip().rstrip("/")
BACKEND = os.getenv("TRANSCRIBE_BACKEND", "nemotron" if BASE_URL else "whisper").lower()
API_KEY = os.getenv("TRANSCRIPTION_API_KEY", "").strip()
API_TIMEOUT = int(os.getenv("TRANSCRIPTION_TIMEOUT_SEC", "3600"))
RETRY_SEC = int(os.getenv("TRANSCRIPTION_RETRY_SEC", "300"))
NEMOTRON_MODEL = os.getenv("TRANSCRIPTION_MODEL", "nemotron-transcribe")
REQUIRE_READY = os.getenv("NEMOTRON_REQUIRE_READY", "false").lower() in ("1", "true", "yes", "on")
SPEACHES_BASE_URL = os.getenv("SPEACHES_BASE_URL", "").strip().rstrip("/")
SPEACHES_MODEL = os.getenv("SPEACHES_MODEL", "deepdml/faster-whisper-large-v3-turbo-ct2")
FALLBACK_WHISPER = os.getenv("NEMOTRON_FALLBACK_WHISPER", "false").lower() in ("1", "true", "yes", "on")
MODEL_NAME = os.getenv("WHISPER_MODEL", "small")
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cuda")
WHISPER_COMPUTE_TYPE = os.getenv("WHISPER_COMPUTE_TYPE", "int8" if WHISPER_DEVICE == "cpu" else "float16")
WHISPER_ENFORCE_GPU = os.getenv("WHISPER_ENFORCE_GPU", "true").lower() in ("1", "true", "yes", "on")
MIN_FILE_AGE_SEC = int(os.getenv("MIN_FILE_AGE_SEC", "120"))
MIN_STABLE_SEC = int(os.getenv("MIN_STABLE_SEC", "30"))
CHUNK_SEC = int(os.getenv("CHUNK_SEC", "30"))
RETRY_EMPTY_TRANSCRIPTS = os.getenv("RETRY_EMPTY_TRANSCRIPTS", "true").lower() in ("1", "true", "yes", "on")
RETRY_SUFFIX = ".retry"
if BACKEND not in ("whisper", "nemotron") or (BACKEND == "nemotron" and not BASE_URL):
    raise ValueError("Set TRANSCRIBE_BACKEND to whisper or nemotron (requires TRANSCRIPTION_BASE_URL)")
if min(CHUNK_SEC, API_TIMEOUT, RETRY_SEC) <= 0:
    raise ValueError("Chunk, timeout and retry intervals must be positive")

# Whisper segment-level noise rejection. Raise no_speech_threshold to discard
# more uncertain segments; lower compression_ratio_threshold to drop repetitive
# hallucinated output.
NO_SPEECH_THRESHOLD = float(os.getenv("NO_SPEECH_THRESHOLD", "0.7"))
COMPRESSION_RATIO_THRESHOLD = float(os.getenv("COMPRESSION_RATIO_THRESHOLD", "2.0"))
LOG_PROB_THRESHOLD = float(os.getenv("LOG_PROB_THRESHOLD", "-1.0"))

# Whisper hallucinates these phrases from silence/noise. Any segment whose
# entire text matches is treated as non-speech and discarded.
_HALLUCINATION_RE = re.compile(
    r"^\s*(?:"
    r"[^\w]+"                                            # only punctuation / symbols
    r"|(?:thanks?|thank you)\s+(?:for\s+)?(?:watching|listening)[.!?]?"  # sign-off filler
    r"|(?:thank\s+you|bye|goodbye|see\s+you)[.!?]?"        # common filler
    r"|\[(?:music|applause|laughter|silence|noise|inaudible)[^\]]*\]"  # sound tags
    r")\s*$",
    re.IGNORECASE,
)


@lru_cache(maxsize=1)
def whisper_model():
    # A Nemotron-only worker needs neither Whisper nor a GPU. An optional
    # fallback must already be installed and cached, including during outages.
    from faster_whisper import WhisperModel

    local_only = BACKEND == "nemotron"
    try:
        return WhisperModel(MODEL_NAME, device=WHISPER_DEVICE,
                            compute_type=WHISPER_COMPUTE_TYPE, local_files_only=local_only)
    except Exception:
        if WHISPER_DEVICE != "cuda" or WHISPER_ENFORCE_GPU:
            raise
        print("CUDA Whisper init failed, falling back to CPU")
        return WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", local_files_only=local_only)


file_state = {}
APRS_BANDS_HZ = (
    (144370000, 144410000),
    (145805000, 145845000),
)


def parse_voice_frequency_hz(filename):
    match = re.match(r"(\d+)_(\d+)\.wav$", filename)
    if not match:
        return None
    try:
        return int(match.group(1))
    except ValueError:
        return None


def is_aprs_frequency_hz(freq_hz):
    if freq_hz is None:
        return False
    return any(lo <= freq_hz <= hi for (lo, hi) in APRS_BANDS_HZ)


def list_dir(directory, attempts=3, delay_sec=0.5):
    """List a directory, riding out transient network-share errors.

    An unreadable directory yields no names for this pass instead of killing
    the decoder; the main loop scans again shortly.
    """
    for attempt in range(1, attempts + 1):
        try:
            return os.listdir(directory)
        except FileNotFoundError:
            return []
        except OSError as exc:
            print(f"Listing {directory} failed ({attempt}/{attempts}): {exc}", flush=True)
            if attempt < attempts:
                time.sleep(delay_sec)
    return []


# Only scan files from the last N seconds to avoid NFS stalls on 30k+ file dirs.
_SCAN_WINDOW_SEC = int(os.getenv("SCAN_WINDOW_SEC", "7200"))  # 2 hours


def iter_wav_candidates():
    current_paths = set()
    candidates = []
    now = time.time()
    cutoff_ts = now - _SCAN_WINDOW_SEC
    retry_names = {
        f[:-len(RETRY_SUFFIX)]
        for f in list_dir(TEXT_DIR)
        if f.endswith(RETRY_SUFFIX)
    }
    for audio_dir in AUDIO_DIRS:
        wav_names = [f for f in list_dir(audio_dir) if f.endswith(".wav")]
        for fname in wav_names:
            is_retry = fname in retry_names
            # Use the embedded timestamp in the filename ({freq}_{epoch}.wav)
            # to skip old files without stat() calls.
            parts = fname.replace(".wav", "").split("_")
            if not is_retry and len(parts) >= 2:
                try:
                    file_epoch = int(parts[-1])
                    if file_epoch < cutoff_ts:
                        continue
                except ValueError:
                    pass
            wav_path = os.path.join(audio_dir, fname)
            txt_path = os.path.join(TEXT_DIR, fname.replace(".wav", ".txt"))
            current_paths.add(wav_path)
            try:
                mtime = os.path.getmtime(wav_path)
                has_text = not is_retry and os.path.exists(txt_path) and os.path.getsize(txt_path) > 0
            except OSError:
                continue
            candidates.append((has_text, -mtime, audio_dir, fname))
    candidates.sort()
    return current_paths, [(audio_dir, fname) for _, _, audio_dir, fname in candidates]


def wav_bytes_for_frames(wf, start_frame, num_frames):
    """Return an in-memory WAV file (bytes) for a slice of an open wave file."""
    wf.setpos(start_frame)
    pcm = wf.readframes(num_frames)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setnchannels(wf.getnchannels())
        out.setsampwidth(wf.getsampwidth())
        out.setframerate(wf.getframerate())
        out.writeframes(pcm)
    return buf.getvalue()


def speech_lines(text):
    for line in text.splitlines():
        line = line.strip()
        if line and not _HALLUCINATION_RE.match(line):
            yield line


def transcribe_whisper(wav_path):
    """Publish only after every chunk and the lazy segment iterator finish."""
    model = whisper_model()
    lines = []
    with wave.open(wav_path, "rb") as wf:
        total = wf.getnframes()
        step = wf.getframerate() * CHUNK_SEC
        for start in range(0, total, step):
            audio = wav_path
            if total > step:
                audio = io.BytesIO(wav_bytes_for_frames(wf, start, min(step, total - start)))
            segments, _ = model.transcribe(
                audio, language="en", vad_filter=True, condition_on_previous_text=False,
                no_speech_threshold=NO_SPEECH_THRESHOLD,
                compression_ratio_threshold=COMPRESSION_RATIO_THRESHOLD,
            )
            for seg in segments:
                if seg.avg_logprob >= LOG_PROB_THRESHOLD:
                    lines.extend(speech_lines(seg.text))
    return lines


_LOCAL_NETWORKS = tuple(map(ipaddress.ip_network, (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "::1/128", "fc00::/7",
)))


class LocalConnection(http.client.HTTPConnection):
    """Connect to a checked numeric address, retaining the hostname for TLS."""

    def __init__(self, url):
        self.tls = url.scheme == "https"
        self.default_port = 443 if self.tls else 80
        super().__init__(url.hostname, url.port, timeout=API_TIMEOUT)

    def connect(self):
        # No environment proxies, redirects or second DNS lookup for the upload.
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        for _, _, _, _, addr in addresses:
            ip = ipaddress.ip_address(addr[0])
            if any(ip in network for network in _LOCAL_NETWORKS):
                self.sock = socket.create_connection((str(ip), self.port), self.timeout)
                if self.tls:
                    self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=self.host)
                return
        raise ValueError("The transcription endpoint must resolve to a local address")


def asr_lines(result, *, whisper=False):
    # The adapter's top-level text includes timestamps and speaker headings.
    # Missing/invalid segments are errors, never evidence of silence.
    if not isinstance(result, dict) or "error" in result:
        raise ValueError("Invalid ASR response")
    segments = result.get("segments")
    if not isinstance(segments, list) or (not segments and result.get("text")):
        raise ValueError("Invalid ASR segments")
    lines = []
    for segment in segments:
        if not isinstance(segment, dict) or not isinstance(segment.get("text"), str):
            raise TypeError("Invalid ASR segment")
        if not segment["text"].strip():
            raise ValueError("Blank ASR segment")
        if whisper and (segment.get("avg_logprob", 0) < LOG_PROB_THRESHOLD
                        or segment.get("no_speech_prob", 0) > NO_SPEECH_THRESHOLD
                        or segment.get("compression_ratio", 0) > COMPRESSION_RATIO_THRESHOLD):
            continue
        lines.extend(speech_lines(segment["text"]))
    return lines


class AdapterError(Exception):
    def __init__(self, status):
        self.status = status
        super().__init__(f"HTTP {status}")


def adapter_url(base_url):
    url = urlsplit(base_url)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment):
        raise ValueError("Invalid transcription base URL")
    return url


def nemotron_ready():
    """The adapter can return HTTP 200 even while the model is stopped."""
    conn = LocalConnection(adapter_url(BASE_URL))
    conn.timeout = min(3, API_TIMEOUT)
    try:
        conn.request("GET", "/health")
        with conn.getresponse() as response:
            if response.status != 200:
                raise AdapterError(response.status)
            state = json.load(response)
            return (isinstance(state, dict) and state.get("vllm") == "ready"
                    and state.get("busy") is False)
    finally:
        conn.close()


def upload_wav(wav_path, base_url, fields, *, api_key=None, whisper=False):
    """Stream a complete WAV to one local backend without following redirects."""
    url = adapter_url(base_url)
    boundary = uuid.uuid4().hex
    prefix = "".join(
        f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        for name, value in fields
    ).encode() + (
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
        'Content-Type: audio/wav\r\n\r\n'
    ).encode()
    suffix = f"\r\n--{boundary}--\r\n".encode()
    conn = LocalConnection(url)
    try:
        with open(wav_path, "rb") as audio:
            length = len(prefix) + os.fstat(audio.fileno()).st_size + len(suffix)
            conn.putrequest("POST", url.path + "/audio/transcriptions")
            conn.putheader("Content-Type", "multipart/form-data; boundary=" + boundary)
            conn.putheader("Content-Length", str(length))
            if api_key:
                conn.putheader("Authorization", "Bearer " + api_key)
            conn.endheaders(prefix)
            conn.send(audio)
            conn.send(suffix)
        with conn.getresponse() as response:
            if response.status != 200:
                raise AdapterError(response.status)
            return asr_lines(json.load(response), whisper=whisper)
    finally:
        conn.close()


def transcribe_nemotron(wav_path):
    fields = (("model", NEMOTRON_MODEL), ("language", "en"), ("response_format", "json"))
    return upload_wav(wav_path, BASE_URL, fields, api_key=API_KEY)


def transcribe_speaches(wav_path):
    fields = (("model", SPEACHES_MODEL), ("language", "en"),
              ("response_format", "verbose_json"), ("vad_filter", "true"))
    return upload_wav(wav_path, SPEACHES_BASE_URL, fields, whisper=True)


nemotron_retry_at = 0.0


def capture_metadata(wav_path):
    """Only trust hints that match this recording's frequency."""
    frequency = parse_voice_frequency_hz(os.path.basename(wav_path))
    if frequency is None:
        return {}
    try:
        with open(os.path.splitext(wav_path)[0] + ".capture.json") as f:
            capture = json.load(f)
    except (FileNotFoundError, ValueError):
        return {}
    return capture if isinstance(capture, dict) and capture.get("frequency_hz") == frequency else {}


def check_sideband(wav_path, capture, lines):
    """Check sparse results on sustained sideband signals with local VAD."""
    meta = {"backend": "nemotron", "model": NEMOTRON_MODEL}
    active = capture.get("active_seconds")
    # SSB filtering puts even hiss in the speech band. Use gate-open time,
    # excluding quiet tails, so short exchanges can stand on their own.
    if (capture.get("modulation") not in ("USB", "LSB")
            or type(active) not in (int, float) or not math.isfinite(active) or active < 8):
        return lines, meta
    primary = re.findall(r"\w+", " ".join(lines).casefold())
    if len(primary) > 1:
        return lines, meta

    checked = transcribe_speaches(wav_path)
    words = re.findall(r"\w+", " ".join(checked).casefold())
    if len(set(words)) >= 2:
        return checked, {
            "backend": "speaches", "model": SPEACHES_MODEL,
            "requested_backend": "nemotron", "fallback_reason": "sparse_sideband",
        }
    meta["verification_model"] = SPEACHES_MODEL
    if primary and primary == words:
        meta["verification"] = "confirmed"
    elif lines or checked:
        # Do not convert a disagreement to the auto-deleting silence marker.
        meta["verification"] = "unconfirmed"
        lines = ["[unconfirmed speech]"]
    else:
        meta["verification"] = "both_empty"
    return lines, meta


def transcribe_file(wav_path):
    global nemotron_retry_at
    reason = None
    if BACKEND == "nemotron":
        capture = capture_metadata(wav_path) if SPEACHES_BASE_URL else {}
        if capture.get("voice_band_fraction") == 0:
            reason = "voice_activity_check"
        elif time.monotonic() < nemotron_retry_at:
            reason = "cooldown"
        else:
            try:
                if REQUIRE_READY and not nemotron_ready():
                    reason = "not_ready"
                else:
                    lines = transcribe_nemotron(wav_path)
            except (AdapterError, OSError, http.client.HTTPException, ValueError, TypeError) as exc:
                # Never log the endpoint, response body, credentials or transcript.
                reason = str(exc) if isinstance(exc, AdapterError) else type(exc).__name__
                print(f"Nemotron failed ({reason})")
                # One rejected or undecodable clip must not stall the whole queue.
                if not isinstance(exc, AdapterError) or exc.status not in (400, 413, 415, 422):
                    nemotron_retry_at = time.monotonic() + RETRY_SEC
            else:
                if reason is None:
                    # A verifier outage must defer just this WAV, without a
                    # second upload or a cooldown on a healthy primary.
                    return check_sideband(wav_path, capture, lines)
        if SPEACHES_BASE_URL:
            return transcribe_speaches(wav_path), {
                "backend": "speaches", "model": SPEACHES_MODEL,
                "requested_backend": "nemotron", "fallback_reason": reason,
            }
        if not FALLBACK_WHISPER:
            raise RuntimeError("Nemotron unavailable")
    meta = {"backend": "whisper", "model": MODEL_NAME}
    if reason:
        meta.update(requested_backend="nemotron", fallback_reason=reason)
    return transcribe_whisper(wav_path), meta


def publish(txt_path, lines, meta):
    text = ("\n".join(lines or ["[no speech detected]"]) + "\n").encode()
    meta_path = os.path.splitext(txt_path)[0] + ".asr.json"
    # Commit text last. Consumers can reject stale metadata during replacement.
    meta["transcript_sha256"] = hashlib.sha256(text).hexdigest()
    with open(txt_path + ".tmp", "wb") as out:
        out.write(text)
    with open(meta_path + ".tmp", "w") as out:
        json.dump(meta, out)
    os.replace(meta_path + ".tmp", meta_path)
    os.replace(txt_path + ".tmp", txt_path)


def process_wav(wav_path, now):
    fname = os.path.basename(wav_path)
    if is_aprs_frequency_hz(parse_voice_frequency_hz(fname)) or not os.path.isfile(wav_path):
        return
    txt_path = os.path.join(TEXT_DIR, fname.replace(".wav", ".txt"))
    retry_path = os.path.join(TEXT_DIR, fname + RETRY_SUFFIX)
    force_retry = os.path.exists(retry_path)
    st = os.stat(wav_path)
    if not st.st_size or (not force_retry and now - st.st_mtime < MIN_FILE_AGE_SEC):
        return
    if not force_retry and os.path.exists(txt_path):
        if os.path.getsize(txt_path) > 0:
            with open(txt_path, "rb") as f:
                if b"recording too long for auto-transcribe" not in f.read(80):
                    return
        elif not RETRY_EMPTY_TRANSCRIPTS:
            return

    sig = (st.st_size, st.st_mtime_ns)
    state = file_state.get(wav_path)
    if not state or state["sig"] != sig:
        state = file_state[wav_path] = {"sig": sig, "since": now}
        if not force_retry:
            return
    if not force_retry and now - state["since"] < MIN_STABLE_SEC:
        return
    if now < state.get("retry_after", 0):
        return

    try:
        with wave.open(wav_path, "rb") as wf:
            frames = wf.getnframes()
            if not frames:
                raise ValueError("Empty WAV")
            wf.setpos(frames - 1)
            if len(wf.readframes(1)) != wf.getnchannels() * wf.getsampwidth():
                raise ValueError("Incomplete WAV")
        lines, meta = transcribe_file(wav_path)
        current = os.stat(wav_path)
        if (current.st_size, current.st_mtime_ns) != sig:
            raise ValueError("WAV changed during transcription")
        publish(txt_path, lines, meta)
    except Exception as exc:  # noqa: BLE001 - isolate each file, including native ASR failures
        state["retry_after"] = time.time() + RETRY_SEC
        print(f"Transcription deferred for {fname} ({type(exc).__name__})")
        # Keep failures eligible even after the normal scan window or a restart.
        if not force_retry and os.path.isfile(wav_path):
            with open(retry_path, "a"):
                pass
        return

    if force_retry:
        os.remove(retry_path)
    # Wake the API indexer's incremental mtime scan.
    os.utime(wav_path, None)
    file_state.pop(wav_path, None)
    print(f"Wrote {meta['backend']} transcript ({len(lines)} lines) for {fname}")


def scan_once():
    current_wavs, wav_entries = iter_wav_candidates()
    for path in file_state.keys() - current_wavs:
        file_state.pop(path)
    for audio_dir, fname in wav_entries:
        try:
            process_wav(os.path.join(audio_dir, fname), time.time())
            mark_progress()
        except OSError as exc:
            print(f"Voice scan deferred for {fname} ({type(exc).__name__})")


def mark_progress():
    """Publish loop progress locally even on quiet bands."""
    path = os.getenv("WORKER_HEARTBEAT_PATH")
    if path and time.monotonic() - getattr(mark_progress, "last", -60) >= 10:
        mark_progress.last = time.monotonic()
        with open(path, "w") as f:
            f.write(str(time.time()))


def main():
    for directory in (*AUDIO_DIRS, TEXT_DIR):
        os.makedirs(directory, exist_ok=True)
    print(f"Voice decoder started (backend={BACKEND})")
    while True:
        scan_once()
        mark_progress()
        time.sleep(5)


if __name__ == "__main__":
    main()
