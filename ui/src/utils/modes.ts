/** One name and one color per mode, everywhere in the app. */
const MODES: Record<string, { label: string; color: string }> = {
  voice: { label: "Voice", color: "bg-mode-voice" },
  cw: { label: "CW", color: "bg-mode-cw" },
  aprs: { label: "APRS", color: "bg-mode-aprs" },
  pager: { label: "Pager", color: "bg-mode-pager" },
  hfdl: { label: "HFDL", color: "bg-mode-datalink" },
  acars: { label: "ACARS", color: "bg-mode-datalink" },
  vdl2: { label: "VDL2", color: "bg-mode-datalink" },
  sstv: { label: "SSTV", color: "bg-mode-sstv" },
  eas: { label: "EAS", color: "bg-mode-eas" },
  ft8: { label: "FT8", color: "bg-ink-dim" },
  wspr: { label: "WSPR", color: "bg-ink-dim" },
};

export function getMode(mode: string) {
  return MODES[mode] ?? { label: mode.toUpperCase(), color: "bg-ink-dim" };
}

export function isKnownMode(mode: string): boolean {
  return Object.keys(MODES).includes(mode);
}
