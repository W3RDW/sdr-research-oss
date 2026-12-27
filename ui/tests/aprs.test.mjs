// Run from ui with node --test tests/aprs.test.mjs
import assert from "node:assert/strict";
import { after, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { StaticRouter } from "react-router-dom/server.js";
import { createServer } from "vite";

// No network listener, effects, map tiles, or API requests. Render Leaflet
// children so the same tests exercise the marker popup and legend.
const vite = await createServer({
  configFile: false,
  ssr: { noExternal: ["leaflet", "react-leaflet"] },
  esbuild: { jsx: "automatic" },
  server: { middlewareMode: true, hmr: false, ws: false, watch: null },
  optimizeDeps: { noDiscovery: true },
  plugins: [{
    name: "test-leaflet",
    enforce: "pre",
    resolveId(id) {
      if (id === "leaflet" || id === "react-leaflet") return "\0map";
    },
    load(id) {
      if (id === "\0map") return `
        export default {};
        const wrapper = ({ children }) => children;
        export const MapContainer = wrapper, CircleMarker = wrapper, Tooltip = wrapper,
          Popup = wrapper, TileLayer = wrapper, Circle = wrapper, Marker = wrapper,
          Polyline = wrapper, Rectangle = wrapper, useMap = wrapper;
      `;
    },
  }],
});
after(() => vite.close());
const { default: MapPage } = await vite.ssrLoadModule("/src/pages/MapPage.tsx");
const { default: APRSPage } = await vite.ssrLoadModule("/src/pages/APRSPage.tsx");
const { mapStations, historyDots, reportTime, stationPosition, validCoordinates } =
  await vite.ssrLoadModule("/src/utils/aprs.ts");

const asOf = Date.parse("2026-01-02T12:00:00Z");
const station = {
  callsign: "TEST-1", source: "aprs-is", frequency_hz: 144390000,
  packet: "TEST-1>APRS:@021130z1230.00S/04515.00E>",
  latitude: -12.5, longitude: 45.25, last_heard: "2026-01-02T11:30:00",
};
const packet = { ...station, id: 1, timestamp: station.last_heard };

function render(Page, client) {
  return renderToStaticMarkup(h(StaticRouter, null, h(QueryClientProvider, { client }, h(Page))));
}

test("map labels an internet report without its placeholder frequency or a default receiver range", () => {
  const client = new QueryClient();
  client.setQueryData(["station-center"], { latitude: 0, longitude: 0 });
  client.setQueryData(["repeaters-map"], []);
  client.setQueryData(["aprs-stations-map"], { stations: [station] }, { updatedAt: asOf });
  const html = render(MapPage, client);
  assert.match(html, /TEST-1 · APRS-IS \(internet\)/);
  assert.match(html, /Position recorded/);
  assert.doesNotMatch(html, /MHz|Range circle|Invalid Date/);
  assert.equal(client.getQueryCache().find({ queryKey: ["aprs-tracks-map"] }).options.enabled, false);
});

test("packet sources drive frequency display and counts reflect recordings", () => {
  const client = new QueryClient();
  const key = ["aprs-packets", "", 24, 1];
  const packets = [packet, { ...packet, source: "rf" }, { ...packet, source: undefined }];
  client.setQueryData(key, { total: 51, packets });
  const html = render(APRSPage, client);
  assert.match(html, /51 matching recordings · 3 packets on this page/);
  assert.match(html, /RF · 144.3900 MHz/);
  assert.equal(html.match(/MHz/g)?.length, 1);
  assert.match(html, /APRS-IS \(internet\)/);
  assert.match(html, /Unknown source/);
  client.setQueryData(key, { total: 51, packets: [] });
  assert.match(render(APRSPage, client), /No decoded APRS packets on this page.*Next/s);
});

test("positions must belong to the sender and match valid uncompressed coordinates", () => {
  assert.equal(stationPosition(station).symbol, ">");
  const report = { ...station, packet: "TEST-1>APRS:!1230.00S/04515.00E_" };
  assert.equal(stationPosition(report).symbol, "_");
  for (const prefix of ["}OTHER>APRS:", ">status ", ";OBJECT   *"]) {
    assert.equal(stationPosition({ ...report, packet: report.packet.replace("!", prefix + "!") }), null);
  }
  assert.equal(stationPosition({ ...report, latitude: 12.5 }), null);
  assert.equal(stationPosition({ ...report, callsign: "TEST-2" }), null);
  assert.equal(stationPosition({ ...report, packet: "TEST-1>APRS:!1170.00S/04515.00E>", latitude: -12.166667 }), null);
  for (const coords of [[null, 1], [1, NaN], [0, 0], [91, 0], [1, -181], [Infinity, 0]]) {
    assert.equal(validCoordinates(...coords), false);
  }
  assert.ok(validCoordinates(0, 1) && validCoordinates(1, 0));
});

test("snapshot window treats naive times as UTC and rejects future, old and missing reports", () => {
  assert.equal(reportTime(station.last_heard), Date.parse("2026-01-02T11:30:00Z"));
  assert.equal(reportTime("2026-01-02T06:30:00-05:00"), reportTime(station.last_heard));
  const invalid = [null, "bad", "2026-01-01T11:59:59", "2026-01-02T12:00:01"];
  const reports = invalid.map((last_heard) => ({ ...station, last_heard }));
  assert.deepEqual(mapStations([...reports, station], asOf, 24), [{ ...station, table: "/", symbol: ">" }]);
});

test("source filters apply to the displayed report without guessing RF from a frequency", () => {
  const reports = [station, { ...station, source: "rf" }, { ...station, source: "other" }];
  const select = (key) => mapStations(reports, asOf, 24, key).map((s) => s.source);
  assert.deepEqual(select("all"), ["aprs-is", "rf", "other"]);
  assert.deepEqual(select("aprs-is"), ["aprs-is"]);
  assert.deepEqual(select("rf"), ["rf"]);
  assert.deepEqual(select("unknown"), ["other"]);
  assert.deepEqual(select("off"), []);
});

test("history requires the same fix and keeps only distinct valid earlier locations", () => {
  const latest = { lat: station.latitude, lon: station.longitude, timestamp: station.last_heard };
  const earlier = { lat: -12.4, lon: 45.2, timestamp: "2026-01-02T11:00:00" };
  const dots = (positions) => historyDots([{ callsign: station.callsign, positions }], [station], asOf, 24);
  assert.deepEqual(dots([earlier, { ...latest, lat: 42 }]), []);
  assert.deepEqual(dots([earlier, { ...latest, timestamp: earlier.timestamp }]), []);
  assert.deepEqual(dots([
    latest, earlier, earlier, { ...earlier, lat: NaN }, { ...earlier, lon: 195 },
    { ...earlier, lat: 4, timestamp: null }, { ...earlier, lat: 5, timestamp: "2026-01-02T11:31:00" },
    { ...earlier, lat: 6, timestamp: "2026-01-01T09:00:00" },
  ]), [[earlier.lat, earlier.lon]]);
});

test("source-specific history excludes other and unverified reports", () => {
  const fixes = [
    { lat: station.latitude, lon: station.longitude, timestamp: station.last_heard, source: station.source },
    { lat: -12.4, lon: 45.2, timestamp: "2026-01-02T11:00:00", source: "aprs-is" },
    { lat: -12.3, lon: 45.2, timestamp: "2026-01-02T10:00:00", source: "rf" },
    { lat: -12.2, lon: 45.2, timestamp: "2026-01-02T09:00:00" },
  ];
  assert.deepEqual(historyDots([{ callsign: station.callsign, positions: fixes }],
    [station], asOf, 24, "aprs-is"), [[-12.4, 45.2]]);
});
