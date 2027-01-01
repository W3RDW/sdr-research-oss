import L from "leaflet";
import { useEffect, useMemo, useRef, useState } from "react";
import { CircleMarker, Marker, Polyline, Popup, Tooltip, useMap } from "react-leaflet";
import type { SatelliteTleEntry } from "../api/client";
import {
  PASS_HOURS, SAT_COLORS, azimuthToCompass, computeCurrentPosition, nearLongitude, orbitTrack, passAddress,
  passPath,
  type Pass, type ShownPass,
} from "../utils/satellites";
import { formatShortTime } from "../utils/time";

const color = (id: number) => SAT_COLORS[id] ?? "#a855f7";
const time = (d: Date) => formatShortTime(d.toISOString());
const key = (p: Pass) => Object.values(passAddress(p)).join("-");

function useClock(ms: number): number {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(timer);
  }, [ms]);
  return now;
}

/** The next pass in words, and the choice of which one to draw. */
export function PassBar({ passes, shown, status, onShow }: {
  passes: Pass[];
  shown: Pass | null;
  status?: string;
  onShow: (pass: Pass | null) => void;
}) {
  const now = useClock(10_000);
  const upcoming = passes.filter((p) => p.los.getTime() > now);
  const pass = shown ?? upcoming[0];
  const choices = shown && !upcoming.some((p) => key(p) === key(shown)) ? [shown, ...upcoming] : upcoming;
  const downlinks = pass?.frequencies.filter((f) => f.direction === "downlink") ?? [];
  const when = !pass ? "" : pass.los.getTime() <= now ? "Ended"
    : pass.aos.getTime() <= now ? "Passing now" : shown ? "Upcoming" : "Next";

  return (
    <div className="mb-3 flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg bg-gray-800 px-3 py-2 text-sm">
      <label className="flex min-w-0 items-center gap-2">
        <span className="whitespace-nowrap">Passes · {PASS_HOURS}h</span>
        <select
          className="min-w-0 rounded border border-gray-600 bg-gray-900 px-2 py-1"
          aria-label="Satellite pass drawn on the map"
          value={shown ? key(shown) : ""}
          onChange={(event) => onShow(choices.find((p) => key(p) === event.target.value) ?? null)}
        >
          <option value="">None drawn</option>
          {choices.map((p) => (
            <option value={key(p)} key={key(p)}>
              {time(p.aos)} · {p.satellite} · {Math.round(p.max_elevation)}°
            </option>
          ))}
        </select>
      </label>
      <span role="status" className="text-gray-300">
        {status ?? (!pass ? `No passes in the next ${PASS_HOURS} hours` : (
          <>
            {when} · <span className="font-semibold text-white">{pass.satellite}</span>
            {` · rises ${azimuthToCompass(pass.aos_azimuth)} ${time(pass.aos)}`}
            {` · ${Math.round(pass.max_elevation)}° at highest`}
            {` · sets ${azimuthToCompass(pass.los_azimuth)} ${time(pass.los)}`}
          </>
        ))}
      </span>
      {!status && downlinks.length > 0 && (
        <span className="text-xs text-gray-300">
          Listen on {downlinks.map((f) => `${f.mhz.toFixed(3)} MHz ${f.mode}`).join(", ")}
        </span>
      )}
      {!status && pass && (
        <button
          type="button"
          className="rounded border border-gray-600 px-2 py-1 text-xs hover:border-green-400"
          onClick={() => onShow(shown ? null : pass)}
        >
          {shown ? "Hide" : "Show on map"}
        </button>
      )}
    </div>
  );
}

