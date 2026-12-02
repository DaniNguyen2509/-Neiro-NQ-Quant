"""Data loader and sanitization utilities for Neiro-NQ-Quant HUD."""
from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pandas as pd

from src.collector.nasdaq_collector import NasdaqCollector, calculate_dte, generate_benchmark_nq_chain
from src.config import load_settings
from src.quant_engine.engine import process_options_chain_black76


def clean_val(v: Any, default: float = 0.0) -> float:
    """Sanitize dirty string or numeric values cleanly."""
    if v is None:
        return default
    if isinstance(v, (int, float)):
        return default if (math.isnan(v) or math.isinf(v)) else float(v)
    s = str(v).strip().replace('"', "").replace("'", "").replace("$", "")
    for ch in ("=", "+"):
        if s.startswith(ch):
            s = s[1:].strip()
    if s.endswith(("%", "s", "S")):
        s = s[:-1].strip()
    s = s.replace(",", "").replace(" ", "")
    try:
        res = float(s)
        return default if (math.isnan(res) or math.isinf(res)) else res
    except Exception:
        return default


def load_options_dataset(
    csv_path: Optional[str] = None,
    basis: float = 0.0,
    multiplier: Optional[float] = None,
    source: str = "yfinance",
    spot_override: Optional[float] = None,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """
    Load options dataset from live yfinance (QQQ -> NQ, fast & free, default)
    or fall back to CSV file / embedded benchmark data.
    """
    cfg = load_settings()
    engine_cfg = cfg.get("engine", {})
    collector_cfg = cfg.get("collector", {})

    eff_mult_base = float(multiplier if multiplier is not None else engine_cfg.get("nq_point_value", 20.0))
    fetched_r_rate = float(engine_cfg.get("risk_free_rate", 0.045))
    symbol = str(collector_cfg.get("underlying_symbol", "QQQ"))
    futures_symbol = str(collector_cfg.get("futures_symbol", "NQ=F"))
    timeout = int(collector_cfg.get("request_timeout", 20))

    df_raw = None
    eff_multiplier = eff_mult_base
    eff_basis = basis
    market_fut = spot_override
    spot_underlying_ndx = None

    if source == "yfinance":
        try:
            print(f"[Dashboard] Fetching real-time {symbol} options chain via yfinance...")
            collector = NasdaqCollector(
                symbol=symbol,
                futures_symbol=futures_symbol,
                risk_free_rate=fetched_r_rate,
                timeout=timeout,
            )
            df_live, prices = collector.fetch_standardized_nq_chain()
            if market_fut is None and prices and "futures" in prices:
                market_fut = float(prices["futures"])
            if prices and "r_rate" in prices:
                fetched_r_rate = float(prices["r_rate"])
            if prices and "ndx" in prices:
                spot_underlying_ndx = float(prices["ndx"])
            if not df_live.empty and len(df_live) >= 5:
                df_raw = df_live
                basis_ratio = max(1.0, float(prices.get("basis", 41.3)))
                eff_multiplier = round((100.0 / basis_ratio) * (eff_mult_base / 20.0), 4)
                if eff_basis is None:
                    eff_basis = 0.0
                print(
                    f"[+] Loaded {len(df_raw)} strikes via yfinance "
                    f"({symbol} ${prices['underlying']:.2f} -> NQ {prices['futures']:.2f}, "
                    f"Basis: {basis_ratio:.2f}, EffMult: {eff_multiplier}, r: {fetched_r_rate*100:.2f}%)."
                )
                if csv_path:
                    try:
                        p_csv = Path(csv_path)
                        p_csv.parent.mkdir(parents=True, exist_ok=True)
                        df_raw.to_csv(p_csv, index=False)
                        print(f"[+] Fresh options snapshot saved to CSV: {csv_path}")
                    except Exception as e:
                        print(f"[!] Warning: Could not save snapshot to {csv_path}: {e}")
        except Exception as e:
            print(f"[Dashboard] Notice: yfinance fetch encountered ({e}). Checking CSV/benchmark fallback...")

    if (df_raw is None or df_raw.empty) and csv_path and os.path.exists(csv_path):
        try:
            df_cand = pd.read_csv(csv_path)
            df_cand.rename(columns={c: c.strip() for c in df_cand.columns}, inplace=True)
            total_oi = 0.0
            if "callOpenInterest" in df_cand.columns and "putOpenInterest" in df_cand.columns:
                total_oi = float(
                    pd.to_numeric(df_cand["callOpenInterest"], errors="coerce").fillna(0).sum()
                    + pd.to_numeric(df_cand["putOpenInterest"], errors="coerce").fillna(0).sum()
                )
            if total_oi <= 0:
                print(f"[Dashboard] Warning: CSV at {csv_path} has ZERO total Open Interest. Rejecting stale/empty CSV.")
            else:
                df_raw = df_cand
                eff_multiplier = eff_mult_base
                print(f"[+] Loaded {len(df_raw)} strikes from CSV: {csv_path} (Total OI: {int(total_oi):,})")
        except Exception as e:
            print(f"[Dashboard] Warning: Could not read CSV at {csv_path} ({e}). Using benchmark.")
            df_raw = None

    if df_raw is None or df_raw.empty or len(df_raw) < 5:
        print("[Dashboard] Loading high-fidelity E-mini NQ benchmark options chain...")
        df_raw = generate_benchmark_nq_chain(spot=28500.0)
        eff_multiplier = eff_mult_base

    dte_val = 1.0
    if "expirationDate" in df_raw.columns and not df_raw["expirationDate"].empty:
        exp_val = str(df_raw["expirationDate"].iloc[0])
        try:
            dte_val = calculate_dte(exp_val)
        except Exception:
            dte_val = 1.0

    df_enriched, meta = process_options_chain_black76(
        df_raw,
        multiplier=eff_multiplier,
        risk_free_rate=fetched_r_rate,
        dte_days=dte_val,
        basis_offset=eff_basis,
        underlying_price=market_fut,
    )
    meta["raw_source"] = source
    meta["effective_multiplier"] = eff_multiplier
    meta["dte_days"] = dte_val
    meta["basis_offset"] = eff_basis
    meta["risk_free_rate"] = fetched_r_rate
    if spot_underlying_ndx is not None:
        meta["spot_underlying_ndx"] = spot_underlying_ndx

    try:
        cand_collector = NasdaqCollector(symbol=symbol, futures_symbol=futures_symbol, timeout=timeout)
        meta["real_candles"] = cand_collector.fetch_real_candles(limit=120)
        print(f"[+] Loaded real CME historical candles: {list(meta['real_candles'].keys())}")
    except Exception as e:
        print(f"[!] Notice: Could not fetch real candles ({e}), fallback enabled.")
        meta["real_candles"] = {}

    return df_enriched, meta
