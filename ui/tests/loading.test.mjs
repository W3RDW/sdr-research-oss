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
  assert.deepEqual(enabledQueries(Browse, "/browse"), ["files", "tags-list"]);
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
