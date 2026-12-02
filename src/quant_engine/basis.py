"""src/quant_engine/basis.py

Honest Basis & Live CME E-mini Nasdaq Futures (NQ) Tape Engine.
Follows System Honesty Mandate:
- If a Cloudflare Worker relay URL is configured (`NEIRO_CLOUD_FEED_URL` or config `[cloud].live_feed_worker_url`),
  prefers the Worker endpoint first.
- Otherwise falls back explicitly to Yahoo Finance (`NQ=F` / active quarterly `.CME`) and marks
  `feed_honesty = "DELAYED_YAHOO_10M"` so the UI NEVER masquerades 10-minute delayed quotes as 0s real-time.
"""
from __future__ import annotations

import concurrent.futures
import copy
from datetime import datetime, timedelta, timezone
import gzip
import json
import logging
import os
from pathlib import Path
import threading
import time
import tomllib
from typing import Any, Final, Optional
import urllib.request

logger = logging.getLogger(__name__)

_HTTP_TIMEOUT_S: Final[float] = 5.0
_CACHE_TTL_S: Final[float] = 5.0
_M5_CACHE_TTL_S: Final[float] = 3.0
_HTF_CACHE_TTL_S: Final[float] = 60.0

_cache_lock = threading.Lock()
_cached_futures: Optional[float] = None
_last_fetch_futures_mono: float = 0.0
_M5_TAPE_CACHE: dict[tuple[int, bool], tuple[float, dict[str, Any]]] = {}
_HTF_TAPE_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def clear_spot_cache() -> None:
    """Clears in-memory futures and tape caches."""
    global _cached_futures, _last_fetch_futures_mono
    with _cache_lock:
        _cached_futures = None
        _last_fetch_futures_mono = 0.0
        _M5_TAPE_CACHE.clear()
        _HTF_TAPE_CACHE.clear()


def _resolve_worker_url() -> str:
    env_url = str(os.environ.get("NEIRO_CLOUD_FEED_URL") or "").strip().rstrip("/")
    if env_url:
        return env_url
    cfg_path = Path(__file__).resolve().parents[2] / "config" / "settings.toml"
    try:
        with cfg_path.open("rb") as fh:
            cfg = tomllib.load(fh)
        val = str((cfg.get("cloud") or {}).get("live_feed_worker_url") or "").strip().rstrip("/")
        return val if val.startswith(("https://", "http://127.0.0.1", "http://localhost")) else ""
    except Exception:
        return ""


def is_cme_globex_market_open(dt: Optional[datetime] = None) -> bool:
    """Checks whether CME Equity Index Globex (NQ=F) is trading (Sun 18:00 ET - Fri 17:00 ET, break 17:00-18:00 ET)."""
    check_time = dt or datetime.now(timezone.utc)
    if check_time.tzinfo is None:
        check_time = check_time.replace(tzinfo=timezone.utc)
    try:
        import zoneinfo
        et_dt = check_time.astimezone(zoneinfo.ZoneInfo("America/New_York"))
        wd, hr = et_dt.weekday(), et_dt.hour
        if wd == 5 or (wd == 4 and hr >= 17) or (wd == 6 and hr < 18) or (wd in (0, 1, 2, 3) and hr == 17):
            return False
        return True
    except Exception:
        return check_time.weekday() != 5


def _read_json_http(url: str, timeout: float = 4.0) -> Optional[dict[str, Any]]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "Mozilla/5.0 Neiro-NQ-Quant/4.0", "Accept": "application/json", "Accept-Encoding": "gzip"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        if resp.status == 200:
            raw = resp.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            return json.loads(raw.decode("utf-8"))
    return None


def _active_yahoo_nq_tickers() -> list[str]:
    tickers: list[str] = ["NQ=F"]
    try:
        from src.quant_engine.synthetic import resolve_active_cme_futures
        act = resolve_active_cme_futures()
        if act:
            tickers.append(f"{act}.CME")
    except Exception:
        pass
    return tickers


