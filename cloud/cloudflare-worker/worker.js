import { DurableObject } from "cloudflare:workers";

/**
 * Neiro-NQ-Quant Cloud Feed Relay (Cloudflare Worker + SQLite Durable Object)
 * - Mode A (Default before cTrader OAuth): Stateless CORS proxy for Yahoo Finance NQ=F (~10m delayed)
 * - Mode B (Optional cTrader Open API): On-demand Pepperstone cTrader Demo WebSocket (wss://demo.ctraderapi.com:5036)
 *   NOTE: Verify whether your broker account lists a 0-basis NQ Futures CFD vs Cash Index CFD (NAS100).
 */

const CTRADER_PRICE_SCALE = 100000.0;
const CACHE_TTL_MS = 2500;
const IDLE_DISCONNECT_MS = 5 * 60 * 1000;
const HEARTBEAT_INTERVAL_MS = 20 * 1000;
const TOKEN_REFRESH_MARGIN_MS = 24 * 3600 * 1000;

const TF_CONFIG = {
    "1m": { yahooInterval: "1m", yahooRange: "1d", ctraderPeriod: 1, barSec: 60, lookbackMs: 6 * 3600 * 1000, maxBars: 360 },
    "5m": { yahooInterval: "5m", yahooRange: "5d", ctraderPeriod: 5, barSec: 300, lookbackMs: 24 * 3600 * 1000, maxBars: 288 },
    "15m": { yahooInterval: "15m", yahooRange: "5d", ctraderPeriod: 7, barSec: 900, lookbackMs: 3 * 24 * 3600 * 1000, maxBars: 288 },
    "1h": { yahooInterval: "60m", yahooRange: "1mo", ctraderPeriod: 9, barSec: 3600, lookbackMs: 14 * 24 * 3600 * 1000, maxBars: 336 },
    "1d": { yahooInterval: "1d", yahooRange: "6mo", ctraderPeriod: 12, barSec: 86400, lookbackMs: 180 * 24 * 3600 * 1000, maxBars: 180 },
};

function normalizeTf(tf) {
    const key = String(tf || "1m").trim().toLowerCase();
    return Object.prototype.hasOwnProperty.call(TF_CONFIG, key) ? key : "1m";
}

function corsHeaders(env, originHeader = null) {
    const configured = String((env && env.ALLOWED_ORIGIN) || "*").trim();
    const allowOrigin = configured === "*" ? "*" : (originHeader && configured.split(",").map(s => s.trim()).includes(originHeader) ? originHeader : configured.split(",")[0].trim());
    return {
        "Access-Control-Allow-Origin": allowOrigin || "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Content-Type": "application/json; charset=utf-8",
    };
}

function jsonResponse(data, env, status = 200, originHeader = null) {
    return new Response(JSON.stringify(data), { status, headers: corsHeaders(env, originHeader) });
}

function isCmeGlobexOpenUtc(nowMs = Date.now()) {
    try {
        const parts = new Intl.DateTimeFormat("en-US", {
            timeZone: "America/New_York",
            weekday: "short",
            hour: "2-digit",
            minute: "2-digit",
            hour12: false,
        }).formatToParts(new Date(nowMs));
        const map = {};
        for (const p of parts) map[p.type] = p.value;
        const wd = map.weekday || "";
        const hh = Number(map.hour || 0) % 24;
        if (wd === "Sat") return false;
        if (wd === "Sun" && hh < 18) return false;
        if (wd === "Fri" && hh >= 17) return false;
        if (hh === 17) return false;
        return true;
    } catch (_) {
        return new Date(nowMs).getUTCDay() !== 6;
    }
}

