"""Exercise the decoder with synthetic PCM, in-memory HTTP and fake Whisper only."""

import hashlib
import importlib.util
import io
import json
import os
import socket
import sys
import wave
from email.parser import BytesParser
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "decoders/voice/transcribe.py"


@pytest.fixture
def load(tmp_path, monkeypatch):
    for name in list(os.environ):
        if name.startswith(("TRANSCRIPTION_", "TRANSCRIBE_", "WHISPER_", "NEMOTRON_", "SPEACHES_")):
            monkeypatch.delenv(name)
    monkeypatch.setenv("WHISPER_DEVICE", "cpu")
    monkeypatch.setenv("CHUNK_SEC", "1")
    monkeypatch.setenv("MIN_FILE_AGE_SEC", "0")
    monkeypatch.setenv("MIN_STABLE_SEC", "0")
    monkeypatch.setattr(socket, "getaddrinfo", Mock(return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 8000)),
    ]))
    monkeypatch.setattr(socket, "create_connection", Mock(side_effect=AssertionError("Network disabled")))
    monkeypatch.setitem(sys.modules, "faster_whisper", None)

    def decoder(**env):
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        spec = importlib.util.spec_from_file_location("voice_worker", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        mod.TEXT_DIR = str(tmp_path)
        mod.AUDIO_DIRS = (str(tmp_path),)
        return mod

    return decoder


@pytest.fixture
def voice(load):
    return load(TRANSCRIPTION_BASE_URL="http://asr.test:8000/v1/",
                TRANSCRIPTION_API_KEY="dummy-test-key", TRANSCRIPTION_TIMEOUT_SEC="42")


@pytest.fixture
def wav(tmp_path):
    path = tmp_path / "146940000_1700000000.wav"
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 8000, 0, "NONE", ""))
        out.writeframes(b"\x05\x01" * 12000)
    path.with_suffix(".wav.retry").touch()  # Outside the bounded filename scan.
    return path


def http_reply(status, data):
    body = data if isinstance(data, bytes) else json.dumps(data).encode()
    headers = f"HTTP/1.1 {status} Status\r\nContent-Length: {len(body)}\r\n\r\n"
    sock = Mock()
    sock.makefile.return_value = io.BytesIO(headers.encode() + body)
    socket.create_connection.side_effect = None
    socket.create_connection.return_value = sock
    return sock


def test_deployed_adapter_contract_and_provenance(voice, wav, capsys):
    sock = http_reply(200, {
        "text": "[00:00:00] Speaker 1\nK1ABC clear",
        "segments": [{"speaker": "Speaker 1", "text": "  K1ABC clear  "},
                     {"text": "[noise]"}, {"text": "Thanks for listening."},
                     {"text": "Thank you for watching!"}, {"text": "..."}, {"text": "73."}],
    })
    voice.scan_once()
    socket.create_connection.assert_called_once_with(("127.0.0.1", 8000), 42)
    request = b"".join(call.args[0] for call in sock.sendall.call_args_list)
    method, envelope = request.split(b"\r\n", 1)
    assert method == b"POST /v1/audio/transcriptions HTTP/1.1"
    multipart = BytesParser().parsebytes(envelope)
    assert multipart["Host"] == "asr.test:8000"
    assert multipart["Authorization"] == "Bearer dummy-test-key"
    assert int(multipart["Content-Length"]) == len(envelope.split(b"\r\n\r\n", 1)[1])
    fields = {p.get_param("name", header="content-disposition"): p for p in multipart.get_payload()}
    assert fields["model"].get_payload() == "nemotron-transcribe"
    assert fields["language"].get_payload() == "en"
    assert fields["response_format"].get_payload() == "json"
    assert fields["file"].get_filename() == "audio.wav"
    assert fields["file"].get_content_type() == "audio/wav"
    assert fields["file"].get_payload(decode=True) == wav.read_bytes()
    text = wav.with_suffix(".txt").read_bytes()
    assert text == b"K1ABC clear\n73.\n"
    assert json.loads(wav.with_suffix(".asr.json").read_text()) == {
        "backend": "nemotron", "model": "nemotron-transcribe",
        "transcript_sha256": hashlib.sha256(text).hexdigest(),
    }
    assert not wav.with_suffix(".wav.retry").exists()
    assert not list(wav.parent.glob("*.tmp"))
    output = capsys.readouterr().out
    assert not any(value in output for value in ("dummy-test-key", "asr.test", "K1ABC"))


