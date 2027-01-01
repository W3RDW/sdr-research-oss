// Run from ui with node --test tests/loading.test.mjs
import assert from "node:assert/strict";
import { after, test } from "node:test";
import { QueryClient, QueryClientProvider, QueryObserver } from "@tanstack/react-query";
import { createElement as h } from "react";
import { renderToString } from "react-dom/server";
import { Routes, Route } from "react-router-dom";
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
    date: "2026-12-29", as_of: "2026-12-29T05:11:00+00:00", total: 170, pending: 4, weather: 3, by_source: { "rtl-hf": { voice: 2, cw: 3, weather: 3 } },
    by_mode: { voice: 17, cw: 153 },
    feeds: {
      text: [clip], cw: [],
      voice: [{ ...clip, id: 8, has_transcript: false, transcript_status: "no",
        transcript_reason: "No speech detected", transcript_preview: undefined }],
    },
  };
  client.setQueryData(["recent-recordings", TZ], data);
  const view = markup(Dashboard, client);
  assert.match(view, /170/);
  assert.match(view, /17 voice · 153 CW/);
  assert.match(view, /href="\/weather\/radio"/);
  assert.doesNotMatch(view, /Weather broadcasts appear after/);
  assert.match(view, /Today · 2 voice · 3 CW · 3 weather/);
  assert.match(view, /Today · 0 voice · 0 CW/);
  assert.match(view, /Synthetic voice sample/);
  assert.match(view, /No speech detected/);
  assert.match(view, /href="\/player\/7"/);
  assert.match(view, /href="\/browse\?audio=1&amp;day=2026-12-29"/);
  assert.match(view, /href="\/browse\?audio=1&amp;day=2026-12-29&amp;text=1"/);
});

test("the dashboard distinguishes rejected signals from retained clips", () => {
  const client = render(Dashboard, "/");
  const health = { source: "heartbeat", healthy: true, voice_attempts: { queued: 2, noise: 48, short: 4, failed: 3 } };
  client.setQueryData(["sdr-health", "2m"], health);
  const view = markup(Dashboard, client);
  assert.match(view, /2 queued · 48 filtered as noise · 4 too short/);
  assert.match(view, /3.*capture failures/);
  client.setQueryData(["sdr-health", "2m"], { ...health, healthy: false });
  assert.doesNotMatch(markup(Dashboard, client), /filtered as noise/);
});

