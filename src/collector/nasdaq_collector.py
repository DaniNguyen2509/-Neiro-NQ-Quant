"""Nasdaq Options Collector (QQQ / ^NDX / NQ=F Futures + ^VXN Volatility Index).

Fetches options chains, validates Open Interest integrity (blocks OI=0 overwrites),
calculates Black-76/BS Greeks, and maps QQQ ETF options to E-mini NQ equivalents.
Includes embedded benchmark data strictly flagged with `is_benchmark_fallback=True`.
"""
from __future__ import annotations

import datetime
import math
from typing import Any, Dict, List, Optional, Tuple
import numpy as np
import pandas as pd

from src.collector.base import BaseCollector
from src.collector.greeks import vectorized_black_scholes_greeks
from src.quant_engine.synthetic import compute_dynamic_dte


def clean_num(val: Any, default: float = 0.0) -> float:
    """Sanitize any numeric or NaN value safely."""
    if val is None or pd.isna(val):
        return default
    try:
        f = float(val)
        return default if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return default


def calculate_dte(expiration_date_str: str) -> float:
    """Calculate fractional days to expiration relative to US Eastern Time (16:00 ET settlement)."""
    return compute_dynamic_dte(expiration_date_str, default_dte=1.0)


class NasdaqCollector(BaseCollector):
    """Collector specialized for E-mini Nasdaq & QQQ Options with Dual-Frame support."""

    def __init__(
        self,
        symbol: str = "QQQ",
        futures_symbol: str = "NQ=F",
        volatility_symbol: str = "^VXN",
        risk_free_rate: float = 0.045,
        timeout: int = 20,
    ):
        super().__init__(symbol=symbol, timeout=timeout)
        self.futures_symbol = futures_symbol
        self.volatility_symbol = volatility_symbol
        self.risk_free_rate = risk_free_rate

    def get_available_expirations(self) -> List[str]:
        """Fetch list of available option expirations."""
        try:
            import yfinance as yf
            tk = yf.Ticker(self.symbol)
            expirations = list(tk.options)
            today_str = datetime.date.today().strftime("%Y-%m-%d")
            valid = [e for e in expirations if e >= today_str]
            if valid:
                return sorted(valid)
            if expirations:
                return sorted(expirations)
        except Exception as e:
            print(f"[NasdaqCollector] Warning: Could not fetch online expirations ({e})")

        today_str = datetime.date.today().strftime("%Y-%m-%d")
        next_month = (datetime.date.today() + datetime.timedelta(days=30)).strftime("%Y-%m-%d")
        return [today_str, next_month]

    def get_underlying_prices(self) -> Dict[str, float]:
        """Fetch current prices for QQQ, NQ=F, ^NDX, ^VXN, and ^IRX."""
        spot_price = 500.0
        futures_price = 20500.0
        ndx_price = 20350.0
        vxn_iv = 22.0
        r_rate = 0.042

        try:
            import yfinance as yf

            def _fetch_last(sym: str, default_val: float) -> float:
                try:
                    tk = yf.Ticker(sym)
                    fi = getattr(tk, "fast_info", None)
                    if fi and "lastPrice" in fi and fi["lastPrice"]:
                        return float(fi["lastPrice"])
                    hist = tk.history(period="1d")
                    if not hist.empty:
                        return float(hist["Close"].iloc[-1])
                except Exception:
                    pass
                return default_val

            spot_price = _fetch_last(self.symbol, spot_price)
            futures_price = _fetch_last(self.futures_symbol, futures_price)
            ndx_price = _fetch_last("^NDX", futures_price - 150.0)
            vxn_iv = _fetch_last(self.volatility_symbol, vxn_iv)
            irx = _fetch_last("^IRX", 4.2)
            r_rate = irx / 100.0 if irx > 0.5 else irx
        except Exception as e:
            print(f"[NasdaqCollector] Price fetch fallback used ({e})")

        basis_ratio = futures_price / max(1.0, spot_price)
        auto_basis_offset = futures_price - ndx_price
        return {
            "underlying": float(spot_price),
            "futures": float(futures_price),
            "ndx": float(ndx_price),
            "vxn_iv": float(round(vxn_iv, 2)),
            "basis": float(basis_ratio),
            "basis_offset": float(round(auto_basis_offset, 2)),
            "r_rate": float(round(r_rate, 4)),
        }

    def fetch_options_chain(self, expiration_date: Optional[str] = None) -> pd.DataFrame:
        """Fetch options chain for QQQ, validating non-zero Open Interest."""
        prices = self.get_underlying_prices()
        spot = prices["underlying"]
        basis = prices["basis"]

        df_chain = pd.DataFrame()
        is_benchmark = False
        target_expiry = expiration_date

        try:
            import yfinance as yf
            tk = yf.Ticker(self.symbol)
            all_expiries = list(tk.options)
            today_str = datetime.date.today().strftime("%Y-%m-%d")
            valid_expiries = [e for e in all_expiries if e >= today_str] if all_expiries else []

            candidate_expiries = (
                [target_expiry]
                if (target_expiry and target_expiry in all_expiries)
                else (valid_expiries[:4] if valid_expiries else all_expiries[:2])
            )

            for exp_cand in candidate_expiries:
                if not exp_cand:
                    continue
                chain = tk.option_chain(exp_cand)
                merged = pd.merge(
                    chain.calls, chain.puts, on="strike", suffixes=("_call", "_put"), how="outer"
                ).sort_values("strike").reset_index(drop=True)

                total_oi_raw = (
                    pd.to_numeric(merged.get("openInterest_call", 0), errors="coerce").fillna(0).sum()
                    + pd.to_numeric(merged.get("openInterest_put", 0), errors="coerce").fillna(0).sum()
                )
                if total_oi_raw <= 0 and target_expiry is None:
                    print(f"[NasdaqCollector] Skipping {exp_cand}: yfinance returned total OI = 0.")
                    continue

                rows = []
                for _, r in merged.iterrows():
                    stk = float(r["strike"])
                    c_bid = clean_num(r.get("bid_call"), 0.0)
                    c_ask = clean_num(r.get("ask_call"), 0.0)
                    c_last = clean_num(r.get("lastPrice_call"), 0.0)
                    c_mid = 0.5 * (c_bid + c_ask) if (c_bid + c_ask) > 0 else c_last
                    c_iv = clean_num(r.get("impliedVolatility_call"), 0.20)
                    if c_iv <= 0.01:
                        c_iv = 0.20

                    p_bid = clean_num(r.get("bid_put"), 0.0)
                    p_ask = clean_num(r.get("ask_put"), 0.0)
                    p_last = clean_num(r.get("lastPrice_put"), 0.0)
                    p_mid = 0.5 * (p_bid + p_ask) if (p_bid + p_ask) > 0 else p_last
                    p_iv = clean_num(r.get("impliedVolatility_put"), 0.20)
                    if p_iv <= 0.01:
                        p_iv = 0.20

                    rows.append({
                        "strike": stk,
                        "strikeNQ": round(stk * basis, 2),
                        "callBid": c_bid, "callAsk": c_ask, "callMid": c_mid,
                        "callVolume": clean_num(r.get("volume_call"), 0.0),
                        "callOpenInterest": clean_num(r.get("openInterest_call"), 0.0),
                        "callIV": c_iv,
                        "putBid": p_bid, "putAsk": p_ask, "putMid": p_mid,
                        "putVolume": clean_num(r.get("volume_put"), 0.0),
                        "putOpenInterest": clean_num(r.get("openInterest_put"), 0.0),
                        "putIV": p_iv,
                        "expirationDate": exp_cand,
                    })

                df_cand = pd.DataFrame(rows)
                if not df_cand.empty and len(df_cand) >= 5:
                    df_chain = df_cand
                    target_expiry = exp_cand
                    break
        except Exception as e:
            print(f"[NasdaqCollector] Online chain fetch failed ({e}), loading benchmark fallback.")

        if df_chain.empty or len(df_chain) < 5:
            df_chain = self._generate_benchmark_chain(spot, basis)
            is_benchmark = True

        dte_days = calculate_dte(target_expiry or datetime.date.today().strftime("%Y-%m-%d"))
        df_chain = self._enrich_quant_metrics(df_chain, spot, dte_days=dte_days)
        df_chain.attrs["is_benchmark_fallback"] = is_benchmark
        df_chain.attrs["expiration_date"] = target_expiry or ""
        return df_chain

    def fetch_standardized_nq_chain(self, expiration_date: Optional[str] = None) -> Tuple[pd.DataFrame, Dict[str, float]]:
        """Fetch QQQ options chain via yfinance and map cleanly to E-mini NQ strikes."""
        prices = self.get_underlying_prices()
        basis = prices["basis"]
        df_raw = self.fetch_options_chain(expiration_date=expiration_date)
        is_benchmark = bool(df_raw.attrs.get("is_benchmark_fallback", False))

        def safe_f(v: Any, default: float = 0.0) -> float:
            return clean_num(v, default)

        def safe_i(v: Any, default: int = 0) -> int:
            return int(clean_num(v, float(default)))

        rows = []
        for _, r in df_raw.iterrows():
            stk_q = safe_f(r.get("strike"), 500.0)
            stk_nq = round(stk_q * basis, 0)
            c_bid = round(safe_f(r.get("callBid")) * basis, 2)
            c_ask = round(safe_f(r.get("callAsk")) * basis, 2)
            c_mid = round(safe_f(r.get("callMid")) * basis, 2)
            p_bid = round(safe_f(r.get("putBid")) * basis, 2)
            p_ask = round(safe_f(r.get("putAsk")) * basis, 2)
            p_mid = round(safe_f(r.get("putMid")) * basis, 2)
            rows.append({
                "strike": stk_nq,
                "strikeQQQ": stk_q,
                "callBid": c_bid, "callAsk": c_ask, "callMid": c_mid, "callLatest": c_mid,
                "callVolume": safe_i(r.get("callVolume")),
                "callOpenInterest": safe_i(r.get("callOpenInterest")),
                "callGamma": safe_f(r.get("callGamma"), 0.0003),
                "callIV": safe_f(r.get("callIV"), 0.20),
                "putBid": p_bid, "putAsk": p_ask, "putMid": p_mid, "putLatest": p_mid,
                "putVolume": safe_i(r.get("putVolume")),
                "putOpenInterest": safe_i(r.get("putOpenInterest")),
                "putGamma": safe_f(r.get("putGamma"), 0.0003),
                "putIV": safe_f(r.get("putIV"), 0.20),
                "expirationDate": r.get("expirationDate", datetime.date.today().strftime("%Y-%m-%d")),
            })

        df_nq = pd.DataFrame(rows).sort_values("strike").drop_duplicates(subset=["strike"]).reset_index(drop=True)
        df_nq.attrs["is_benchmark_fallback"] = is_benchmark
        return df_nq, prices

    def fetch_dual_frame_chains(self) -> Dict[str, pd.DataFrame]:
        """Fetch both Front-Frame (0DTE/Weekly) and Institutional-Frame (Monthly)."""
        expiries = self.get_available_expirations()
        front_exp = expiries[0] if expiries else None
        inst_exp = expiries[min(len(expiries) - 1, 4)] if len(expiries) > 1 else front_exp
        df_front = self.fetch_options_chain(expiration_date=front_exp)
        df_inst = self.fetch_options_chain(expiration_date=inst_exp) if (inst_exp and inst_exp != front_exp) else df_front.copy()
        return {"front": df_front, "institutional": df_inst}

    def fetch_real_candles(self, timeframes: Optional[List[str]] = None, limit: int = 120) -> Dict[str, List[Dict[str, Any]]]:
        """Fetch historical OHLCV data for NQ=F across timeframes (Yahoo 10m delayed)."""
        if timeframes is None:
            timeframes = ["1m", "5m", "15m", "1h", "1d"]
        import yfinance as yf
        result: Dict[str, List[Dict[str, Any]]] = {}
        tk = yf.Ticker(self.futures_symbol)
        period_map = {"1m": "2d", "5m": "5d", "15m": "5d", "1h": "1mo", "1d": "3mo"}
        for tf in timeframes:
            try:
                hist = tk.history(period=period_map.get(tf, "5d"), interval=tf)
                if not hist.empty:
                    bars = []
                    for idx, row in hist.tail(limit).iterrows():
                        bars.append({
                            "time": int(idx.timestamp()),
                            "open": round(float(row["Open"]), 2),
                            "high": round(float(row["High"]), 2),
                            "low": round(float(row["Low"]), 2),
                            "close": round(float(row["Close"]), 2),
                            "volume": int(row["Volume"]) if ("Volume" in row and not pd.isna(row["Volume"])) else 0,
                        })
                    if bars:
                        result[tf] = bars
            except Exception as e:
                print(f"[NasdaqCollector] Warning: Could not fetch real candles for {tf}: {e}")
        return result

    def _enrich_quant_metrics(self, df: pd.DataFrame, spot: float, dte_days: float = 1.0) -> pd.DataFrame:
        """Vectorized enrichment: calculates Greeks (Delta, Gamma, Vega, Vanna, Charm), GEX, DEX, VEX, CHEX."""
        t_years = max(float(dte_days) / 365.0, 1.0 / (365.0 * 1440.0))
        r = self.risk_free_rate
        mult = 100.0
        scale = (spot ** 2) * 0.01 / 1e6

        strikes = df["strike"].values
        _, c_delta, c_gamma, c_vega, c_vanna, c_charm = vectorized_black_scholes_greeks(spot, strikes, t_years, r, df["callIV"].values, is_call=True)
        _, p_delta, p_gamma, p_vega, p_vanna, p_charm = vectorized_black_scholes_greeks(spot, strikes, t_years, r, df["putIV"].values, is_call=False)

        df["callDelta"], df["callGamma"], df["callVega"], df["callVanna"], df["callCharm"] = c_delta, c_gamma, c_vega, c_vanna, c_charm
        df["putDelta"], df["putGamma"], df["putVega"], df["putVanna"], df["putCharm"] = p_delta, p_gamma, p_vega, p_vanna, p_charm

        df["callGEX"] = df["callGamma"] * df["callOpenInterest"] * mult * scale
        df["putGEX"] = -(df["putGamma"] * df["putOpenInterest"] * mult * scale)
        df["netGEX"] = df["callGEX"] + df["putGEX"]

        df["callDEX"] = df["callDelta"] * df["callOpenInterest"] * mult * spot / 1e6
        df["putDEX"] = df["putDelta"] * df["putOpenInterest"] * mult * spot / 1e6
        df["netDEX"] = df["callDEX"] + df["putDEX"]

        df["callVEX"] = df["callVanna"] * df["callOpenInterest"] * mult * spot * 0.01 / 1e6
        df["putVEX"] = -(df["putVanna"] * df["putOpenInterest"] * mult * spot * 0.01 / 1e6)
        df["netVEX"] = df["callVEX"] + df["putVEX"]

        df["callCHEX"] = (df["callCharm"] / 365.0) * df["callOpenInterest"] * mult * spot / 1e6
        df["putCHEX"] = -((df["putCharm"] / 365.0) * df["putOpenInterest"] * mult * spot / 1e6)
        df["netCHEX"] = df["callCHEX"] + df["putCHEX"]
        return df

    def _generate_benchmark_chain(self, spot: float, basis: float) -> pd.DataFrame:
        """Embedded fallback QQQ options chain (strictly flagged as benchmark)."""
        atm = round(spot / 5.0) * 5.0
        offsets = [-30, -25, -20, -15, -10, -8, -6, -4, -2, 0, 2, 4, 6, 8, 10, 15, 20, 25, 30]
        rows = []
        for off in offsets:
            stk = atm + off
            c_oi = max(50.0, 1800.0 - abs(off) * 45.0 + (500.0 if off == 10 else 0.0))
            p_oi = max(50.0, 2200.0 - abs(off) * 50.0 + (800.0 if off == -10 else 0.0))
            c_mid = max(0.1, spot - stk + 3.5) if stk <= spot else max(0.1, 4.0 - off * 0.2)
            p_mid = max(0.1, stk - spot + 3.5) if stk >= spot else max(0.1, 4.0 + off * 0.2)
            rows.append({
                "strike": float(stk),
                "strikeNQ": round(stk * basis, 2),
                "callBid": round(c_mid * 0.98, 2), "callAsk": round(c_mid * 1.02, 2), "callMid": round(c_mid, 2),
                "callVolume": round(c_oi * 0.4, 0), "callOpenInterest": round(c_oi, 0), "callIV": 0.195,
                "putBid": round(p_mid * 0.98, 2), "putAsk": round(p_mid * 1.02, 2), "putMid": round(p_mid, 2),
                "putVolume": round(p_oi * 0.35, 0), "putOpenInterest": round(p_oi, 0), "putIV": 0.215,
                "expirationDate": datetime.date.today().strftime("%Y-%m-%d"),
            })
        return pd.DataFrame(rows)


