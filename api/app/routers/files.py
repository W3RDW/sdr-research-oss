import io
import os
import re
import zipfile
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Optional, List

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse, FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, func, or_, text as sql_text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, defer

from ..database import get_db
from ..models import CallsignInfo, Recording, Repeater
from ..services.known_freqs import classify_frequency_group, frequency_group_label
from ..services.transcript_status import (
    CW_NO_DECODE, UNCONFIRMED_SPEECH, VOICE_NO_SPEECH, has_transcript_sql, recording_feed_sql, same_feed_sql,
    transcript_status as _transcript_status, weather_voice_sql,
)
from ..services.tagging import extract_callsign_tags, normalize_callsign, parse_ai_tags
from ..services.transcription import queue_retranscription, unlink_artifact
from .stats import tag_counts

router = APIRouter()


class UpdateRecordingRequest(BaseModel):
    ai_tags: Optional[List[str]] = None
    transcript: Optional[str] = None


class ModeChangeRequest(BaseModel):
    mode: str  # "voice" or "cw"

class BulkDeleteRequest(BaseModel):
    ids: List[int]


class BulkDeleteFilteredRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, str_min_length=1)
    tag: Optional[str] = None
    repeater: Optional[str] = None
    expected_count: Optional[int] = Field(default=None, ge=1)
    mode: Optional[str] = None
    frequency_min: Optional[float] = None
    frequency_max: Optional[float] = None
    q: Optional[str] = None
    callsign: Optional[str] = None
    date_from: Optional[datetime] = None
    date_to: Optional[datetime] = None
    date_tz: Optional[str] = None
    audio_only: bool = False
    duration_min: Optional[float] = None
    duration_max: Optional[float] = None
    has_transcript: Optional[bool] = None
    transcript_pending: Optional[bool] = None
    dry_run: bool = False


_VALID_MODES = {"cw", "voice", "aprs", "pager", "eas", "acars", "vdl2", "hfdl", "sstv"}

def _validate_mode(mode: Optional[str]):
    if mode is not None and mode not in _VALID_MODES:
        raise HTTPException(status_code=422, detail=f"mode must be one of: {', '.join(sorted(_VALID_MODES))}")


def _validate_duration_bounds(duration_min: Optional[float], duration_max: Optional[float]):
    if (
        duration_min is not None
        and duration_max is not None
        and duration_min > duration_max
    ):
        raise HTTPException(
            status_code=422,
            detail="duration_min cannot be greater than duration_max",
        )


def _all_tags(callsign_tags: List[str], ai_tags: List[str]) -> List[str]:
    return list(dict.fromkeys(callsign_tags + ai_tags))


def _frequency_group_fields(
    frequency_hz: Optional[float],
    frequency_label: Optional[str],
    mode: Optional[str] = None,
    repeater_id: Optional[int] = None,
) -> dict:
    group = classify_frequency_group(
        frequency_hz=frequency_hz,
        label=frequency_label,
        mode=mode,
        repeater_id=repeater_id,
    )
    return {
        "frequency_group": group,
        "frequency_group_label": frequency_group_label(group),
    }


def _zone(name: str):
    try:
        return ZoneInfo(name)
    except (ValueError, OSError, ZoneInfoNotFoundError):
        raise HTTPException(status_code=422, detail="Invalid time zone")


def _day_start(day, zone):
    # Stored timestamps are naive UTC. Local midnights can be 23 or 25 hours apart.
    return datetime.combine(day, datetime.min.time(), zone).astimezone(UTC).replace(tzinfo=None)


_AUDIO_MODES = ("voice", "cw")


def _with_audio_path(query):
    return query.filter(Recording.audio_path.isnot(None), Recording.audio_path != "")


def _callsign_match(normalized: str):
    # normalize_callsign gives us only A-Z and 0-9. Match the same substring
    # through punctuation/whitespace without rewriting every transcript.
    if len(normalized) > 20:
        raise HTTPException(status_code=422, detail="Callsign is too long")
    return func.upper(Recording.transcript).regexp_match("[^A-Z0-9]*".join(normalized))


def _archive_read(db: Session, read, *, optional_count: bool = False):
    """Bound these read-only requests without changing the pooled connection."""
    try:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(
                sql_text("SELECT set_config('statement_timeout', :timeout, true)"),
                {"timeout": "1s" if optional_count else "6s"},
            )
        return read()
    except DBAPIError as exc:
        # SQLSTATE 57014 also covers explicit cancellations by an operator.
        code = getattr(exc.orig, "pgcode", None) or getattr(exc.orig, "sqlstate", None)
        if code != "57014" or "statement timeout" not in str(exc.orig).lower():
            raise
        db.rollback()
        if optional_count:
            return None
        raise HTTPException(
            status_code=503, detail="Archive query timed out. Please retry.",
            headers={"Retry-After": "5"},
        ) from exc