test("a quiet day points listeners to the separate weather archive", () => {
  const client = render(Dashboard, "/");
  client.setQueryData(["recent-recordings", TZ], {
    date: "2026-12-29", as_of: "2026-12-29T05:11:00+00:00",
    total: 0, pending: 0, weather: 11, by_source: {}, by_mode: { voice: 0 }, feeds: { text: [], voice: [], cw: [] },
  });
  const view = markup(Dashboard, client);
  assert.match(view, /No voice clips outside Weather Radio/);
  assert.match(view, /href="\/weather\/radio"/);
  assert.doesNotMatch(view, /Recent transcript ·|Recording data unavailable/);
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

for (const [name, path, key] of [
  ["HFPage", "/hf", "hfdl-messages"],
  ["SStvPage", "/sstv", "sstv-captures"],
  ["TagsPage", "/tags?tag=test", "tag-recordings"],
]) {
  test(`${name} uses has_more when the exact count is unavailable`, async () => {
    const { default: Page } = await vite.ssrLoadModule(`/src/pages/${name}.tsx`);
    const client = render(Page, path);
    const query = client.getQueryCache().find({ queryKey: [key], exact: false });
    const page = { total: null, page: 1, limit: 1, items: [clip], has_more: true };
    client.setQueryData(query.queryKey, page);
    const view = markup(Page, client, path).replaceAll("<!-- -->", "");
    assert.match(view, /<button(?![^>]* disabled=)[^>]*>Next<\/button>/);
    assert.doesNotMatch(view, /Page 1 of|NaN|>0 (?:frame|result)/);
    if (name === "SStvPage") assert.match(view, /Total Images<\/p><p[^>]*>—<\/p>/);
    client.setQueryData(query.queryKey, { ...page, total: 3 });
    assert.match(markup(Page, client, path), / of 3/);
    client.setQueryData(query.queryKey, { ...page, has_more: false });
    assert.doesNotMatch(markup(Page, client, path), />Next<\/button>/);
  });
}

test("callsign activity skips counting and stays visible after a summary timeout", async () => {
  const { default: Callsign } = await vite.ssrLoadModule("/src/pages/CallsignPage.tsx");
  const Page = () => h(Routes, null, h(Route, { path: "/callsign/:callsign", element: h(Callsign) }));
  const path = "/callsign/N0TEST";
  const client = render(Page, path);
  client.setQueryDefaults(["callsign-info"], { retryOnMount: false });
  const summary = client.getQueryCache().find({ queryKey: ["callsign-info", "N0TEST"] });
  summary.setState({ status: "error", error: new Error("timeout") });
  api.defaults.adapter = async ({ url, params }) => {
    assert.equal(url, "/files/browse");
    assert.equal(params.callsign, "N0TEST");
    assert.equal(params.include_total, false);
    return { data: { total: null, items: [{ ...clip, frequency_label: "Synthetic channel" }] } };
  };
  await client.getQueryCache().find({ queryKey: ["callsign-activity", "N0TEST"] }).fetch();
  const view = markup(Page, client, path);
  assert.match(view, /Callsign summary unavailable/);
  assert.match(view, /Retry summary/);
  assert.match(view, /Synthetic channel/);
  assert.doesNotMatch(view, /No recordings found/);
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

test("today’s transcripts selects audio with readable text in the station day", () => {
  const client = render(Browse, "/browse?audio=1&day=2026-12-29&text=1");
  const params = client.getQueryCache().find({ queryKey: ["files"], exact: false }).queryKey[1];
  assert.equal(params.date_from, "2026-12-29");
  assert.equal(params.date_to, params.date_from);
  assert.equal(params.date_tz, TZ);
  assert.ok(params.has_transcript && params.audio_only && params.include_preview);
  assert.equal(params.transcript_pending, undefined);
});

test("player and compare do not request separate waveform reads", async () => {
  const { default: Player } = await vite.ssrLoadModule("/src/pages/PlayerPage.tsx");
  const { default: Compare } = await vite.ssrLoadModule("/src/pages/ComparePage.tsx");
  const client = new QueryClient();
  client.setQueryData(["file", "7"], { ...clip, transcript: "Synthetic text" });
  client.setQueryData(["file", "8"], { ...clip, id: 8, has_audio: false });
  const player = renderToString(h(StaticRouter, { location: "/player/7" },
    h(QueryClientProvider, { client }, h(Routes, null,
      h(Route, { path: "/player/:id", element: h(Player) })))));
  assert.match(player, /Loading audio/);
  assert.match(player, /Synthetic text/);
  const compare = markup(Compare, client, "/compare?left=7&right=8");
  assert.match(compare, /No audio attached/);
  assert.equal(compare.match(/Loading audio/g)?.length, 1);
  assert.deepEqual(client.getQueryCache().findAll({ queryKey: ["waveform"] }), []);
  const refetch = client.getQueryCache().find({ queryKey: ["file", "7"] }).options.refetchInterval;
  assert.equal(refetch({ state: { data: { transcript_status: "pending" } } }), 15000);
  assert.equal(refetch({ state: { data: { transcript_status: "no" } } }), false);
});

const { fetchPlayback } = await vite.ssrLoadModule("/src/components/Player/playback.ts");

function envelope() {
  const wav = Buffer.alloc(44 + 8000 * 2);
  wav.write("RIFF");
  wav.writeUInt32LE(wav.length - 8, 4);
  wav.write("WAVEfmt ", 8);
  wav.writeUInt32LE(16, 16);
  wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22);
  wav.writeUInt32LE(8000, 24);
  wav.writeUInt32LE(16000, 28);
  wav.writeUInt16LE(2, 32);
  wav.writeUInt16LE(16, 34);
  wav.write("data", 36);
  wav.writeUInt32LE(wav.length - 44, 40);
  for (let i = 0; i < 8000; i++) {
    wav.writeInt16LE(i < 4000 ? 30 : i < 6000 ? 0 : 15, 44 + 2 * i);
  }
  return wav;
}

test("a single request provides an unchanged original and a level-preserving CW tone", async (t) => {
  const wav = envelope();
  const { signal } = new AbortController();
  const request = t.mock.method(globalThis, "fetch", async (_, init) => {
    assert.equal(init.signal, signal);
    return new Response(wav, { headers: { "Content-Type": "audio/wav" } });
  });
  const { original, tone } = await fetchPlayback("/clip", true, signal);
  assert.equal(request.mock.callCount(), 1);
  assert.deepEqual(Buffer.from(await original.arrayBuffer()), wav);
  const rendered = Buffer.from(await tone.arrayBuffer());
  assert.equal(rendered.length, wav.length);
  assert.deepEqual(rendered.subarray(0, 44), wav.subarray(0, 44));
  const pcm = Array.from({ length: 8000 }, (_, i) => rendered.readInt16LE(44 + i * 2));
  const first = pcm.slice(0, 4000);
  assert.equal(first.filter((v, i) => v > 0 && first[i - 1] <= 0).length, 350);
  assert.equal(Math.max(...first), 8192);
  assert.ok(pcm.slice(4000, 6000).every(v => v === 0));
  assert.equal(Math.max(...pcm.slice(6000)), 4096);
});

test("voice, signed audio, silence and unsupported WAVs never get a generated tone", async (t) => {
  const signed = envelope();
  signed.writeInt16LE(-1, signed.length - 2);
  const stereo = envelope();
  stereo.writeUInt16LE(2, 22);
  const silent = envelope().fill(0, 44);
  const rate = envelope();
  rate.writeUInt32LE(48000, 24);
  let body;
  t.mock.method(globalThis, "fetch", async () => new Response(body));
  for (const [cw, data] of [[false, envelope()], [true, signed], [true, stereo],
    [true, silent], [true, rate], [true, envelope().subarray(0, 56)], [true, Buffer.alloc(12)]]) {
    body = data;
    const { original, tone } = await fetchPlayback("/clip", cw, new AbortController().signal);
    assert.equal(tone, undefined);
    assert.deepEqual(Buffer.from(await original.arrayBuffer()), data);
  }
});

test("unavailable audio and cancelled requests are surfaced to the player", async (t) => {
  const controller = new AbortController();
  t.mock.method(globalThis, "fetch", async (url, { signal }) => {
    signal.throwIfAborted();
    return new Response(null, { status: url === "/missing" ? 404 : 200 });
  });
  await assert.rejects(fetchPlayback("/missing", false, controller.signal), /HTTP 404/);
  await assert.rejects(fetchPlayback("/empty", true, controller.signal), /empty/);
  controller.abort();
  await assert.rejects(fetchPlayback("/clip", true, controller.signal), { name: "AbortError" });
});

test("weather radio is a separate, paginated history with player links", async () => {
  const { default: Radio } = await vite.ssrLoadModule("/src/pages/WeatherRadioPage.tsx");
  const client = render(Radio, "/weather/radio?page=2");
  const query = client.getQueryCache().find({ queryKey: ["weather-radio-history", 2] });
  let request;
  api.defaults.adapter = async (config) => {
    request = config;
    return { data: { has_more: true, items: [{ ...clip, frequency_hz: 162425000,
      frequency_label: "NOAA WX-2", transcript_preview: "Synthetic weather report" }] } };
  };
  await query.fetch();
  assert.equal(request.url, "/files/browse");
  assert.equal(request.params.weather_only, true);
  assert.equal(request.params.mode, "voice");
  assert.equal(request.params.include_total, false);
  assert.equal(request.params.page, 2);
  const view = markup(Radio, client, "/weather/radio?page=2");
  assert.match(view, /Synthetic weather report/);
  assert.match(view, /href="\/player\/7"/);
  assert.match(view, /page=1/);
  assert.match(view, /page=3/);
});

test("transcript updates are opt-in and preserve the voice stream filter", async () => {
  const { buildEventStreamUrl } = await vite.ssrLoadModule("/src/api/client.ts");
  assert.equal(buildEventStreamUrl({ mode: "voice" }), "/api/v1/events/stream?mode=voice");
  assert.equal(buildEventStreamUrl({ mode: "voice", include_updates: true }),
    "/api/v1/events/stream?mode=voice&include_updates=true");
});
