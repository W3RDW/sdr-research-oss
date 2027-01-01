import * as sat from "satellite.js";
import type { SatelliteFrequencyInfo, SatelliteTleEntry } from "../api/client";

export const SAT_COLORS: Record<number, string> = {
  25544: "#22d3ee", // ISS
  48274: "#fb923c", // CSS
  25338: "#86efac", // NOAA-15
  28654: "#c084fc", // NOAA-18
  33591: "#86efac", // NOAA-19
  43013: "#f472b6", // NOAA-20
  43017: "#facc15", // AO-91
  27607: "#f87171", // SO-50
  7530: "#a78bfa",  // AO-7
  54684: "#38bdf8", // TEVEL-3
};

const DEG2RAD = Math.PI / 180;
const RAD2DEG = 180 / Math.PI;
const STEP_MS = 30_000;
/** Longer than any pass of the highest satellite tracked (AO-7, about 1,450 km). */
const MARGIN_MS = 30 * 60_000;

export interface Pass {
  satellite: string;
  norad_id: number;
  aos: Date;
  los: Date;
  max_elevation: number;
  duration_minutes: number;
  aos_azimuth: number;
  los_azimuth: number;
  direction: string;
  frequencies: SatelliteFrequencyInfo[];
}

export interface CurrentPosition {
  name: string;
  norad_id: number;
  latitude: number;
  longitude: number;
  altitude_km: number;
  velocity_kms: number;
  elevation: number;
  azimuth: number;
  in_range: boolean;
  frequencies: SatelliteFrequencyInfo[];
}

export function azimuthToCompass(deg: number): string {
  const dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
                "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"];
  return dirs[Math.round(deg / 22.5) % 16];
}

/** Where a satellite is, and where that puts it in the station's sky. */
function locate(satrec: sat.SatRec, when: Date, stationLat: number, stationLng: number) {
  const pv = sat.propagate(satrec, when);
  if (!pv || !pv.position || typeof pv.position === "boolean") return null;
  const position = pv.position as sat.EciVec3<number>;
  const gmst = sat.gstime(when);
  const geo = sat.eciToGeodetic(position, gmst);
  const latitude = sat.degreesLat(geo.latitude);
  const longitude = sat.degreesLong(geo.longitude);
  if (!isFinite(latitude) || !isFinite(longitude)) return null;
  const look = sat.ecfToLookAngles(
    { longitude: stationLng * DEG2RAD, latitude: stationLat * DEG2RAD, height: 0 },
    sat.eciToEcf(position, gmst),
  );
  const v = pv.velocity && typeof pv.velocity !== "boolean" ? pv.velocity as sat.EciVec3<number> : null;
  return {
    latitude, longitude, altitude: geo.height,
    speed: v ? Math.hypot(v.x, v.y, v.z) : 0,
    elevation: look.elevation * RAD2DEG,
    azimuth: look.azimuth * RAD2DEG,
  };
}

/** Passes that are under way or begin within the time window, whole even where they cross its edges. */
export function predictPasses(
  tle: SatelliteTleEntry,
  stationLat: number,
  stationLng: number,
  hours: number,
  minElevation: number,
  now = Date.now(),
): Pass[] {
  const satrec = sat.twoline2satrec(tle.tle_line1, tle.tle_line2);
  const look = (t: number) => locate(satrec, new Date(t), stationLat, stationLng);
  const end = now + hours * 3600_000;
  const passes: Pass[] = [];

  /** The moment, to the second, the satellite crosses the horizon between two samples. */
  const crossing = (low: number, high: number, rising: boolean) => {
    while (high - low > 1000) {
      const middle = (low + high) / 2;
      if (((look(middle)?.elevation ?? -90) > 0) === rising) high = middle;
      else low = middle;
    }
    return high;
  };

  /** The highest elevation between rise and set; a fixed step can miss an overhead pass by many degrees. */
  const highest = (low: number, high: number) => {
    while (high - low > 1000) {
      const third = (high - low) / 3;
      if ((look(low + third)?.elevation ?? -90) < (look(high - third)?.elevation ?? -90)) low += third;
      else high -= third;
    }
    return look((low + high) / 2)?.elevation ?? 0;
  };

  let rise: number | null = null;
  let previous = 90; // a pass older than the margin has no known start
  for (let t = now - MARGIN_MS; t <= end + MARGIN_MS; t += STEP_MS) {
    const elevation = look(t)?.elevation;
    if (elevation == null) continue;
    if (elevation > 0 && previous <= 0) {
      rise = crossing(t - STEP_MS, t, true);
      if (rise > end) break;
    } else if (elevation <= 0 && rise != null) {
      const set = crossing(t - STEP_MS, t, false);
      const minutes = (set - rise) / 60_000;
      const peak = highest(rise, set);
      if (set > now && peak >= minElevation && minutes > 0.5) {
        const from = look(rise)?.azimuth ?? 0;
        const to = look(set)?.azimuth ?? 0;
        passes.push({
          satellite: tle.name,
          norad_id: tle.norad_id,
          aos: new Date(rise),
          los: new Date(set),
          max_elevation: Math.round(peak * 10) / 10,
          duration_minutes: Math.round(minutes * 10) / 10,
          aos_azimuth: Math.round(from),
          los_azimuth: Math.round(to),
          direction: `${azimuthToCompass(from)}-${azimuthToCompass(to)}`,
          frequencies: tle.frequencies,
        });
      }
      rise = null;
    }
    previous = elevation;
  }
  return passes;
}