@pytest.mark.parametrize("status,payload", [
    (503, {"error": "private body"}), (401, {}), (307, {}), (200, b"invalid JSON"),
    (200, {"error": "busy", "segments": []}), (200, {"text": "unstructured"}),
    (200, {"segments": [], "text": "inconsistent"}), (200, {"segments": {}}),
    (200, {"segments": [{"text": "  "}]}),
    (200, {"segments": [{"text": "partial"}, {"text": None}]}),
])
def test_failures_keep_previous_result_and_marker(voice, wav, status, payload, capsys):
    wav.with_suffix(".txt").write_text("old")
    wav.with_suffix(".asr.json").write_text("{}")
    http_reply(status, payload)
    voice.scan_once()
    assert wav.with_suffix(".txt").read_text() == "old"
    assert wav.with_suffix(".asr.json").read_text() == "{}"
    assert wav.with_suffix(".wav.retry").exists()
    assert socket.create_connection.call_count == 1
    assert "private body" not in capsys.readouterr().out


def test_retry_after_outage_recovers_even_outside_scan_window(voice, wav, monkeypatch):
    wav.with_suffix(".wav.retry").unlink()
    voice._SCAN_WINDOW_SEC = 10**10
    clock = Mock(time=Mock(return_value=2_000_000_000), monotonic=Mock(return_value=100))
    monkeypatch.setattr(voice, "time", clock)
    socket.create_connection.side_effect = TimeoutError()
    voice.scan_once()  # First stability check.
    voice.scan_once()
    assert not wav.with_suffix(".txt").exists()
    assert not wav.with_suffix(".asr.json").exists()
    assert wav.with_suffix(".wav.retry").exists()
    voice._SCAN_WINDOW_SEC = 1
    voice.scan_once()
    assert socket.create_connection.call_count == 1
    clock.time.return_value += voice.RETRY_SEC
    clock.monotonic.return_value += voice.RETRY_SEC
    http_reply(200, {"segments": [], "text": ""})
    voice.scan_once()
    assert wav.with_suffix(".txt").read_text() == "[no speech detected]\n"
    assert not wav.with_suffix(".wav.retry").exists()


def test_opt_in_offline_whisper_fallback_and_cooldown(voice, wav, monkeypatch):
    voice.FALLBACK_WHISPER = True
    socket.create_connection.side_effect = TimeoutError()
    factory = Mock()
    factory.return_value.transcribe.return_value = ([
        SimpleNamespace(text="weak", avg_logprob=-2),
        SimpleNamespace(text="K1ABC", avg_logprob=-0.1),
    ], None)
    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=factory))
    voice.scan_once()
    factory.assert_called_once_with("small", device="cpu", compute_type="int8", local_files_only=True)
    assert wav.with_suffix(".txt").read_text() == "K1ABC\nK1ABC\n"
    meta = json.loads(wav.with_suffix(".asr.json").read_text())
    assert meta["backend"] == "whisper" and meta["model"] == "small"
    assert meta["requested_backend"] == "nemotron" and meta["fallback_reason"] == "TimeoutError"
    assert voice.transcribe_file(str(wav))[1]["fallback_reason"] == "cooldown"
    assert socket.create_connection.call_count == 1


def test_default_whisper_mid_file_failure_never_publishes_partial_text(load, wav, monkeypatch):
    voice = load()
    assert voice.BACKEND == "whisper"
    model = Mock()
    model.transcribe.side_effect = [
        ([SimpleNamespace(text="partial", avg_logprob=0)], None), RuntimeError(),
    ]
    monkeypatch.setattr(voice, "whisper_model", lambda: model)
    voice.scan_once()
    assert model.transcribe.call_count == 2
    assert not wav.with_suffix(".txt").exists()
    assert wav.with_suffix(".wav.retry").exists()
    socket.getaddrinfo.assert_not_called()


@pytest.mark.parametrize("address", ["8.8.8.8", "169.254.169.254", "2001:db8::1"])
def test_only_local_addresses_can_receive_audio(voice, wav, address):
    socket.getaddrinfo.return_value = [(None, None, None, None, (address, 80))]
    with pytest.raises(ValueError):
        voice.transcribe_nemotron(wav)
    socket.create_connection.assert_not_called()