def fetch_live_nq_futures_price(timeout: float = 4.0) -> Optional[float]:
    """Fetches NQ futures price from configured Cloud Worker or Yahoo Finance (NQ=F)."""
    global _cached_futures, _last_fetch_futures_mono
    with _cache_lock:
        if _cached_futures is not None and (time.monotonic() - _last_fetch_futures_mono) < _CACHE_TTL_S:
            return _cached_futures

    worker_url = _resolve_worker_url()
    if worker_url:
        for path in ("/health", "/api/yahoo_nq?tf=1m"):
            try:
                data = _read_json_http(f"{worker_url}{path}", timeout=timeout)
                if not data:
                    continue
                px = data.get("live_spot_price") or data.get("latest_price")
                if px is None and data.get("candles"):
                    px = data["candles"][-1].get("close")
                if px is not None and float(px) > 1000.0:
                    p = round(float(px), 2)
                    with _cache_lock:
                        _cached_futures, _last_fetch_futures_mono = p, time.monotonic()
                    return p
            except Exception as e:
                logger.debug("Worker NQ fetch failed (%s): %s", path, e)

    for sym in _active_yahoo_nq_tickers():
        for host in ("query1", "query2"):
            try:
                data = _read_json_http(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}", timeout=timeout)
                res = (data or {}).get("chart", {}).get("result", [])
                if res:
                    px = res[0].get("meta", {}).get("regularMarketPrice")
                    if px is not None and float(px) > 1000.0:
                        p = round(float(px), 2)
                        with _cache_lock:
                            _cached_futures, _last_fetch_futures_mono = p, time.monotonic()
                        return p
            except Exception as e:
                logger.debug("Yahoo NQ fetch failed (%s/%s): %s", host, sym, e)
    return None


def _resample_ohlcv(raw_candles: list[dict[str, Any]], period_sec: int, max_bars: int = 240) -> list[dict[str, Any]]:
    if not raw_candles:
        return []
    if period_sec <= 60:
        return [
            {
                "time": int(rc.get("t", rc.get("time", 0))),
                "open": rc["open"], "high": rc["high"], "low": rc["low"], "close": rc["close"],
                "volume": int(rc.get("volume", 0)),
            }
            for rc in raw_candles[-max_bars:]
        ]
    resampled: list[dict[str, Any]] = []
    cur: Optional[dict[str, Any]] = None
    for rc in raw_candles:
        ts = int(rc.get("t", rc.get("time", 0)))
        bucket = ts - (ts % period_sec)
        if cur is None or cur["time"] != bucket:
            if cur is not None:
                resampled.append(cur)
            cur = {"time": bucket, "open": rc["open"], "high": rc["high"], "low": rc["low"], "close": rc["close"], "volume": int(rc.get("volume", 0))}
        else:
            cur["high"] = round(max(cur["high"], rc["high"]), 2)
            cur["low"] = round(min(cur["low"], rc["low"]), 2)
            cur["close"] = rc["close"]
            cur["volume"] += int(rc.get("volume", 0))
    if cur is not None:
        resampled.append(cur)
    return resampled[-max_bars:]