export function computeCurrentPosition(
  tle: SatelliteTleEntry,
  stationLat: number,
  stationLng: number,
  now = new Date(),
): CurrentPosition | null {
  try {
    const spot = locate(sat.twoline2satrec(tle.tle_line1, tle.tle_line2), now, stationLat, stationLng);
    if (!spot) return null;
    return {
      name: tle.name,
      norad_id: tle.norad_id,
      latitude: spot.latitude,
      longitude: spot.longitude,
      altitude_km: spot.altitude,
      velocity_kms: spot.speed,
      elevation: Math.round(spot.elevation * 10) / 10,
      azimuth: Math.round(spot.azimuth * 10) / 10,
      in_range: spot.elevation > 0,
      frequencies: tle.frequencies,
    };
  } catch {
    return null;
  }
}

export const PASS_HOURS = 24;
export const PASS_MIN_ELEVATION = 10;

/** A pass drawn on the map, named in the address as ?sat=<NORAD id>&at=<rise, Unix seconds>. */
export interface ShownPass { tle: SatelliteTleEntry; pass: Pass }

export function passAddress(pass: Pass): { sat: string; at: string } {
  return { sat: String(pass.norad_id), at: String(Math.round(pass.aos.getTime() / 1000)) };
}

export function findPass(
  satellites: SatelliteTleEntry[], params: URLSearchParams, latitude: number, longitude: number,
): ShownPass | null {
  const at = Number(params.get("at")) * 1000;
  const tle = satellites.find((s) => String(s.norad_id) === params.get("sat"));
  // The upper limit (the year 2286) keeps a mistyped time from stalling the page.
  if (!tle || !(at > 0 && at < 1e13)) return null;
  // New orbit data can move the rise a little between making the link and opening it.
  const near = (pass: Pass) => Math.abs(pass.aos.getTime() - at);
  const pass = predictPasses(tle, latitude, longitude, 0.1, 0, at).sort((a, b) => near(a) - near(b))[0];
  return pass && near(pass) < 5 * 60_000 ? { tle, pass } : null;
}

type Point = [number, number];

/** A longitude on the same side of the date line as a reference, so a line between them never wraps. */
export function nearLongitude(longitude: number, reference: number): number {
  return longitude - 360 * Math.round((longitude - reference) / 360);
}

/** The ground below a satellite from rise to set, and the edge of the area the station can hear it over. */
export function passPath(
  tle: SatelliteTleEntry, pass: Pass, stationLat: number, stationLng: number,
): { track: Point[]; horizon: Point[] } {
  const satrec = sat.twoline2satrec(tle.tle_line1, tle.tle_line2);
  const start = pass.aos.getTime();
  const length = pass.los.getTime() - start;
  const track: Point[] = [];
  let altitude = 400;
  let best = -90;
  let near = stationLng;
  for (let i = 0; i <= 60; i++) {
    const spot = locate(satrec, new Date(start + length * i / 60), stationLat, stationLng);
    if (!spot) continue;
    near = nearLongitude(spot.longitude, near);
    track.push([spot.latitude, near]);
    if (spot.elevation > best) {
      best = spot.elevation;
      altitude = spot.altitude;
    }
  }
  return { track, horizon: horizon(stationLat, stationLng, altitude) };
}

/** The ground a satellite covers in about one orbit from now, split where it crosses the date line. */
export function orbitTrack(tle: SatelliteTleEntry, now: number): Point[][] {
  const satrec = sat.twoline2satrec(tle.tle_line1, tle.tle_line2);
  const lines: Point[][] = [[]];
  for (let minute = 0; minute <= 95; minute++) {
    const spot = locate(satrec, new Date(now + minute * 60_000), 0, 0);
    if (!spot) continue;
    const last = lines[lines.length - 1];
    const point: Point = [spot.latitude, spot.longitude];
    if (last.length && Math.abs(last[last.length - 1][1] - point[1]) > 180) lines.push([point]);
    else last.push(point);
  }
  return lines;
}

/** Where a satellite this high (km) is just on the station's horizon. On a flat map this is an egg, not a circle. */
export function horizon(stationLat: number, stationLng: number, altitude: number): Point[] {
  const reach = Math.acos(6371 / (6371 + Math.max(altitude, 0)));
  const lat = stationLat * DEG2RAD;
  let near = stationLng;
  return Array.from({ length: 121 }, (_, i): Point => {
    const bearing = i * 3 * DEG2RAD;
    const there = Math.asin(Math.sin(lat) * Math.cos(reach) + Math.cos(lat) * Math.sin(reach) * Math.cos(bearing));
    const turn = Math.atan2(
      Math.sin(bearing) * Math.sin(reach) * Math.cos(lat),
      Math.cos(reach) - Math.sin(lat) * Math.sin(there),
    );
    near = nearLongitude(stationLng + turn * RAD2DEG, near);
    return [there * RAD2DEG, near];
  });
}