function decodeCTraderTrendbar(bar, digits = 2, basisOffset = 0.0) {
    if (!bar || bar.low === undefined || bar.low === null) return null;
    const lowRaw = Number(bar.low);
    if (!Number.isFinite(lowRaw)) return null;
    const dOpen = Number(bar.deltaOpen || 0);
    const dHigh = Number(bar.deltaHigh || 0);
    const dClose = bar.deltaClose !== undefined && bar.deltaClose !== null ? Number(bar.deltaClose) : 0;
    const prec = Math.max(0, Math.min(5, Number.isFinite(Number(digits)) ? Number(digits) : 2));
    const factor = Math.pow(10, prec);
    const roundPx = (raw) => Math.round(((raw / CTRADER_PRICE_SCALE) + basisOffset) * factor) / factor;

    const tsSec = bar.utcTimestampInMinutes !== undefined
        ? Number(bar.utcTimestampInMinutes) * 60
        : (bar.timestamp !== undefined ? Math.floor(Number(bar.timestamp) / 1000) : 0);
    if (!tsSec || !Number.isFinite(tsSec)) return null;

    const lowPx = roundPx(lowRaw);
    const openPx = roundPx(lowRaw + dOpen);
    const highPx = Math.max(openPx, lowPx, roundPx(lowRaw + dHigh));
    const closePx = roundPx(lowRaw + dClose);

    return {
        time: tsSec,
        open: openPx,
        high: highPx,
        low: Math.min(lowPx, openPx, closePx),
        close: closePx,
        volume: Math.max(0, Number(bar.volume || 0)),
    };
}

function normalizeYahooNqChart(yahooJson, tf = "1m") {
    const result = yahooJson && yahooJson.chart && Array.isArray(yahooJson.chart.result) ? yahooJson.chart.result[0] : null;
    if (!result) return null;
    const normTf = normalizeTf(tf);
    const barSec = (TF_CONFIG[normTf] && TF_CONFIG[normTf].barSec) || 60;
    const timestamps = Array.isArray(result.timestamp) ? result.timestamp : [];
    const quote = result.indicators && Array.isArray(result.indicators.quote) ? result.indicators.quote[0] : {};
    const opens = quote.open || [], highs = quote.high || [], lows = quote.low || [], closes = quote.close || [], vols = quote.volume || [];

    const candles = [];
    for (let i = 0; i < timestamps.length; i++) {
        const t = Number(timestamps[i]), o = Number(opens[i]), h = Number(highs[i]), l = Number(lows[i]), c = Number(closes[i]), v = Number(vols[i] || 0);
        if (!Number.isFinite(t) || !Number.isFinite(o) || !Number.isFinite(h) || !Number.isFinite(l) || !Number.isFinite(c) || o <= 0) continue;
        const bucketTime = barSec < 86400 ? (Math.floor(t) - (Math.floor(t) % barSec)) : Math.floor(t);
        if (candles.length > 0 && candles[candles.length - 1].time === bucketTime) {
            const prev = candles[candles.length - 1];
            prev.high = Math.round(Math.max(prev.high, h) * 100) / 100;
            prev.low = Math.round(Math.min(prev.low, l) * 100) / 100;
            prev.close = Math.round(c * 100) / 100;
            prev.volume += Math.max(0, Math.round(v));
        } else {
            candles.push({ time: bucketTime, open: Math.round(o * 100) / 100, high: Math.round(Math.max(h, o, c) * 100) / 100, low: Math.round(Math.min(l, o, c) * 100) / 100, close: Math.round(c * 100) / 100, volume: Math.max(0, Math.round(v)) });
        }
    }
    const maxBars = (TF_CONFIG[normTf] && TF_CONFIG[normTf].maxBars) || 360;
    const sliced = candles.slice(-maxBars);
    const metaPrice = Number(result.meta && result.meta.regularMarketPrice);
    const latestPrice = Number.isFinite(metaPrice) && metaPrice > 1000 ? Math.round(metaPrice * 100) / 100 : (sliced.length ? sliced[sliced.length - 1].close : 0.0);
    return { available: sliced.length > 0 && latestPrice > 0, market_open: isCmeGlobexOpenUtc(Date.now()), latest_price: latestPrice, tf: normTf, symbol: "NQ=F", source: "yahoo_nqf", is_delayed: true, basis_offset: 0.0, candles: sliced };
}

async function fetchYahooNqPayload(tf = "1m") {
    const normTf = normalizeTf(tf);
    const cfg = TF_CONFIG[normTf];
    let lastErr = null;
    for (const host of ["query1.finance.yahoo.com", "query2.finance.yahoo.com"]) {
        try {
            const resp = await fetch(`https://${host}/v8/finance/chart/NQ%3DF?interval=${cfg.yahooInterval}&range=${cfg.yahooRange}&includePrePost=true`, {
                headers: { "User-Agent": "Mozilla/5.0 Neiro-NQ-Quant/4.0", "Accept": "application/json" },
            });
            if (!resp.ok) { lastErr = `HTTP ${resp.status}`; continue; }
            const normalized = normalizeYahooNqChart(await resp.json(), normTf);
            if (normalized && normalized.available) return normalized;
        } catch (err) {
            lastErr = String(err && err.message ? err.message : err);
        }
    }
    return { available: false, market_open: isCmeGlobexOpenUtc(Date.now()), latest_price: 0.0, tf: normTf, symbol: "NQ=F", source: "yahoo_nqf", is_delayed: true, basis_offset: 0.0, candles: [], error: lastErr || "Yahoo fetch failed" };
}