def test_aprs_and_incomplete_audio_are_not_uploaded(voice, wav):
    aprs = wav.with_name("144390000_1700000000.wav")
    aprs.write_bytes(wav.read_bytes())
    aprs.with_suffix(".wav.retry").touch()
    wav.write_bytes(wav.read_bytes()[:-1])
    voice.scan_once()
    socket.getaddrinfo.assert_not_called()
    assert not list(wav.parent.glob("*.txt"))


def test_explicit_whisper_disables_adapter_even_with_url(load):
    voice = load(TRANSCRIBE_BACKEND="whisper", TRANSCRIPTION_BASE_URL="https://asr.test/v1")
    voice.transcribe_whisper = Mock(return_value=["test"])
    lines, meta = voice.transcribe_file("unused")
    assert lines == ["test"] and meta == {"backend": "whisper", "model": "small"}
    socket.getaddrinfo.assert_not_called()


def test_tls_preserves_hostname_and_overrides_model_without_auth(load, wav, monkeypatch):
    voice = load(TRANSCRIPTION_BASE_URL="https://asr.test/v1", TRANSCRIPTION_MODEL="local-model")
    sock = http_reply(200, {"segments": [{"text": "test"}]})
    context = Mock()
    context.wrap_socket.return_value = sock
    monkeypatch.setattr(voice.ssl, "create_default_context", lambda: context)
    voice.scan_once()
    socket.create_connection.assert_called_once_with(("127.0.0.1", 443), 3600)
    context.wrap_socket.assert_called_once_with(sock, server_hostname="asr.test")
    request = b"".join(call.args[0] for call in sock.sendall.call_args_list)
    assert b"Authorization:" not in request and b"local-model" in request
    assert json.loads(wav.with_suffix(".asr.json").read_text())["model"] == "local-model"


def test_missing_whisper_after_adapter_outage_keeps_retry(voice, wav):
    voice.FALLBACK_WHISPER = True
    http_reply(503, {})
    voice.scan_once()
    assert wav.with_suffix(".wav.retry").exists()
    assert not wav.with_suffix(".txt").exists()
    assert not wav.with_suffix(".asr.json").exists()


def test_adapter_rejecting_one_clip_does_not_block_next_clip(voice, wav):
    http_reply(400, {})
    with pytest.raises(RuntimeError):
        voice.transcribe_file(wav)
    http_reply(200, {"segments": [{"text": "K1ABC"}]})
    assert voice.transcribe_file(wav)[0] == ["K1ABC"]


def test_changed_wav_is_not_published(voice, wav):
    def during_request(path):
        wav.write_bytes(wav.read_bytes() + b"more")
        return ["outdated"]

    voice.transcribe_nemotron = during_request
    voice.scan_once()
    assert wav.with_suffix(".wav.retry").exists()
    assert not wav.with_suffix(".txt").exists()


@pytest.fixture
def shared(load):
    return load(TRANSCRIPTION_BASE_URL="http://asr.test:8000/v1",
                TRANSCRIPTION_API_KEY="primary-test-key", NEMOTRON_REQUIRE_READY="true",
                SPEACHES_BASE_URL="http://fallback.test:8100/v1/", SPEACHES_MODEL="cached-turbo")


def wire(sock):
    return b"".join(call.args[0] for call in sock.sendall.call_args_list)


@pytest.mark.parametrize("state", [
    {"vllm": "stopped", "busy": False}, {"vllm": "starting", "busy": True},
    {"vllm": "ready", "busy": True}, {"vllm": "ready"}, {}, None,
])
def test_warm_model_preflight_and_fallback_isolation(shared, wav, state):
    check = http_reply(200, state)
    fallback = http_reply(200, {"segments": [
        {"text": "Radio check", "avg_logprob": -0.2, "no_speech_prob": 0.01},
        {"text": "weak", "avg_logprob": -2}, {"text": "noise", "no_speech_prob": 0.9},
        {"text": "loop", "compression_ratio": 3},
    ]})
    socket.create_connection.side_effect = [check, fallback]
    shared.scan_once()
    assert socket.create_connection.call_args_list[0].args == (("127.0.0.1", 8000), 3)
    assert wire(check).startswith(b"GET /health HTTP/1.1")
    assert b"Authorization" not in wire(check) and b"Authorization" not in wire(fallback)
    assert wav.read_bytes() not in wire(check)
    request = wire(fallback)
    assert b"Host: fallback.test:8100" in request and wav.read_bytes() in request
    assert b"verbose_json" in request and b"cached-turbo" in request and b"vad_filter" in request
    assert wav.with_suffix(".txt").read_text() == "Radio check\n"
    meta = json.loads(wav.with_suffix(".asr.json").read_text())
    assert meta["backend"] == "speaches" and meta["model"] == "cached-turbo"
    assert meta["requested_backend"] == "nemotron" and meta["fallback_reason"] == "not_ready"
    assert not wav.with_suffix(".wav.retry").exists()


