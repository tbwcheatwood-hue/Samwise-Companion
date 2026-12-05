"""Subprocess helper for cross-process playback ownership tests."""
from __future__ import annotations

import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from samwise_companion.config import Settings
from samwise_companion.db import Database
from samwise_companion.voice import VoiceService


db_path, job_id, hold = Path(sys.argv[1]), sys.argv[2], float(sys.argv[3])
db = Database(db_path)
settings = Settings(data_dir=db_path.parent)
service = VoiceService(settings, db)
claimed, status = service._claim_playback(job_id)
print(json.dumps({"claimed": claimed, "status": status}), flush=True)
time.sleep(hold)
asyncio.run(service.client.aclose())
db.close()