def _fetch_yahoo_tf_bars(interval: str, range_str: str, timeout: float = 4.0, max_bars: int = 180) -> list[dict[str, Any]]:
    for sym in _active_yahoo_nq_tickers():
        for host in ("query1", "query2"):
            try:
                data = _read_json_http(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?interval={interval}&range={range_str}", timeout=timeout)
                res = (data or {}).get("chart", {}).get("result", [])
                if not res:
                    continue
                res0 = res[0]
                meta = res0.get("meta", {})
                ts_list = res0.get("timestamp", [])
                q = res0.get("indicators", {}).get("quote", [{}])[0]
                bars: list[dict[str, Any]] = []
                seen: set[int] = set()
                for t, o, h, l, c, v in zip(ts_list, q.get("open", []), q.get("high", []), q.get("low", []), q.get("close", []), q.get("volume", [])):
                    if None in (t, o, h, l, c) or float(o) <= 0:
                        continue
                    ts = int(t)
                    if ts in seen:
                        continue
                    seen.add(ts)
                    bars.append({
                        "time": ts, "open": round(float(o), 2), "high": round(float(h), 2),
                        "low": round(float(l), 2), "close": round(float(c), 2),
                        "volume": int(v) if v is not None else 0,
                    })
                if len(bars) > 1 and bars[-1]["volume"] <= 0 and (bars[-1]["high"] - bars[-1]["low"]) < 0.25:
                    bars.pop()
                if bars:
                    reg_p = meta.get("regularMarketPrice")
                    if reg_p is not None and float(reg_p) > 1000.0:
                        rp = round(float(reg_p), 2)
                        if abs(rp - bars[-1]["close"]) <= 150.0:
                            bars[-1]["close"] = rp
                            bars[-1]["high"] = round(max(bars[-1]["high"], rp), 2)
                            bars[-1]["low"] = round(min(bars[-1]["low"], rp), 2)
                    return bars[-max_bars:]
            except Exception as e:
                logger.debug("HTF Yahoo NQ (%s) failed: %s", interval, e)
    return []


def fetch_live_cme_m5_tape(
    limit: int = 12,
    timeout: float = _HTTP_TIMEOUT_S,
    include_htf: bool = False,
) -> dict[str, Any]:
    """Fetches NQ=F candles & orderflow pulse with explicit latency honesty metadata."""
    global _cached_futures, _last_fetch_futures_mono
    now_mono = time.monotonic()
    tape_key = (int(limit), bool(include_htf))
    with _cache_lock:
        cached = _M5_TAPE_CACHE.get(tape_key)
        if cached and (now_mono - cached[0]) < _M5_CACHE_TTL_S:
            return copy.deepcopy(cached[1])

    cached_1h = cached_1d = None
    if include_htf:
        with _cache_lock:
            e1h = _HTF_TAPE_CACHE.get("1h")
            if e1h and (now_mono - e1h[0]) < _HTF_CACHE_TTL_S:
                cached_1h = [dict(b) for b in e1h[1]]
            e1d = _HTF_TAPE_CACHE.get("1d")
            if e1d and (now_mono - e1d[0]) < _HTF_CACHE_TTL_S:
                cached_1d = [dict(b) for b in e1d[1]]

    pool: Optional[concurrent.futures.ThreadPoolExecutor] = None
    h1_fut = d1_fut = None
    if include_htf and (cached_1h is None or cached_1d is None):
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=2)
        if cached_1h is None:
            h1_fut = pool.submit(_fetch_yahoo_tf_bars, "60m", "1mo", timeout, 160)
        if cached_1d is None:
            d1_fut = pool.submit(_fetch_yahoo_tf_bars, "1d", "6mo", timeout, 120)

    chart_urls: list[str] = []
    worker_url = _resolve_worker_url()
    if worker_url:
        chart_urls.append(f"{worker_url}/api/yahoo_nq?tf=1m")
    for sym in _active_yahoo_nq_tickers():
        for itv in ("1m", "5m"):
            for host in ("query1", "query2"):
                chart_urls.append(f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?interval={itv}&range=5d")

    try:
        for url in chart_urls:
            try:
                data = _read_json_http(url, timeout=timeout)
                if not data:
                    continue
                raw_candles: list[dict[str, Any]] = []
                meta: dict[str, Any] = {}
                last_p = 0.0
                feed_source = str(data.get("source") or ("yahoo_nqf" if "yahoo.com" in url else "cloud_worker"))
                is_delayed = "yahoo" in feed_source.lower() or "yahoo.com" in url

                if isinstance(data.get("candles"), list) and data["candles"]:
                    for c in data["candles"]:
                        ts = c.get("time", c.get("t"))
                        o, h, l, cl = c.get("open"), c.get("high"), c.get("low"), c.get("close")
                        if None in (ts, o, h, l, cl) or float(o) <= 0:
                            continue
                        raw_candles.append({
                            "t": int(ts), "open": round(float(o), 2), "high": round(float(h), 2),
                            "low": round(float(l), 2), "close": round(float(cl), 2),
                            "volume": int(c.get("volume") or 0),
                        })
                    if raw_candles:
                        last_p = round(float(data.get("latest_price") or raw_candles[-1]["close"]), 2)
                else:
                    res = (data.get("chart") or {}).get("result", [])
                    if res:
                        res0 = res[0]
                        meta = res0.get("meta", {})
                        q = res0.get("indicators", {}).get("quote", [{}])[0]
                        for t, o, h, l, c, v in zip(res0.get("timestamp", []), q.get("open", []), q.get("high", []), q.get("low", []), q.get("close", []), q.get("volume", [])):
                            if None in (t, o, h, l, c) or float(o) <= 0:
                                continue
                            raw_candles.append({
                                "t": int(t), "open": round(float(o), 2), "high": round(float(h), 2),
                                "low": round(float(l), 2), "close": round(float(c), 2),
                                "volume": int(v) if v is not None else 0,
                            })
                        if raw_candles:
                            last_p = round(float(meta.get("regularMarketPrice") or raw_candles[-1]["close"]), 2)

                if not raw_candles:
                    continue
                if len(raw_candles) > 1 and raw_candles[-1]["volume"] <= 0 and (raw_candles[-1]["high"] - raw_candles[-1]["low"]) < 0.25:
                    raw_candles.pop()

                deduped = []
                seen_ts = set()
                for rc in raw_candles:
                    if rc["t"] not in seen_ts:
                        seen_ts.add(rc["t"])
                        deduped.append(rc)
                raw_candles = deduped
                if not raw_candles:
                    continue

                if last_p <= 0:
                    last_p = raw_candles[-1]["close"]
                if last_p > 1000.0 and abs(last_p - raw_candles[-1]["close"]) <= 150.0:
                    raw_candles[-1]["close"] = last_p
                    raw_candles[-1]["high"] = round(max(raw_candles[-1]["high"], last_p), 2)
                    raw_candles[-1]["low"] = round(min(raw_candles[-1]["low"], last_p), 2)
                if last_p > 1000.0:
                    with _cache_lock:
                        _cached_futures, _last_fetch_futures_mono = last_p, time.monotonic()

                valid_vols = [rc["volume"] for rc in raw_candles if rc["volume"] > 0]
                avg_vol = float(sum(valid_vols[-20:]) / len(valid_vols[-20:])) if valid_vols else 150.0

                processed = []
                for sc in raw_candles[-limit:]:
                    dt_vn = datetime.fromtimestamp(sc["t"], timezone.utc).astimezone(timezone(timedelta(hours=7)))
                    vol = sc["volume"]
                    ratio = round(vol / avg_vol, 2) if avg_vol > 0 else 1.0
                    is_spike = ratio >= 1.4 and vol >= 250
                    spread = max(0.25, sc["high"] - sc["low"])
                    lower_wick = min(sc["open"], sc["close"]) - sc["low"]
                    upper_wick = sc["high"] - max(sc["open"], sc["close"])
                    is_bull_reb = (sc["close"] > sc["open"]) and ((sc["close"] - sc["low"]) >= spread * 0.60)
                    is_bear_rej = (sc["close"] < sc["open"]) and ((sc["high"] - sc["close"]) >= spread * 0.60)
                    is_churn = lower_wick >= spread * 0.30 and upper_wick >= spread * 0.30

                    if is_spike and is_churn:
                        note, sig_cls = "[ĐỘT BIẾN GIẰNG CO]", "spike-neutral"
                    elif is_spike and (is_bull_reb or lower_wick >= spread * 0.38):
                        note, sig_cls = "[HẤP THỤ ĐÁY RÚT CHÂN]", "spike-absorption"
                    elif is_spike and (is_bear_rej or upper_wick >= spread * 0.38):
                        note, sig_cls = "[CHẶN BÁN ĐÈ ĐỈNH]", "spike-rejection"
                    elif is_spike:
                        note, sig_cls = "[ĐỘT BIẾN KHỐI LƯỢNG]", "spike-neutral"
                    elif ratio <= 0.6:
                        note, sig_cls = "[THANH KHOẢN CẠN KIỆT]", "low-vol"
                    else:
                        note, sig_cls = "[BÌNH THƯỜNG]", "normal"

                    processed.append({
                        "time_vn": dt_vn.strftime("%H:%M"),
                        "open": sc["open"], "high": sc["high"], "low": sc["low"], "close": sc["close"],
                        "volume": vol, "ratio": ratio, "is_spike": is_spike, "note": note, "signal_class": sig_cls,
                    })

                chart_candles = _resample_ohlcv(raw_candles, 60, max_bars=360)
                tf_candles = {
                    "1m": chart_candles,
                    "5m": _resample_ohlcv(raw_candles, 300, max_bars=200),
                    "15m": _resample_ohlcv(raw_candles, 900, max_bars=150),
                    "1h": _resample_ohlcv(raw_candles, 3600, max_bars=120),
                    "1d": _resample_ohlcv(raw_candles, 86400, max_bars=90),
                }
                if include_htf:
                    if cached_1h is None and h1_fut is not None:
                        try:
                            cached_1h = h1_fut.result(timeout=max(1.0, timeout + 0.5))
                            if cached_1h:
                                with _cache_lock:
                                    _HTF_TAPE_CACHE["1h"] = (time.monotonic(), [dict(b) for b in cached_1h])
                        except Exception:
                            cached_1h = []
                    if cached_1h:
                        tf_candles["1h"] = cached_1h
                    if cached_1d is None and d1_fut is not None:
                        try:
                            cached_1d = d1_fut.result(timeout=max(1.0, timeout + 0.5))
                            if cached_1d:
                                with _cache_lock:
                                    _HTF_TAPE_CACHE["1d"] = (time.monotonic(), [dict(b) for b in cached_1d])
                        except Exception:
                            cached_1d = []
                    if cached_1d:
                        tf_candles["1d"] = cached_1d

                day_high = float(meta.get("regularMarketDayHigh") or max(rc["high"] for rc in raw_candles))
                day_low = float(meta.get("regularMarketDayLow") or min(rc["low"] for rc in raw_candles))
                result_tape = {
                    "available": True,
                    "timeframe_label": "M1" if ("interval=1m" in url or "tf=1m" in url) else "M5",
                    "candles": processed,
                    "chart_candles": chart_candles,
                    "tf_candles": tf_candles,
                    "market_open": is_cme_globex_market_open(),
                    "day_high": round(day_high, 2),
                    "day_low": round(day_low, 2),
                    "day_range": round(day_high - day_low, 2),
                    "avg_m5_volume": round(avg_vol, 1),
                    "latest_price": round(last_p, 2),
                    "feed_source": feed_source,
                    "is_delayed": is_delayed,
                    "feed_honesty": "DELAYED_YAHOO_10M" if is_delayed else "LIVE_CTRADER_0S",
                }
                with _cache_lock:
                    _M5_TAPE_CACHE[tape_key] = (time.monotonic(), copy.deepcopy(result_tape))
                return result_tape
            except Exception as e:
                logger.debug("M5 tape fetch (%s) failed: %s", url, e)
    finally:
        if pool is not None:
            pool.shutdown(wait=False)

    return {
        "available": False,
        "timeframe_label": "M1",
        "candles": [],
        "chart_candles": [],
        "tf_candles": {},
        "market_open": is_cme_globex_market_open(),
        "day_high": 0.0,
        "day_low": 0.0,
        "day_range": 0.0,
        "avg_m5_volume": 0.0,
        "latest_price": 0.0,
        "feed_source": "offline",
        "is_delayed": True,
        "feed_honesty": "OFFLINE_SNAPSHOT",
    }
