"""Distinguish decoder outcomes from actual text in queries and responses."""

from sqlalchemy import and_, func, or_

from .known_freqs import WEATHER_BANDS_HZ, is_weather_frequency_hz
from .tagging import is_no_speech_transcript

CW_NO_DECODE = "[no decodable cw]"
UNCONFIRMED_SPEECH = "[unconfirmed speech]"
VOICE_NO_SPEECH = ("[no speech detected]", "[blank_audio]")
FAILED_MARKERS = (
    CW_NO_DECODE, UNCONFIRMED_SPEECH, "[cw decode failed]", "[no transcribable audio]",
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


def weather_voice_sql():
    """Match only NOAA voice broadcasts, leaving SAME alerts independent."""
    from ..models import Recording

    return and_(
        Recording.mode == "voice",
        or_(*(Recording.frequency_hz.between(low, high) for low, high in WEATHER_BANDS_HZ)),
    )


def recording_feed_sql(weather_only=False):
    """Preserve unknown frequencies in the main feed and bound archive reads."""
    from ..models import Recording

    if weather_only:
        return and_(
            Recording.frequency_hz.between(WEATHER_BANDS_HZ[0][0], WEATHER_BANDS_HZ[-1][1]),
            weather_voice_sql(),
        )
    return weather_voice_sql().is_not(True)


def same_feed_sql(recording):
    """Scope playback and suggestions to the feed of the selected recording."""
    return recording_feed_sql(recording.mode == "voice" and is_weather_frequency_hz(recording.frequency_hz))
