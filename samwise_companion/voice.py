"""Kayock Voice client and native Windows WAV playback.

Remote synthesis and local playback are deliberately separate operations.  The
Kayock adapter does not advertise cancellation, so ``stop`` only interrupts the
local speaker operation.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import wave
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from samwise_companion.jobs.engine import JobContext, PayloadError, TaskSpec


def normalize_base(url: str) -> str:
    base = (url or "").strip().rstrip("/")
    for suffix in ("/audio/speech", "/voices", "/models"):
        if base.endswith(suffix):
            base = base[:-len(suffix)]
    if not base.endswith("/v1"):
        base += "/v1"
    return base


def validate_endpoint(url: str) -> str:
    base = normalize_base(url)
    parsed = urlsplit(base)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Kayock Voice endpoint must be an http(s) URL without credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("Kayock Voice endpoint must not contain a query or fragment")
    return base


MAX_WAV_BYTES = 64 * 1024 * 1024
MAX_WAV_DURATION_SECONDS = 3600.0


def validate_wav(data: bytes, *, max_bytes: int = MAX_WAV_BYTES,
                 max_duration_seconds: float = MAX_WAV_DURATION_SECONDS) -> dict[str, Any]:
    """Validate both WAV structure and the physical PCM payload.

    ``wave`` trusts the data chunk's declared length.  Verify RIFF/chunk bounds
    independently so a short response cannot claim frames that are not present.
    """
    if not isinstance(data, bytes) or len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise RuntimeError("voice provider returned invalid WAV audio")
    if len(data) > max_bytes:
        raise RuntimeError(f"voice provider WAV exceeds {max_bytes} bytes")
    import struct
    declared_riff = struct.unpack_from("<I", data, 4)[0] + 8
    if declared_riff != len(data):
        raise RuntimeError("voice provider returned truncated or size-mismatched WAV audio")
    offset, data_size = 12, None
    while offset + 8 <= len(data):
        chunk_id = data[offset:offset + 4]
        chunk_size = struct.unpack_from("<I", data, offset + 4)[0]
        payload_end = offset + 8 + chunk_size
        padded_end = payload_end + (chunk_size & 1)
        if payload_end > len(data) or padded_end > len(data):
            raise RuntimeError("voice provider returned a truncated WAV chunk")
        if chunk_id == b"data":
            if data_size is not None:
                raise RuntimeError("voice provider returned multiple WAV data chunks")
            data_size = chunk_size
        offset = padded_end
    if offset != len(data) or data_size is None or data_size == 0:
        raise RuntimeError("voice provider returned malformed or empty WAV audio")
    import io
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            frames = wav.getnframes()
            rate = wav.getframerate()
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            compression = wav.getcomptype()
    except (wave.Error, EOFError) as exc:
        raise RuntimeError(f"voice provider returned unreadable WAV audio: {exc}") from exc
    frame_size = channels * width
    if (compression != "NONE" or not frames or not 8000 <= rate <= 192000
            or channels not in (1, 2) or width not in (1, 2, 3, 4)
            or not frame_size or data_size % frame_size or frames * frame_size != data_size):
        raise RuntimeError("voice provider returned an empty or unsupported WAV file")
    duration = frames / rate
    if duration > max_duration_seconds:
        raise RuntimeError(f"voice provider WAV exceeds {max_duration_seconds:g} seconds")
    return {"frames": frames, "sample_rate": rate, "channels": channels,
            "sample_width": width, "duration_seconds": round(duration, 3)}


class VoiceService:
    def __init__(self, settings, db, *, transport=None):
        self.settings = settings
        self.db = db
        self.endpoint = validate_endpoint(settings.kayock_voice_url)
        self.audio_dir = settings.resolved_data_dir / "audio"
        self.audio_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.client = httpx.AsyncClient(base_url=self.endpoint,
                                        timeout=settings.kayock_voice_timeout_seconds,
                                        transport=transport)
        self._owner_token = f"{os.getpid()}:{uuid.uuid4().hex}"
        self._playing_job: str | None = None
        self._lease_seconds = 5.0

    async def close(self):
        await self.stop_playback()
        await self.client.aclose()

    async def health(self) -> dict[str, Any]:
        try:
            response = await self.client.get("/models")
            response.raise_for_status()
            return {"healthy": True, "endpoint": self.endpoint, "status_code": response.status_code}
        except Exception as exc:
            return {"healthy": False, "endpoint": self.endpoint, "error": str(exc)[:300]}

    async def voices(self) -> list[dict[str, Any]]:
        last: Exception | None = None
        for path in ("/voices", "/models"):
            try:
                response = await self.client.get(path)
                if response.status_code == 404:
                    continue
                response.raise_for_status()
                body = response.json()
                items = body.get("data", []) if isinstance(body, dict) else body
                result = []
                for item in items if isinstance(items, list) else []:
                    if isinstance(item, str):
                        result.append({"voice": item, "name": item})
                    elif isinstance(item, dict):
                        voice = item.get("voice") or item.get("voice_id") or item.get("id")
                        if voice:
                            result.append({**item, "voice": str(voice),
                                           "name": str(item.get("name") or voice)})
                return result
            except Exception as exc:
                last = exc
        raise RuntimeError(f"voice discovery failed: {last or 'no discovery endpoint'}")

    async def synthesize(self, text: str, voice: str) -> tuple[Path, dict[str, Any]]:
        response = await self.client.post("/audio/speech", json={
            "model": self.settings.kayock_voice_model,
            "voice": voice,
            "input": text,
            "response_format": "wav",
        })
        response.raise_for_status()
        audio = response.content
        metadata = validate_wav(audio)
        digest = hashlib.sha256(audio).hexdigest()
        path = self.audio_dir / f"speech-{digest[:24]}.wav"
        if not path.exists():
            path.write_bytes(audio)
        metadata.update({"sha256": digest, "bytes": len(audio), "filename": path.name})
        return path, metadata

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat(timespec="milliseconds")

    def _lease_until(self) -> str:
        return (datetime.now(timezone.utc) + timedelta(seconds=self._lease_seconds)).isoformat(timespec="milliseconds")

    def _claim_playback(self, job_id: str) -> tuple[bool, dict[str, Any] | None]:
        """Claim the single native speaker across processes.

        A pre-existing started operation for this logical job is never replayed:
        after a crash its audible outcome is unknowable, so it becomes uncertain.
        """
        now = self._now()
        with self.db.transaction() as conn:
            existing = conn.execute("SELECT * FROM playback_operations WHERE job_id=?", (job_id,)).fetchone()
            if existing is not None:
                state = existing["state"]
                if state in {"started", "stopping"}:
                    conn.execute("UPDATE playback_operations SET state='uncertain', owner_token=NULL, "
                                 "lease_expires_at=NULL, finished_at=?, detail=? WHERE job_id=?",
                                 (now, "recovery suppressed replay after an incomplete playback attempt", job_id))
                    return False, {"requested": True, "state": "uncertain", "completed": False,
                                   "suppressed_on_recovery": True, "human_confirmed_audible": False}
                return False, {"requested": True, "state": state,
                               "completed": state == "completed", "recovered": True,
                               "human_confirmed_audible": False}
            active = conn.execute(
                "SELECT job_id FROM playback_operations WHERE state IN ('started','stopping') "
                "AND lease_expires_at>? ORDER BY started_at LIMIT 1", (now,)).fetchone()
            if active is not None:
                return False, {"requested": True, "state": "waiting", "completed": False,
                               "blocked_by_job_id": active["job_id"], "human_confirmed_audible": False}
            conn.execute("UPDATE playback_operations SET state='uncertain', owner_token=NULL, "
                         "lease_expires_at=NULL, finished_at=?, detail=? "
                         "WHERE state IN ('started','stopping') AND lease_expires_at<=?",
                         (now, "stale owner lease; audible outcome unknown", now))
            conn.execute("INSERT INTO playback_operations(job_id,state,owner_token,lease_expires_at,started_at) "
                         "VALUES(?, 'started', ?, ?, ?)",
                         (job_id, self._owner_token, self._lease_until(), now))
            return True, None

    def _finish_playback(self, job_id: str, state: str, detail: str = "") -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE playback_operations SET state=?, owner_token=NULL, lease_expires_at=NULL, "
                         "finished_at=?, detail=? WHERE job_id=? AND owner_token=?",
                         (state, self._now(), detail, job_id, self._owner_token))

    async def _heartbeat(self, job_id: str, done: asyncio.Event) -> None:
        while not done.is_set():
            await asyncio.sleep(0.5)
            with self.db.transaction() as conn:
                conn.execute("UPDATE playback_operations SET lease_expires_at=? "
                             "WHERE job_id=? AND owner_token=? AND state IN ('started','stopping')",
                             (self._lease_until(), job_id, self._owner_token))

    async def play(self, job_id: str, path: Path, duration_seconds: float | None = None) -> dict[str, Any]:
        if os.name != "nt":
            raise RuntimeError("native speaker playback is available on Windows only")
        import winsound
        deadline = asyncio.get_running_loop().time() + 120.0
        while True:
            claimed, prior = self._claim_playback(job_id)
            if claimed:
                break
            if prior and prior["state"] != "waiting":
                return prior
            if asyncio.get_running_loop().time() >= deadline:
                return {"requested": True, "state": "failed", "completed": False,
                        "error": "timed out waiting for native speaker ownership",
                        "human_confirmed_audible": False}
            await asyncio.sleep(0.1)
        self._playing_job = job_id
        done = asyncio.Event()
        heartbeat = asyncio.create_task(self._heartbeat(job_id, done))
        if duration_seconds is None:
            with wave.open(str(path), "rb") as wav:
                duration_seconds = wav.getnframes() / wav.getframerate()
        # SND_ASYNC is required for a controllable native playback session.
        # Start and stop are invoked on this same event-loop thread; blocking
        # PlaySound in a worker thread cannot reliably be stopped from another
        # thread on Windows.
        winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_NODEFAULT | winsound.SND_ASYNC)
        expected_end = asyncio.get_running_loop().time() + duration_seconds
        stopped = False
        try:
            while asyncio.get_running_loop().time() < expected_end:
                row = self.db.query_one("SELECT stop_requested,owner_token FROM playback_operations WHERE job_id=?",
                                        (job_id,))
                if row is None or row["owner_token"] != self._owner_token:
                    winsound.PlaySound(None, 0)
                    self._finish_playback(job_id, "uncertain", "speaker ownership was lost")
                    return {"requested": True, "state": "uncertain", "completed": False,
                            "human_confirmed_audible": False}
                if row["stop_requested"]:
                    stopped = True
                    with self.db.transaction() as conn:
                        conn.execute("UPDATE playback_operations SET state='stopping' WHERE job_id=? AND owner_token=?",
                                     (job_id, self._owner_token))
                    winsound.PlaySound(None, 0)
                    break
                await asyncio.sleep(0.05)
            state = "stopped" if stopped else "completed"
            self._finish_playback(job_id, state, "local playback stop requested" if stopped else "")
            return {"requested": True, "state": state, "completed": state == "completed",
                    "backend": "winsound.PlaySound", "human_confirmed_audible": False}
        except asyncio.CancelledError:
            winsound.PlaySound(None, 0)
            self._finish_playback(job_id, "interrupted", "worker task cancelled during playback")
            raise
        except Exception as exc:
            self._finish_playback(job_id, "failed", str(exc)[:300])
            return {"requested": True, "state": "failed", "completed": False,
                    "error": str(exc)[:300], "human_confirmed_audible": False}
        finally:
            done.set()
            heartbeat.cancel()
            self._playing_job = None

    async def stop_playback(self, job_id: str | None = None) -> dict[str, Any]:
        with self.db.transaction() as conn:
            if job_id:
                row = conn.execute("SELECT * FROM playback_operations WHERE job_id=?", (job_id,)).fetchone()
            else:
                row = conn.execute("SELECT * FROM playback_operations WHERE state IN ('started','stopping') "
                                   "ORDER BY started_at LIMIT 1").fetchone()
            if row is None or row["state"] not in {"started", "stopping"}:
                state = row["state"] if row else "not-active"
                return {"local_playback_stopped": state == "stopped", "target_job_id": job_id,
                        "state": state,
                        "remote_synthesis_cancelled": False,
                        "note": "Kayock Voice does not expose synthesis cancellation"}
            conn.execute("UPDATE playback_operations SET stop_requested=1, state='stopping' WHERE job_id=?",
                         (row["job_id"],))
            target = row["job_id"]
        deadline = asyncio.get_running_loop().time() + 10.0
        state = "stopping"
        while asyncio.get_running_loop().time() < deadline:
            current = self.db.query_one("SELECT state FROM playback_operations WHERE job_id=?", (target,))
            state = current["state"] if current else "uncertain"
            if state not in {"started", "stopping"}:
                break
            await asyncio.sleep(0.05)
        return {"local_playback_stopped": state == "stopped", "target_job_id": target,
                "state": state,
                "remote_synthesis_cancelled": False,
                "note": "Kayock Voice does not expose synthesis cancellation"}

    def cleanup(self) -> int:
        import time
        cutoff = time.time() - self.settings.kayock_audio_retention_seconds
        removed = 0
        for path in self.audio_dir.glob("speech-*.wav"):
            if path.stat().st_mtime < cutoff:
                path.unlink(missing_ok=True)
                removed += 1
        return removed

    def speech_spec(self) -> TaskSpec:
        def validate(payload: dict[str, Any]) -> dict[str, Any]:
            unknown = set(payload) - {"text", "voice", "play"}
            if unknown:
                raise PayloadError(f"unknown speech fields: {', '.join(sorted(unknown))}")
            text = payload.get("text")
            if not isinstance(text, str) or not text.strip():
                raise PayloadError("payload.text must be a non-empty string")
            if len(text) > self.settings.kayock_voice_max_chars:
                raise PayloadError(f"payload.text exceeds {self.settings.kayock_voice_max_chars} characters")
            voice = payload.get("voice", self.settings.kayock_voice_default_voice)
            if not isinstance(voice, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", voice):
                raise PayloadError("payload.voice is invalid")
            play = payload.get("play", False)
            if not isinstance(play, bool):
                raise PayloadError("payload.play must be a boolean")
            if play and not self.settings.kayock_auto_play_enabled:
                raise PayloadError("speaker playback is disabled; enable kayock_auto_play_enabled explicitly")
            return {"text": text, "voice": voice, "play": play}

        async def run(ctx: JobContext) -> dict[str, Any]:
            await ctx.checkpoint()
            path, audio = await self.synthesize(ctx.payload["text"], ctx.payload["voice"])
            result = {"voice": ctx.payload["voice"], "synthesis": "completed", "audio": audio,
                      "audio_url": f"/api/voice/audio/{path.name}",
                      "playback": {"requested": bool(ctx.payload["play"]), "completed": False,
                                   "human_confirmed_audible": False}}
            if ctx.payload["play"]:
                result["playback"] = await self.play(ctx.job_id, path, audio["duration_seconds"])
            self.cleanup()
            return result

        return TaskSpec(kind="speech", title="Kayock speech",
                        description="Generate WAV speech and optionally play it through Windows speakers.",
                        default_timeout_seconds=self.settings.kayock_voice_timeout_seconds + 120,
                        validate_fn=validate, run_fn=run)

    def stop_spec(self) -> TaskSpec:
        def validate(payload):
            unknown = set(payload) - {"job_id"}
            if unknown:
                raise PayloadError("speech_stop accepts only optional job_id")
            job_id = payload.get("job_id")
            if job_id is not None and (not isinstance(job_id, str) or not re.fullmatch(r"job_[0-9a-f]{32}", job_id)):
                raise PayloadError("speech_stop.job_id is invalid")
            return {"job_id": job_id}
        async def run(ctx):
            await ctx.checkpoint()
            return await self.stop_playback(ctx.payload.get("job_id"))
        return TaskSpec(kind="speech_stop", title="Stop local speech playback",
                        description="Stops Windows playback only; remote synthesis is not cancelled.",
                        default_timeout_seconds=20, validate_fn=validate, run_fn=run)
