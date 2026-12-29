// Run from ui with node --test tests/loading.test.mjs
import assert from "node:assert/strict";
import { after, test } from "node:test";
import { QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import { createElement as h } from "react";
import { renderToString } from "react-dom/server";
import { StaticRouter } from "react-router-dom/server.js";
import { createServer } from "vite";

// Render without mounting effects or starting a listener. The query cache
// records the real options passed to useQuery on each initial route.
Object.defineProperty(globalThis, "localStorage", { value: { getItem: () => null } });
const vite = await createServer({
  configFile: false,
  esbuild: { jsx: "automatic" },
  server: { middlewareMode: true, hmr: false, watch: null },
  optimizeDeps: { noDiscovery: true },
});
after(() => vite.close());
const { default: Browse } = await vite.ssrLoadModule("/src/pages/BrowsePage.tsx");
const { default: Frequencies } = await vite.ssrLoadModule("/src/pages/FrequencyBrowserPage.tsx");
const { default: api } = await vite.ssrLoadModule("/src/api/client.ts");

const { default: Dashboard } = await vite.ssrLoadModule("/src/pages/DashboardPage.tsx");
const { default: TranscriptSync } = await vite.ssrLoadModule("/src/components/Player/TranscriptSync.tsx");
const { TZ } = await vite.ssrLoadModule("/src/utils/time.ts");

function render(Page, location) {
  const client = new QueryClient();
  renderToString(h(StaticRouter, { location }, h(QueryClientProvider, { client }, h(Page))));
  return client;
}

function enabledQueries(Page, location) {
  return render(Page, location).getQueryCache().getAll()
    .filter((query) => query.options.enabled !== false)
    .map((query) => query.queryKey[0]).sort();
}

test("transcript search skips browse polling and tag suggestions", () => {
  assert.deepEqual(enabledQueries(Browse, "/browse?view=search"), []);
  assert.deepEqual(enabledQueries(Browse, "/browse?view=search&q=test"), ["text-search"]);
  assert.deepEqual(enabledQueries(Browse, "/browse"), ["files"]);
});

test("only the frequency database tab loads its three data sources", () => {
  assert.deepEqual(enabledQueries(Frequencies, "/frequencies"), [
    "freq-activity-24h", "frequency-labels", "repeaters-all-for-freqdb",
  ]);
  for (const tab of ["bookmarks", "repeaters"]) {
    const enabled = enabledQueries(Frequencies, "/frequencies?tab=" + tab);
    assert.deepEqual(enabled, []);
  }
});

for (const [url, key, path] of [
  ["/browse", "files", "/files/browse"],
  ["/browse?view=search&q=test", "text-search", "/search/text"],
]) {
  test(`unsubscribing from a pending ${key} request aborts the transport`, () => {
    const client = render(Browse, url);
    const query = client.getQueryCache().find({ queryKey: [key], exact: false });
    const observer = new QueryObserver(client, query.options);
    let request;
    api.defaults.adapter = (config) => new Promise((resolve) => {
      request = config;
      config.signal.addEventListener("abort", () => resolve({ data: {} }), { once: true });
    });
    const unsubscribe = observer.subscribe(() => {});
    assert.equal(request.url, path);
    assert.equal(request.signal.aborted, false);
    unsubscribe();
    assert.equal(request.signal.aborted, true);
  });
}

const clip = {
  id: 7, filename: "sample.wav", frequency_hz: 146520000, mode: "voice",
  timestamp: "2026-12-29T05:10:15", duration_seconds: null, has_audio: true,
  has_transcript: true, transcript_status: "yes", transcript_preview: "Synthetic voice sample",
};

function markup(Page, client, location = "/") {
  return renderToString(h(StaticRouter, { location }, h(QueryClientProvider, { client }, h(Page))));
}

test("the dashboard reads recent audio without loading the archive or waiting for a transcript", () => {
  const client = render(Dashboard, "/");
  const keys = enabledQueries(Dashboard, "/");
  assert.ok(keys.includes("recent-recordings"));
  assert.ok(!keys.includes("stats") && !keys.includes("activity-heatmap"));
  const data = {
    date: "2026-12-29", as_of: "2026-12-29T05:11:00+00:00", total: 173, pending: 4, weather: 3, by_source: { "rtl-hf": { voice: 2, cw: 3, weather: 3 } },
    by_mode: { voice: 20, cw: 153 },
    feeds: {
      text: [clip], cw: [],
      voice: [{ ...clip, id: 8, has_transcript: false, transcript_status: "no",
        transcript_reason: "No speech detected", transcript_preview: undefined }],
    },
  };
  client.setQueryData(["recent-recordings", TZ], data);
  const view = markup(Dashboard, client);
  assert.match(view, /173/);
  assert.match(view, /17 voice · 153 CW · 3 weather/);
  assert.match(view, /Today · 2 voice · 3 CW · 3 weather/);
  assert.match(view, /Today · 0 voice · 0 CW/);
  assert.match(view, /Synthetic voice sample/);
  assert.match(view, /No speech detected/);
  assert.match(view, /href="\/player\/7"/);
  assert.match(view, /href="\/browse\?audio=1&amp;day=2026-12-29"/);
});

test("a failed dashboard query is not an empty day and a failed refresh retains clips", () => {
  const client = render(Dashboard, "/");
  // Simulate the settled error state, without an automatic retry on SSR remount.
  client.setQueryDefaults(["recent-recordings"], { retryOnMount: false, refetchOnMount: false });
  const query = client.getQueryCache().find({ queryKey: ["recent-recordings", TZ] });
  query.setState({ status: "error", error: new Error("timeout") });
  const failed = markup(Dashboard, client);
  assert.match(failed, /Recording data unavailable/);
  assert.doesNotMatch(failed, /No voice clips|0 voice/);
  client.setQueryData(query.queryKey, {
    date: "2026-12-29", as_of: "2026-12-29T05:11:00+00:00",
    total: 1, pending: 0, weather: 0, by_source: {}, by_mode: { voice: 1 }, feeds: { text: [], voice: [clip], cw: [] },
  });
  query.setState({ status: "error", error: new Error("timeout") });
  const stale = markup(Dashboard, client);
  assert.match(stale, /Refresh failed/);
  assert.match(stale, /Synthetic voice sample/);
});

test("browse requests previews and filters the date link in the station time zone", () => {
  const location = "/browse?audio=1&day=2026-12-29&pending=1";
  const client = render(Browse, location);
  const key = client.getQueryCache().find({ queryKey: ["files"], exact: false }).queryKey;
  assert.equal(key[1].date_from, "2026-12-29");
  assert.equal(key[1].date_to, key[1].date_from);
  assert.equal(key[1].date_tz, TZ);
  assert.ok(key[1].include_preview && key[1].transcript_pending && key[1].audio_only);
  const archive = render(Browse, "/browse");
  const listKey = archive.getQueryCache().find({ queryKey: ["files"], exact: false }).queryKey;
  assert.equal(listKey[1].include_total, false);
  archive.setQueryData(listKey, { total: null, page: 1, limit: 50, items: [clip], has_more: true });
  const view = markup(Browse, archive, "/browse");
  assert.match(view, /Synthetic voice sample/);
  assert.match(view, /Next/);
  assert.doesNotMatch(view, /Delete filtered/);
});

test("transcript is readable before playback even when the duration is missing or invalid", () => {
  for (const duration of [0, -1, NaN, Infinity]) {
    const view = renderToString(h(TranscriptSync, { transcript: "Synthetic <test>\nsecond line", duration, currentTime: 0 }));
    assert.match(view, /Synthetic &lt;test&gt;\nsecond line/);
  }
  const timed = renderToString(h(TranscriptSync, { transcript: "Synthetic test", duration: 4, currentTime: 1 }));
  assert.match(timed, /bg-green-600/);
  assert.match(timed, /Synthetic/);
});
