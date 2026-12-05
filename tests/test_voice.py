from __future__ import annotations

import asyncio
import io
import wave
import struct
import threading
import subprocess
import sys
import json

import httpx
import pytest

from samwise_companion.jobs.engine import PayloadError
from samwise_companion.voice import VoiceService, normalize_base, validate_wav


def test_voice_audio_filename_validation(client):
    response = client.get("/api/voice/audio/not-a-speech-file.wav")
    assert response.status_code == 404
    assert response.json()["error"] == "not_found"


def wav_bytes() -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(b"\0\0" * 160)
    return out.getvalue()


def test_normalize_base():
    assert normalize_base("http://10.0.0.45:8768") == "http://10.0.0.45:8768/v1"
    assert normalize_base("http://10.0.0.45:8768/v1/audio/speech") == "http://10.0.0.45:8768/v1"


def test_wav_validation_rejects_provider_garbage():
    with pytest.raises(RuntimeError, match="invalid WAV"):
        validate_wav(b"not audio")
    assert validate_wav(wav_bytes())["duration_seconds"] == 0.01


def test_wav_validation_rejects_declared_frames_without_payload():
    fmt = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16)
    raw = struct.pack("<4sI4s", b"RIFF", 36 + 32000, b"WAVE") + fmt + struct.pack("<4sI", b"data", 32000) + b"\0\0"
    assert len(raw) == 46
    with pytest.raises(RuntimeError, match="truncated|size-mismatched"):
        validate_wav(raw)


def test_wav_validation_rejects_header_mismatch_empty_and_limits():
    valid = wav_bytes()
    damaged = bytearray(valid)
    damaged[4:8] = struct.pack("<I", len(valid) + 99)
    with pytest.raises(RuntimeError, match="size-mismatched"):
        validate_wav(bytes(damaged))
    with pytest.raises(RuntimeError, match="exceeds"):
        validate_wav(valid, max_bytes=10)
    with pytest.raises(RuntimeError, match="seconds"):
        validate_wav(valid, max_duration_seconds=0.001)


def test_discovery_unicode_synthesis_and_persistence(app):
    settings, db = app.state.companion.settings, app.state.companion.db
    seen = {}
    async def handler(request: httpx.Request):
        if request.url.path.endswith("/voices"):
            return httpx.Response(200, json={"data": [{"voice": "picard", "name": "Captain Picard"}]})
        if request.url.path.endswith("/audio/speech"):
            seen.update(__import__("json").loads(request.content))
            return httpx.Response(200, content=wav_bytes(), headers={"content-type": "audio/wav"})
        return httpx.Response(200, json={"data": []})
    async def scenario():
        service = VoiceService(settings, db, transport=httpx.MockTransport(handler))
        try:
            assert (await service.voices())[0]["voice"] == "picard"
            path, metadata = await service.synthesize("Hello 🌟", "picard")
            assert path.is_file() and metadata["bytes"] == len(wav_bytes())
            assert seen["input"] == "Hello 🌟" and seen["response_format"] == "wav"
        finally:
            await service.close()
    asyncio.run(scenario())


def test_provider_timeout_is_reported(app):
    settings, db = app.state.companion.settings, app.state.companion.db
    def handler(request):
        raise httpx.ReadTimeout("provider timed out", request=request)
    async def scenario():
        service = VoiceService(settings, db, transport=httpx.MockTransport(handler))
        try:
            with pytest.raises(httpx.ReadTimeout, match="provider timed out"):
                await service.synthesize("hello", "picard")
        finally:
            await service.close()
    asyncio.run(scenario())