/** Draws a pass and moves the map to it, then back to the station when it is hidden. */
export function PassOverlay({ shown, center, zoom }: {
  shown: ShownPass | null; center: [number, number]; zoom: number;
}) {
  const map = useMap();
  const now = useClock(1000);
  const moved = useRef(false);
  const [latitude, longitude] = center;
  const id = shown ? key(shown.pass) : "";
  const path = useMemo(
    () => shown && passPath(shown.tle, shown.pass, latitude, longitude),
    [shown, latitude, longitude],
  );
  const latest = useRef(path);
  latest.current = path;

  useEffect(() => {
    if (id && latest.current) {
      moved.current = true;
      map.fitBounds(L.latLngBounds([...latest.current.track, ...latest.current.horizon]), { padding: [24, 24] });
    } else if (moved.current) {
      moved.current = false;
      map.setView([latitude, longitude], zoom);
    }
  }, [id, map, latitude, longitude, zoom]);

  if (!shown || !path?.track.length) return null;
  const { pass, tle } = shown;
  const ends = [
    { at: path.track[0], text: `Rises ${time(pass.aos)}` },
    { at: path.track[path.track.length - 1], text: `Sets ${time(pass.los)}` },
  ];
  return (
    <>
      <Polyline
        positions={path.horizon}
        interactive={false}
        pathOptions={{ color: "#4f46e5", weight: 2, opacity: 0.8, dashArray: "4 6" }}
      />
      <Polyline positions={path.track} interactive={false} pathOptions={{ color: "#111827", weight: 7, opacity: 0.6 }} />
      <Polyline positions={path.track} interactive={false} pathOptions={{ color: color(pass.norad_id), weight: 4 }} />
      {ends.map(({ at, text }) => (
        <CircleMarker
          key={text}
          center={at}
          radius={5}
          pathOptions={{ color: "#111827", weight: 2, fillColor: color(pass.norad_id), fillOpacity: 1 }}
        >
          <Tooltip permanent>{text}</Tooltip>
        </CircleMarker>
      ))}
      <LiveSatellite tle={tle} now={now} center={center} />
    </>
  );
}

/** Every satellite where it is now, with the orbit ahead of it. */
export function LiveSatellites({ satellites, center, tracks }: {
  satellites: SatelliteTleEntry[]; center: [number, number] | null; tracks: boolean;
}) {
  const now = useClock(30_000);
  const orbits = useMemo(
    () => tracks ? satellites.map((tle) => ({ tle, lines: orbitTrack(tle, now) })) : [],
    [satellites, tracks, now],
  );
  return (
    <>
      {orbits.flatMap(({ tle, lines }) => lines.map((line, i) => (
        <Polyline
          key={`${tle.norad_id}-${i}`}
          positions={line}
          interactive={false}
          pathOptions={{ color: color(tle.norad_id), weight: 1.5, opacity: 0.5, dashArray: "6 5" }}
        />
      )))}
      {satellites.map((tle) => <LiveSatellite key={tle.norad_id} tle={tle} now={now} center={center} />)}
    </>
  );
}

function LiveSatellite({ tle, now, center }: {
  tle: SatelliteTleEntry; now: number; center: [number, number] | null;
}) {
  const spot = computeCurrentPosition(tle, center?.[0] ?? 0, center?.[1] ?? 0, new Date(now));
  if (!spot) return null;
  return (
    <SatelliteMarker
      name={spot.name}
      color={color(spot.norad_id)}
      latitude={spot.latitude}
      longitude={nearLongitude(spot.longitude, center?.[1] ?? 0)}
      altitude={spot.altitude_km}
      velocity={spot.velocity_kms}
      elevation={center ? spot.elevation : undefined}
    />
  );
}

function SatelliteMarker({ name, color, latitude, longitude, altitude, velocity, elevation }: {
  name: string; color: string; latitude: number; longitude: number;
  /** km */ altitude: number; /** km/s */ velocity: number; /** degrees */ elevation?: number;
}) {
  const icon = useMemo(() => L.divIcon({
    html: `<div style="position:relative;width:28px;height:28px;display:flex;align-items:center;justify-content:center;">
      <div style="position:absolute;inset:0;border-radius:50%;background:${color};opacity:0.2;"></div>
      <div style="position:absolute;inset:0;border-radius:50%;border:2px solid ${color};opacity:0.8;"></div>
      <div style="font-size:16px;line-height:1;filter:drop-shadow(0 1px 2px rgba(0,0,0,0.9));">🛰️</div>
    </div>`,
    className: "",
    iconSize: [28, 28],
    iconAnchor: [14, 14],
    popupAnchor: [0, -15],
  }), [color]);
  return (
    <Marker position={[latitude, longitude]} icon={icon}>
      <Popup>
        <div className="text-sm">
          <div className="font-bold flex items-center gap-1.5">
            <span style={{ color }}>●</span>
            {name}
          </div>
          <div>Alt: {altitude.toFixed(1)} km</div>
          <div>Speed: {Math.round(velocity * 3600 / 1.852).toLocaleString()} kt</div>
          {elevation != null && (
            <div>{elevation > 0 ? `${Math.round(elevation)}° above the horizon` : "Below the horizon"}</div>
          )}
          <div className="text-gray-500 text-xs mt-1">
            {latitude.toFixed(4)}, {nearLongitude(longitude, 0).toFixed(4)}
          </div>
        </div>
      </Popup>
    </Marker>
  );
}
