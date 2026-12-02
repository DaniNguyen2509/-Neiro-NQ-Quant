"""Market Microstructure & Structural Levels Engine for E-mini Nasdaq.

Reuses canonical AirPocketZone & detect_strike_air_pockets from level_state.py
while enforcing OTM Wall Lock and Nasdaq-scale levels.
"""
from __future__ import annotations

import math
from typing import Any, Dict
import pandas as pd

from .level_state import AirPocketZone, detect_strike_air_pockets

__all__ = ["AirPocketZone", "detect_strike_air_pockets", "calculate_microstructure_levels"]


def calculate_microstructure_levels(
    df: pd.DataFrame,
    spot_price: float,
    basis_ratio: float,
    r: float = 0.045,
    dte_days: float = 1.0,
    air_pocket_threshold: float = 0.35,
    sigma_factor: float = 0.85,
) -> Dict[str, Any]:
    """Computes complete quantitative tactical matrix for E-mini Nasdaq."""
    if df.empty or len(df) < 3:
        raise ValueError("DataFrame is too small to calculate microstructure levels.")

    # OTM Wall Lock: Call Wall >= spot_price, Put Wall <= spot_price
    otm_calls = df[(df["strike"] >= spot_price) & (df["callOpenInterest"] > 0)]
    otm_puts = df[(df["strike"] <= spot_price) & (df["putOpenInterest"] > 0)]
    call_wall_idx = otm_calls["callOpenInterest"].idxmax() if not otm_calls.empty else df["callOpenInterest"].idxmax()
    put_wall_idx = otm_puts["putOpenInterest"].idxmax() if not otm_puts.empty else df["putOpenInterest"].idxmax()
    abs_gex_idx = df["netGEX"].abs().idxmax()

    call_wall_strike = float(df.loc[call_wall_idx, "strike"])
    put_wall_strike = float(df.loc[put_wall_idx, "strike"])
    abs_gex_strike = float(df.loc[abs_gex_idx, "strike"])

    c_mid_cw = float(df.loc[call_wall_idx, "callMid"]) if "callMid" in df.columns else 0.0
    p_mid_pw = float(df.loc[put_wall_idx, "putMid"]) if "putMid" in df.columns else 0.0

    trigger_up = call_wall_strike + c_mid_cw
    trigger_down = put_wall_strike - p_mid_pw

    df_combined_oi = df["callOpenInterest"] + df["putOpenInterest"]
    pin_magnet_strike = float(df.loc[df_combined_oi.idxmax(), "strike"])

    atm_idx = (df["callMid"] - df["putMid"]).abs().idxmin() if ("callMid" in df.columns and "putMid" in df.columns) else (df["strike"] - spot_price).abs().idxmin()
    atm_strike = float(df.loc[atm_idx, "strike"])
    c_mid_atm = float(df.loc[atm_idx, "callMid"]) if "callMid" in df.columns else 1.0
    p_mid_atm = float(df.loc[atm_idx, "putMid"]) if "putMid" in df.columns else 1.0

    t_years = max(dte_days / 365.0, 1.0 / 365.0)
    implied_pivot = atm_strike + math.exp(r * t_years) * (c_mid_atm - p_mid_atm)
    atm_straddle = max(0.5, c_mid_atm + p_mid_atm)

    upper_band_1s = implied_pivot + atm_straddle
    lower_band_1s = implied_pivot - atm_straddle
    upper_band_085s = implied_pivot + sigma_factor * atm_straddle
    lower_band_085s = implied_pivot - sigma_factor * atm_straddle
    upper_band_2s = implied_pivot + 2.0 * atm_straddle
    lower_band_2s = implied_pivot - 2.0 * atm_straddle

    total_net_gex = float(df["netGEX"].sum())
    if total_net_gex > 0:
        regime = "POSITIVE_GAMMA_MEAN_REVERTING"
        regime_desc = "Dealer hấp thụ biến động (Bán khi tăng, Mua khi giảm). Nén chặt biên độ, ưu tiên Fade Reversal."
    else:
        regime = "NEGATIVE_GAMMA_VOLATILE_EXPANSION"
        regime_desc = "Dealer khuếch đại xu hướng (Mua đuổi khi tăng, Bán tháo khi giảm). Cực kỳ nguy hiểm khi chạm Air Pocket."

    flip_strike = None
    sorted_df = df.sort_values("strike").reset_index(drop=True)
    for i in range(len(sorted_df) - 1):
        g1, g2 = sorted_df.loc[i, "netGEX"], sorted_df.loc[i + 1, "netGEX"]
        if g1 * g2 <= 0 and g1 != g2:
            s1, s2 = sorted_df.loc[i, "strike"], sorted_df.loc[i + 1, "strike"]
            flip_strike = float(s1 - g1 * (s2 - s1) / (g2 - g1))
            break
    if flip_strike is None:
        flip_strike = abs_gex_strike

    total_oi = df["callOpenInterest"] + df["putOpenInterest"]
    cutoff_oi = total_oi.mean() * air_pocket_threshold
    air_pocket_strikes = [
        {
            "strike_qqq": float(r_row["strike"]),
            "strike_nq": round(float(r_row["strike"]) * basis_ratio, 2),
            "total_oi": float(r_row["callOpenInterest"] + r_row["putOpenInterest"]),
        }
        for _, r_row in df.iterrows()
        if float(r_row["callOpenInterest"] + r_row["putOpenInterest"]) < cutoff_oi and abs(float(r_row["strike"]) - atm_strike) <= 30
    ]

    nq_current = spot_price * basis_ratio
    cw_nq = call_wall_strike * basis_ratio
    pw_nq = put_wall_strike * basis_ratio
    pivot_nq = implied_pivot * basis_ratio

    def _eval_state(level_price: float) -> str:
        dist = abs(nq_current - level_price)
        if dist > 60.0:
            return "DORMANT"
        if dist <= 20.0:
            return "ABSORPTION_DEFENDED" if total_net_gex > 0 else "SLICING_RISK"
        return "TRIGGERED_TESTING"

    return {
        "spot_price_qqq": round(spot_price, 2),
        "nq_futures_price": round(nq_current, 2),
        "basis_ratio": round(basis_ratio, 4),
        "regime": regime,
        "regime_description": regime_desc,
        "total_net_gex_millions": round(total_net_gex, 2),
        "level_states": {
            "call_wall": _eval_state(cw_nq),
            "put_wall": _eval_state(pw_nq),
            "atm_pivot": _eval_state(pivot_nq),
        },
        "qqq_levels": {
            "call_wall": round(call_wall_strike, 2),
            "put_wall": round(put_wall_strike, 2),
            "pin_risk_magnet": round(pin_magnet_strike, 2),
            "trigger_up": round(trigger_up, 2),
            "trigger_down": round(trigger_down, 2),
            "absolute_gamma_strike": round(abs_gex_strike, 2),
            "atm_synthetic_pivot": round(implied_pivot, 2),
            "gamma_flip": round(flip_strike, 2),
            "straddle_implied_move": round(atm_straddle, 2),
            "upper_band_1s": round(upper_band_1s, 2),
            "lower_band_1s": round(lower_band_1s, 2),
            "upper_band_085s": round(upper_band_085s, 2),
            "lower_band_085s": round(lower_band_085s, 2),
            "upper_band_2s": round(upper_band_2s, 2),
            "lower_band_2s": round(lower_band_2s, 2),
        },
        "nq_levels": {
            "call_wall": round(cw_nq, 2),
            "put_wall": round(pw_nq, 2),
            "pin_risk_magnet": round(pin_magnet_strike * basis_ratio, 2),
            "trigger_up": round(trigger_up * basis_ratio, 2),
            "trigger_down": round(trigger_down * basis_ratio, 2),
            "absolute_gamma_strike": round(abs_gex_strike * basis_ratio, 2),
            "atm_synthetic_pivot": round(pivot_nq, 2),
            "gamma_flip": round(flip_strike * basis_ratio, 2),
            "straddle_implied_move": round(atm_straddle * basis_ratio, 2),
            "upper_band_1s": round(upper_band_1s * basis_ratio, 2),
            "lower_band_1s": round(lower_band_1s * basis_ratio, 2),
            "upper_band_085s": round(upper_band_085s * basis_ratio, 2),
            "lower_band_085s": round(lower_band_085s * basis_ratio, 2),
            "upper_band_2s": round(upper_band_2s * basis_ratio, 2),
            "lower_band_2s": round(lower_band_2s * basis_ratio, 2),
        },
        "air_pockets": air_pocket_strikes,
    }