def test_warm_nemotron_recovers_immediately_after_stopped(shared, wav):
    check = http_reply(200, {"vllm": "stopped", "busy": False})
    fallback = http_reply(200, {"segments": []})
    ready = http_reply(200, {"vllm": "ready", "busy": False})
    primary = http_reply(200, {"segments": [{"text": "test"}]})
    socket.create_connection.side_effect = [check, fallback, ready, primary]
    assert shared.transcribe_file(wav)[1]["backend"] == "speaches"
    assert shared.transcribe_file(wav)[1]["backend"] == "nemotron"
    assert b"Bearer primary-test-key" in wire(primary)
    assert b"primary-test-key" not in wire(ready) + wire(check) + wire(fallback)


def test_weak_modulation_requests_vad_before_nemotron(shared, wav):
    wav.with_suffix(".capture.json").write_text(json.dumps(
        {"frequency_hz": 146940000, "voice_band_fraction": 0.0}))
    fallback = http_reply(200, {"segments": []})
    shared.scan_once()
    assert socket.create_connection.call_count == 1
    assert b"Host: fallback.test:8100" in wire(fallback)
    assert b"Authorization" not in wire(fallback)
    assert json.loads(wav.with_suffix(".asr.json").read_text())["fallback_reason"] == "voice_activity_check"
    assert wav.with_suffix(".txt").read_text() == "[no speech detected]\n"
    assert wav.is_file()


@pytest.mark.parametrize("status,payload", [(503, {}), (307, {}), (200, {"text": "bad"})])
def test_failed_fallback_keeps_retry_marker(shared, wav, status, payload):
    check = http_reply(200, {"vllm": "ready", "busy": False})
    primary = http_reply(503, {})
    fallback = http_reply(status, payload)
    socket.create_connection.side_effect = [check, primary, fallback]
    shared.scan_once()
    assert wav.with_suffix(".wav.retry").exists()
    assert not wav.with_suffix(".txt").exists()
    assert b"Authorization" not in wire(fallback)
    http_reply(200, {"segments": []})
    assert shared.transcribe_file(wav)[1]["fallback_reason"] == "cooldown"


def test_unreachable_preflight_and_untrusted_fallback(shared, wav):
    socket.getaddrinfo.side_effect = [
        [(None, None, None, None, ("127.0.0.1", 8000))],
        [(None, None, None, None, ("8.8.8.8", 8100))],
    ]
    socket.create_connection.side_effect = TimeoutError()
    shared.scan_once()
    assert wav.with_suffix(".wav.retry").exists()
    assert not wav.with_suffix(".txt").exists()
    assert socket.create_connection.call_count == 1


def test_warm_only_without_fallback_defers_while_stopped(voice, wav):
    voice.REQUIRE_READY = True
    check = http_reply(200, {"vllm": "stopped", "busy": False})
    voice.scan_once()
    assert wav.with_suffix(".wav.retry").exists()
    assert not wav.with_suffix(".txt").exists()
    assert b"POST" not in wire(check)


@pytest.fixture
def sideband(wav):
    path = wav.with_name("14325000_1700000000.wav")
    wav.rename(path)
    wav.with_suffix(".wav.retry").rename(path.with_suffix(".wav.retry"))
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, 8000, 0, "NONE", ""))
        out.writeframes(b"\x05\x01" * 8000 * 18)
    path.with_suffix(".capture.json").write_text(json.dumps(
        {"frequency_hz": 14325000, "modulation": "USB", "active_seconds": 16.5, "voice_band_fraction": 1}))
    return path