def _apply_recording_filters(
    query,
    mode: Optional[str] = None,
    frequency_min: Optional[float] = None,
    frequency_max: Optional[float] = None,
    q: Optional[str] = None,
    callsign: Optional[str] = None,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    date_tz: Optional[str] = None,
    audio_only: bool = False,
    duration_min: Optional[float] = None,
    duration_max: Optional[float] = None,
    has_transcript: Optional[bool] = None,
    transcript_pending: Optional[bool] = None,
    weather_only: bool = False,
):
    # Apply before pagination, counting and filtered deletion. SAME alerts
    # and APRS packets on the same channels remain independent records.
    if weather_only or not mode or mode == "voice":
        query = query.filter(recording_feed_sql(weather_only))
    # Combining mode IN (...) with mode = ... can make PostgreSQL read
    # the whole mode index instead of the bounded (mode, timestamp) range.
    if (audio_only or transcript_pending is True) and mode not in _AUDIO_MODES:
        query = query.filter(Recording.mode.in_(_AUDIO_MODES))
    if mode:
        query = query.filter(Recording.mode == mode)
    if frequency_min is not None:
        query = query.filter(Recording.frequency_hz >= frequency_min)
    if frequency_max is not None:
        query = query.filter(Recording.frequency_hz <= frequency_max)

    if q:
        cleaned_q = q.strip()
        if cleaned_q:
            search_query = func.plainto_tsquery("english", cleaned_q)
            query = query.filter(
                or_(
                    Recording.search_vector.op("@@")(search_query),
                    Recording.transcript.ilike(f"%{cleaned_q}%"),
                )
            )

    if callsign:
        normalized_callsign = normalize_callsign(callsign)
        if normalized_callsign:
            query = query.filter(_callsign_match(normalized_callsign))

    if audio_only:
        query = _with_audio_path(query)
    if date_tz:
        # Only the station calendar picker opts into whole-day semantics.
        zone = _zone(date_tz)
        if date_from:
            query = query.filter(Recording.timestamp >= _day_start(date_from.date(), zone))
        if date_to:
            query = query.filter(Recording.timestamp < _day_start(date_to.date() + timedelta(days=1), zone))
    else:
        if date_from:
            query = query.filter(Recording.timestamp >= date_from)
        if date_to:
            query = query.filter(Recording.timestamp <= date_to)
    if duration_min is not None:
        query = query.filter(Recording.duration_seconds >= duration_min)
    if duration_max is not None:
        query = query.filter(Recording.duration_seconds <= duration_max)

    if has_transcript is not None:
        present = has_transcript_sql(Recording.transcript)
        query = query.filter(present if has_transcript else ~present)

    if transcript_pending is True:
        query = query.filter(Recording.transcript.is_(None))

    return query


def _apply_tag_filter(query, tag: Optional[str]):
    """Filter by an AI or callsign tag substring present in the JSON tags list."""
    if not tag:
        return query
    cleaned = tag.strip().lower()
    if not cleaned:
        return query
    # ai_tags is JSONB — cast to text for ILIKE compatibility
    from sqlalchemy import String as _StrType
    query = query.filter(Recording.ai_tags.cast(_StrType).ilike(f'%"{cleaned}"%'))
    return query


def _browse_scope(query, mode, callsign, tag, repeater):
    if not mode and not callsign:
        query = query.filter(Recording.mode != "aprs")
    query = _apply_tag_filter(query, tag)

    if repeater:
        query = (
            query
            .join(Repeater, Recording.repeater_id == Repeater.id)
            .filter(Repeater.callsign.ilike(f"%{repeater.strip().upper()}%"))
        )
    return query


