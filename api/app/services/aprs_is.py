"""APRS-IS network client — ingests packets from the APRS Internet System.

Supplements local RF APRS decoding with internet-sourced data for broader
coverage. Packets are stored as mode='aprs' recordings with source_sdr='aprs-is'
to distinguish them from RF-decoded packets.

Controlled by env vars:
  APRS_IS_ENABLED   — "true" to activate (default "false")
  APRS_IS_HOST      — server hostname (default "rotate.aprs2.net")
  APRS_IS_PORT      — server port (default 14580)
  APRS_IS_CALLSIGN  — login callsign (default "N0CALL")
  APRS_IS_FILTER    — server-side filter (default "r/39.0/-84.0/100")
"""
import asyncio
import os
import time as _time
from datetime import datetime

from ..database import SessionLocal
from ..models import Recording
from .alerting import check_alerts
from .metrics import aprs_is_packets_indexed, aprs_is_connected
from .known_freqs import classify_frequency_group, frequency_group_label
from .tagging import dump_ai_tags, extract_callsign_tags

APRS_IS_HOST = os.getenv("APRS_IS_HOST", "rotate.aprs2.net")
APRS_IS_PORT = int(os.getenv("APRS_IS_PORT", "14580"))
APRS_IS_CALLSIGN = os.getenv("APRS_IS_CALLSIGN", "N0CALL")
APRS_IS_FILTER = os.getenv("APRS_IS_FILTER", "r/39.0/-84.0/100")
APRS_IS_ENABLED = os.getenv("APRS_IS_ENABLED", "false").lower() == "true"


def _store_packet(packet_line: str, timestamp: datetime) -> int | None:
    """Return a committed packet ID without passing an ORM object between threads."""
    if ">" not in packet_line or ":" not in packet_line:
        return None
    # PostgreSQL text cannot contain NUL. U+2400 is outside the Latin-1
    # input alphabet, so each original byte position can be recovered.
    packet_line = packet_line.replace("\x00", "\u2400")
    callsign = packet_line.partition(">")[0].strip()
    if not callsign:
        return None

    # Unique filename for dedup — one row per callsign per second
    epoch = int(timestamp.timestamp())
    filename = f"aprs-is_{callsign}_{epoch}.txt"

    db = SessionLocal()
    try:
        existing = db.query(Recording.id).filter(Recording.filename == filename).first()
        if existing:
            return None

        recording = Recording(
            filename=filename,
            mode="aprs",
            frequency_hz=None,  # Internet reports provide no measured RF frequency.
            frequency_label="APRS-IS",
            timestamp=timestamp,
            duration_seconds=None,
            audio_path=None,
            text_path=None,
            transcript=packet_line.strip(),
            source_sdr="aprs-is",
        )

        callsign_tags = extract_callsign_tags(packet_line)
        if callsign_tags:
            recording.ai_tags = dump_ai_tags(callsign_tags)

        check_alerts(recording, db)
        db.add(recording)
        db.flush()
        recording_id = recording.id
        db.commit()
    except Exception as exc:
        db.rollback()
        # Database exception messages can include the full packet.
        print(f"[APRS-IS] DB error storing packet: {type(exc).__name__}")
        return None
    finally:
        db.close()

    aprs_is_packets_indexed.inc()
    return recording_id


async def _ingest_packet(packet_line: str, timestamp: datetime) -> bool:
    recording_id = await asyncio.to_thread(_store_packet, packet_line, timestamp)
    if recording_id is None:
        return False

    # The database worker has no event loop. Notify on the stream's loop
    # after commit, without exposing packet contents or station details.
    try:
        from ..routers.events import broadcast_recording

        group = classify_frequency_group(frequency_hz=None, label="APRS-IS", mode="aprs")
        await broadcast_recording({
            "id": recording_id,
            "mode": "aprs",
            "frequency_hz": None,
            "frequency_label": "APRS-IS",
            "frequency_group": group,
            "frequency_group_label": frequency_group_label(group),
            "timestamp": timestamp.isoformat(),
            "duration_seconds": None,
            "has_transcript": True,
            "source_sdr": "aprs-is",
        })
    except Exception as exc:
        print(f"[APRS-IS] Event delivery failed: {type(exc).__name__}")
    return True


async def run_aprs_is_client():
    """Connect to APRS-IS and ingest packets into the database.

    Long-lived background task. Reconnects automatically on errors.
    Returns immediately if APRS_IS_ENABLED is not 'true'.
    """
    if not APRS_IS_ENABLED:
        print("[APRS-IS] Disabled (set APRS_IS_ENABLED=true to activate)")
        return

    print(f"[APRS-IS] Starting client: {APRS_IS_HOST}:{APRS_IS_PORT} "
          f"callsign={APRS_IS_CALLSIGN} filter={APRS_IS_FILTER}")

    while True:
        writer = None
        try:
            reader, writer = await asyncio.open_connection(
                APRS_IS_HOST, APRS_IS_PORT,
            )
            print(f"[APRS-IS] Connected to {APRS_IS_HOST}:{APRS_IS_PORT}")
            aprs_is_connected.set(1)

            # Login: passcode -1 = receive-only (no TX)
            login_line = (
                f"user {APRS_IS_CALLSIGN} pass -1 vers SDRViewer 1.0 "
                f"filter {APRS_IS_FILTER}\r\n"
            )
            writer.write(login_line.encode())
            await writer.drain()

            greeting = await asyncio.wait_for(reader.readline(), timeout=30)
            print(f"[APRS-IS] Server: {greeting.decode('latin-1').strip()}")

            stored_count = 0
            last_log = _time.time()

            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=90)
                if not line:
                    print("[APRS-IS] Connection closed by server")
                    break

                packet = line.decode("latin-1").strip()
                if not packet or packet.startswith("#"):
                    continue

                now = datetime.utcnow()
                stored = await _ingest_packet(packet, now)
                if stored:
                    stored_count += 1

                # Progress log every 60s
                if _time.time() - last_log >= 60:
                    print(f"[APRS-IS] Stored {stored_count} packets in last 60s")
                    stored_count = 0
                    last_log = _time.time()

        except asyncio.CancelledError:
            print("[APRS-IS] Task cancelled, disconnecting")
            aprs_is_connected.set(0)
            if writer is not None:
                try:
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    pass
            raise
        except Exception as e:
            print(f"[APRS-IS] Connection error: {e}, reconnecting in 30s")
            aprs_is_connected.set(0)
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
            await asyncio.sleep(30)
