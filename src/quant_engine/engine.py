"""Neiro-NQ-Quant Core Quantitative Engine (Black-76 for Futures Options).

Synchronized with Neiro-Gold-Quant v4.0 mathematical invariants:
- Pure-Python Dekker-Brent Zero Gamma Flip S* (crossing closest to spot)
- OTM Dealer Wall Lock & Gamma-Weighted Walls (Power = OI * Gamma)
- Wall Siege Ratio = Volume / max(1, OI)
- Net Delta Dealer Book Tilt (DEX) & 25-Delta Skew (RR25 / BF25)
- Precomputed Squeeze Ladder & Air Pocket Corridor Detection
"""
from __future__ import annotations

import math
from typing import Any, Dict, Optional, Tuple
import numpy as np
import pandas as pd

from .black76 import black76_price_and_greeks, norm_cdf, norm_pdf, solve_iv_newton_brent
from .dealer import (
    compute_exact_gamma_flip,
    compute_net_delta_positions,
    find_gamma_weighted_walls,
)
from .institutional import extract_rr_bf
from .level_state import detect_strike_air_pockets, find_next_major_wall
from .strategy import precompute_squeeze_ladder

BRENNER_SUBRAHMANYAM_CONST = 0.7979
DEFAULT_MULTIPLIER_NQ = 20.0


def _black76_theta_per_day(
    F: float,
    K: np.ndarray,
    T: float,
    r: float,
    sigma: np.ndarray,
    is_call: bool,
) -> np.ndarray:
    """Analytical Black-76 daily theta (index points per calendar day)."""
    T_val = max(float(T), 1e-5)
    sqrt_T = math.sqrt(T_val)
    sig_arr = np.clip(np.asarray(sigma, dtype=float), 0.005, 5.0)
    d1 = (np.log(np.maximum(1e-4, F / K)) + 0.5 * (sig_arr ** 2) * T_val) / (sig_arr * sqrt_T)
    d2 = d1 - sig_arr * sqrt_T
    discount = math.exp(-r * T_val)
    pdf_d1 = norm_pdf(d1)
    term1 = -(F * discount * pdf_d1 * sig_arr) / (2.0 * sqrt_T)
    if is_call:
        annual = term1 + r * discount * (F * norm_cdf(d1) - K * norm_cdf(d2))
    else:
        annual = term1 - r * discount * (F * norm_cdf(-d1) - K * norm_cdf(-d2))
    return annual / 365.0


def solve_zero_gamma_flip(
    strikes: np.ndarray,
    c_oi: np.ndarray,
    p_oi: np.ndarray,
    c_ivs: np.ndarray,
    p_ivs: np.ndarray,
    net_gex_grid: np.ndarray,
    T_years: float,
    r: float,
    multiplier: float,
    fallback_strike: float,
    spot_price: Optional[float] = None,
) -> float:
    """Solve Zero Gamma Flip (S*) via pure-Python Dekker-Brent closest to spot."""
    df_tmp = pd.DataFrame({
        "strike": strikes,
        "callOpenInterest": c_oi,
        "putOpenInterest": p_oi,
    })
    ref_spot = float(spot_price if (spot_price and spot_price > 0) else fallback_strike)
    dte_days = max(T_years * 365.0, 1.0 / 24.0)
    med_iv = float(np.median(c_ivs[c_ivs > 0.01])) if np.any(c_ivs > 0.01) else 0.22
    root = compute_exact_gamma_flip(df_tmp, spot_price=ref_spot, r=r, dte_days=dte_days, default_iv=med_iv)
    if root is not None:
        return float(root)

    # Fallback: crossing along netGEX grid closest to ref_spot
    crossings = []
    for idx in range(len(strikes) - 1):
        g1, g2 = float(net_gex_grid[idx]), float(net_gex_grid[idx + 1])
        if g1 * g2 <= 0 and g1 != g2:
            s1, s2 = float(strikes[idx]), float(strikes[idx + 1])
            crossings.append(float(s1 - g1 * (s2 - s1) / (g2 - g1)))
    if crossings:
        return min(crossings, key=lambda c: abs(c - ref_spot))
    return float(fallback_strike)