@router.get("/browse")
def browse_files(
    response: Response,
    mode: Optional[str] = Query(None, pattern="^(cw|voice|aprs|pager|eas|acars|vdl2|hfdl|sstv)$"),
    frequency_min: Optional[float] = None,
    frequency_max: Optional[float] = None,
    q: Optional[str] = Query(None, min_length=1),
    callsign: Optional[str] = Query(None, min_length=1, max_length=20),
    tag: Optional[str] = Query(None, min_length=1, max_length=50),
    repeater: Optional[str] = Query(None, min_length=1, max_length=20),
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    date_tz: Optional[str] = None,
    audio_only: bool = False,
    duration_min: Optional[float] = Query(None, ge=0),
    duration_max: Optional[float] = Query(None, ge=0),
    has_transcript: Optional[bool] = None,
    transcript_pending: Optional[bool] = None,
    weather_only: bool = False,
    include_total: bool = True,
    include_preview: bool = False,
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """List regular recordings, or only NOAA voice broadcasts with weather_only.

    Use has_more for pagination. The total is null if omitted or if counting times out.
    """
    _validate_duration_bounds(duration_min, duration_max)
    if include_preview:
        response.headers["Cache-Control"] = "private, no-store"

    query = _apply_recording_filters(
        db.query(Recording),
        mode=mode,
        frequency_min=frequency_min,
        frequency_max=frequency_max,
        q=q,
        callsign=callsign,
        date_from=date_from,
        date_to=date_to,
        date_tz=date_tz,
        audio_only=audio_only,
        duration_min=duration_min,
        duration_max=duration_max,
        has_transcript=has_transcript,
        transcript_pending=transcript_pending,
        weather_only=weather_only,
    )
    query = _browse_scope(query, mode, callsign, tag, repeater)
    offset = (page - 1) * limit
    page_query = (
        query.options(defer(Recording.search_vector))
        .order_by(desc(Recording.timestamp), desc(Recording.id))
        .offset(offset).limit(limit + 1)
    )
    recordings = _archive_read(db, page_query.all)
    has_more = len(recordings) > limit
    # A timed-out count rolls back the transaction and expires ORM objects.
    # Finish the page first so it never needs to re-fetch individual rows.
    items = [_recording_summary(r, include_preview) for r in recordings[:limit]]
    total = None
    if include_total:
        if not has_more and (recordings or offset == 0):
            total = offset + len(recordings)
        else:
            count = query.with_entities(func.count())
            total = _archive_read(db, count.scalar, optional_count=True)

    return {
        "total": total,
        "has_more": has_more,
        "page": page,
        "limit": limit,
        "items": items,
    }


def _transcript_reason(recording):
    return {
        **dict.fromkeys(VOICE_NO_SPEECH, "No speech detected"),
        UNCONFIRMED_SPEECH: "Speech unconfirmed. Audio available for review.",
        CW_NO_DECODE: "No decodable CW",
        "[cw decode failed]": "CW decoding failed",
        "[no transcribable audio]": "No result from the voice decoder",
        "[recording too long for auto-transcribe]": "Too long for automatic transcription",
    }.get((recording.transcript or "").strip().lower())


def _recording_summary(r, preview):
    status = _transcript_status(r)
    callsigns = extract_callsign_tags(r.transcript)
    tags = parse_ai_tags(r.ai_tags)
    result = {
        "id": r.id,
        "filename": r.filename,
        "has_audio": bool(r.audio_path),
        "mode": r.mode,
        "frequency_hz": r.frequency_hz,
        "frequency_label": r.frequency_label,
        **_frequency_group_fields(r.frequency_hz, r.frequency_label, r.mode, r.repeater_id),
        "timestamp": r.timestamp.isoformat() if r.timestamp else None,
        "duration_seconds": r.duration_seconds,
        "has_transcript": status == "yes",
        "transcript_status": status,
        "transcript_reason": _transcript_reason(r),
        "signal_db": r.signal_db,
        "source_sdr": getattr(r, "source_sdr", None),
        "callsign_tags": callsigns,
        "ai_tags": tags,
        "tags": _all_tags(callsigns, tags),
    }
    if preview and status == "yes" and r.mode in ("voice", "cw"):
        snippet = " ".join(r.transcript.split())
        result["transcript_preview"] = snippet[:180] + ("…" if len(snippet) > 180 else "")
    return result


@router.get("/recent")
def recent_audio(response: Response, tz: str = "UTC", db: Session = Depends(get_db)):
    """Today's indexed voice/CW audio and recent clips independent of archive statistics."""
    response.headers["Cache-Control"] = "private, no-store"
    now = datetime.now(UTC)
    zone = _zone(tz)
    day = now.astimezone(zone).date()
    end = now.replace(tzinfo=None)
    start = _day_start(day, zone)
    audio = _with_audio_path(db.query(Recording)).filter(Recording.timestamp <= end)
    weather = weather_voice_sql()
    counts = (
        audio.filter(Recording.mode.in_(_AUDIO_MODES), Recording.timestamp >= start)
        .with_entities(
            Recording.mode, Recording.source_sdr, func.count().label("total"),
            func.count().filter(Recording.transcript.is_(None), weather.is_not(True)).label("pending"),
            func.count().filter(weather).label("weather"),
        )
        .group_by(Recording.mode, Recording.source_sdr).all()
    )
    by_mode = {}
    by_source = {}
    for row in counts:
        by_mode[row.mode] = by_mode.get(row.mode, 0) + row.total - row.weather
        if row.source_sdr:
            source = by_source.setdefault(row.source_sdr, {"voice": 0, "cw": 0, "weather": 0})
            source[row.mode] += row.total - row.weather
            source["weather"] += row.weather
    # Keep yesterday's last clips visible across midnight. Separate limits
    # prevent bursts of undecodable CW from pushing voice or text off the page.
    recent = audio.filter(recording_feed_sql(), Recording.timestamp >= end - timedelta(hours=24)).order_by(
        Recording.timestamp.desc(), Recording.id.desc())
    feeds = {
        mode: [_recording_summary(r, True) for r in recent.filter(Recording.mode == mode).limit(15)]
        for mode in _AUDIO_MODES
    }
    # Apply the same final quality check as the player before limiting results.
    candidates = recent.filter(
        Recording.mode.in_(_AUDIO_MODES), has_transcript_sql(Recording.transcript)
    )
    feeds["text"] = []
    for r in candidates.yield_per(30):
        if _transcript_status(r) == "yes":
            feeds["text"].append(_recording_summary(r, True))
            if len(feeds["text"]) == 15:
                break
    return {
        "date": day.isoformat(),
        "as_of": now.isoformat(),
        "total": sum(by_mode.values()),
        "by_mode": by_mode,
        "by_source": by_source,
        "weather": sum(row.weather for row in counts),
        "pending": sum(row.pending for row in counts),
        "feeds": feeds,
    }


@router.get("/callsign/{callsign}")
def get_callsign_info(callsign: str, db: Session = Depends(get_db)):
    """Return operator info and recording statistics for a callsign."""
    cs = callsign.strip().upper()
    # Strip SSID (e.g. W1AW-8 → W1AW) for operator DB lookup
    base_cs = re.sub(r"-\w+$", "", cs)
    info = db.get(CallsignInfo, cs)
    if info is None and cs != base_cs:
        info = db.get(CallsignInfo, base_cs)
    normalized_cs = normalize_callsign(cs)
    total = 0
    first_heard = None
    last_heard = None
    total_airtime = 0.0
    if normalized_cs:
        stats = db.query(
            func.count(), func.min(Recording.timestamp),
            func.max(Recording.timestamp), func.sum(Recording.duration_seconds),
        ).filter(_callsign_match(normalized_cs))
        total, first_heard, last_heard, total_airtime = _archive_read(db, stats.one)
    return {
        "callsign": cs,
        "operator": {
            "name": info.name,
            "qth_city": info.qth_city,
            "qth_state": info.qth_state,
            "license_class": info.license_class,
            "grid": info.grid,
        } if info else None,
        "total_recordings": total,
        "first_heard": first_heard.isoformat() if first_heard else None,
        "last_heard": last_heard.isoformat() if last_heard else None,
        "total_airtime_seconds": round(total_airtime or 0.0, 1),
    }


# `:int` keeps this from swallowing "/bookmarks" and "/export-zip" below.
@router.get("/{file_id:int}")
def get_file(file_id: int, db: Session = Depends(get_db)):
    """Get file metadata and transcript."""
    recording = db.query(Recording).filter(Recording.id == file_id).first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")

    callsign_tags = extract_callsign_tags(recording.transcript)
    ai_tags = parse_ai_tags(recording.ai_tags)

    # Repeater info
    repeater_info = None
    if recording.repeater_id:
        rep = db.query(Repeater).filter(Repeater.id == recording.repeater_id).first()
        if rep:
            repeater_info = {
                "id": rep.id,
                "callsign": rep.callsign,
                "location": rep.location,
                "county": rep.county,
                "state": rep.state,
                "frequency_hz": rep.frequency_hz,
                "input_hz": rep.input_hz,
                "pl_tone": rep.pl_tone,
                "digital_modes": [m.strip() for m in rep.digital_modes.split(",")] if rep.digital_modes else [],
                "linked_nodes": rep.linked_nodes,
                "use": rep.use,
            }

    # Operator info for callsigns heard in transcript
    operators = []
    for cs in callsign_tags[:5]:
        info = db.query(CallsignInfo).filter(CallsignInfo.callsign == cs).first()
        if info:
            operators.append({
                "callsign": info.callsign,
                "name": info.name,
                "qth_city": info.qth_city,
                "qth_state": info.qth_state,
                "license_class": info.license_class,
                "grid": info.grid,
            })

    # Resolve the matching clip at read time. Either decoder can finish
    # first, and voice audio can expire before its SAME record.
    source_audio_id = None
    if recording.mode == "eas" and re.fullmatch(r"eas_\d+_\d+\.txt", recording.filename):
        source_audio_id = db.query(Recording.id).filter(
            Recording.filename == recording.filename[4:-4] + ".wav",
            Recording.mode == "voice", Recording.audio_path.isnot(None),
        ).scalar()

    return {
        "id": recording.id,
        "filename": recording.filename,
        "mode": recording.mode,
        "frequency_hz": recording.frequency_hz,
        "timestamp": recording.timestamp.isoformat() if recording.timestamp else None,
        "duration_seconds": recording.duration_seconds,
        # The native player prefers any nonempty text over the result reason.
        "transcript": (None if (recording.transcript or "").strip().lower() == UNCONFIRMED_SPEECH
                       else recording.transcript),
        "transcript_status": _transcript_status(recording),
        "transcript_reason": _transcript_reason(recording),
        "frequency_label": recording.frequency_label,
        **_frequency_group_fields(recording.frequency_hz, recording.frequency_label, recording.mode, recording.repeater_id),
        "callsign_tags": callsign_tags,
        "ai_tags": ai_tags,
        "tags": _all_tags(callsign_tags, ai_tags),
        "signal_db": recording.signal_db,
        "source_sdr": getattr(recording, "source_sdr", None),
        "has_audio": bool(recording.audio_path),
        "source_audio_id": source_audio_id,
        "has_waveform": recording.waveform_cached is not None,
        "has_spectrogram": recording.spectrogram_cached is not None,
        "repeater": repeater_info,
        "operators": operators,
    }


@router.get("/{file_id}/neighbors")
def get_file_neighbors(file_id: int, db: Session = Depends(get_db)):
    """Get previous and next recording IDs by timestamp."""
    recording = db.query(Recording).filter(Recording.id == file_id).first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")
    # Keep automatic playback within the recording's own feed.
    column = Recording.timestamp if recording.timestamp else Recording.id
    value = recording.timestamp or file_id
    neighbors = db.query(Recording.id).filter(same_feed_sql(recording))
    prev_rec = neighbors.filter(column < value).order_by(column.desc()).first()
    next_rec = neighbors.filter(column > value).order_by(column).first()
    return {
        "prev_id": prev_rec[0] if prev_rec else None,
        "next_id": next_rec[0] if next_rec else None,
    }


@router.get("/{file_id}/related")
def get_related_recordings(file_id: int, db: Session = Depends(get_db)):
    """Get nearby recordings on the same frequency (±10 kHz, ±1 hour)."""
    recording = db.query(Recording).filter(Recording.id == file_id).first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")
    items = []
    if recording.frequency_hz is not None and recording.timestamp is not None:
        ts_min = recording.timestamp - timedelta(hours=1)
        ts_max = recording.timestamp + timedelta(hours=1)
        freq_min = recording.frequency_hz - 10000
        freq_max = recording.frequency_hz + 10000
        rows = (
            db.query(Recording)
            .filter(
                Recording.id != recording.id,
                same_feed_sql(recording),
                Recording.frequency_hz.between(freq_min, freq_max),
                Recording.timestamp.between(ts_min, ts_max),
            )
            .order_by(desc(Recording.timestamp))
            .limit(10)
            .all()
        )
        for r in rows:
            cs_tags = extract_callsign_tags(r.transcript)
            ai_tags_list = parse_ai_tags(r.ai_tags)
            items.append({
                "id": r.id,
                "filename": r.filename,
                "mode": r.mode,
                "frequency_hz": r.frequency_hz,
                "frequency_label": r.frequency_label,
                **_frequency_group_fields(r.frequency_hz, r.frequency_label, r.mode, r.repeater_id),
                "timestamp": r.timestamp.isoformat() if r.timestamp else None,
                "duration_seconds": r.duration_seconds,
                "has_transcript": _transcript_status(r) == "yes",
                "transcript_status": _transcript_status(r),
                "callsign_tags": cs_tags,
                "ai_tags": ai_tags_list,
                "tags": _all_tags(cs_tags, ai_tags_list),
            })
    return {"items": items, "count": len(items)}


@router.patch("/{file_id}")
def update_recording(
    file_id: int, body: UpdateRecordingRequest, db: Session = Depends(get_db)
):
    """Update mutable fields on a recording (ai_tags and/or transcript)."""
    recording = db.query(Recording).filter(Recording.id == file_id).with_for_update().first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")

    if body.ai_tags is not None:
        from ..services.tagging import dump_ai_tags
        recording.ai_tags = dump_ai_tags(body.ai_tags)

    if body.transcript is not None:
        from ..services.indexer import update_search_vector
        new_transcript = body.transcript.strip() or None
        recording.transcript = new_transcript
        db.execute(
            sql_text("UPDATE recordings SET search_vector = NULL WHERE id = :id"),
            {"id": recording.id},
        )
        db.commit()
        if new_transcript:
            update_search_vector(db, recording.id, new_transcript)
    else:
        db.commit()
    ai_tags = parse_ai_tags(recording.ai_tags)
    callsign_tags = extract_callsign_tags(recording.transcript)
    return {
        "id": recording.id,
        "ai_tags": ai_tags,
        "callsign_tags": callsign_tags,
        "tags": _all_tags(callsign_tags, ai_tags),
        "transcript": recording.transcript,
    }


@router.patch("/{file_id}/mode")
def reclassify_recording_mode(
    file_id: int, body: ModeChangeRequest, db: Session = Depends(get_db)
):
    """Reclassify a voice recording as CW or vice versa.

    Moves the audio file to the appropriate directory, deletes any existing
    transcript, and resets mode so the correct decoder re-processes it.
    """
    from ..config import settings as _settings

    def _unlink(p):
        try:
            if p and os.path.exists(p):
                os.remove(p)
        except OSError:
            pass

    recording = db.query(Recording).filter(Recording.id == file_id).with_for_update().first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")

    new_mode = body.mode
    if new_mode not in ("voice", "cw"):
        raise HTTPException(status_code=400, detail="Mode must be 'voice' or 'cw'")
    if recording.mode not in ("voice", "cw"):
        raise HTTPException(
            status_code=400,
            detail=f"Cannot reclassify recordings with mode='{recording.mode}'"
        )
    if recording.mode == new_mode:
        raise HTTPException(status_code=400, detail=f"Recording is already mode='{new_mode}'")

    # Move audio file to the directory the target decoder watches
    new_audio_path = recording.audio_path
    if recording.audio_path and os.path.exists(recording.audio_path):
        old_base = os.path.basename(recording.audio_path)
        if new_mode == "cw":
            new_name = old_base if old_base.startswith("cw_") else f"cw_{old_base}"
            new_audio_path = os.path.join(_settings.audio_base_path, "cw", new_name)
        else:
            new_name = old_base[3:] if old_base.startswith("cw_") else old_base
            new_audio_path = os.path.join(_settings.audio_base_path, "voice", new_name)
        os.makedirs(os.path.dirname(new_audio_path), exist_ok=True)
        os.rename(recording.audio_path, new_audio_path)
        # Touch so the incremental mtime scanner picks it up on next cycle.
        # os.rename preserves the original mtime, which may predate the
        # scanner's last-run timestamp, causing the file to be skipped.
        try:
            import pathlib as _pathlib
            _pathlib.Path(new_audio_path).touch()
        except OSError:
            pass

    # Delete any existing text files for this recording
    if recording.audio_path:
        base = os.path.basename(recording.audio_path).replace(".wav", ".txt")
        base_stripped = base[3:] if base.startswith("cw_") else base
        for sub in ("voice", "cw"):
            for b in {base, base_stripped, f"cw_{base_stripped}"}:
                _unlink(os.path.join(_settings.text_base_path, sub, b))
    _unlink(recording.text_path)

    # Reset for re-processing
    recording.filename = os.path.basename(new_audio_path)  # must match new file name
    recording.mode = new_mode
    recording.transcript = None
    recording.text_path = None
    recording.audio_path = new_audio_path
    queue_retranscription(new_audio_path, _settings.text_base_path, new_mode)
    db.execute(
        sql_text("UPDATE recordings SET search_vector = NULL WHERE id = :id"),
        {"id": recording.id},
    )
    db.commit()
    return {"id": recording.id, "mode": new_mode, "status": "re-queued"}


@router.post("/{file_id}/retag")
def retag_recording(file_id: int, db: Session = Depends(get_db)):
    """Clear AI tags so the indexer re-runs tagging on the next cycle."""
    recording = db.query(Recording).filter(Recording.id == file_id).first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")
    recording.ai_tags = None
    db.commit()
    return {"status": "ok", "message": "AI tags cleared — will be regenerated on next indexer cycle"}


@router.post("/{file_id}/retranscribe")
def retranscribe_recording(file_id: int, db: Session = Depends(get_db)):
    """Clear transcript and delete text file so Whisper re-transcribes on next cycle."""
    recording = db.query(Recording).filter(Recording.id == file_id).with_for_update().first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")
    if not recording.audio_path:
        raise HTTPException(status_code=400, detail="No audio file — cannot re-transcribe")
    if recording.text_path and os.path.exists(recording.text_path):
        try:
            unlink_artifact(recording.text_path)
        except OSError:
            pass
    recording.transcript = None
    recording.text_path = None
    recording.ai_tags = None
    from ..config import settings as _settings
    retry_marker = queue_retranscription(recording.audio_path, _settings.text_base_path, recording.mode)
    db.execute(sql_text("UPDATE recordings SET search_vector = NULL WHERE id = :id"), {"id": recording.id})
    db.commit()
    return {
        "status": "ok",
        "message": "Transcript cleared — decoder will re-transcribe on next cycle",
        "retry_queued": retry_marker is not None,
    }


@router.get("/{file_id}/stream")
def stream_file(file_id: int, request: Request, db: Session = Depends(get_db)):
    """Stream audio file with Range request support."""
    recording = db.query(Recording).filter(Recording.id == file_id).first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")

    audio_path = recording.audio_path
    # Text-only records (for example APRS packets) deliberately do not have
    # an audio artifact.  Do not pass None to os.path.exists(): that turns a
    # normal unavailable-audio response into an unhandled 500.
    if not audio_path:
        raise HTTPException(status_code=404, detail="This recording has no audio file")
    if not os.path.exists(audio_path):
        raise HTTPException(status_code=404, detail="Audio file not found")

    file_size = os.path.getsize(audio_path)

    # Handle Range requests for seeking
    range_header = request.headers.get("Range")
    if range_header:
        try:
            range_spec = range_header.replace("bytes=", "")
            start, end = range_spec.split("-")
            start = int(start) if start else 0
            end = int(end) if end else file_size - 1
            end = min(end, file_size - 1)

            content_length = end - start + 1

            def iter_file():
                with open(audio_path, "rb") as f:
                    f.seek(start)
                    remaining = content_length
                    while remaining > 0:
                        chunk_size = min(8192, remaining)
                        data = f.read(chunk_size)
                        if not data:
                            break
                        remaining -= len(data)
                        yield data

            return StreamingResponse(
                iter_file(),
                status_code=206,
                media_type="audio/wav",
                headers={
                    "Content-Range": f"bytes {start}-{end}/{file_size}",
                    "Content-Length": str(content_length),
                    "Accept-Ranges": "bytes",
                },
            )
        except (ValueError, IndexError):
            pass

    # Full file response
    return FileResponse(
        audio_path,
        media_type="audio/wav",
        headers={"Accept-Ranges": "bytes"},
    )


@router.get("/{file_id}/image")
def serve_image(file_id: int, db: Session = Depends(get_db)):
    """Serve an image file (for mode=sstv SSTV captures; audio_path holds image path)."""
    recording = db.query(Recording).filter(Recording.id == file_id).first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")
    if recording.mode != "sstv" or not recording.audio_path:
        raise HTTPException(status_code=400, detail="Not an image recording")
    path = recording.audio_path
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="Image file not found")
    ext = os.path.splitext(path)[1].lower()
    media_type = "image/png" if ext == ".png" else "image/jpeg"
    return FileResponse(path, media_type=media_type)


