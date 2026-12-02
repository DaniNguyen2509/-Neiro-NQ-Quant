"""Data loader, validator gate, and institutional enrichment for Neiro-NQ-Quant HUD."""
from __future__ import annotations

import datetime
import math
import os
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import pandas as pd

from src.collector.nasdaq_collector import NasdaqCollector, calculate_dte, generate_benchmark_nq_chain
from src.collector.validator import clean_and_sanitize_options_dataset, validate_options_frame
from src.config import load_settings
from src.quant_engine.basis import fetch_live_cme_m5_tape, fetch_live_nq_futures_price
from src.quant_engine.dealer import reconstruct_institutional_orderflow, resolve_cme_session_liquidity
from src.quant_engine.engine import process_options_chain_black76
from src.quant_engine.institutional import (
    compute_vrp_metrics,
    detect_cta_confluence,
    evaluate_informed_trader_regime,
)
from src.quant_engine.strategy import compute_m5_equivalent_atr
from src.quant_engine.synthetic import resolve_front_month_cme_option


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
    """Load options dataset with strict OI > 0 validator gate and honest feed attribution."""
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
    eff_basis = float(basis)
    market_fut = spot_override
    spot_underlying_ndx = None
    vxn_iv = None
    is_benchmark_fallback = False
    options_source_label = "CSV_SNAPSHOT"

    if source == "yfinance":
        try:
            print(f"[Dashboard] Fetching {symbol} options chain via yfinance (proxy for NQ)...")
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
            if prices and "vxn_iv" in prices:
                vxn_iv = float(prices["vxn_iv"])

            live_is_bench = bool(df_live.attrs.get("is_benchmark_fallback", False))
            val_res = validate_options_frame(df_live, reference_price=market_fut)
            if not live_is_bench and val_res.ok:
                df_raw = clean_and_sanitize_options_dataset(df_live)
                basis_ratio = max(1.0, float(prices.get("basis", 41.0)))
                eff_multiplier = round((100.0 / basis_ratio) * (eff_mult_base / 20.0), 4)
                options_source_label = "YFINANCE_QQQ_PROXY"
                print(
                    f"[+] Loaded {len(df_raw)} validated strikes via yfinance "
                    f"({symbol} ${prices['underlying']:.2f} -> NQ {prices['futures']:.2f})."
                )
                if csv_path:
                    try:
                        p_csv = Path(csv_path)
                        p_csv.parent.mkdir(parents=True, exist_ok=True)
                        df_raw.to_csv(p_csv, index=False)
                        print(f"[+] Fresh validated options snapshot saved to CSV: {csv_path}")
                    except Exception as e:
                        print(f"[!] Warning: Could not save snapshot to {csv_path}: {e}")
            else:
                print(f"[!] Rejecting live yfinance chain ({'; '.join(val_res.errors) or 'benchmark fallback'}). Preserving valid CSV if available.")
        except Exception as e:
            print(f"[Dashboard] Notice: yfinance fetch encountered ({e}). Checking CSV fallback...")

    is_data_stale = False
    file_age_hours = 0.0
    if (df_raw is None or df_raw.empty) and csv_path and os.path.exists(csv_path):
        try:
            p_csv = Path(csv_path)
            file_age_hours = max(0.0, (datetime.datetime.now().timestamp() - p_csv.stat().st_mtime) / 3600.0)
            is_data_stale = file_age_hours > 24.0
            df_cand = clean_and_sanitize_options_dataset(pd.read_csv(p_csv))
            val_csv = validate_options_frame(df_cand, reference_price=market_fut)
            if val_csv.ok:
                df_raw = df_cand
                eff_multiplier = eff_mult_base
                options_source_label = "CSV_SNAPSHOT"
                total_oi = int(df_raw["callOpenInterest"].sum() + df_raw["putOpenInterest"].sum())
                print(f"[+] Loaded {len(df_raw)} strikes from CSV: {csv_path} (Total OI: {total_oi:,})")
            else:
                print(f"[Dashboard] Warning: CSV at {csv_path} failed validation ({'; '.join(val_csv.errors)}).")
        except Exception as e:
            print(f"[Dashboard] Warning: Could not read CSV at {csv_path} ({e}).")
            df_raw = None

    if df_raw is None or df_raw.empty or len(df_raw) < 5:
        print("[Dashboard] Loading benchmark E-mini NQ options chain (offline fallback)...")
        df_raw = generate_benchmark_nq_chain(spot=float(market_fut or 25000.0))
        eff_multiplier = eff_mult_base
        is_benchmark_fallback = True
        options_source_label = "BENCHMARK_FALLBACK"

    if market_fut is None and source == "yfinance":
        market_fut = fetch_live_nq_futures_price()

    dte_val = 1.0
    exp_date_str = ""
    if "expirationDate" in df_raw.columns and not df_raw["expirationDate"].dropna().empty:
        exp_date_str = str(df_raw["expirationDate"].dropna().iloc[0])
        try:
            dte_val = calculate_dte(exp_date_str)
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

    front_contract = resolve_front_month_cme_option()
    meta["raw_source"] = source
    meta["options_source_label"] = options_source_label
    meta["effective_multiplier"] = eff_multiplier
    meta["dte_days"] = dte_val
    meta["basis_offset"] = eff_basis
    meta["risk_free_rate"] = fetched_r_rate
    meta["is_benchmark_fallback"] = is_benchmark_fallback
    meta["is_data_stale"] = is_data_stale
    meta["file_age_hours"] = round(file_age_hours, 1)
    meta["contract_symbol"] = str(front_contract.get("active_futures") or "NQZ26")
    meta["option_symbol"] = str(front_contract.get("option_symbol") or "NQZ26")
    meta["expiration_date"] = exp_date_str or str(front_contract.get("expiration_date") or "")
    meta["expiration_date_iso"] = meta["expiration_date"]
    if spot_underlying_ndx is not None:
        meta["spot_underlying_ndx"] = spot_underlying_ndx
    if vxn_iv is not None:
        meta["vxn_iv"] = vxn_iv

    # Live / Delayed Tape + Institutional Orderflow Reconstruction
    if source == "yfinance":
        try:
            m5_tape = fetch_live_cme_m5_tape(limit=12, include_htf=True)
        except Exception as e:
            print(f"[!] Notice: Could not fetch NQ tape ({e}).")
            m5_tape = {"available": False, "candles": [], "chart_candles": [], "tf_candles": {}, "feed_honesty": "OFFLINE_SNAPSHOT", "is_delayed": True}
    else:
        m5_tape = {"available": False, "candles": [], "chart_candles": [], "tf_candles": {}, "feed_honesty": "OFFLINE_SNAPSHOT", "is_delayed": True}

    meta["m5_tape"] = m5_tape
    meta["real_candles"] = m5_tape.get("tf_candles") or {}
    meta["feed_honesty"] = str(m5_tape.get("feed_honesty") or "OFFLINE_SNAPSHOT")
    meta["is_delayed_feed"] = bool(m5_tape.get("is_delayed", True))
    meta["futures_feed"] = (
        "CLOUD WORKER (0s)" if meta["feed_honesty"] == "LIVE_CTRADER_0S"
        else ("YAHOO NQ=F (DELAYED ~10m)" if meta["feed_honesty"] == "DELAYED_YAHOO_10M" else "STATIC SNAPSHOT")
    )

    candles_1m = m5_tape.get("chart_candles") or []
    atr_5m = compute_m5_equivalent_atr(m5_tape, default_atr=22.0)
    meta["atr_5m"] = atr_5m

    vrp = compute_vrp_metrics(candles_1m, float(meta.get("sigma_atm", 0.22)))
    session_name, session_desc = resolve_cme_session_liquidity()
    inst_flow = reconstruct_institutional_orderflow(
        df_enriched,
        spot_price=float(meta["spot_price"]),
        r=fetched_r_rate,
        dte_days=dte_val,
        m5_tape=m5_tape,
        zero_gamma_flip=float(meta.get("zero_gamma_flip", meta["spot_price"])),
        call_wall=float(meta["call_wall"]),
        put_wall=float(meta["put_wall"]),
        air_pockets=meta.get("air_pockets", []),
        vrp_spread_pct=vrp.vrp_spread_pct,
        session_tag=session_name,
    )
    informed = evaluate_informed_trader_regime(
        vpin_pct=float(inst_flow.get("vpin_pct", 32.0)),
        total_net_gex=float(meta.get("total_net_gex", 0.0)),
        dealer_hedge_flow=float(inst_flow.get("dealer_hedge_futures_flow", 0.0)),
    )
    cta = detect_cta_confluence(candles_1m, float(meta["call_wall"]), float(meta["put_wall"]))

    inst_flow["vrp_label"] = vrp.vrp_label
    inst_flow["vrp_spread_pct"] = vrp.vrp_spread_pct
    inst_flow["session_name"] = session_name
    inst_flow["session_desc"] = session_desc
    inst_flow["bayesian_conviction_rho"] = informed.bayesian_conviction_rho
    inst_flow["kelly_fraction_mult"] = informed.kelly_fraction_mult
    inst_flow["informed_action_badge"] = informed.informed_action_badge
    inst_flow["informed_action_color"] = informed.informed_action_color
    if cta is not None:
        inst_flow["cta_badge"] = cta.confluence_badge
        inst_flow["cta_desc"] = cta.confluence_desc
    meta["institutional_orderflow"] = inst_flow
    return df_enriched, meta