def process_options_chain_black76(
    df: pd.DataFrame,
    multiplier: float = DEFAULT_MULTIPLIER_NQ,
    risk_free_rate: float = 0.045,
    dte_days: float = 1.0,
    basis_offset: float = 0.0,
    underlying_price: Optional[float] = None,
) -> Tuple[pd.DataFrame, Dict[str, Any]]:
    """Compute full quantitative matrix for E-mini Nasdaq options chain using Black-76."""
    if df.empty or len(df) < 3:
        raise ValueError("DataFrame is too small to calculate quantitative metrics.")

    df_clean = df.copy().sort_values("strike").reset_index(drop=True)

    for col in [
        "callMid", "callBid", "callAsk", "callLatest", "callVolume", "callOpenInterest", "callGamma", "callIV",
        "putMid", "putBid", "putAsk", "putLatest", "putVolume", "putOpenInterest", "putGamma", "putIV",
    ]:
        if col not in df_clean.columns:
            df_clean[col] = 0.0
        df_clean[col] = pd.to_numeric(df_clean[col], errors="coerce").fillna(0.0)

    mask_c = (df_clean["callMid"] <= 0) & (df_clean["callBid"] > 0) & (df_clean["callAsk"] > 0)
    df_clean.loc[mask_c, "callMid"] = (df_clean.loc[mask_c, "callBid"] + df_clean.loc[mask_c, "callAsk"]) / 2.0
    mask_p = (df_clean["putMid"] <= 0) & (df_clean["putBid"] > 0) & (df_clean["putAsk"] > 0)
    df_clean.loc[mask_p, "putMid"] = (df_clean.loc[mask_p, "putBid"] + df_clean.loc[mask_p, "putAsk"]) / 2.0

    T_years = max(float(dte_days) / 365.0, 1.0 / (365.0 * 1440.0))
    r = float(risk_free_rate)

    # 1. Put-Call Parity Implied Synthetic Futures Pivot
    valid_quotes = df_clean[(df_clean["callMid"] > 0.5) & (df_clean["putMid"] > 0.5)]
    if underlying_price is not None and underlying_price > 0 and not valid_quotes.empty:
        near_vq = valid_quotes.loc[(valid_quotes["strike"] - float(underlying_price)).abs().idxmin()]
        atm_idx = near_vq.name
    elif not valid_quotes.empty:
        atm_idx = (valid_quotes["callMid"] - valid_quotes["putMid"]).abs().idxmin()
    else:
        atm_idx = (df_clean["callMid"] - df_clean["putMid"]).abs().idxmin()

    atm_strike = float(df_clean.loc[atm_idx, "strike"])
    c_mid_atm = float(df_clean.loc[atm_idx, "callMid"])
    p_mid_atm = float(df_clean.loc[atm_idx, "putMid"])

    s_implied = atm_strike + math.exp(r * T_years) * (c_mid_atm - p_mid_atm)
    if s_implied <= 0 or math.isnan(s_implied):
        s_implied = atm_strike
    F_futures = float(underlying_price) if (underlying_price is not None and underlying_price > 0) else s_implied

    # 2. Pure-Python Newton-Brent IV Solver
    strikes = df_clean["strike"].values.astype(float)
    call_mids = df_clean["callMid"].values.astype(float)
    put_mids = df_clean["putMid"].values.astype(float)
    c_ivs = df_clean["callIV"].values.astype(float).copy()
    p_ivs = df_clean["putIV"].values.astype(float).copy()

    for i in range(len(df_clean)):
        if c_ivs[i] <= 0.01 or c_ivs[i] >= 2.5 or math.isnan(c_ivs[i]):
            c_ivs[i] = solve_iv_newton_brent(call_mids[i], F_futures, strikes[i], T_years, r, is_call=True) if call_mids[i] > 0.01 else 0.22
        if p_ivs[i] <= 0.01 or p_ivs[i] >= 2.5 or math.isnan(p_ivs[i]):
            p_ivs[i] = solve_iv_newton_brent(put_mids[i], F_futures, strikes[i], T_years, r, is_call=False) if put_mids[i] > 0.01 else 0.22

    df_clean["callIV"] = np.round(c_ivs, 4)
    df_clean["putIV"] = np.round(p_ivs, 4)

    # 3. Vectorized Black-76 Greeks
    _, c_delta, c_gamma, c_vega, c_vanna, c_charm = black76_price_and_greeks(F_futures, strikes, T_years, r, c_ivs, is_call=True)
    _, p_delta, p_gamma, p_vega, p_vanna, p_charm = black76_price_and_greeks(F_futures, strikes, T_years, r, p_ivs, is_call=False)

    df_clean["callDelta"], df_clean["callGamma"], df_clean["callVega"], df_clean["callVanna"], df_clean["callCharm"] = (
        c_delta, c_gamma, c_vega, c_vanna, c_charm
    )
    df_clean["putDelta"], df_clean["putGamma"], df_clean["putVega"], df_clean["putVanna"], df_clean["putCharm"] = (
        p_delta, p_gamma, p_vega, p_vanna, p_charm
    )

    # 4. GEX, VEX, CHEX, TEX ($M Exposure)
    scale_gex = (F_futures ** 2) * 0.01 / 1e6
    df_clean["callGEX"] = df_clean["callGamma"] * df_clean["callOpenInterest"] * multiplier * scale_gex
    df_clean["putGEX"] = -(df_clean["putGamma"] * df_clean["putOpenInterest"] * multiplier * scale_gex)
    df_clean["netGEX"] = df_clean["callGEX"] + df_clean["putGEX"]

    scale_vex = F_futures * 0.01 / 1e6
    df_clean["callVEX"] = df_clean["callVanna"] * df_clean["callOpenInterest"] * multiplier * scale_vex
    df_clean["putVEX"] = -(df_clean["putVanna"] * df_clean["putOpenInterest"] * multiplier * scale_vex)
    df_clean["netVEX"] = df_clean["callVEX"] + df_clean["putVEX"]

    scale_chex = F_futures / 1e6
    df_clean["callCHEX"] = (df_clean["callCharm"] / 365.0) * df_clean["callOpenInterest"] * multiplier * scale_chex
    df_clean["putCHEX"] = -((df_clean["putCharm"] / 365.0) * df_clean["putOpenInterest"] * multiplier * scale_chex)
    df_clean["netCHEX"] = df_clean["callCHEX"] + df_clean["putCHEX"]

    c_theta = _black76_theta_per_day(F_futures, strikes, T_years, r, c_ivs, is_call=True)
    p_theta = _black76_theta_per_day(F_futures, strikes, T_years, r, p_ivs, is_call=False)
    df_clean["netTEX"] = (c_theta * df_clean["callOpenInterest"] + p_theta * df_clean["putOpenInterest"]) * multiplier / 1e6
    df_clean["totalTheta"] = df_clean["netTEX"]
    df_clean["netDeltaContracts"] = (df_clean["callOpenInterest"] * c_delta) + (df_clean["putOpenInterest"] * p_delta)

    # 5. Volatility & Expected Move
    atm_straddle = max(1.0, c_mid_atm + p_mid_atm)
    expected_move_1s = atm_straddle / BRENNER_SUBRAHMANYAM_CONST
    sigma_atm = float(np.clip(atm_straddle / (BRENNER_SUBRAHMANYAM_CONST * F_futures * math.sqrt(T_years)), 0.01, 3.0))
    intraday_rule16_move = (sigma_atm / 16.0) * F_futures

    # 6. Gamma-Weighted OTM Structural Walls & Siege Velocity
    call_walls, put_walls = find_gamma_weighted_walls(
        df_clean,
        top_n=2,
        spot_price=F_futures,
        r=r,
        dte_days=dte_days,
        default_iv=sigma_atm,
        multiplier=multiplier,
    )
    if call_walls:
        cw1 = call_walls[0]
        call_wall, call_wall_oi = float(cw1.strike), int(cw1.oi)
        call_wall_power, call_wall_siege, call_wall_regime = cw1.gamma_power, cw1.siege_ratio, cw1.regime
    else:
        call_wall_row = df_clean.loc[df_clean["callOpenInterest"].idxmax()]
        call_wall, call_wall_oi = float(call_wall_row["strike"]), int(call_wall_row["callOpenInterest"])
        call_wall_power, call_wall_siege, call_wall_regime = 0.0, 0.0, "NEUTRAL"

    if put_walls:
        pw1 = put_walls[0]
        put_wall, put_wall_oi = float(pw1.strike), int(pw1.oi)
        put_wall_power, put_wall_siege, put_wall_regime = pw1.gamma_power, pw1.siege_ratio, pw1.regime
    else:
        put_wall_row = df_clean.loc[df_clean["putOpenInterest"].idxmax()]
        put_wall, put_wall_oi = float(put_wall_row["strike"]), int(put_wall_row["putOpenInterest"])
        put_wall_power, put_wall_siege, put_wall_regime = 0.0, 0.0, "NEUTRAL"

    # OI raw walls for reference
    otm_c = df_clean[(df_clean["strike"] >= F_futures) & (df_clean["callOpenInterest"] > 0)]
    otm_p = df_clean[(df_clean["strike"] <= F_futures) & (df_clean["putOpenInterest"] > 0)]
    major_call_oi_wall = float(otm_c.loc[otm_c["callOpenInterest"].idxmax(), "strike"]) if not otm_c.empty else call_wall
    major_put_oi_wall = float(otm_p.loc[otm_p["putOpenInterest"].idxmax(), "strike"]) if not otm_p.empty else put_wall

    combined_oi = df_clean["callOpenInterest"] + df_clean["putOpenInterest"]
    pin_magnet = float(df_clean.loc[combined_oi.idxmax(), "strike"])

    total_net_gex = float(df_clean["netGEX"].sum())
    total_net_vex = float(df_clean["netVEX"].sum())
    total_net_chex = float(df_clean["netCHEX"].sum())
    total_net_thex = float(df_clean["netTEX"].sum())

    abs_gex_strike = float(df_clean.loc[df_clean["netGEX"].abs().idxmax(), "strike"])
    zero_gamma_flip = solve_zero_gamma_flip(
        strikes=strikes,
        c_oi=df_clean["callOpenInterest"].values.astype(float),
        p_oi=df_clean["putOpenInterest"].values.astype(float),
        c_ivs=c_ivs,
        p_ivs=p_ivs,
        net_gex_grid=df_clean["netGEX"].values.astype(float),
        T_years=T_years,
        r=r,
        multiplier=multiplier,
        fallback_strike=abs_gex_strike,
        spot_price=F_futures,
    )

    pockets = (
        detect_strike_air_pockets(df_clean, F_futures, call_wall)
        + detect_strike_air_pockets(df_clean, F_futures, put_wall)
    )
    air_pockets_list = [
        {
            "from": round(p.start_strike, 2),
            "to": round(p.end_strike, 2),
            "gap": round(p.gap_size, 2),
            "avg_oi": round(p.avg_oi, 1),
            "direction": p.direction,
            "severity": "CRITICAL" if p.avg_oi < 50 else ("HIGH" if p.avg_oi < 150 else "MEDIUM"),
        }
        for p in pockets
        if p.gap_size >= 5.0
    ]

    if total_net_gex > 5.0:
        regime = "POSITIVE_GAMMA_MEAN_REVERTING"
        regime_desc = "Dealer hấp thụ biến động (Bán khi tăng, Mua khi giảm). Nén chặt biên độ, ưu tiên Fade Reversal."
    elif total_net_gex < -5.0:
        regime = "NEGATIVE_GAMMA_VOLATILE_EXPANSION"
        regime_desc = "Dealer khuếch đại xu hướng (Mua đuổi khi tăng, Bán tháo khi giảm). Cực kỳ nguy hiểm khi thủng cản."
    else:
        regime = "NEUTRAL_GAMMA_TRANSITION"
        regime_desc = "Thị trường chuyển giao trạng thái cân bằng. Cần theo dõi chặt chẽ phản ứng tại trục ATM Pivot."

    diff_strikes = np.diff(strikes)
    pos_diffs = diff_strikes[diff_strikes > 0]
    step = float(pos_diffs.min()) if len(pos_diffs) > 0 else 50.0
    buffer_val = min(step * 0.15, 25.0)

    cw_match = df_clean[df_clean["strike"] == call_wall]
    pw_match = df_clean[df_clean["strike"] == put_wall]
    c_mid_cw = float(cw_match["callMid"].iloc[0]) if not cw_match.empty else buffer_val
    p_mid_pw = float(pw_match["putMid"].iloc[0]) if not pw_match.empty else buffer_val
    squeeze_trigger = call_wall + (c_mid_cw if c_mid_cw > 0.5 else buffer_val)
    waterfall_trigger = put_wall - (p_mid_pw if p_mid_pw > 0.5 else buffer_val)

    strikes_above = strikes[strikes > F_futures]
    strike_above = float(strikes_above[0]) if len(strikes_above) > 0 else call_wall
    next_above = float(strikes_above[1]) if len(strikes_above) > 1 else strike_above + step
    strikes_below = strikes[strikes <= F_futures]
    strike_below = float(strikes_below[-1]) if len(strikes_below) > 0 else put_wall
    next_below = float(strikes_below[-2]) if len(strikes_below) > 1 else strike_below - step

    major_up_wall, _ = find_next_major_wall(df_clean, strike_above, direction="UP")
    major_down_wall, _ = find_next_major_wall(df_clean, strike_below, direction="DOWN")
    has_up_ap = len(detect_strike_air_pockets(df_clean, strike_above, major_up_wall)) > 0
    has_down_ap = len(detect_strike_air_pockets(df_clean, strike_below, major_down_wall)) > 0

    dex_info = compute_net_delta_positions(df_clean, F_futures, r=r, dte_days=dte_days, default_iv=sigma_atm, multiplier=multiplier)
    skew_info = extract_rr_bf(df_clean, atm_strike=atm_strike)
    net_gex_map = {float(row["strike"]): float(row["netGEX"]) for _, row in df_clean.iterrows()}
    squeeze_ladder = precompute_squeeze_ladder(strikes, call_wall=call_wall, put_wall=put_wall, net_gex_by_strike=net_gex_map, air_pockets=air_pockets_list)

    meta = {
        "spot_price": round(F_futures, 2),
        "s_implied": round(s_implied, 2),
        "spot_mt5": round(F_futures - basis_offset, 2),
        "basis_offset": round(basis_offset, 2),
        "multiplier": multiplier,
        "atm_strike": round(atm_strike, 2),
        "atm_straddle": round(atm_straddle, 2),
        "atm_delta": round(float(df_clean.loc[atm_idx, "callDelta"]), 4),
        "atm_gamma": round(float(df_clean.loc[atm_idx, "callGamma"]), 6),
        "sigma_atm": round(sigma_atm, 4),
        "expected_move_1s": round(expected_move_1s, 2),
        "intraday_rule16_move": round(intraday_rule16_move, 2),
        "upper_band_1s": round(F_futures + expected_move_1s, 2),
        "lower_band_1s": round(F_futures - expected_move_1s, 2),
        "upper_band_2s": round(F_futures + 2.0 * expected_move_1s, 2),
        "lower_band_2s": round(F_futures - 2.0 * expected_move_1s, 2),
        "call_wall": round(call_wall, 2),
        "call_wall_oi": call_wall_oi,
        "call_wall_power": call_wall_power,
        "call_wall_siege": call_wall_siege,
        "call_wall_regime": call_wall_regime,
        "major_call_oi_wall": round(major_call_oi_wall, 2),
        "put_wall": round(put_wall, 2),
        "put_wall_oi": put_wall_oi,
        "put_wall_power": put_wall_power,
        "put_wall_siege": put_wall_siege,
        "put_wall_regime": put_wall_regime,
        "major_put_oi_wall": round(major_put_oi_wall, 2),
        "major_up_wall": round(major_up_wall, 2),
        "major_down_wall": round(major_down_wall, 2),
        "has_up_air_pocket": has_up_ap,
        "has_down_air_pocket": has_down_ap,
        "pin_risk_magnet": round(pin_magnet, 2),
        "total_net_gex": round(total_net_gex, 2),
        "total_net_vex": round(total_net_vex, 2),
        "total_net_chex": round(total_net_chex, 2),
        "total_net_thex": round(total_net_thex, 2),
        "total_theta": round(total_net_thex, 2),
        "total_net_delta_contracts": float(dex_info["total_net_delta"]),
        "delta_tilt_label": str(dex_info["regime_label"]),
        "max_tilt_strike": float(dex_info["max_tilt_strike"]),
        "max_tilt_contracts": float(dex_info["max_tilt_contracts"]),
        "rr25": float(skew_info.rr25),
        "bf25": float(skew_info.bf25),
        "skew_label": str(skew_info.label_vi),
        "skew_short": str(skew_info.regime.value).replace("_", " "),
        "abs_gex_strike": round(abs_gex_strike, 2),
        "zero_gamma_flip": round(zero_gamma_flip, 2),
        "air_pockets": air_pockets_list,
        "regime": regime,
        "regime_description": regime_desc,
        "step": step,
        "buffer_val": round(buffer_val, 2),
        "squeeze_trigger": round(squeeze_trigger, 2),
        "waterfall_trigger": round(waterfall_trigger, 2),
        "strike_above": round(strike_above, 2),
        "next_above": round(next_above, 2),
        "strike_below": round(strike_below, 2),
        "next_below": round(next_below, 2),
        "secondary_support": round(next_below, 2),
        "squeeze_ladder": squeeze_ladder,
    }
    return df_clean, meta
