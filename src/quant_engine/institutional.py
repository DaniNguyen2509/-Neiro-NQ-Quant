"""src/quant_engine/institutional.py

Institutional Quantitative Mechanisms tailored for E-mini Nasdaq-100 (NQ / MNQ):
1. 25-Delta Risk Reversal (RR25) & 25-Delta Butterfly (BF25) Volatility Skew (Equity Index Put Skew).
2. Volatility-Targeted Position Sizing Calculator for CME NQ ($20/pt) & MNQ ($2/pt).
3. CTA Momentum Breakout & Structural Confluence Detection.
4. Volatility Risk Premium (VRP) via ^VXN / ATM IV & Informed Trader Regime.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from enum import Enum
from typing import Final, Optional

import numpy as np
import pandas as pd


class SkewRegime(str, Enum):
    BULLISH_CALL_SKEW = "BULLISH_CALL_SKEW"
    BEARISH_PUT_SKEW = "BEARISH_PUT_SKEW"
    NEUTRAL_SKEW = "NEUTRAL_SKEW"


@dataclass(frozen=True, slots=True)
class SkewMetrics:
    """Institutional Volatility Skew metrics extracted from options chain."""
    rr25: float
    bf25: float
    iv_call_25d: float
    iv_put_25d: float
    iv_atm: float
    regime: SkewRegime
    label_vi: str
    bias_pct: float


def _interp_iv_at_delta(deltas: np.ndarray, ivs: np.ndarray, target_delta: float) -> float:
    """Linear interpolation of IV at a target delta."""
    if len(deltas) == 0:
        raise ValueError("Empty delta array for interpolation")
    order = np.argsort(deltas)
    d_sorted, iv_sorted = deltas[order], ivs[order]
    target_clamped = float(np.clip(target_delta, d_sorted[0], d_sorted[-1]))
    return float(np.interp(target_clamped, d_sorted, iv_sorted))


def extract_rr_bf(
    chain: pd.DataFrame,
    tau: float = 0.005,
    atm_strike: Optional[float] = None,
) -> SkewMetrics:
    """Extracts 25-Delta Risk Reversal (RR25) and Butterfly (BF25) for Nasdaq options."""
    df = chain.copy()
    if "callDelta" not in df.columns or "putDelta" not in df.columns:
        raise ValueError("DataFrame missing required callDelta or putDelta columns")

    valid_calls = df[(df["callIV"] > 0.01) & (df["callDelta"] > 0.0)]
    valid_puts = df[(df["putIV"] > 0.01) & (df["putDelta"] < 0.0)]

    if len(valid_calls) < 2 or len(valid_puts) < 2:
        median_iv = float(df["callIV"][df["callIV"] > 0].median()) if (df["callIV"] > 0).any() else 0.22
        baseline_bf25 = max(0.015, round(median_iv * 0.08, 4))
        return SkewMetrics(
            rr25=0.0,
            bf25=baseline_bf25,
            iv_call_25d=median_iv + baseline_bf25,
            iv_put_25d=median_iv + baseline_bf25,
            iv_atm=median_iv,
            regime=SkewRegime.NEUTRAL_SKEW,
            label_vi="CÂN BẰNG (NEUTRAL SKEW)",
            bias_pct=0.0,
        )

    iv_c25 = _interp_iv_at_delta(valid_calls["callDelta"].to_numpy(), valid_calls["callIV"].to_numpy(), 0.25)
    iv_p25 = _interp_iv_at_delta(valid_puts["putDelta"].to_numpy(), valid_puts["putIV"].to_numpy(), -0.25)

    if atm_strike is None:
        atm_strike = float(df["strike"].median())
    idx_atm = (df["strike"] - atm_strike).abs().idxmin()
    c_iv_atm = df.loc[idx_atm, "callIV"]
    p_iv_atm = df.loc[idx_atm, "putIV"]
    valid_all_iv = pd.concat([valid_calls["callIV"], valid_puts["putIV"]])
    if c_iv_atm > 0.05 and p_iv_atm > 0.05:
        iv_atm = float((c_iv_atm + p_iv_atm) / 2.0)
    elif c_iv_atm > 0.05:
        iv_atm = float(c_iv_atm)
    elif p_iv_atm > 0.05:
        iv_atm = float(p_iv_atm)
    elif not valid_all_iv.empty:
        avg_wings = 0.5 * (iv_c25 + iv_p25)
        median_iv = float(valid_all_iv.median())
        iv_atm = float(min(median_iv, max(0.10, avg_wings - 0.015)))
    else:
        iv_atm = 0.22

    rr25 = iv_c25 - iv_p25
    bf25 = max(0.005, 0.5 * (iv_c25 + iv_p25) - iv_atm)

    if rr25 > tau:
        regime = SkewRegime.BULLISH_CALL_SKEW
        label_vi = "BULLISH CALL SKEW (DÒNG TIỀN FOMO MUA CALL PHÁ ĐỈNH)"
    elif rr25 < -tau:
        regime = SkewRegime.BEARISH_PUT_SKEW
        label_vi = "DEFENSIVE PUT SKEW (QUỸ MUA PUT PHÒNG HỘ SẬP CHỈ SỐ)"
    else:
        regime = SkewRegime.NEUTRAL_SKEW
        label_vi = "CÂN BẰNG (NEUTRAL SKEW)"

    bias_pct = float(np.clip(rr25 / 0.04 * 100.0, -100.0, 100.0))

    return SkewMetrics(
        rr25=round(rr25, 4),
        bf25=round(bf25, 4),
        iv_call_25d=round(iv_c25, 4),
        iv_put_25d=round(iv_p25, 4),
        iv_atm=round(iv_atm, 4),
        regime=regime,
        label_vi=label_vi,
        bias_pct=round(bias_pct, 1),
    )


NQ_POINT_VALUE: Final[float] = 20.0
MNQ_POINT_VALUE: Final[float] = 2.0
MAX_CONTRACTS_MNQ: Final[int] = 20


@dataclass(frozen=True, slots=True)
class SizingResult:
    """Output of quantitative position sizing calculation for Nasdaq."""
    recommended_lots: float     # Contracts (MNQ or CFD lots equivalent)
    recommended_mnq: int        # Integer Micro E-mini MNQ contracts ($2/pt)
    recommended_nq: int         # Integer E-mini NQ contracts ($20/pt)
    base_lots: float
    risk_usd: float
    regime_multiplier: float
    account_equity: float
    risk_pct: float
    sl_pts: float
    regime_note: str


def size_nq_contracts(
    equity_usd: float = 10000.0,
    risk_pct: float = 1.0,
    sl_pts: float = 25.0,
    gex_regime: str = "LONG_GAMMA",
    point_value: float = MNQ_POINT_VALUE,
    max_contracts: int = MAX_CONTRACTS_MNQ,
) -> SizingResult:
    """Calculates volatility-targeted contract sizing for MNQ ($2/pt) / NQ ($20/pt)."""
    if sl_pts <= 0:
        sl_pts = 25.0

    risk_budget_usd = equity_usd * (risk_pct / 100.0)
    pv = max(0.1, float(point_value))
    base_contracts = risk_budget_usd / (pv * sl_pts)

    reg_upper = gex_regime.upper()
    if "LONG" in reg_upper or "POSITIVE" in reg_upper:
        kappa = 1.00
        regime_note = "Long Gamma (Chuẩn 100% Vol Budget)"
    elif "SHORT" in reg_upper or "NEGATIVE" in reg_upper:
        kappa = 0.50
        regime_note = "Short Gamma (Giảm 50% Vol Bảo Vệ Vốn)"
    else:
        kappa = 0.75
        regime_note = "Neutral Gamma (75% Vol Baseline)"

    raw_contracts = min(base_contracts * kappa, float(max_contracts))
    mnq_count = max(1, int(math.floor(raw_contracts))) if pv <= 2.5 else max(1, int(math.floor(raw_contracts * (pv / MNQ_POINT_VALUE))))
    nq_count = int(math.floor((risk_budget_usd * kappa) / (NQ_POINT_VALUE * sl_pts)))
    actual_risk_usd = round(mnq_count * MNQ_POINT_VALUE * sl_pts, 2)

    return SizingResult(
        recommended_lots=round(float(mnq_count) * 0.1, 2),
        recommended_mnq=mnq_count,
        recommended_nq=nq_count,
        base_lots=round(base_contracts, 2),
        risk_usd=actual_risk_usd,
        regime_multiplier=kappa,
        account_equity=equity_usd,
        risk_pct=risk_pct,
        sl_pts=sl_pts,
        regime_note=regime_note,
    )


@dataclass(frozen=True, slots=True)
class CTAConfluence:
    """Detects confluence between Dealer Walls and algorithmic CTA Breakout levels."""
    h20: float
    l20: float
    is_call_wall_confluent: bool
    is_put_wall_confluent: bool
    confluence_badge: str
    confluence_desc: str


def detect_cta_confluence(
    candles: list[dict],
    call_wall: float,
    put_wall: float,
    tolerance_pts: float = 75.0,
) -> Optional[CTAConfluence]:
    """Identifies confluence between Dealer Walls and 20-bar Donchian CTA triggers."""
    if not candles or len(candles) < 5:
        return None
    sample = candles[-20:]
    h20 = max(float(c.get("high", 0.0) or 0.0) for c in sample)
    l20 = min(float(c.get("low", 0.0) or 0.0) for c in sample if float(c.get("low", 0.0) or 0.0) > 0)
    if h20 <= 0 or l20 <= 0:
        return None

    cw_conf = abs(h20 - call_wall) <= tolerance_pts
    pw_conf = abs(l20 - put_wall) <= tolerance_pts

    if cw_conf and pw_conf:
        badge = "⚡ DOUBLE CTA CONFLUENCE"
        desc = f"Cả đỉnh H20 ({h20:,.0f}) & đáy L20 ({l20:,.0f}) trùng Wall Dealer"
    elif cw_conf:
        badge = f"⚡ CTA UPPER CONFLUENCE (H20≈CW {h20:,.0f})"
        desc = f"Đỉnh Donchian H20 ({h20:,.0f}) hợp lưu Call Wall ({call_wall:,.0f})"
    elif pw_conf:
        badge = f"⚡ CTA LOWER CONFLUENCE (L20≈PW {l20:,.0f})"
        desc = f"Đáy Donchian L20 ({l20:,.0f}) hợp lưu Put Wall ({put_wall:,.0f})"
    else:
        badge = "NO CTA CONFLUENCE"
        desc = f"H20: {h20:,.0f} | L20: {l20:,.0f} tách biệt với Wall"

    return CTAConfluence(
        h20=round(h20, 2),
        l20=round(l20, 2),
        is_call_wall_confluent=cw_conf,
        is_put_wall_confluent=pw_conf,
        confluence_badge=badge,
        confluence_desc=desc,
    )


@dataclass(frozen=True, slots=True)
class VRPMetrics:
    """Volatility Risk Premium (IV vs Realized Volatility) for Nasdaq."""
    iv_atm_pct: float
    rv_pct: float
    vrp_spread_pct: float
    vrp_regime: str
    vrp_label: str


def compute_vrp_metrics(candles: list[dict], iv_atm: float) -> VRPMetrics:
    """Compares ATM Implied Volatility (^VXN / Options IV) vs Realized Volatility (RV)."""
    iv_pct = round(float(iv_atm * 100.0 if iv_atm < 1.5 else iv_atm), 2)
    closes = [float(c.get("close", 0.0) or 0.0) for c in (candles or []) if float(c.get("close", 0.0) or 0.0) > 0]
    if len(closes) >= 10:
        rets = np.diff(np.log(np.asarray(closes, dtype=float)))
        # Annualize 1m/5m bars heuristically to 252 trading days * 390 min (or ~78 5m bars)
        bar_sec = 60
        if len(candles) >= 2 and candles[-1].get("time") and candles[-2].get("time"):
            dt_s = abs(int(candles[-1]["time"]) - int(candles[-2]["time"]))
            if dt_s >= 240:
                bar_sec = dt_s
        bars_per_year = 252.0 * max(1.0, (23.0 * 3600.0) / bar_sec)
        rv_pct = round(float(np.std(rets) * math.sqrt(bars_per_year) * 100.0), 2)
        rv_pct = max(5.0, min(120.0, rv_pct))
    else:
        rv_pct = round(iv_pct * 0.85, 2)

    spread = round(iv_pct - rv_pct, 2)
    if spread >= 4.0:
        regime = "HIGH_VRP_FADE"
        label = f"🟢 VRP DƯƠNG (+{spread:.1f}v | IV {iv_pct:.1f}% > RV {rv_pct:.1f}%) — ƯU TIÊN FADE"
    elif spread <= -3.0:
        regime = "NEGATIVE_VRP_EXPANSION"
        label = f"🔴 VRP ÂM ({spread:.1f}v | RV {rv_pct:.1f}% > IV {iv_pct:.1f}%) — BÙNG NỔ BIẾN ĐỘNG"
    else:
        regime = "NEUTRAL_VRP"
        label = f"⚖️ VRP CÂN BẰNG ({spread:+.1f}v | IV {iv_pct:.1f}% vs RV {rv_pct:.1f}%)"

    return VRPMetrics(
        iv_atm_pct=iv_pct,
        rv_pct=rv_pct,
        vrp_spread_pct=spread,
        vrp_regime=regime,
        vrp_label=label,
    )


@dataclass(frozen=True, slots=True)
class InformedTraderRegime:
    """Bayesian conviction & VPIN-gated informed trader execution badge."""
    bayesian_conviction_rho: float
    kelly_fraction_mult: float
    informed_action_badge: str
    informed_action_color: str


def evaluate_informed_trader_regime(
    vpin_pct: float,
    total_net_gex: float,
    dealer_hedge_flow: float = 0.0,
) -> InformedTraderRegime:
    """Computes Bayesian conviction score and action safety badge from VPIN + GEX."""
    vpin_norm = float(np.clip(vpin_pct / 100.0, 0.05, 0.99))
    rho = round(float(np.clip(0.85 - 0.70 * vpin_norm, 0.10, 0.90)), 2)

    if vpin_pct >= 65.0:
        return InformedTraderRegime(
            bayesian_conviction_rho=rho,
            kelly_fraction_mult=0.25,
            informed_action_badge=f"🚨 VPIN ĐỘC HẠI ({vpin_pct:.1f}% >= 65%) — CẤM ĐẶT LIMIT CHẶN TÀU",
            informed_action_color="#F87171",
        )
    if total_net_gex < -10.0 and vpin_pct >= 45.0:
        return InformedTraderRegime(
            bayesian_conviction_rho=rho,
            kelly_fraction_mult=0.50,
            informed_action_badge="⚠️ SHORT GAMMA + LỆCH FLOW — GIẢM SIZE / CHỈ ĐÁNH BREAKOUT",
            informed_action_color="#FACC15",
        )
    return InformedTraderRegime(
        bayesian_conviction_rho=rho,
        kelly_fraction_mult=1.0 if total_net_gex >= 0 else 0.75,
        informed_action_badge="🟢 AN TOÀN ĐÁNH ĐẢO CHIỀU TẠI WALL (VPIN THẤP)",
        informed_action_color="#4ADE80",
    )