def _delete_recording_files(recording: Recording):
    """Remove audio, text, and cache files for a recording."""
    for path in [
        recording.audio_path,
        recording.text_path,
        recording.waveform_cached,
        recording.spectrogram_cached,
    ]:
        if path:
            try:
                unlink_artifact(path)
            except OSError:
                pass


@router.delete("/{file_id}")
def delete_file(file_id: int, db: Session = Depends(get_db)):
    """Delete a single recording and its files."""
    recording = db.query(Recording).filter(Recording.id == file_id).first()
    if not recording:
        raise HTTPException(status_code=404, detail="Recording not found")

    _delete_recording_files(recording)
    db.delete(recording)
    db.commit()
    return {"deleted": 1}


@router.post("/bulk-delete")
def bulk_delete_files(body: BulkDeleteRequest, db: Session = Depends(get_db)):
    """Delete multiple recordings by ID."""
    recordings = db.query(Recording).filter(Recording.id.in_(body.ids)).all()
    count = 0
    for recording in recordings:
        _delete_recording_files(recording)
        db.delete(recording)
        count += 1
    db.commit()
    return {"deleted": count}


@router.post("/bulk-delete-filtered")
@router.post("/bulk-delete-browse")
def bulk_delete_filtered_files(
    body: BulkDeleteFilteredRequest,
    db: Session = Depends(get_db),
):
    """Delete all recordings matching the provided filter criteria."""
    _validate_mode(body.mode)
    _validate_duration_bounds(body.duration_min, body.duration_max)

    if body.callsign and not normalize_callsign(body.callsign):
        raise HTTPException(status_code=422, detail="Invalid callsign filter")
    has_any_filter = any(
        [
            body.mode is not None,
            body.frequency_min is not None,
            body.frequency_max is not None,
            body.q is not None,
            body.callsign is not None,
            body.tag is not None,
            body.repeater is not None,
            body.date_from is not None,
            body.date_to is not None,
            body.duration_min is not None,
            body.duration_max is not None,
            body.has_transcript is not None,
            body.transcript_pending is True,
        ]
    )
    if not has_any_filter:
        raise HTTPException(
            status_code=400,
            detail="At least one filter is required for bulk-delete-filtered",
        )

    query = _apply_recording_filters(
        db.query(Recording),
        mode=body.mode,
        frequency_min=body.frequency_min,
        frequency_max=body.frequency_max,
        q=body.q,
        callsign=body.callsign,
        date_from=body.date_from,
        date_to=body.date_to,
        date_tz=body.date_tz,
        audio_only=body.audio_only,
        duration_min=body.duration_min,
        duration_max=body.duration_max,
        has_transcript=body.has_transcript,
        transcript_pending=body.transcript_pending,
    )
    query = _browse_scope(query, body.mode, body.callsign, body.tag, body.repeater)
    if body.dry_run:
        return {"matched": query.count(), "deleted": 0}
    recordings = query.all()
    matched = len(recordings)

    if body.expected_count is not None and matched != body.expected_count:
        raise HTTPException(status_code=409, detail="Results changed. Refresh and confirm again.")

    for recording in recordings:
        _delete_recording_files(recording)
        db.delete(recording)
    db.commit()

    return {"matched": matched, "deleted": matched}


