import type { Recording } from "../api/client";
import { parseFrequencyLabelToHz } from "./frequencyGroups";
import { getMode } from "./modes";

export function formatMHz(hz: number | null): string {
  return hz ? (hz / 1_000_000).toFixed(3) : "—";
}

/** The channel's name, or its mode when the label only repeats the frequency. */
export function clipName(rec: Recording): string {
  const label = rec.frequency_label?.trim();
  return label && parseFrequencyLabelToHz(label) == null ? label : getMode(rec.mode).label;
}

export function clipText(rec: Recording): string {
  if (rec.mode === "aprs") return "Position or data packet";
  if (rec.has_transcript) return rec.transcript_preview ?? "Read transcript";
  if (rec.transcript_status === "pending") return "Transcription pending";
  return rec.transcript_reason ?? "Audio only";
}

/** The two bands drawn on the dashboard, in MHz. */
export const SCOPE_BANDS = [
  { label: "2 m", low: 144, high: 148, ticks: [144, 145, 146, 147, 148], grow: "sm:col-span-3" },
  { label: "70 cm", low: 440, high: 450, ticks: [440, 442, 444, 446, 448, 450], grow: "sm:col-span-2" },
];
export type ScopeBand = (typeof SCOPE_BANDS)[number];

export function inBand(rec: Recording, band: ScopeBand): boolean {
  const mhz = (rec.frequency_hz ?? 0) / 1_000_000;
  return mhz >= band.low && mhz <= band.high;
}

export function outsideScope(items: Recording[]): number {
  return items.filter((rec) => !SCOPE_BANDS.some((band) => inBand(rec, band))).length;
}
