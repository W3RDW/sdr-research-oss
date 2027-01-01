"""Opt-in removal of completed, empty voice and CW recordings."""

import asyncio
import os
import stat
import time
from collections import Counter, deque
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import and_, case, func, or_

from ..config import settings
from ..database import SessionLocal
from ..models import Recording
from .indexer import decoded_text, is_aprs_frequency_hz, is_weather_frequency_hz
from .metrics import indexer_files_deleted
from .transcript_status import CW_NO_DECODE, VOICE_NO_SPEECH
from .transcription import unlink_artifact, voice_retry_marker_path
from .weather_retention import run_weather_retention

_PAGE = 1024
_BATCH = 8
_GRACE = timedelta(minutes=2)


def _candidates(before=None):
    """Advance even across pages of unrelated records. Only return IDs."""
    with SessionLocal() as db:
        # Put the limit before the marker test. A search for the last remaining
        # match must never scan the whole archive in one transaction.
        page = db.query(
            Recording.id, Recording.mode, Recording.created_at, Recording.timestamp,
            case((Recording.mode.in_(("voice", "cw")), Recording.transcript)).label("result"),
        )
        if before is not None:
            page = page.filter(Recording.id < before)
        page = page.order_by(Recording.id.desc()).limit(_PAGE).subquery()
        trim = func.btrim if db.get_bind().dialect.name == "postgresql" else func.trim
        marker = func.lower(trim(page.c.result, " \t\n\r\v\f"))
        matched = or_(
            and_(page.c.mode == "voice", marker.in_(VOICE_NO_SPEECH)),
            and_(page.c.mode == "cw", marker == CW_NO_DECODE),
        )
        created = func.coalesce(page.c.created_at, page.c.timestamp)
        cutoff = datetime.now(timezone.utc).replace(tzinfo=None) - _GRACE
        eligible = and_(matched, or_(created.is_(None), created <= cutoff))
        rows = db.query(page.c.id, eligible).order_by(page.c.id.desc()).all()
    return [key for key, eligible in rows if eligible], rows[-1][0] if len(rows) == _PAGE else None


def _stat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _remove_files(rec, now):
    """Validate ownership and current decoder state before unlinking anything."""
    if (not rec.audio_path or not rec.filename or "aprs" in (rec.source_sdr or "").lower()
            or "aprs" in (rec.frequency_label or "").lower()):
        return False
    wav = Path(rec.audio_path)
    if wav.name != rec.filename or wav.suffix != ".wav":
        return False
    # Voice also processes FM clips routed through the pager inbox.
    inboxes = ("voice", "pager") if rec.mode == "voice" else ("cw",)
    if wav.parent.name not in inboxes or wav.parent.parent != Path(settings.audio_base_path):
        return False
    channel = wav.stem.removeprefix("cw_").split("_", 1)[0]
    if is_aprs_frequency_hz(rec.frequency_hz) or (channel.isdigit() and is_aprs_frequency_hz(int(channel))):
        return False

    txt = Path(settings.text_base_path, rec.mode, wav.with_suffix(".txt").name)
    if rec.text_path and Path(rec.text_path) != txt:
        return False
    if stat.S_ISLNK(wav.parent.lstat().st_mode) or stat.S_ISLNK(txt.parent.lstat().st_mode):
        return False
    if rec.mode == "voice":
        if _stat(Path(voice_retry_marker_path(str(wav), settings.text_base_path))):
            return False
        # Give the independent SAME worker its scan window. Its event files
        # are in a separate directory and are never targets here.
        if (is_weather_frequency_hz(rec.frequency_hz) and rec.timestamp
                and now - rec.timestamp < timedelta(days=1)
                and not _stat(wav.with_suffix(".eas.checked")) and not _stat(txt.parent.parent / "eas" / txt.name)):
            return False

    audio = _stat(wav)
    result = _stat(txt)
    if audio and not stat.S_ISREG(audio.st_mode):
        return False
    if audio and not result:
        return False  # A missing result may be in the middle of a retry.
    if result:
        if not stat.S_ISREG(result.st_mode) or result.st_size > 4096:
            return False
        if rec.mode == "cw" and audio and audio.st_mtime_ns > result.st_mtime_ns:
            return False  # A touched WAV is queued for a new Morse decode.
        # Historical CW indexing also used the negative label for decoder
        # failures. Require the sidecar, when present, to agree with the row.
        with open(txt, encoding="utf-8", opener=_open_result) as f:
            current = decoded_text(rec.mode, f.read(4097).strip())
        if current.lower() != rec.transcript.strip().lower():
            return False

    # Always remove the WAV first so the indexer cannot rediscover it without
    # a result. FileNotFound is idempotent, other errors leave the row for retry.
    unlink_artifact(str(wav))
    unlink_artifact(str(txt))
    for cached, directory, ext in ((rec.waveform_cached, "waveforms", "json"),
                                   (rec.spectrogram_cached, "spectrograms", "png")):
        if (cached and any(Path(cached) == Path(root, directory, f"{rec.id}.{ext}")
                           for root in (settings.cache_path, "/tmp/sdr-viewer-cache"))
                and not Path(cached).parent.is_symlink()):
            unlink_artifact(cached)
    return True


