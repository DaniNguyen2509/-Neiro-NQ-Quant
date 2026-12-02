import { DurableObject } from "cloudflare:workers";

/**
 * Neiro-NQ-Quant Cloud Feed Relay (Cloudflare Worker + SQLite Durable Object)
 * - Mode A (Default before cTrader OAuth): Stateless CORS proxy for CME NQ=F (~10m delayed Yahoo)
 * - Mode B (0s Real-Time via Pepperstone cTrader Open API):
 *   On-demand WebSocket JSON client (wss://demo.ctraderapi.com:5036 | wss://live.ctraderapi.com:5036)
 *   supporting NAS100 / US100 / Nasdaq Futures CFDs + configurable BASIS_OFFSET alignment to CME NQ.
 *   Includes Zero-Mixing Guard: once OAuth token is bound, transient WS issues return 503 instead
 *   of silently mixing -10m delayed Yahoo candles into 0s VPIN/Orderflow streams.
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
    const allowOrigin = configured === "*"
        ? "*"
        : (originHeader && configured.split(",").map(s => s.trim()).includes(originHeader)
            ? originHeader
            : configured.split(",")[0].trim());
    return {
        "Access-Control-Allow-Origin": allowOrigin || "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Access-Control-Allow-Headers": "Content-Type, Authorization",
        "Cache-Control": "no-store, no-cache, must-revalidate",
        "Content-Type": "application/json; charset=utf-8",
    };
}

function jsonResponse(data, env, status = 200, originHeader = null) {
    return new Response(JSON.stringify(data), {
        status,
        headers: corsHeaders(env, originHeader),
    });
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
        // Discard Yahoo trailing regularMarketTime snapshot dot (0 volume and flat spread)
        if (i === timestamps.length - 1 && v === 0 && Math.abs(h - l) < 0.05 && Math.abs(o - c) < 0.05 && candles.length > 0) {
            if (t - candles[candles.length - 1].time < barSec) continue;
        }
        const bucketTime = barSec < 86400 ? (Math.floor(t) - (Math.floor(t) % barSec)) : Math.floor(t);
        if (candles.length > 0 && candles[candles.length - 1].time === bucketTime) {
            const prev = candles[candles.length - 1];
            prev.high = Math.round(Math.max(prev.high, h) * 100) / 100;
            prev.low = Math.round(Math.min(prev.low, l) * 100) / 100;
            prev.close = Math.round(c * 100) / 100;
            prev.volume += Math.max(0, Math.round(v));
        } else {
            candles.push({
                time: bucketTime,
                open: Math.round(o * 100) / 100,
                high: Math.round(Math.max(h, o, c) * 100) / 100,
                low: Math.round(Math.min(l, o, c) * 100) / 100,
                close: Math.round(c * 100) / 100,
                volume: Math.max(0, Math.round(v)),
            });
        }
    }
    const maxBars = (TF_CONFIG[normTf] && TF_CONFIG[normTf].maxBars) || 360;
    const sliced = candles.slice(-maxBars);
    const metaPrice = Number(result.meta && result.meta.regularMarketPrice);
    const latestPrice = Number.isFinite(metaPrice) && metaPrice > 1000
        ? Math.round(metaPrice * 100) / 100
        : (sliced.length ? sliced[sliced.length - 1].close : 0.0);
    return {
        available: sliced.length > 0 && latestPrice > 0,
        market_open: isCmeGlobexOpenUtc(Date.now()),
        latest_price: latestPrice,
        tf: normTf,
        symbol: "NQ=F",
        source: "yahoo_nqf",
        is_delayed: true,
        basis_offset: 0.0,
        candles: sliced,
    };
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
    return {
        available: false,
        market_open: isCmeGlobexOpenUtc(Date.now()),
        latest_price: 0.0,
        tf: normTf,
        symbol: "NQ=F",
        source: "yahoo_nqf",
        is_delayed: true,
        basis_offset: 0.0,
        candles: [],
        error: lastErr || "Yahoo fetch failed",
    };
}

function findMatchingCTraderSymbol(symbols, targetName = "NAS100") {
    const list = Array.isArray(symbols) ? symbols : [];
    const want = String(targetName || "NAS100").toUpperCase().replace(/[^A-Z0-9]/g, "");
    const priorityCandidates = want && want !== "AUTO"
        ? [want, "NAS100F", "NQ100F", "US100F", "NAS100", "US100", "USTEC", "NDX100"]
        : ["NAS100F", "NQ100F", "US100F", "NAS100", "US100", "USTEC", "NDX100"];

    for (const cand of priorityCandidates) {
        for (const s of list) {
            if (!s || !s.symbolName || s.symbolId === undefined) continue;
            const norm = String(s.symbolName).toUpperCase().replace(/[^A-Z0-9]/g, "");
            if (norm === cand) return s;
        }
    }
    for (const cand of priorityCandidates) {
        for (const s of list) {
            if (!s || !s.symbolName || s.symbolId === undefined) continue;
            const norm = String(s.symbolName).toUpperCase().replace(/[^A-Z0-9]/g, "");
            if (norm.startsWith(cand)) return s;
        }
    }
    return null;
}

function listNasdaqSymbols(symbols) {
    const list = Array.isArray(symbols) ? symbols : [];
    return list
        .filter(s => s && s.symbolName && /(NAS|US100|NDX|NQ100|USTEC|NASDAQ)/i.test(String(s.symbolName)))
        .map(s => ({
            symbolId: Number(s.symbolId),
            symbolName: String(s.symbolName),
            digits: Number(s.digits !== undefined ? s.digits : 2),
        }))
        .slice(0, 25);
}

function isNasdaqFuturesCfd(symbolName) {
    const norm = String(symbolName || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
    return norm.endsWith("F") || norm.startsWith("NQ") || norm.startsWith("MNQ");
}

function resolveBasisOffset(env) {
    const raw = env && env.BASIS_OFFSET !== undefined ? Number(env.BASIS_OFFSET) : 0.0;
    return Number.isFinite(raw) ? raw : 0.0;
}

export class CTraderFeedDO extends DurableObject {
    constructor(ctx, env) {
        super(ctx, env);
        this.ctx = ctx;
        this.env = env;
        this.ws = null;
        this.connectPromise = null;
        this.refreshPromise = null;
        this.pendingRpc = new Map();
        this.msgSeq = 0;
        this.symbolInfo = null;
        this.availableNqSymbols = [];
        this.liveSpotPrice = 0.0;
        this.liveSpotTsMs = 0;
        this.lastHeartbeatMs = 0;
        this.lastClientPollMs = 0;
        this.tfCache = new Map();
        this.tokens = null;
        this.lastError = "";
    }

    async loadTokens() {
        if (this.tokens) return this.tokens;
        const stored = await this.ctx.storage.get("tokens");
        if (stored && stored.accessToken) {
            this.tokens = stored;
            return this.tokens;
        }
        const envAccess = String(this.env.CTRADER_ACCESS_TOKEN || "").trim();
        const envRefresh = String(this.env.CTRADER_REFRESH_TOKEN || "").trim();
        const envAccId = String(this.env.CTRADER_ACCOUNT_ID || "").trim();
        if (envAccess || envRefresh) {
            this.tokens = {
                accessToken: envAccess,
                refreshToken: envRefresh,
                expiresAtMs: envAccess ? (Date.now() + 25 * 24 * 3600 * 1000) : 0,
                accountId: envAccId ? Number(envAccId) : 0,
            };
            await this.ctx.storage.put("tokens", this.tokens);
            return this.tokens;
        }
        return null;
    }

    async saveTokens(next) {
        this.tokens = next;
        await this.ctx.storage.put("tokens", next);
    }

    async refreshAccessToken(force = false) {
        if (this.refreshPromise) return this.refreshPromise;
        this.refreshPromise = (async () => {
            const cur = await this.loadTokens();
            const clientId = String(this.env.CTRADER_CLIENT_ID || "").trim();
            const clientSecret = String(this.env.CTRADER_CLIENT_SECRET || "").trim();
            if (!cur || !cur.refreshToken || !clientId || !clientSecret) {
                throw new Error("Missing cTrader refresh token or app secrets");
            }
            if (!force && cur.accessToken && cur.expiresAtMs && (cur.expiresAtMs - Date.now()) > TOKEN_REFRESH_MARGIN_MS) {
                return cur;
            }
            const tokenUrl = new URL("https://openapi.ctrader.com/apps/token");
            tokenUrl.searchParams.set("grant_type", "refresh_token");
            tokenUrl.searchParams.set("refresh_token", cur.refreshToken);
            tokenUrl.searchParams.set("client_id", clientId);
            tokenUrl.searchParams.set("client_secret", clientSecret);

            const resp = await fetch(tokenUrl.toString(), { method: "GET" });
            if (!resp.ok) {
                throw new Error(`cTrader token refresh HTTP ${resp.status}`);
            }
            const data = await resp.json();
            if (!data || !data.accessToken) {
                throw new Error(data && data.description ? data.description : "Invalid refresh response");
            }
            const expiresInSec = Number(data.expiresIn || 2628000);
            const updated = {
                accessToken: String(data.accessToken),
                refreshToken: String(data.refreshToken || cur.refreshToken),
                expiresAtMs: Date.now() + expiresInSec * 1000,
                accountId: Number(cur.accountId || 0),
            };
            await this.saveTokens(updated);
            return updated;
        })().finally(() => {
            this.refreshPromise = null;
        });
        return this.refreshPromise;
    }

    closeUpstream(reason = "reset") {
        for (const [, p] of this.pendingRpc.entries()) {
            clearTimeout(p.timer);
            p.reject(new Error(`Upstream closed (${reason})`));
        }
        this.pendingRpc.clear();
        if (this.ws) {
            try { this.ws.close(1000, reason); } catch (_) { }
            this.ws = null;
        }
        this.symbolInfo = null;
    }

    sendRaw(obj) {
        if (!this.ws) throw new Error("WebSocket not connected");
        this.ws.send(JSON.stringify(obj));
        this.lastHeartbeatMs = Date.now();
    }

    sendRpc(payloadType, payload, expectedResType, timeoutMs = 6000) {
        const clientMsgId = "nq_" + (++this.msgSeq);
        return new Promise((resolve, reject) => {
            const timer = setTimeout(() => {
                this.pendingRpc.delete(clientMsgId);
                reject(new Error(`RPC timeout for payloadType=${payloadType}`));
            }, timeoutMs);
            this.pendingRpc.set(clientMsgId, { expectedResType, resolve, reject, timer });
            try {
                this.sendRaw({ clientMsgId, payloadType, payload });
            } catch (err) {
                clearTimeout(timer);
                this.pendingRpc.delete(clientMsgId);
                reject(err);
            }
        });
    }

    handleSocketMessage(rawData) {
        let msg = null;
        try {
            msg = JSON.parse(typeof rawData === "string" ? rawData : new TextDecoder().decode(rawData));
        } catch (_) {
            return;
        }
        if (!msg) return;

        const pt = Number(msg.payloadType);
        const pl = msg.payload || {};

        if (pt === 51) return; // ProtoHeartbeatEvent

        if (pt === 2147) {
            // PROTO_OA_ACCOUNTS_TOKEN_INVALIDATED_EVENT
            this.closeUpstream("token invalidated");
            this.refreshAccessToken(true).catch((err) => { this.lastError = String(err.message || err); });
            return;
        }

        if (pt === 2131 && this.symbolInfo && Number(pl.symbolId) === Number(this.symbolInfo.symbolId)) {
            const basisOffset = resolveBasisOffset(this.env);
            const bidRaw = pl.bid !== undefined ? Number(pl.bid) : null;
            const askRaw = pl.ask !== undefined ? Number(pl.ask) : null;
            const spotRaw = bidRaw !== null && askRaw !== null ? ((bidRaw + askRaw) / 2.0) : (bidRaw !== null ? bidRaw : askRaw);
            if (spotRaw !== null && spotRaw > 0) {
                const factor = Math.pow(10, Math.min(5, this.symbolInfo.digits || 2));
                this.liveSpotPrice = Math.round(((spotRaw / CTRADER_PRICE_SCALE) + basisOffset) * factor) / factor;
                this.liveSpotTsMs = Date.now();
            }
            if (Array.isArray(pl.trendbar) && pl.trendbar.length > 0 && this.tfCache.has("1m")) {
                const cached1m = this.tfCache.get("1m");
                if (cached1m && cached1m.data && Array.isArray(cached1m.data.candles)) {
                    for (const rawBar of pl.trendbar) {
                        const bar = decodeCTraderTrendbar(rawBar, this.symbolInfo.digits || 2, basisOffset);
                        if (!bar) continue;
                        const arr = cached1m.data.candles;
                        const idx = arr.findIndex(b => b.time === bar.time);
                        if (idx >= 0) arr[idx] = bar;
                        else if (!arr.length || bar.time > arr[arr.length - 1].time) {
                            arr.push(bar);
                            if (arr.length > 360) arr.shift();
                        }
                    }
                    if (this.liveSpotPrice > 0) cached1m.data.latest_price = this.liveSpotPrice;
                }
            }
            return;
        }

        const id = msg.clientMsgId;
        if (id && this.pendingRpc.has(id)) {
            const waiter = this.pendingRpc.get(id);
            this.pendingRpc.delete(id);
            clearTimeout(waiter.timer);
            if (pt === 2142) {
                const code = pl.errorCode || "OA_ERROR";
                const desc = pl.description || "cTrader Open API error";
                waiter.reject(new Error(`${code}: ${desc}`));
                return;
            }
            if (waiter.expectedResType && pt !== waiter.expectedResType) {
                waiter.reject(new Error(`Unexpected payloadType=${pt}, expected=${waiter.expectedResType}`));
                return;
            }
            waiter.resolve(pl);
        }
    }

    async ensureConnected() {
        if (this.ws && this.symbolInfo && this.ws.readyState === 1) {
            if (Date.now() - this.lastHeartbeatMs > HEARTBEAT_INTERVAL_MS) {
                try { this.sendRaw({ payloadType: 51, payload: {} }); } catch (_) { }
            }
            return;
        }
        if (this.connectPromise) return this.connectPromise;

        this.connectPromise = (async () => {
            this.closeUpstream("reconnect");
            const clientId = String(this.env.CTRADER_CLIENT_ID || "").trim();
            const clientSecret = String(this.env.CTRADER_CLIENT_SECRET || "").trim();
            let tok = await this.loadTokens();
            if (!clientId || !clientSecret || !tok || (!tok.accessToken && !tok.refreshToken)) {
                throw new Error("cTrader credentials not configured");
            }
            if (!tok.accessToken || (tok.expiresAtMs && (tok.expiresAtMs - Date.now()) <= TOKEN_REFRESH_MARGIN_MS)) {
                tok = await this.refreshAccessToken(true);
            }

            const envName = String(this.env.CTRADER_ENV || "demo").trim().toLowerCase();
            const host = envName === "live" ? "live.ctraderapi.com" : "demo.ctraderapi.com";
            const resp = await fetch(`https://${host}:5036`, { headers: { Upgrade: "websocket" } });
            const ws = resp && resp.webSocket;
            if (!ws) throw new Error(`WebSocket upgrade failed on ${host}:5036`);
            ws.accept();
            this.ws = ws;
            ws.addEventListener("message", (evt) => this.handleSocketMessage(evt.data));
            ws.addEventListener("close", () => this.closeUpstream("broker_close"));
            ws.addEventListener("error", () => this.closeUpstream("broker_error"));

            // 1. App Auth (2100 -> 2101)
            await this.sendRpc(2100, { clientId, clientSecret }, 2101, 6000);

            // 2. Account ID discovery if unset (2149 -> 2150)
            let accountId = Number(tok.accountId || this.env.CTRADER_ACCOUNT_ID || 0);
            if (!accountId) {
                const accRes = await this.sendRpc(2149, { accessToken: tok.accessToken }, 2150, 6000);
                const accounts = Array.isArray(accRes.ctidTraderAccount) ? accRes.ctidTraderAccount : [];
                const wantLive = envName === "live";
                const match = accounts.find(a => Boolean(a.isLive) === wantLive) || accounts[0];
                if (!match || !match.ctidTraderAccountId) {
                    throw new Error("No cTrader trading account found for accessToken");
                }
                accountId = Number(match.ctidTraderAccountId);
                await this.saveTokens({ ...tok, accountId });
            }

            // 3. Account Auth (2102 -> 2103), auto-refresh once on expired token
            try {
                await this.sendRpc(2102, { ctidTraderAccountId: accountId, accessToken: tok.accessToken }, 2103, 6000);
            } catch (authErr) {
                if (tok.refreshToken && /TOKEN|INVALID|EXPIRED|AUTH/i.test(String(authErr.message))) {
                    tok = await this.refreshAccessToken(true);
                    await this.sendRpc(2102, { ctidTraderAccountId: accountId, accessToken: tok.accessToken }, 2103, 6000);
                } else {
                    throw authErr;
                }
            }

            // 4. Resolve Nasdaq symbol via 2114 -> 2115 & record all Nasdaq candidates
            const targetSym = String(this.env.CTRADER_SYMBOL || "NAS100").trim();
            const symRes = await this.sendRpc(2114, { ctidTraderAccountId: accountId, includeArchivedSymbols: false }, 2115, 7000);
            this.availableNqSymbols = listNasdaqSymbols(symRes.symbol);
            const found = findMatchingCTraderSymbol(symRes.symbol, targetSym);
            if (!found) {
                throw new Error(`Symbol ${targetSym} not found on broker account ${accountId}`);
            }
            this.symbolInfo = {
                symbolId: Number(found.symbolId),
                symbolName: String(found.symbolName),
                digits: Number(found.digits !== undefined ? found.digits : 2),
                accountId,
            };

            // 5. Subscribe live spot quotes (2127) and M1 live trendbars (2135)
            await this.sendRpc(2127, { ctidTraderAccountId: accountId, symbolId: [this.symbolInfo.symbolId], subscribeToSpotTimestamp: true }, 2128, 5000);
            try {
                await this.sendRpc(2135, { ctidTraderAccountId: accountId, symbolId: this.symbolInfo.symbolId, period: 1 }, 2136, 5000);
            } catch (_) {
                // Spot quotes + GetTrendbars already keep prices real-time even if live trendbar sub is unsupported
            }
            await this.ctx.storage.setAlarm(Date.now() + IDLE_DISCONNECT_MS);
            this.lastError = "";
        })().finally(() => {
            this.connectPromise = null;
        });

        return this.connectPromise;
    }

    async alarm() {
        if (Date.now() - this.lastClientPollMs >= IDLE_DISCONNECT_MS) {
            this.closeUpstream("idle_sleep");
            return;
        }
        if (this.ws && this.ws.readyState === 1) {
            await this.ctx.storage.setAlarm(Date.now() + IDLE_DISCONNECT_MS);
        }
    }

    async handleExchangeCode(code, redirectUri, pin = "") {
        const clientId = String(this.env.CTRADER_CLIENT_ID || "").trim();
        const clientSecret = String(this.env.CTRADER_CLIENT_SECRET || "").trim();
        if (!clientId || !clientSecret) {
            return { ok: false, error: "CTRADER_CLIENT_ID / CTRADER_CLIENT_SECRET not configured in Worker secrets" };
        }
        const existing = await this.loadTokens();
        const validPin = Boolean(this.env.SETUP_PIN && pin && pin === String(this.env.SETUP_PIN));
        if (existing && existing.refreshToken && !validPin) {
            return { ok: false, error: "Token already initialized; delete DO state or pass valid ?state=<SETUP_PIN> to re-bind" };
        }
        const u = new URL("https://openapi.ctrader.com/apps/token");
        u.searchParams.set("grant_type", "authorization_code");
        u.searchParams.set("code", code);
        u.searchParams.set("redirect_uri", redirectUri);
        u.searchParams.set("client_id", clientId);
        u.searchParams.set("client_secret", clientSecret);

        const resp = await fetch(u.toString(), { method: "GET" });
        const data = await resp.json();
        if (!resp.ok || !data || !data.accessToken) {
            return { ok: false, error: (data && data.description) || `HTTP ${resp.status}` };
        }
        const expiresInSec = Number(data.expiresIn || 2628000);
        await this.saveTokens({
            accessToken: String(data.accessToken),
            refreshToken: String(data.refreshToken || ""),
            expiresAtMs: Date.now() + expiresInSec * 1000,
            accountId: Number(this.env.CTRADER_ACCOUNT_ID || 0),
        });
        this.tfCache.clear();
        this.lastError = "";
        return { ok: true, message: "Authorized cTrader read-only token stored encrypted inside DO storage." };
    }

    async fetch(request) {
        const url = new URL(request.url);
        const origin = request.headers.get("Origin");
        const feedMode = String((this.env && this.env.FEED_MODE) || "auto").trim().toLowerCase();
        const basisOffset = resolveBasisOffset(this.env);

        if (url.pathname === "/internal/callback") {
            const code = url.searchParams.get("code") || "";
            const redirectUri = url.searchParams.get("redirect_uri") || "";
            const pin = url.searchParams.get("pin") || "";
            if (!code) return jsonResponse({ ok: false, error: "Missing code" }, this.env, 400, origin);
            const res = await this.handleExchangeCode(code, redirectUri, pin);
            return jsonResponse(res, this.env, res.ok ? 200 : 400, origin);
        }

        if (url.pathname === "/health") {
            const tok = await this.loadTokens();
            const sym = this.symbolInfo ? this.symbolInfo.symbolName : String(this.env.CTRADER_SYMBOL || "NAS100");
            return jsonResponse({
                ok: true,
                feed_mode: feedMode,
                ctrader_env: String(this.env.CTRADER_ENV || "demo"),
                ctrader_configured: Boolean(this.env.CTRADER_CLIENT_ID && this.env.CTRADER_CLIENT_SECRET && tok && (tok.accessToken || tok.refreshToken)),
                ws_connected: Boolean(this.ws && this.ws.readyState === 1),
                symbol: sym,
                symbol_type: isNasdaqFuturesCfd(sym) ? "FUTURES_CFD" : "CASH_INDEX_CFD",
                available_nq_symbols: this.availableNqSymbols,
                live_spot_price: this.liveSpotPrice || 0.0,
                basis_offset: basisOffset,
                last_error: this.lastError || null,
            }, this.env, 200, origin);
        }

        if (url.pathname === "/symbols") {
            const tok = await this.loadTokens();
            if (!tok || (!tok.accessToken && !tok.refreshToken)) {
                return jsonResponse({ ok: false, error: "Bind cTrader OAuth token via /auth/url first", available_nq_symbols: [] }, this.env, 401, origin);
            }
            try {
                await this.ensureConnected();
                return jsonResponse({
                    ok: true,
                    selected_symbol: this.symbolInfo ? this.symbolInfo.symbolName : null,
                    symbol_type: this.symbolInfo && isNasdaqFuturesCfd(this.symbolInfo.symbolName) ? "FUTURES_CFD" : "CASH_INDEX_CFD",
                    basis_offset: basisOffset,
                    available_nq_symbols: this.availableNqSymbols,
                }, this.env, 200, origin);
            } catch (err) {
                return jsonResponse({ ok: false, error: String(err && err.message ? err.message : err), available_nq_symbols: this.availableNqSymbols }, this.env, 502, origin);
            }
        }

        this.lastClientPollMs = Date.now();
        const tf = normalizeTf(url.searchParams.get("tf"));
        const targetSym = (this.symbolInfo && this.symbolInfo.symbolName) || String((this.env && this.env.CTRADER_SYMBOL) || "NAS100");
        const targetSource = `ctrader_${String((this.env && this.env.CTRADER_ENV) || "demo").toLowerCase()}_${targetSym.toLowerCase()}`;
        const tok = await this.loadTokens();

        if (!tok || (!tok.accessToken && !tok.refreshToken)) {
            if (feedMode === "ctrader_only") {
                return jsonResponse({
                    available: false,
                    market_open: isCmeGlobexOpenUtc(Date.now()),
                    latest_price: 0.0,
                    tf,
                    symbol: targetSym,
                    source: targetSource,
                    is_delayed: false,
                    basis_offset: basisOffset,
                    candles: [],
                    error: "cTrader OAuth token not authorized yet (ctrader_only mode)",
                }, this.env, 503, origin);
            }
            return jsonResponse(await fetchYahooNqPayload(tf), this.env, 200, origin);
        }

        const cached = this.tfCache.get(tf);
        if (cached && (Date.now() - cached.ts) < CACHE_TTL_MS && cached.data && cached.data.available) {
            if (this.liveSpotPrice > 0 && cached.data.candles.length > 0) {
                const clone = { ...cached.data, candles: cached.data.candles.slice() };
                const last = { ...clone.candles[clone.candles.length - 1] };
                last.close = this.liveSpotPrice;
                last.high = Math.max(last.high, this.liveSpotPrice);
                last.low = Math.min(last.low, this.liveSpotPrice);
                clone.candles[clone.candles.length - 1] = last;
                clone.latest_price = this.liveSpotPrice;
                return jsonResponse(clone, this.env, 200, origin);
            }
            return jsonResponse(cached.data, this.env, 200, origin);
        }

        try {
            await this.ensureConnected();
            const cfg = TF_CONFIG[tf];
            const toMs = Date.now();
            const fromMs = toMs - cfg.lookbackMs;
            const maxBars = cfg.maxBars || 360;
            const res = await this.sendRpc(2137, {
                ctidTraderAccountId: this.symbolInfo.accountId,
                symbolId: this.symbolInfo.symbolId,
                period: cfg.ctraderPeriod,
                fromTimestamp: fromMs,
                toTimestamp: toMs,
                count: maxBars,
            }, 2138, 7000);

            const candles = (Array.isArray(res.trendbar) ? res.trendbar : [])
                .map(b => decodeCTraderTrendbar(b, this.symbolInfo.digits, basisOffset))
                .filter(Boolean)
                .sort((a, b) => a.time - b.time)
                .slice(-maxBars);

            let latestPrice = candles.length ? candles[candles.length - 1].close : 0.0;
            if (this.liveSpotPrice > 0) {
                latestPrice = this.liveSpotPrice;
                if (candles.length > 0) {
                    const last = { ...candles[candles.length - 1] };
                    last.close = latestPrice;
                    last.high = Math.max(last.high, latestPrice);
                    last.low = Math.min(last.low, latestPrice);
                    candles[candles.length - 1] = last;
                }
            }

            const symName = this.symbolInfo.symbolName;
            const payload = {
                available: candles.length > 0 && latestPrice > 0,
                market_open: isCmeGlobexOpenUtc(Date.now()),
                latest_price: latestPrice,
                tf,
                symbol: symName,
                symbol_type: isNasdaqFuturesCfd(symName) ? "FUTURES_CFD" : "CASH_INDEX_CFD",
                source: `ctrader_${String(this.env.CTRADER_ENV || "demo").toLowerCase()}_${symName.toLowerCase()}`,
                is_delayed: false,
                basis_offset: basisOffset,
                candles,
            };
            this.tfCache.set(tf, { ts: Date.now(), data: payload });
            await this.ctx.storage.setAlarm(Date.now() + IDLE_DISCONNECT_MS);
            return jsonResponse(payload, this.env, 200, origin);
        } catch (err) {
            this.lastError = String(err && err.message ? err.message : err);
            // Zero-Mixing Guard: Once OAuth token exists, never fall back silently to -10m Yahoo.
            return jsonResponse({
                available: false,
                market_open: isCmeGlobexOpenUtc(Date.now()),
                latest_price: this.liveSpotPrice || 0.0,
                tf,
                symbol: targetSym,
                source: targetSource,
                is_delayed: false,
                basis_offset: basisOffset,
                candles: [],
                error: this.lastError,
            }, this.env, 503, origin);
        }
    }
}

export default {
    async fetch(request, env) {
        const url = new URL(request.url);
        const origin = request.headers.get("Origin");
        if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: corsHeaders(env, origin) });

        const feedMode = String((env && env.FEED_MODE) || "auto").trim().toLowerCase();
        const hasCTraderAppSecrets = Boolean(env && env.FEED_DO && env.CTRADER_CLIENT_ID && env.CTRADER_CLIENT_SECRET);

        if (url.pathname === "/auth/url") {
            const clientId = String((env && env.CTRADER_CLIENT_ID) || "").trim();
            if (!clientId) {
                return jsonResponse({ ok: false, error: "Set CTRADER_CLIENT_ID in Cloudflare Worker Secrets first" }, env, 400, origin);
            }
            const authUrl = new URL("https://id.ctrader.com/my/settings/openapi/grantingaccess/");
            authUrl.searchParams.set("client_id", clientId);
            authUrl.searchParams.set("redirect_uri", `${url.origin}/callback`);
            authUrl.searchParams.set("scope", "accounts");
            authUrl.searchParams.set("product", "web");
            return jsonResponse({
                ok: true,
                scope: "accounts",
                redirect_uri: `${url.origin}/callback`,
                authorize_url: authUrl.toString(),
            }, env, 200, origin);
        }

        if (url.pathname === "/callback") {
            if (!env || !env.FEED_DO) {
                return jsonResponse({ ok: false, error: "Durable Object FEED_DO binding required for OAuth storage" }, env, 500, origin);
            }
            const code = url.searchParams.get("code") || "";
            if (!code) return jsonResponse({ ok: false, error: "Missing OAuth ?code= parameter" }, env, 400, origin);
            const stub = env.FEED_DO.get(env.FEED_DO.idFromName("nq-feed"));
            const forwardUrl = new URL(request.url);
            forwardUrl.pathname = "/internal/callback";
            forwardUrl.searchParams.set("redirect_uri", `${url.origin}/callback`);
            forwardUrl.searchParams.set("pin", url.searchParams.get("state") || "");
            return stub.fetch(new Request(forwardUrl.toString(), request));
        }

        if (url.pathname === "/health" || url.pathname === "/symbols") {
            if (env && env.FEED_DO) {
                return env.FEED_DO.get(env.FEED_DO.idFromName("nq-feed")).fetch(request);
            }
            return jsonResponse({
                ok: true,
                feed_mode: feedMode,
                ctrader_configured: false,
                symbol: String((env && env.CTRADER_SYMBOL) || "NQ=F"),
                basis_offset: resolveBasisOffset(env),
            }, env, 200, origin);
        }

        if (url.pathname === "/api/trigger_sync") {
            const authHeader = request.headers.get("Authorization") || "";
            const token = String((env && env.GITHUB_DISPATCH_TOKEN) || (authHeader.startsWith("Bearer ") ? authHeader.slice(7) : "")).trim();
            if (!token) return jsonResponse({ ok: false, error: "Missing GITHUB_DISPATCH_TOKEN secret on Worker." }, env, 401, origin);
            const repo = String((env && env.GITHUB_REPO) || "DaniNguyen2509/-Neiro-NQ-Quant").trim();
            const ghResp = await fetch(`https://api.github.com/repos/${repo}/dispatches`, {
                method: "POST",
                headers: {
                    "User-Agent": "Neiro-NQ-Feed-Worker/2.0",
                    "Accept": "application/vnd.github+json",
                    "Authorization": `Bearer ${token}`,
                    "Content-Type": "application/json",
                },
                body: JSON.stringify({ event_type: "sync-options", client_payload: { triggered_at: new Date().toISOString(), source: "mobile_hud_remote_sync" } }),
            });
            return jsonResponse({ ok: ghResp.status === 204 || ghResp.ok, status_code: ghResp.status, repo }, env, ghResp.ok || ghResp.status === 204 ? 200 : 502, origin);
        }

        if (url.pathname === "/api/yahoo_nq" || url.pathname === "/") {
            const tf = normalizeTf(url.searchParams.get("tf"));
            if (feedMode === "ctrader_only" && !hasCTraderAppSecrets) {
                return jsonResponse({
                    available: false,
                    market_open: isCmeGlobexOpenUtc(Date.now()),
                    latest_price: 0.0,
                    tf,
                    symbol: String((env && env.CTRADER_SYMBOL) || "NAS100"),
                    source: `ctrader_${String((env && env.CTRADER_ENV) || "demo").toLowerCase()}_unconfigured`,
                    is_delayed: false,
                    basis_offset: resolveBasisOffset(env),
                    candles: [],
                    error: "cTrader secrets or FEED_DO binding missing in ctrader_only mode",
                }, env, 503, origin);
            }
            if (feedMode !== "yahoo" && hasCTraderAppSecrets) {
                return env.FEED_DO.get(env.FEED_DO.idFromName("nq-feed")).fetch(request);
            }
            return jsonResponse(await fetchYahooNqPayload(tf), env, 200, origin);
        }

        return jsonResponse({ error: "Not found" }, env, 404, origin);
    },
};

export {
    decodeCTraderTrendbar,
    findMatchingCTraderSymbol,
    isCmeGlobexOpenUtc,
    isNasdaqFuturesCfd,
    listNasdaqSymbols,
    normalizeTf,
    normalizeYahooNqChart,
    resolveBasisOffset,
};