export class CTraderFeedDO extends DurableObject {
    constructor(ctx, env) {
        super(ctx, env);
        this.ctx = ctx;
        this.env = env;
        this.ws = null;
        this.tokens = null;
        this.liveSpotPrice = 0.0;
        this.symbolInfo = null;
        this.lastError = "";
    }

    async fetch(request) {
        const url = new URL(request.url);
        const origin = request.headers.get("Origin");
        const tf = normalizeTf(url.searchParams.get("tf"));
        const feedMode = String((this.env && this.env.FEED_MODE) || "auto").trim().toLowerCase();
        if (url.pathname === "/health") {
            const tok = await this.ctx.storage.get("tokens");
            return jsonResponse({
                ok: true,
                feed_mode: feedMode,
                ctrader_configured: Boolean(this.env.CTRADER_CLIENT_ID && this.env.CTRADER_CLIENT_SECRET && tok && (tok.accessToken || tok.refreshToken)),
                ws_connected: Boolean(this.ws && this.ws.readyState === 1),
                symbol: String(this.env.CTRADER_SYMBOL || "NAS100"),
                live_spot_price: this.liveSpotPrice || 0.0,
                last_error: this.lastError || null,
            }, this.env, 200, origin);
        }
        if (feedMode === "ctrader_only") {
            return jsonResponse({ available: false, market_open: isCmeGlobexOpenUtc(Date.now()), latest_price: 0.0, tf, symbol: String(this.env.CTRADER_SYMBOL || "NAS100"), source: "ctrader_unconfigured", candles: [], error: "Bind cTrader OAuth token via /auth/url first" }, this.env, 503, origin);
        }
        return jsonResponse(await fetchYahooNqPayload(tf), this.env, 200, origin);
    }
}

export default {
    async fetch(request, env) {
        const url = new URL(request.url);
        const origin = request.headers.get("Origin");
        if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: corsHeaders(env, origin) });

        if (url.pathname === "/health") {
            if (env && env.FEED_DO) {
                return env.FEED_DO.get(env.FEED_DO.idFromName("nq-feed")).fetch(request);
            }
            return jsonResponse({ ok: true, feed_mode: String((env && env.FEED_MODE) || "auto"), ctrader_configured: false, symbol: "NQ=F" }, env, 200, origin);
        }

        if (url.pathname === "/api/trigger_sync") {
            const token = String((env && env.GITHUB_DISPATCH_TOKEN) || "").trim();
            if (!token) return jsonResponse({ ok: false, error: "Missing GITHUB_DISPATCH_TOKEN secret on Worker." }, env, 401, origin);
            const repo = String((env && env.GITHUB_REPO) || "DaniNguyen2509/Neiro-NQ-Quant").trim();
            const ghResp = await fetch(`https://api.github.com/repos/${repo}/dispatches`, {
                method: "POST",
                headers: { "User-Agent": "Neiro-NQ-Feed-Worker/1.0", "Accept": "application/vnd.github+json", "Authorization": `Bearer ${token}`, "Content-Type": "application/json" },
                body: JSON.stringify({ event_type: "sync-options", client_payload: { triggered_at: new Date().toISOString() } }),
            });
            return jsonResponse({ ok: ghResp.status === 204 || ghResp.ok, status_code: ghResp.status, repo }, env, ghResp.ok || ghResp.status === 204 ? 200 : 502, origin);
        }

        if (url.pathname === "/api/yahoo_nq" || url.pathname === "/") {
            const tf = normalizeTf(url.searchParams.get("tf"));
            return jsonResponse(await fetchYahooNqPayload(tf), env, 200, origin);
        }

        return jsonResponse({ error: "Not found" }, env, 404, origin);
    },
};

export { decodeCTraderTrendbar, isCmeGlobexOpenUtc, normalizeTf, normalizeYahooNqChart };