def generate_benchmark_nq_chain(spot: float = 25000.0) -> pd.DataFrame:
    """Generate benchmark E-mini NQ options chain for offline / unit test execution."""
    atm = round(spot / 50.0) * 50.0
    offsets = [
        -1500, -1250, -1000, -800, -600, -500, -400, -300, -250, -200, -150, -100, -50,
        0, 50, 100, 150, 200, 250, 300, 400, 500, 600, 800, 1000, 1250, 1500,
    ]
    rows = []
    for off in offsets:
        stk = atm + off
        c_oi = max(100.0, 3800.0 - abs(off) * 1.8 + (1200.0 if off == 500 else 0.0))
        p_oi = max(100.0, 4200.0 - abs(off) * 1.9 + (1500.0 if off == -500 else 0.0))
        c_mid = max(5.0, spot - stk + 60.0) if stk <= spot else max(5.0, 75.0 - off * 0.08)
        p_mid = max(5.0, stk - spot + 60.0) if stk >= spot else max(5.0, 75.0 + off * 0.08)
        rows.append({
            "strike": float(stk),
            "callBid": round(c_mid * 0.98, 2), "callAsk": round(c_mid * 1.02, 2),
            "callMid": round(c_mid, 2), "callLatest": round(c_mid, 2),
            "callVolume": int(round(c_oi * 0.35)), "callOpenInterest": int(c_oi),
            "callGamma": 0.00032, "callIV": 0.195,
            "putBid": round(p_mid * 0.98, 2), "putAsk": round(p_mid * 1.02, 2),
            "putMid": round(p_mid, 2), "putLatest": round(p_mid, 2),
            "putVolume": int(round(p_oi * 0.40)), "putOpenInterest": int(p_oi),
            "putGamma": 0.00032, "putIV": 0.215,
        })
    return pd.DataFrame(rows)
