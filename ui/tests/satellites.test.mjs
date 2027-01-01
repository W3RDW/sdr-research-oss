// Run from ui with node --test tests/satellites.test.mjs
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { after, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement as h } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { StaticRouter } from "react-router-dom/server.js";
import { createServer } from "vite";

// As in aprs.test.mjs: no listener, effects, map tiles or API requests.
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
        export default { divIcon: () => ({}) };
        const wrapper = ({ children }) => children;
        export const MapContainer = wrapper, CircleMarker = wrapper, Tooltip = wrapper,
          Popup = wrapper, TileLayer = wrapper, Circle = wrapper, Marker = wrapper,
          Polyline = wrapper, Rectangle = wrapper, useMap = () => ({});
      `;
    },
  }],
});
after(() => vite.close());
const { default: MapPage } = await vite.ssrLoadModule("/src/pages/MapPage.tsx");
const { default: SatellitePage } = await vite.ssrLoadModule("/src/pages/SatellitePage.tsx");
const { findPass, horizon, passAddress, passPath, predictPasses } =
  await vite.ssrLoadModule("/src/utils/satellites.ts");

// The app's reference passes, from Python's sgp4 and Skyfield, for an observer at 38.5, -98.5.
const fixture = async (name) => JSON.parse(await readFile(
  new URL(`../../ios/SDRTests/Fixtures/${name}.json`, import.meta.url), "utf8"));
const reference = await fixture("passes");
const { satellites } = await fixture("satpasses");
const LAT = 38.5, LNG = -98.5, START = 1_798_804_800_000;
const tle = (p) => ({ norad_id: 1, name: p.name, tle_line1: p.line1, tle_line2: p.line2, frequencies: [] });
const names = [...new Set(reference.map((p) => p.name))];

/** Great-circle distance in km. */
function distance([a, b], [c, d]) {
  const r = Math.PI / 180;
  return 6371 * Math.acos(Math.min(1,
    Math.sin(a * r) * Math.sin(c * r) + Math.cos(a * r) * Math.cos(c * r) * Math.cos((b - d) * r)));
}

test("predicts the same passes as the reference", () => {
  for (const name of names) {
    const wanted = reference.filter((p) => p.name === name);
    const found = predictPasses(tle(wanted[0]), LAT, LNG, 24, 10, START);
    assert.equal(found.length, wanted.length, name);
    found.forEach((pass, i) => {
      assert.ok(Math.abs(pass.aos / 1000 - wanted[i].rise) < 3, `${name} rise`);
      assert.ok(Math.abs(pass.los / 1000 - wanted[i].set) < 3, `${name} set`);
      assert.ok(Math.abs(pass.max_elevation - wanted[i].elevation) < 1, `${name} elevation`);
    });
  }
});

test("a pass under way keeps its real start, and goes once it has set", () => {
  const wanted = reference[0];
  const first = (at) => predictPasses(tle(wanted), LAT, LNG, 24, 10, at * 1000)[0];
  assert.ok(Math.abs(first(wanted.peak).aos / 1000 - wanted.rise) < 3);
  assert.ok(first(wanted.set + 5).aos / 1000 > wanted.set);
});

test("a drawn pass runs from one edge of the reception area to the other", () => {
  for (const wanted of reference) {
    const [pass] = predictPasses(tle(wanted), LAT, LNG, 1, 10, wanted.rise * 1000);
    const { track, horizon: edge } = passPath(tle(wanted), pass, LAT, LNG);
    for (const end of [track[0], track.at(-1)]) {
      assert.ok(Math.min(...edge.map((p) => distance(p, end))) < 130, wanted.name);
    }
  }
});

test("lines stay unbroken across the date line", () => {
  const jump = (line) => Math.max(...line.slice(1).map((p, i) => Math.abs(p[1] - line[i][1])));
  const passes = predictPasses(tle(reference[0]), -18, 179, 24, 10, START);
  assert.ok(passes.length > 0);
  for (const pass of passes) {
    const { track, horizon: edge } = passPath(tle(reference[0]), pass, -18, 179);
    assert.ok(jump(track) < 20 && jump(edge) < 20);
    assert.ok([...track, ...edge].every(([, lng]) => Math.abs(lng - 179) < 60));
  }
  assert.ok(horizon(-18, 179, 420).some(([, lng]) => lng > 180));
});

test("a link finds its pass again after small orbit changes, and nothing else", () => {
  const [pass] = predictPasses(satellites[0], LAT, LNG, 24, 10, START);
  const find = (change) => findPass(satellites, new URLSearchParams({ ...passAddress(pass), ...change }), LAT, LNG);
  const at = Number(passAddress(pass).at);
  assert.equal(find({}).pass.norad_id, 25544);
  for (const shift of [-60, 60]) {
    assert.ok(Math.abs(find({ at: String(at + shift) }).pass.aos - pass.aos) < 2000);
  }
  for (const change of [{ at: String(at + 3000) }, { at: "x" }, { at: "1e99" }, { sat: "9" }]) {
    assert.equal(find(change), null);
  }
});

function render(Page, location, setup) {
  const client = new QueryClient();
  client.setQueryData(["station-center"], { latitude: LAT, longitude: LNG });
  client.setQueryData(["repeaters-map"], []);
  client.setQueryData(["satellite-passes", 24, 10], { station: {}, satellites });
  setup?.(client);
  return renderToStaticMarkup(h(StaticRouter, { location }, h(QueryClientProvider, { client }, h(Page))));
}

test("the map offers the next pass, and draws the one in its address", () => {
  const [pass] = predictPasses(satellites[0], LAT, LNG, 24, 10);
  assert.ok(pass, "a day always holds an ISS pass here");
  const plain = render(MapPage, "/map");
  assert.match(plain, /Show on map/);
  assert.doesNotMatch(plain, /Rises /);

  const count = (html) => html.match(/ISS \(ZARYA\)<\/div>/g)?.length ?? 0;
  const drawn = render(MapPage, `/map?${new URLSearchParams(passAddress(pass))}`);
  assert.match(drawn, /Rises /);
  assert.match(drawn, /Sets /);
  assert.match(drawn, /145\.800 MHz/);
  assert.match(drawn, /Edge of the area/);
  assert.equal(count(plain), 1);
  assert.equal(count(drawn), 1, "one marker per satellite");
});

test("live satellites show speed per hour, and height only for a known station", () => {
  const html = render(MapPage, "/map");
  for (const [, speed] of html.matchAll(/Speed: ([\d,]+) kt/g)) {
    assert.ok(Number(speed.replace(",", "")) > 10_000, speed);
  }
  assert.equal(html.match(/Speed: /g).length, satellites.length);
  assert.match(html, /above the horizon|Below the horizon/);
  const unplaced = render(MapPage, "/map", (client) => client.setQueryData(["station-center"], { latitude: null, longitude: null }));
  assert.match(unplaced, /Speed: /);
  assert.doesNotMatch(unplaced, /the horizon|Passes · /);
});

test("each listed pass links to the map", () => {
  assert.match(render(SatellitePage, "/satellites"), /href="\/map\?sat=25544&amp;at=\d+"/);
});