@router.get("/tags/list")
def list_tags(limit: int = 200, db: Session = Depends(get_db)):
    """Return all distinct AI tags sorted by usage count for autocomplete."""
    counts = tag_counts(db)
    sorted_tags = sorted(counts.items(), key=lambda x: x[1], reverse=True)[:limit]
    return {"tags": [{"tag": t, "count": c} for t, c in sorted_tags]}


class UpdateNotesRequest(BaseModel):
    notes: Optional[str] = None


@router.patch("/{recording_id}/notes")
def update_notes(
    recording_id: int,
    body: UpdateNotesRequest,
    db: Session = Depends(get_db),
):
    """Update operator notes on a recording."""
    rec = db.query(Recording).filter(Recording.id == recording_id).first()
    if not rec:
        raise HTTPException(status_code=404, detail="Recording not found")
    rec.notes = body.notes
    db.commit()
    return {"id": recording_id, "notes": rec.notes}


@router.get("/export-zip")
def export_zip(
    mode: Optional[str] = None,
    frequency_min: Optional[float] = None,
    frequency_max: Optional[float] = None,
    date_from: Optional[datetime] = None,
    date_to: Optional[datetime] = None,
    tag: Optional[str] = None,
    limit: int = Query(200, ge=1, le=500),
    db: Session = Depends(get_db),
):
    """Stream a ZIP archive of matching audio recordings (WAV files only)."""
    query = db.query(Recording).filter(Recording.audio_path.isnot(None), recording_feed_sql())
    if mode:
        query = query.filter(Recording.mode == mode)
    if frequency_min is not None:
        query = query.filter(Recording.frequency_hz >= frequency_min)
    if frequency_max is not None:
        query = query.filter(Recording.frequency_hz <= frequency_max)
    if date_from:
        query = query.filter(Recording.timestamp >= date_from)
    if date_to:
        query = query.filter(Recording.timestamp <= date_to)
    if tag:
        from sqlalchemy import String as _StrType
        query = query.filter(Recording.ai_tags.cast(_StrType).ilike(f'%"{tag}"%'))
    recordings = query.order_by(Recording.timestamp.desc()).limit(limit).all()

    def generate_zip():
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for rec in recordings:
                if rec.audio_path and os.path.exists(rec.audio_path):
                    arcname = os.path.basename(rec.audio_path)
                    zf.write(rec.audio_path, arcname=arcname)
        buf.seek(0)
        yield buf.read()

    count = len(recordings)
    return StreamingResponse(
        generate_zip(),
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="sdr-recordings-{count}.zip"',
            "X-Recording-Count": str(count),
        },
    )


