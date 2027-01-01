"""Opt-in age limit for NOAA weather radio: voice broadcasts and SAME alerts."""

import asyncio
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import or_

from ..config import settings
from ..database import SessionLocal
from ..models import Recording
from .known_freqs import is_weather_frequency_hz
from .transcript_status import weather_voice_sql

_NAME = re.compile(r"((\d{9})_(\d{10}))\.")
_INTERVAL = 3600


def _expired_files(folder, cutoff, alerts=frozenset(), every_channel=False):
    """Yield (stem, path) of weather files whose name carries a time before cutoff."""
    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                name = _NAME.match(entry.name)
                if (name and int(name[3]) < cutoff and entry.is_file(follow_symlinks=False)
                        and (every_channel or name[1] in alerts or is_weather_frequency_hz(int(name[2])))):
                    yield name[1], entry.path
    except FileNotFoundError:
        return


def remove_expired_weather(now=None):
    """Remove files by name, so clips the indexer never saw go as well, then the rows."""
    days = settings.weather_retention_days
    if days <= 0:
        return None
    now = now or datetime.now(timezone.utc)
    limit = now - timedelta(days=days)
    cutoff = limit.timestamp()
    audio, text = Path(settings.audio_base_path), Path(settings.text_base_path)
    files = errors = 0
    # Everything in the SAME folder is weather, also when an older receiver
    # named the clip after an off-channel peak.
    alerts = {stem for stem, _ in _expired_files(text / "eas", cutoff, every_channel=True)}
    # Audio goes first, or the voice worker could transcribe a clip again.
    for folder in (audio / "voice", audio / "pager", text / "voice", text / "eas"):
        for _, path in list(_expired_files(folder, cutoff, alerts, folder.name == "eas")):
            try:
                os.unlink(path)
                files += 1
            except FileNotFoundError:
                pass
            except OSError:
                errors += 1  # the next pass finds the file again by its name
    with SessionLocal() as db:
        rows = db.query(Recording).filter(
            Recording.timestamp < limit.astimezone(timezone.utc).replace(tzinfo=None),
            or_(weather_voice_sql(), Recording.mode == "eas"),
        ).delete(synchronize_session=False)
        db.commit()
    return files, rows, errors


async def run_weather_retention():
    while settings.weather_retention_days > 0:
        try:
            files, rows, errors = await asyncio.to_thread(remove_expired_weather)
            if files or rows or errors:
                print(f"[WeatherRetention] Older than {settings.weather_retention_days}d: removed files={files} "
                      f"recordings={rows} file_errors={errors}", flush=True)
        except Exception as exc:
            print(f"[WeatherRetention] Retry in an hour after {type(exc).__name__}", flush=True)
        await asyncio.sleep(_INTERVAL)