def test_temporary_audio_cleanup(app):
    settings, db = app.state.companion.settings, app.state.companion.db
    service = VoiceService(settings, db, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    old = service.audio_dir / ("speech-" + "a" * 24 + ".wav")
    old.write_bytes(wav_bytes())
    os = __import__("os")
    os.utime(old, (1, 1))
    assert service.cleanup() == 1 and not old.exists()
    asyncio.run(service.close())


def test_playback_requires_explicit_global_enable(app):
    settings, db = app.state.companion.settings, app.state.companion.db
    service = VoiceService(settings, db, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    with pytest.raises(PayloadError, match="speaker playback is disabled"):
        service.speech_spec().validate({"text": "hello", "play": True})
    asyncio.run(service.close())


def test_recovery_marker_is_logical_job_not_audio_hash(app):
    settings, db = app.state.companion.settings, app.state.companion.db
    first = VoiceService(settings, db, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    second = VoiceService(settings, db, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    job_id = "job_" + "1" * 32
    claimed, _ = first._claim_playback(job_id)
    assert claimed
    claimed_again, status = second._claim_playback(job_id)
    assert not claimed_again and status["state"] == "uncertain"
    assert status["suppressed_on_recovery"] is True
    asyncio.run(first.client.aclose())
    asyncio.run(second.client.aclose())


def test_database_coordinates_two_process_owners(app):
    settings, db = app.state.companion.settings, app.state.companion.db
    one = VoiceService(settings, db, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    two = VoiceService(settings, db, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    claimed, _ = one._claim_playback("job_" + "2" * 32)
    assert claimed
    claimed2, status = two._claim_playback("job_" + "3" * 32)
    assert not claimed2 and status["state"] == "waiting"
    assert status["blocked_by_job_id"] == "job_" + "2" * 32
    one._finish_playback("job_" + "2" * 32, "interrupted", "test cleanup")
    asyncio.run(one.client.aclose())
    asyncio.run(two.client.aclose())


def test_real_subprocess_ownership_and_stale_recovery(app):
    db_path = app.state.companion.settings.db_path
    helper = str(__import__("pathlib").Path(__file__).with_name("_voice_worker.py"))
    first_id, second_id = "job_" + "5" * 32, "job_" + "6" * 32
    first = subprocess.Popen([sys.executable, helper, str(db_path), first_id, "0.8"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    first_line = first.stdout.readline()
    assert json.loads(first_line)["claimed"] is True
    second = subprocess.run([sys.executable, helper, str(db_path), second_id, "0"],
                            capture_output=True, text=True, timeout=10, check=True)
    second_result = json.loads(second.stdout.strip())
    assert second_result["claimed"] is False
    assert second_result["status"]["blocked_by_job_id"] == first_id
    assert first.wait(timeout=10) == 0
    # Expire the crashed/vanished owner's lease and verify a different process
    # converts it to uncertain before claiming the speaker.
    app.state.companion.db.execute(
        "UPDATE playback_operations SET lease_expires_at='2000-01-01T00:00:00+00:00' WHERE job_id=?",
        (first_id,))
    third = subprocess.run([sys.executable, helper, str(db_path), second_id, "0"],
                           capture_output=True, text=True, timeout=10, check=True)
    assert json.loads(third.stdout.strip())["claimed"] is True
    stale = app.state.companion.db.query_one("SELECT state FROM playback_operations WHERE job_id=?", (first_id,))
    assert stale["state"] == "uncertain"


def test_targeted_stop_reports_stopped_not_completed(app, monkeypatch, tmp_path):
    settings, db = app.state.companion.settings, app.state.companion.db
    service = VoiceService(settings, db, transport=httpx.MockTransport(lambda r: httpx.Response(200)))
    stopped = threading.Event()
    def fake_play(filename, flags=0):
        if filename is None:
            stopped.set()
        return
    import winsound
    monkeypatch.setattr(winsound, "PlaySound", fake_play)
    async def scenario():
        job_id = "job_" + "4" * 32
        task = asyncio.create_task(service.play(job_id, tmp_path / "x.wav", 5.0))
        for _ in range(100):
            if db.query_one("SELECT job_id FROM playback_operations WHERE job_id=?", (job_id,)):
                break
            await asyncio.sleep(0.01)
        stop = await service.stop_playback(job_id)
        result = await task
        assert stop["local_playback_stopped"] is True
        assert result["state"] == "stopped" and result["completed"] is False
        await service.close()
    asyncio.run(scenario())
