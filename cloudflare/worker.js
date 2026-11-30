/**
 * cloudflare/worker.js
 * ────────────────────────────────────────────────────────────────────────────
 * Keep-alive cron Worker for the free-tier Render services.
 *
 * Render free web services are suspended after ~15 min without traffic, which
 * kills the Telegram long-polling loop. This Worker pings /health on BOTH
 * services every 14 min 30 s (≈ 103 pings/day — far below the free Workers
 * limit of 100,000 requests/day and 5 Cron Triggers/account).
 *
 * Why a 1-minute trigger instead of a `*\/15 * * * *` trigger?
 *   - Cron Triggers are UTC-granular and there is no "every 14.5 minutes" cron
 *     expression; a 15-minute trigger drifts relative to Render's idle timer.
 *   - A 1-minute trigger with a modulo gate (870 s) yields exactly 14m30s and
 *     is independent of Cloudflare's minor cron jitter (worst-case gap 15m30s,
 *     still inside Render's 15-minute idle window because the gate re-arms).
 *
 * Required secrets (never commit these):
 *   npx wrangler secret put RENDER_BOT_URL   -> https://equipment-ocr-bot.onrender.com
 *   npx wrangler secret put RENDER_API_URL   -> https://equipment-ocr-api.onrender.com
 *
 * Optional but RECOMMENDED: PING_INTERVAL_SECONDS ("" plain var in
 * wrangler.toml is only a fallback, it is NOT what gates the pings today).
 *
 * Optional PING_SECRET: sent as the X-Ping-Secret header. The current Render
 * services do not validate it, so it adds no security — treat the Worker URL
 * itself (which can trigger an immediate ping) as public.
 */

const DEFAULT_PING_INTERVAL_SECONDS = 870; // 14 min 30 s
const BOOT_RETRY_MS = 20_000;
const MAX_ATTEMPTS = 3;

/**
 * Interval in seconds between real pings.
 *
 * `wrangler.toml` sets PING_INTERVAL_SECONDS = "870" as a fallback, but the
 * deployment that matters is whatever is configured in the Cloudflare dashboard
 * (Settings -> Variables), so read it from `env` — a hardcoded constant once
 * silently ignored that setting. Falls back to 870 if unset/unparsable.
 */
function pingIntervalSeconds(env) {
  const raw = env && env.PING_INTERVAL_SECONDS;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed >= 60 && parsed <= 900
    ? parsed
    : DEFAULT_PING_INTERVAL_SECONDS;
}

export default {
  async scheduled(controller, env, ctx) {
    const nowSeconds = Math.floor(Date.now() / 1000);
    const interval = pingIntervalSeconds(env);

    // Fire only when we are inside the first minute of an `interval`-second
    // bucket. The 60 s window is the 1-minute cron granularity.
    if (nowSeconds % interval >= 60) {
      return;
    }

    ctx.waitUntil(runPings(env, "cron"));
  },

  // Manual check: open the Worker URL in a browser to ping immediately.
  async fetch(request, env) {
    const report = await runPings(env, "manual");
    return new Response(JSON.stringify(report, null, 2), {
      headers: { "content-type": "application/json; charset=utf-8" },
    });
  },
};

async function runPings(env, source) {
  const path = env.HEALTH_PATH || "/health";
  const targets = [env.RENDER_BOT_URL, env.RENDER_API_URL]
    .filter(Boolean)
    .map((base) => `${String(base).replace(/\/+$/, "")}${path}`);

  if (targets.length === 0) {
    console.error("[keepalive] RENDER_BOT_URL / RENDER_API_URL not configured");
    return { source, results: [] };
  }

  const results = await Promise.all(targets.map((url) => pingWithRetry(url, env)));

  for (const r of results) {
    if (r.ok) {
      console.log(`[keepalive] OK ${r.url} -> ${r.status} (${r.ms}ms, attempt ${r.attempts})`);
    } else {
      console.error(`[keepalive] FAIL ${r.url} -> ${r.error}`);
    }
  }
  return { source, results };
}

async function pingWithRetry(url, env) {
  let lastError = null;

  for (let attempt = 1; attempt <= MAX_ATTEMPTS; attempt++) {
    const started = Date.now();
    try {
      const response = await fetch(url, {
        method: "GET",
        // A cold start after spin-down can take ~50 s.
        signal: AbortSignal.timeout(60_000),
        headers: {
          "user-agent": "ocr-bot-keepalive/1.0",
          ...(env.PING_SECRET ? { "x-ping-secret": env.PING_SECRET } : {}),
        },
      });

      // 503 = service is up but the bot is still not polling -> retry shortly.
      if (response.status === 503 && attempt < MAX_ATTEMPTS) {
        lastError = new Error("HTTP 503 (starting)");
        await sleep(BOOT_RETRY_MS);
        continue;
      }

      return {
        url,
        ok: response.ok,
        status: response.status,
        ms: Date.now() - started,
        attempts: attempt,
        error: response.ok ? null : `HTTP ${response.status}`,
      };
    } catch (error) {
      lastError = error;
      if (attempt < MAX_ATTEMPTS) await sleep(BOOT_RETRY_MS);
    }
  }

  return {
    url,
    ok: false,
    status: null,
    ms: null,
    attempts: MAX_ATTEMPTS,
    error: String(lastError),
  };
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

