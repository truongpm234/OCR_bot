/**
 * Offline test for cloudflare/worker.js — no network, no Cloudflare account.
 *
 *   node cloudflare/worker.test.mjs
 *
 * Verifies the 14m30s gating logic, the boot-retry path (503) and that both
 * Render services are pinged.
 */
import assert from "node:assert/strict";

const realFetch = globalThis.fetch;
const realNow = Date.now;
let calls = [];

function stubFetch(handler) {
  globalThis.fetch = async (url, init) => {
    calls.push({ url: String(url), init });
    return handler(String(url));
  };
}

const { default: worker } = await import("./worker.js");

const env = {
  RENDER_BOT_URL: "https://equipment-ocr-bot.onrender.com/", // trailing slash on purpose
  RENDER_API_URL: "https://equipment-ocr-api.onrender.com",
  HEALTH_PATH: "/health",
  PING_SECRET: "s3cret",
};

const okResponse = () => new Response("{}", { status: 200 });

// --- 1. Not due: cron fire outside the first minute of a 870s bucket ------
calls = [];
stubFetch(okResponse);
Date.now = () => 870_000 + 120_000; // 2 min into a bucket -> not due
await worker.scheduled({}, env, { waitUntil: (p) => p });
assert.equal(calls.length, 0, "should not ping when not due");

// --- 2. Due: pings BOTH services, normalises the URL ---------------------
calls = [];
Date.now = () => 870_000 + 5_000; // 5s into a bucket -> due
await worker.scheduled({}, env, { waitUntil: (p) => p });
assert.equal(calls.length, 2, `expected 2 pings, got ${calls.length}`);
assert.deepEqual(
  calls.map((c) => c.url).sort(),
  [
    "https://equipment-ocr-api.onrender.com/health",
    "https://equipment-ocr-bot.onrender.com/health",
  ],
  "URLs must have a single slash and use HEALTH_PATH"
);
assert.equal(calls[0].init.headers["x-ping-secret"], "s3cret");

// --- 3. Manual fetch trigger reports results ------------------------------
calls = [];
const report = await worker.fetch(new Request("https://w.dev/"), env);
assert.equal(calls.length, 2, "fetch handler should ping both");
const parsed = JSON.parse(await report.text());
assert.equal(parsed.results.length, 2);
assert.ok(parsed.results.every((r) => r.ok && r.status === 200));

// --- 4. 503 (booting) is retried and eventually reported as success -------
// The retry sleeps 20s between attempts; speed it up by overriding timers.
calls = [];
let n = 0;
stubFetch(() => (++n === 1 ? new Response("", { status: 503 }) : okResponse()));
const realSetTimeout = globalThis.setTimeout;
globalThis.setTimeout = (fn) => realSetTimeout(fn, 0);
try {
  const retryReport = await worker.fetch(new Request("https://w.dev/"), {
    ...env,
    RENDER_API_URL: "", // ping only the bot
  });
  const retryJson = JSON.parse(await retryReport.text());
  assert.equal(calls.length, 2, "first attempt 503 must be retried once");
  assert.equal(retryJson.results[0].ok, true, "retry should end in success");
  assert.equal(retryJson.results[0].attempts, 2);
} finally {
  globalThis.setTimeout = realSetTimeout;
}

// --- 5. Persistent failure is reported, not thrown -----------------------
calls = [];
stubFetch(() => new Response("", { status: 500 }));
globalThis.setTimeout = (fn) => realSetTimeout(fn, 0);
try {
  const failReport = await worker.fetch(new Request("https://w.dev/"), {
    ...env,
    RENDER_API_URL: "",
  });
  const failJson = JSON.parse(await failReport.text());
  assert.equal(failJson.results[0].ok, false);
  assert.equal(failJson.results[0].status, 500);
} finally {
  globalThis.setTimeout = realSetTimeout;
}

// --- 6. Missing config is handled, not thrown -----------------------------
const empty = await worker.fetch(new Request("https://w.dev/"), {});
assert.deepEqual(JSON.parse(await empty.text()).results, []);

// --- 7. PING_INTERVAL_SECONDS from the environment actually gates the pings
// Regression guard: the interval used to be a hardcoded constant, so changing
// the variable in the Cloudflare dashboard silently did nothing.
const gatedEnv = { ...env, PING_INTERVAL_SECONDS: "300" };
assert.equal(gatedEnv.PING_INTERVAL_SECONDS, "300");

calls = [];
stubFetch(okResponse);
Date.now = () => 300_000 + 5_000; // 5s into a 300s bucket -> due
await worker.scheduled({}, gatedEnv, { waitUntil: (p) => p });
assert.equal(calls.length, 2, "env interval 300 must be honoured (due)");

calls = [];
Date.now = () => 870_000 + 5_000; // due for 870, NOT due for 300
await worker.scheduled({}, gatedEnv, { waitUntil: (p) => p });
assert.equal(calls.length, 0, "env interval 300 must be honoured (not due)");

// Unparsable / out-of-range values fall back to 870 rather than disabling pings.
for (const bad of ["", "abc", "-5", "0", "100000", undefined]) {
  calls = [];
  stubFetch(okResponse);
  Date.now = () => 870_000 + 5_000;
  await worker.scheduled({}, { ...env, PING_INTERVAL_SECONDS: bad }, { waitUntil: (p) => p });
  assert.equal(calls.length, 2, `interval ${JSON.stringify(bad)} must fall back to 870`);
}

globalThis.fetch = realFetch;
Date.now = realNow;
console.log(
  "PASS worker: 14m30s gating, URL normalisation, both targets, 503 retry, " +
  "failure reporting, empty config, env-driven interval"
);

