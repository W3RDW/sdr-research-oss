// Run from ui with node --test tests/dashboard.test.mjs
import assert from "node:assert/strict";
import { after, test } from "node:test";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createElement as h } from "react";
import { renderToString } from "react-dom/server";
import { StaticRouter } from "react-router-dom/server.js";
import { createServer } from "vite";

Object.defineProperty(globalThis, "localStorage", { value: { getItem: () => null } });
const vite = await createServer({
  configFile: false,
  esbuild: { jsx: "automatic" },
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
after(() => vite.close());
const { default: Dashboard } = await vite.ssrLoadModule("/src/pages/DashboardPage.tsx");
const { default: api } = await vite.ssrLoadModule("/src/api/client.ts");
const { TZ, formatShortTime } = await vite.ssrLoadModule("/src/utils/time.ts");

const naive = (minutesAgo) => new Date(Date.now() - minutesAgo * 60_000).toISOString().slice(0, 19);
const clip = (id, mhz, minutesAgo, extra = {}) => ({
  id, filename: `clip-${id}`, mode: "voice", frequency_hz: mhz * 1e6, frequency_label: null,
  timestamp: naive(minutesAgo), duration_seconds: 20, has_audio: true, has_transcript: false,
  transcript_status: "pending", signal_db: -20, ...extra,
});
const markup = (client) => renderToString(h(StaticRouter, { location: "/" },
  h(QueryClientProvider, { client }, h(Dashboard)))).replaceAll("<!-- -->", "");
function rendered() {
  const client = new QueryClient();
  markup(client);
  return client;
}
const recent = (feeds) => ({
  date: "2026-12-29", as_of: "2026-12-29T05:11:00+00:00", total: 1, pending: 0, weather: 0,
  by_source: {}, by_mode: { voice: 1 }, feeds: { text: [], voice: [], cw: [], ...feeds },
});
const page = (items) => ({ total: null, has_more: false, page: 1, limit: 500, items });

test("the last-hour plot bounds its time range and asks only for APRS heard on the air", async () => {
  const requests = [];
  api.defaults.adapter = async (config) => {
    requests.push(config.params);
    return { data: page([]), status: 200, headers: {}, config };
  };
  const client = rendered();
  for (const kind of ["audio", "aprs"]) await client.fetchQuery(client.getQueryCache().find({ queryKey: ["last-hour", kind] }).options);
  const [audio, aprs] = requests;
  for (const params of requests) {
    // Naive UTC, like the stored timestamps. A zone suffix would shift the comparison.
    assert.match(params.date_from, /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$/);
    assert.ok(Math.abs(Date.now() - 3_600_000 - Date.parse(`${params.date_from}Z`)) < 5_000);
    assert.equal(params.include_total, false);
  }
  assert.equal(audio.audio_only, true);
  assert.equal(aprs.mode, "aprs");
  assert.ok(aprs.frequency_min && aprs.frequency_max, "internet reports have no frequency, so a bound excludes them");
});

test("the readout shows the newest clip and the plot counts what it cannot draw", () => {
  const client = rendered();
  client.setQueryData(["recent-recordings", TZ], recent({ voice: [clip(1, 146.955, 30)] }));
  client.setQueryData(["last-hour", "audio"], page([clip(2, 7.268, 5, { mode: "cw" }), clip(1, 146.955, 30), clip(3, 435.1, 40)]));
  client.setQueryData(["last-hour", "aprs"], page([clip(4, 144.39, 1, { mode: "aprs", has_audio: false })]));
  const view = markup(client);
  assert.match(view, /Last heard 5 min ago/);
  assert.match(view, />7\.268</);
  assert.match(view, /2 m: 2 recordings in the last hour/);
  assert.match(view, /70 cm: 0 recordings/);
  assert.match(view, /2 more on other frequencies/);
});

test("a failed last-hour query is reported without hiding the clips", () => {
  const client = rendered();
  client.setQueryDefaults(["last-hour"], { retryOnMount: false, refetchOnMount: false });
  client.setQueryData(["recent-recordings", TZ], recent({ voice: [clip(1, 146.955, 30)] }));
  client.getQueryCache().find({ queryKey: ["last-hour", "aprs"] }).setState({ status: "error", error: new Error("timeout") });
  const view = markup(client);
  assert.match(view, /Couldn’t refresh APRS\./);
  assert.match(view, />146\.955</);
});

test("failed spot data is not reported as a quiet hour", () => {
  const client = rendered();
  client.setQueryDefaults(["spot-stats-1h"], { retryOnMount: false, refetchOnMount: false });
  client.getQueryCache().find({ queryKey: ["spot-stats-1h"] }).setState({ status: "error", error: new Error("timeout") });
  const view = markup(client);
  assert.match(view, /Spot data unavailable/);
  assert.doesNotMatch(view, /No FT8\/WSPR spots/);
});

test("clip times carry a date when they are not from today", () => {
  const now = Date.parse("2026-12-30T17:00:00Z");
  assert.equal(formatShortTime("2026-12-30T16:05:00", now).replace(/\s/g, " "), "11:05 AM");
  // Already the 30th in UTC, still the 29th at the station.
  assert.match(formatShortTime("2026-12-30T03:05:00", now), /^Dec 29, 10:05/);
});