# ── Frequency Bookmarks ──────────────────────────────────────────────────────

class BookmarkCreate(BaseModel):
    frequency_hz: float
    bandwidth_hz: float = 5000.0
    label: str
    notes: Optional[str] = None
    alert_on_activity: bool = False


class BookmarkUpdate(BaseModel):
    label: Optional[str] = None
    bandwidth_hz: Optional[float] = None
    notes: Optional[str] = None
    alert_on_activity: Optional[bool] = None


def _bm_row(bm) -> dict:
    return {
        "id": bm.id,
        "frequency_hz": bm.frequency_hz,
        "bandwidth_hz": bm.bandwidth_hz,
        "label": bm.label,
        "notes": bm.notes,
        "alert_on_activity": bm.alert_on_activity,
        "created_at": bm.created_at.isoformat() if bm.created_at else None,
    }


@router.get("/bookmarks")
def list_bookmarks(db: Session = Depends(get_db)):
    from ..models import FrequencyBookmark
    rows = db.query(FrequencyBookmark).order_by(FrequencyBookmark.frequency_hz).all()
    return {"items": [_bm_row(r) for r in rows]}


@router.post("/bookmarks", status_code=201)
def create_bookmark(body: BookmarkCreate, db: Session = Depends(get_db)):
    from ..models import FrequencyBookmark
    if not body.label.strip():
        raise HTTPException(status_code=422, detail="label cannot be empty")
    bm = FrequencyBookmark(
        frequency_hz=body.frequency_hz,
        bandwidth_hz=body.bandwidth_hz,
        label=body.label.strip(),
        notes=body.notes,
        alert_on_activity=body.alert_on_activity,
    )
    db.add(bm)
    db.commit()
    db.refresh(bm)
    return _bm_row(bm)


@router.patch("/bookmarks/{bookmark_id}")
def update_bookmark(
    bookmark_id: int, body: BookmarkUpdate, db: Session = Depends(get_db)
):
    from ..models import FrequencyBookmark
    bm = db.query(FrequencyBookmark).filter(FrequencyBookmark.id == bookmark_id).first()
    if not bm:
        raise HTTPException(status_code=404, detail="Bookmark not found")
    if body.label is not None:
        bm.label = body.label.strip()
    if body.bandwidth_hz is not None:
        bm.bandwidth_hz = body.bandwidth_hz
    if body.notes is not None:
        bm.notes = body.notes
    if body.alert_on_activity is not None:
        bm.alert_on_activity = body.alert_on_activity
    db.commit()
    return _bm_row(bm)


@router.delete("/bookmarks/{bookmark_id}")
def delete_bookmark(bookmark_id: int, db: Session = Depends(get_db)):
    from ..models import FrequencyBookmark
    bm = db.query(FrequencyBookmark).filter(FrequencyBookmark.id == bookmark_id).first()
    if not bm:
        raise HTTPException(status_code=404, detail="Bookmark not found")
    db.delete(bm)
    db.commit()
    return {"deleted": bookmark_id}
