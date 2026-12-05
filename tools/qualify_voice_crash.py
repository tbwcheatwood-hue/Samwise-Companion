"""Qualification helper: terminate native playback and verify replay suppression."""
from __future__ import annotations

import argparse
import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from samwise_companion.config import Settings, ensure_data_dir
from samwise_companion.db import Database
from samwise_companion.voice import VoiceService, validate_wav


async def child(data_dir: Path, audio: Path, job_id: str) -> None:
    db = Database(data_dir / "samwise.db")
    service = VoiceService(Settings(data_dir=data_dir), db)
    duration = validate_wav(audio.read_bytes())["duration_seconds"]
    await service.play(job_id, audio, duration)


def parent(data_dir: Path, audio: Path) -> int:
    data_dir, audio = data_dir.resolve(), audio.resolve()
    ensure_data_dir(Settings(data_dir=data_dir))
    db = Database(data_dir / "samwise.db")
    job_id = "job_" + "c" * 32
    proc = subprocess.Popen([sys.executable, __file__, "--child", "--data-dir", str(data_dir),
                             "--audio", str(audio), "--job-id", job_id],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        row = db.query_one("SELECT state FROM playback_operations WHERE job_id=?", (job_id,))
        if row and row["state"] == "started":
            break
        if proc.poll() is not None:
            raise RuntimeError(proc.stderr.read())
        time.sleep(0.02)
    else:
        proc.kill()
        raise RuntimeError("child did not start playback")
    proc.terminate()
    proc.wait(timeout=10)
    recovered = VoiceService(Settings(data_dir=data_dir), db)
    claimed, status = recovered._claim_playback(job_id)
    print(json.dumps({"child_exit": proc.returncode, "claimed": claimed, "recovery": status}, indent=2))
    asyncio.run(recovered.client.aclose())
    db.close()
    return 0 if not claimed and status and status.get("state") == "uncertain" else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--job-id", default="")
    args = parser.parse_args()
    if args.child:
        asyncio.run(child(args.data_dir, args.audio, args.job_id))
    else:
        raise SystemExit(parent(args.data_dir, args.audio))
