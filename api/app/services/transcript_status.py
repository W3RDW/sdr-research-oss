"""Distinguish decoder outcomes from actual text in queries and responses."""

from sqlalchemy import func

from .tagging import is_no_speech_transcript

CW_NO_DECODE = "[no decodable cw]"
VOICE_NO_SPEECH = ("[no speech detected]", "[blank_audio]")
FAILED_MARKERS = (
    CW_NO_DECODE, "[cw decode failed]", "[no transcribable audio]",
    "aprs_decode_failed", "acars_decode_failed", "pager_decode_failed", "eas_no_alert", "vdl2_decode_failed",
    *VOICE_NO_SPEECH, "[recording too long for auto-transcribe]",
)


def has_transcript_sql(column):
    # COALESCE keeps the inverse predicate inclusive of pending recordings.
    return func.lower(func.trim(func.coalesce(column, ""))).notin_(("", *FAILED_MARKERS))


def transcript_status(recording):
    text = (recording.transcript or "").strip()
    if text and text.lower() not in FAILED_MARKERS and not is_no_speech_transcript(text):
        return "yes"
    if recording.transcript is None and recording.mode in ("voice", "cw"):
        return "pending"
    return "no"
