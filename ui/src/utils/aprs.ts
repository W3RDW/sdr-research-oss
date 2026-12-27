import type { AprsPacket, AprsStation, AprsTrack } from "../api/client";

export const APRS_SOURCES = {
  rf: { label: "RF", color: "#60a5fa" },
  "aprs-is": { label: "APRS-IS (internet)", color: "#c084fc" },
  unknown: { label: "Unknown source", color: "#94a3b8" },
};

export function aprsSource(source?: string | null) {
  switch (source?.trim().toLowerCase()) {
    case "rf": return "rf";
    case "aprs-is": return "aprs-is";
    default: return "unknown";
  }
}

// The API can supply a nominal frequency even for internet packets.
export function packetSource(packet: AprsPacket) {
  const source = aprsSource(packet.source);
  const hz = packet.frequency_hz;
  const label = APRS_SOURCES[source].label;
  return source === "rf" && hz != null && Number.isFinite(hz) && hz > 0
    ? `${label} · ${(hz / 1_000_000).toFixed(4)} MHz`
    : label;
}

export function validCoordinates(lat: number | null, lon: number | null) {
  return lat != null && lon != null && Number.isFinite(lat) && Number.isFinite(lon)
    && Math.abs(lat) <= 90 && Math.abs(lon) <= 180 && (lat !== 0 || lon !== 0);
}

type Report = Pick<AprsStation, "packet" | "latitude" | "longitude" | "callsign">;
export type LocatedStation = AprsStation & NonNullable<ReturnType<typeof stationPosition>>;

// The decoder can match coordinate-like text anywhere in a payload. Only
// attribute a position to the sender when the data type and fields agree.
const POSITION = /^(?:[!=]|[@/]\d{6}[zh/])(\d{2})([0-5]\d\.\d+)([NS])([/\\A-Z0-9])(\d{3})([0-5]\d\.\d+)([EW])([!-~])/;

export function stationPosition(report: Report) {
  const { latitude, longitude, packet, callsign } = report;
  if (latitude == null || longitude == null || !validCoordinates(latitude, longitude)) return null;
  if (!packet?.startsWith(`${callsign}>`) || !/^[A-Z0-9]{1,6}(?:-(?:[0-9]|1[0-5]))?$/i.test(callsign)) return null;
  const match = POSITION.exec(packet.slice(packet.indexOf(":") + 1));
  if (!match) return null;
  const [, lat, latMin, ns, table, lon, lonMin, ew, symbol] = match;
  const expectedLat = (Number(lat) + Number(latMin) / 60) * (ns === "N" ? 1 : -1);
  const expectedLon = (Number(lon) + Number(lonMin) / 60) * (ew === "E" ? 1 : -1);
  // The API rounds decimal degrees to six places.
  if (Math.abs(latitude - expectedLat) > 0.000001 || Math.abs(longitude - expectedLon) > 0.000001) return null;
  return { latitude, longitude, table, symbol };
}

// API timestamps without a zone are UTC.
export function reportTime(timestamp: string | null) {
  if (!timestamp || !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)?$/.test(timestamp)) return NaN;
  return Date.parse(/(?:Z|[+-]\d\d:\d\d)$/.test(timestamp) ? timestamp : timestamp + "Z");
}

export function mapStations(stations: AprsStation[], asOf: number, hours: number, source = "all"): LocatedStation[] {
  const oldest = asOf - hours * 3_600_000;
  const located: LocatedStation[] = [];
  for (const station of stations) {
    if (source !== "all" && aprsSource(station.source) !== source) continue;
    const time = reportTime(station.last_heard);
    if (!Number.isFinite(time) || time < oldest || time > asOf) continue;
    const position = stationPosition(station);
    if (position) located.push({ ...station, ...position });
  }
  return located;
}

// Older APIs omit source. Never borrow provenance from the latest
// report, infer a route, or attach an older, truncated track to a newer fix.
export function historyDots(tracks: AprsTrack[], stations: LocatedStation[], asOf: number, hours: number, source = "all") {
  const oldest = asOf - hours * 3_600_000;
  const byCallsign = new Map(stations.map((s) => [s.callsign, s]));
  const dots = new Map<string, [number, number]>();
  for (const track of tracks) {
    const station = byCallsign.get(track.callsign);
    if (!station) continue;
    const latest = reportTime(station.last_heard);
    if (!track.positions.some((p) => reportTime(p.timestamp) === latest
      && p.lat === station.latitude && p.lon === station.longitude)) continue;
    for (const { lat, lon, timestamp, source: origin } of track.positions) {
      if (source !== "all" && aprsSource(origin) !== source) continue;
      const time = reportTime(timestamp);
      if (!(time >= oldest && time < latest) || !validCoordinates(lat, lon)) continue;
      if (lat === station.latitude && lon === station.longitude) continue;
      dots.set(`${lat},${lon}`, [lat, lon]);
    }
  }
  return [...dots.values()];
}