@pytest.mark.parametrize("primary,secondary,result,outcome", [
    ("CQ!", "cq", "CQ!", "confirmed"),
    ("Test", None, "[unconfirmed speech]", "unconfirmed"),
    ("Test", "Testing", "[unconfirmed speech]", "unconfirmed"),
    ("Test", "go go go", "[unconfirmed speech]", "unconfirmed"),
    ("Test", "Radio test complete", "Radio test complete", "sparse_sideband"),
    (None, "Radio test complete", "Radio test complete", "sparse_sideband"),
    (None, None, "[no speech detected]", "both_empty"),
])
def test_sustained_sideband_requires_support_for_sparse_text(
        shared, sideband, primary, secondary, result, outcome):
    check = http_reply(200, {"vllm": "ready", "busy": False})
    first = http_reply(200, {"segments": [{"text": primary}] if primary else []})
    second = http_reply(200, {"segments": [
        {"text": "Low confidence", "avg_logprob": -2.5},
        {"text": "Background noise", "no_speech_prob": 0.99},
    ] + ([{"text": secondary, "avg_logprob": -0.1}] if secondary else [])})
    socket.create_connection.side_effect = [check, first, second]
    shared.scan_once()
    assert socket.create_connection.call_count == 3
    assert b"primary-test-key" in wire(first) and b"Authorization" not in wire(second)
    assert b"vad_filter" in wire(second)
    assert sideband.is_file() and not sideband.with_suffix(".wav.retry").exists()
    text = sideband.with_suffix(".txt").read_bytes()
    assert text == (result + "\n").encode()
    meta = json.loads(sideband.with_suffix(".asr.json").read_text())
    assert meta["transcript_sha256"] == hashlib.sha256(text).hexdigest()
    if outcome == "sparse_sideband":
        assert meta["backend"] == "speaches" and meta["fallback_reason"] == outcome
    else:
        assert meta["backend"] == "nemotron" and meta["verification"] == outcome
        assert meta["verification_model"] == shared.SPEACHES_MODEL


@pytest.mark.parametrize("changes,words", [
    ({"active_seconds": 7.9}, "Mayday"),
    ({"active_seconds": "9"}, "Test"),
    ({"active_seconds": None}, "Test"),
    ({"active_seconds": float("nan")}, "Test"),
    ({"modulation": "FM"}, "Test"),
    ({"frequency_hz": 14326000}, "Test"),
    ({}, "Radio check"),
])
def test_sideband_check_leaves_other_results_alone(shared, sideband, changes, words):
    hint = sideband.with_suffix(".capture.json")
    hint.write_text(json.dumps({**json.loads(hint.read_text()), **changes}))
    shared.nemotron_ready = Mock(return_value=True)
    shared.transcribe_nemotron = Mock(return_value=[words])
    shared.transcribe_speaches = Mock(side_effect=AssertionError("unexpected fallback"))
    assert shared.transcribe_file(sideband)[0] == [words]
    shared.transcribe_speaches.assert_not_called()


def test_lsb_verifier_outage_preserves_retry_without_primary_cooldown(shared, sideband):
    hint = sideband.with_suffix(".capture.json")
    hint.write_text(json.dumps({"frequency_hz": 14325000, "modulation": "LSB", "active_seconds": 8}))
    shared.nemotron_ready = Mock(return_value=True)
    shared.transcribe_nemotron = Mock(return_value=["Test"])
    shared.transcribe_speaches = Mock(side_effect=TimeoutError())
    sideband.with_suffix(".txt").write_text("prior result")
    shared.scan_once()
    shared.transcribe_speaches.assert_called_once()
    assert shared.nemotron_retry_at == 0
    assert sideband.with_suffix(".txt").read_text() == "prior result"
    assert sideband.with_suffix(".wav.retry").exists()
    shared.transcribe_nemotron.return_value = ["Radio check"]
    assert shared.transcribe_file(sideband)[0] == ["Radio check"]


def test_sideband_without_second_backend_preserves_primary(voice, sideband):
    voice.transcribe_nemotron = Mock(return_value=["Test"])
    assert voice.transcribe_file(sideband)[0] == ["Test"]
    socket.getaddrinfo.assert_not_called()
