export interface Playback {
  original: Blob;
  tone?: Blob;
}

// The receiver records CW as a nonnegative magnitude envelope. Only convert
// its canonical mono 8 kHz, 16-bit PCM layout. A reclassified voice WAV,
// a recording with a real audio tone or an unfamiliar header stays original.
function cwTone(buffer: ArrayBuffer): Blob | undefined {
  if (buffer.byteLength <= 44 || buffer.byteLength % 2) return;
  const view = new DataView(buffer);
  const tag = (offset: number) => String.fromCharCode(...new Uint8Array(buffer, offset, 4));
  const u32 = (offset: number) => view.getUint32(offset, true);
  const u16 = (offset: number) => view.getUint16(offset, true);
  if (tag(0) !== "RIFF" || u32(4) !== buffer.byteLength - 8 || tag(8) !== "WAVE" ||
      tag(12) !== "fmt " || u32(16) !== 16 || u16(20) !== 1 || u16(22) !== 1 ||
      u32(24) !== 8000 || u32(28) !== 16000 || u16(32) !== 2 || u16(34) !== 16 ||
      tag(36) !== "data" || u32(40) !== buffer.byteLength - 44) return;

  let peak = 0;
  for (let offset = 44; offset < buffer.byteLength; offset += 2) {
    const amplitude = view.getInt16(offset, true);
    if (amplitude < 0) return;
    peak = Math.max(peak, amplitude);
  }
  if (!peak) return;

  // The Blob's arrayBuffer is a private copy. Scale once for the entire
  // clip, keeping relative levels and gaps intact, with 12 dB of headroom.
  const gain = 8192 / peak;
  const phaseStep = 2 * Math.PI * 700 / 8000;
  for (let offset = 44; offset < buffer.byteLength; offset += 2) {
    const amplitude = view.getInt16(offset, true);
    const tone = Math.sin(phaseStep * ((offset - 44) / 2));
    view.setInt16(offset, Math.round(amplitude * gain * tone), true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}

export async function fetchPlayback(src: string, cw: boolean, signal: AbortSignal): Promise<Playback> {
  const response = await fetch(src, { signal });
  if (!response.ok) throw new Error(`Audio request failed (HTTP ${response.status})`);
  const original = await response.blob();
  if (!original.size) throw new Error("The recording is empty.");
  // Bound the extra copy to the receiver's maximum five-minute clip.
  if (!cw || original.size > 44 + 300 * 16000) return { original };
  const buffer = await original.arrayBuffer();
  signal.throwIfAborted();
  return { original, tone: cwTone(buffer) };
}