def _open_result(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW)


def _delete_batch(ids):
    removed = Counter()
    for key in ids:
        try:
            with SessionLocal() as db:
                # Recheck after acquiring the lock shared with edits and retries.
                query = db.query(Recording).filter(Recording.id == key, Recording.mode.in_(("voice", "cw")))
                rec = query.with_for_update(skip_locked=True).first()
                if not rec:
                    continue
                markers = {"voice": VOICE_NO_SPEECH, "cw": (CW_NO_DECODE,)}.get(rec.mode, ())
                if (rec.transcript or "").strip().lower() not in markers:
                    continue
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                created = rec.created_at or rec.timestamp
                if created and now - created < _GRACE:
                    continue
                if not _remove_files(rec, now):
                    continue
                mode = rec.mode
                # Partitioned installations use (id, mode) as the primary key.
                query.filter(Recording.mode == mode).delete(synchronize_session=False)
                db.commit()
                removed[mode] += 1
                indexer_files_deleted.labels(reason=f"empty_{mode}").inc()
        except (OSError, UnicodeError) as exc:
            removed["errors"] += 1
            if removed["errors"] == 1:
                print(f"[EmptyDecodes] File cleanup deferred ({type(exc).__name__})", flush=True)
    return removed


async def run_empty_decode_cleanup():
    """Drain newest first, revisiting recent results while working backwards."""
    pending = deque()
    recent = deque()
    before = None
    next_recent = next_archive = next_report = 0
    totals = Counter()
    heartbeat = os.getenv("EMPTY_DECODE_HEARTBEAT_PATH")
    while settings.auto_delete_empty_decodes:
        try:
            now = time.monotonic()
            if not pending and now >= next_archive:
                first_page = before is None
                ids, before = await asyncio.to_thread(_candidates, before)
                pending.extend(ids)
                if first_page:
                    next_recent = now + 30
                if before is None:
                    next_archive = now + 6 * 3600
            if not recent and now >= next_recent:
                ids, _ = await asyncio.to_thread(_candidates)
                recent.extend(ids)
                next_recent = now + 30
            # Alternate the two queues. An inaccessible first file must not
            # prevent later results or old recordings from being visited.
            batch = []
            while (recent or pending) and len(batch) < _BATCH:
                for queue in (recent, pending):
                    if queue and len(batch) < _BATCH:
                        key = queue.popleft()
                        if key not in batch:
                            batch.append(key)
            result = await asyncio.to_thread(_delete_batch, batch) if batch else Counter()
            totals.update(result)
            if now >= next_report:
                if heartbeat:
                    Path(heartbeat).touch()
                print(f"[EmptyDecodes] Removed voice={totals['voice']} cw={totals['cw']} "
                      f"file_errors={totals['errors']} archive_active={bool(pending or before)}", flush=True)
                next_report = now + 30
            await asyncio.sleep(30 if result["errors"] else 1)
        except Exception as exc:
            print(f"[EmptyDecodes] Retry after {type(exc).__name__}", flush=True)
            await asyncio.sleep(30)


async def _run_worker():
    await asyncio.gather(run_empty_decode_cleanup(), run_weather_retention())


if __name__ == "__main__":
    if not settings.auto_delete_empty_decodes:
        raise SystemExit("Set AUTO_DELETE_EMPTY_DECODES=true to enable cleanup")
    asyncio.run(_run_worker())
