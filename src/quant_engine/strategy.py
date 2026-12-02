"""src/quant_engine/strategy.py

Institutional-Grade Options Flow Strategy & Tactical Intraday Matrix for E-mini Nasdaq (NQ / MNQ).
Synchronized with Gold-Quant v4.0 architecture and calibrated in Nasdaq NQ index points:
  - Put-Call Parity Implied Forward
  - Brenner-Subrahmanyam Expected Move (1-Sigma = Straddle / 0.7979)
  - ATR M5 bounded [8.0, 80.0] pts NQ, Hard SL >= 20.0 pts NQ
  - Precomputed Squeeze Ladder (O(1) lookup)
  - KHỐI 6 4-Scenario Intraday Matrix (Squeeze, Fade, Rebound, Breakdown)
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Literal, Optional, Tuple

import numpy as np

from .level_state import AirPocketZone, detect_strike_air_pockets

DEFAULT_RISK_FREE_RATE: float = 0.045
MIN_T_YEARS: float = 1.0 / (365.0 * 1440.0)
BRENNER_SUBRAHMANYAM_K: float = 0.7979
GAMMA_TRIGGER_OFFSET: float = 15.0   # NQ index points
NQ_STOP_LOSS_DEFAULT: float = 25.0   # NQ index points
NEWS_BLACKOUT_MINUTES: int = 5


@dataclass(frozen=True, slots=True)
class OptionQuote:
    """Single option contract snapshot."""
    strike: float
    call_mid: float
    put_mid: float
    call_oi: float
    put_oi: float
    call_gamma: float = 0.0
    put_gamma: float = 0.0
    call_iv: float = 0.0
    put_iv: float = 0.0

    @property
    def total_oi(self) -> float:
        return self.call_oi + self.put_oi

    @property
    def net_gex(self) -> float:
        return (self.call_gamma * self.call_oi - self.put_gamma * self.put_oi) * 20.0


@dataclass(frozen=True, slots=True)
class MarketSnapshot:
    """Full option chain + spot + macro context."""
    spot: float
    dte_days: float
    quotes: Tuple[OptionQuote, ...]
    risk_free_rate: float = DEFAULT_RISK_FREE_RATE
    atr_m5: Optional[float] = None
    high_impact_news_utc: Tuple[datetime, ...] = field(default_factory=tuple)
    now_utc: Optional[datetime] = None

    @property
    def T(self) -> float:
        return max(MIN_T_YEARS, self.dte_days / 365.0)


@dataclass(frozen=True, slots=True)
class TradeSignal:
    """Actionable trade signal with full risk context."""
    action: Literal["BUY", "SELL", "HOLD", "PROHIBITED"]
    strategy: str
    entry: float
    stop_loss: float
    take_profit: float
    risk_reward: float
    rationale: str
    prohibitions: Tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class GammaLevels:
    """Key gamma-derived price levels."""
    s_implied: float
    call_wall_spot: float
    put_wall_spot: float
    total_net_gex: float
    gamma_regime: Literal["LONG_GAMMA", "SHORT_GAMMA", "NEUTRAL"]
    squeeze_trigger: float
    waterfall_trigger: float


@dataclass(frozen=True, slots=True)
class ExpectedMove:
    """Brenner-Subrahmanyam expected move bands."""
    straddle: float
    expected_move: float
    sigma_1_move: float
    upper_1s: float
    lower_1s: float
    upper_085s: float
    lower_085s: float


def compute_implied_spot(
    k_atm: float,
    call_mid: float,
    put_mid: float,
    r: float = DEFAULT_RISK_FREE_RATE,
    T: float = MIN_T_YEARS,
) -> float:
    """Put-Call Parity for European options on futures (Black-76)."""
    return k_atm + math.exp(r * max(MIN_T_YEARS, T)) * (call_mid - put_mid)


def compute_expected_move(s_implied: float, call_mid: float, put_mid: float) -> ExpectedMove:
    """Brenner-Subrahmanyam (1988) 1-Sigma and 0.85-Sigma expected move bands."""
    straddle = call_mid + put_mid
    sigma_1_move = straddle / BRENNER_SUBRAHMANYAM_K
    return ExpectedMove(
        straddle=straddle,
        expected_move=straddle,
        sigma_1_move=sigma_1_move,
        upper_1s=s_implied + sigma_1_move,
        lower_1s=s_implied - sigma_1_move,
        upper_085s=s_implied + 0.85 * straddle,
        lower_085s=s_implied - 0.85 * straddle,
    )


def compute_gamma_levels(snapshot: MarketSnapshot, atm_strike: Optional[float] = None) -> GammaLevels:
    """Compute OTM gamma walls and squeeze/waterfall triggers for Nasdaq."""
    quotes = snapshot.quotes
    if not quotes:
        raise ValueError("Empty option chain")
    if atm_strike is None:
        atm_strike = min(quotes, key=lambda q: abs(q.strike - snapshot.spot)).strike
    atm_quote = min(quotes, key=lambda q: abs(q.strike - atm_strike))
    s_implied = compute_implied_spot(atm_quote.strike, atm_quote.call_mid, atm_quote.put_mid, snapshot.risk_free_rate, snapshot.T)

    otm_calls = [q for q in quotes if q.strike >= snapshot.spot and q.call_oi > 0]
    call_wall = max(otm_calls, key=lambda q: q.call_oi) if otm_calls else max(quotes, key=lambda q: q.call_oi)
    otm_puts = [q for q in quotes if q.strike <= snapshot.spot and q.put_oi > 0]
    put_wall = max(otm_puts, key=lambda q: q.put_oi) if otm_puts else max(quotes, key=lambda q: q.put_oi)

    total_net_gex = sum(q.net_gex for q in quotes)
    regime: Literal["LONG_GAMMA", "SHORT_GAMMA", "NEUTRAL"] = "LONG_GAMMA" if total_net_gex > 0 else ("SHORT_GAMMA" if total_net_gex < 0 else "NEUTRAL")
    return GammaLevels(
        s_implied=s_implied,
        call_wall_spot=call_wall.strike,
        put_wall_spot=put_wall.strike,
        total_net_gex=total_net_gex,
        gamma_regime=regime,
        squeeze_trigger=call_wall.strike + GAMMA_TRIGGER_OFFSET,
        waterfall_trigger=put_wall.strike - GAMMA_TRIGGER_OFFSET,
    )


@dataclass(frozen=True, slots=True)
class PrecomputedSqueezeLevel:
    strike: float
    squeeze_trigger: float
    squeeze_tp: float
    squeeze_sl: float
    waterfall_trigger: float
    waterfall_tp: float
    waterfall_sl: float
    regime: str
    is_call_wall: bool
    is_put_wall: bool


def precompute_squeeze_ladder(
    strikes: list[float] | np.ndarray,
    call_wall: float = 0.0,
    put_wall: float = 0.0,
    net_gex_by_strike: dict[float, float] | None = None,
    air_pockets: list[dict[str, Any]] | tuple | None = None,
) -> dict[float, PrecomputedSqueezeLevel]:
    """Pre-computes invariant Squeeze triggers and TP targets across all Nasdaq strikes."""
    sorted_k = sorted(list(set(float(k) for k in strikes if k > 0)))
    if not sorted_k:
        return {}

    gex_map = net_gex_by_strike or {}
    pocket_ranges = []
    if air_pockets:
        for p in air_pockets:
            if isinstance(p, dict):
                pocket_ranges.append((float(p.get("from", 0.0)), float(p.get("to", 0.0))))
            elif hasattr(p, "start_strike") and hasattr(p, "end_strike"):
                pocket_ranges.append((float(p.start_strike), float(p.end_strike)))

    ladder: dict[float, PrecomputedSqueezeLevel] = {}
    n = len(sorted_k)
    for i, k in enumerate(sorted_k):
        next_k = sorted_k[i + 1] if i + 1 < n else k + 50.0
        prev_k = sorted_k[i - 1] if i - 1 >= 0 else k - 50.0
        step_up = max(10.0, next_k - k)
        step_down = max(10.0, k - prev_k)

        sq_brk = max(10.0, min(step_up * 0.25, 20.0))
        sq_trig = round(k + sq_brk, 2)
        sq_sl = round(sq_trig - max(20.0, sq_brk + 12.0), 2)
        tp_target = next_k - 5.0
        for p_from, p_to in pocket_ranges:
            if min(p_from, p_to) <= next_k <= max(p_from, p_to):
                tp_target = max(tp_target, max(p_from, p_to))
                break
        sq_tp = round(max(sq_trig + 15.0, tp_target), 2)

        wf_brk = max(10.0, min(step_down * 0.25, 20.0))
        wf_trig = round(k - wf_brk, 2)
        wf_sl = round(wf_trig + max(20.0, wf_brk + 12.0), 2)
        wf_target = prev_k + 5.0
        for p_from, p_to in pocket_ranges:
            if min(p_from, p_to) <= prev_k <= max(p_from, p_to):
                wf_target = min(wf_target, min(p_from, p_to))
                break
        wf_tp = round(min(wf_trig - 15.0, wf_target), 2)

        k_gex = gex_map.get(k, 0.0)
        regime = "SHORT_GAMMA_ACCELERATOR" if k_gex < -1.0 else ("LONG_GAMMA_DAMPER" if k_gex > 1.0 else "NEUTRAL")
        ladder[k] = PrecomputedSqueezeLevel(
            strike=k,
            squeeze_trigger=sq_trig,
            squeeze_tp=sq_tp,
            squeeze_sl=sq_sl,
            waterfall_trigger=wf_trig,
            waterfall_tp=wf_tp,
            waterfall_sl=wf_sl,
            regime=regime,
            is_call_wall=bool(abs(k - call_wall) < 5.0),
            is_put_wall=bool(abs(k - put_wall) < 5.0),
        )
    return ladder


def lookup_precomputed_squeeze(
    ladder: dict[float, PrecomputedSqueezeLevel],
    spot: float,
) -> tuple[PrecomputedSqueezeLevel | None, PrecomputedSqueezeLevel | None]:
    """O(log N) lookup of immediate strike above and below spot."""
    if not ladder:
        return None, None
    sorted_k = sorted(ladder.keys())
    idx = bisect.bisect_right(sorted_k, spot)
    level_below = ladder[sorted_k[idx - 1]] if idx > 0 else ladder[sorted_k[0]]
    level_above = ladder[sorted_k[idx]] if idx < len(sorted_k) else ladder[sorted_k[-1]]
    return level_above, level_below


def compute_m5_equivalent_atr(m5_tape: Optional[dict] = None, default_atr: float = 22.0) -> float:
    """Estimate Nasdaq M5-equivalent bar range ATR (bounded [8.0, 80.0] pts NQ)."""
    if not isinstance(m5_tape, dict):
        return default_atr
    tf_map = m5_tape.get("tf_candles") or {}
    bars_5m = tf_map.get("5m") or []
    if len(bars_5m) >= 6:
        sample = bars_5m[-14:]
        scale = 1.0
    else:
        candles = m5_tape.get("chart_candles") or m5_tape.get("candles") or []
        if not candles:
            return default_atr
        sample = candles[-14:]
        bar_sec = int(m5_tape.get("bar_seconds", 300) or 300)
        scale = 2.2 if bar_sec <= 90 else 1.0

    ranges = [
        max(0.0, float(b.get("high", 0.0)) - float(b.get("low", 0.0)))
        for b in sample
        if b.get("high") is not None and b.get("low") is not None
    ]
    if not ranges:
        return default_atr
    raw_atr = (sum(ranges) / len(ranges)) * scale
    return round(max(8.0, min(80.0, raw_atr)), 2)


def _r2(v: float) -> float:
    sign = -1.0 if v < 0 else 1.0
    av = abs(v) * 100.0
    fl = math.floor(av)
    if (av - fl) == 0.5:
        return sign * ((fl if int(fl) % 2 == 0 else fl + 1) / 100.0)
    return sign * (math.floor(av + 0.5) / 100.0)


def _format_gate_meta(active: bool, is_breakout: bool, reason: str) -> tuple[str, str]:
    if active:
        return "[KÍCH HOẠT]", reason
    return ("[CHỜ XÁC NHẬN]" if is_breakout else "[TẠM KHÓA]"), reason


def compute_tactical_intraday_matrix(
    *,
    spot: float,
    strike_above: float,
    next_above: float,
    strike_below: float,
    next_below: float,
    step: float,
    call_wall: float,
    put_wall: float,
    zero_gamma: Optional[float],
    major_up_wall: float,
    major_down_wall: float,
    has_up_air_pocket: bool,
    has_down_air_pocket: bool,
    regime: str,
    vpin_pct: float = 32.0,
    call_wall_siege: float = 0.0,
    put_wall_siege: float = 0.0,
    session_tag: str = "NY_COMEX_DEEP",
    atr_5m: float = 22.0,
) -> dict[str, dict[str, Any]]:
    """Compute stop-hunt-resistant Entry/SL/TP and Gamma-aligned execution gates for Nasdaq KHỐI 6."""
    atr5 = max(8.0, min(80.0, float(atr_5m)))
    brk_off = max(12.0, _r2(0.65 * atr5))
    sl_brk = max(20.0, _r2(1.4 * atr5), _r2(brk_off + 10.0))
    sl_rev = max(20.0, _r2(1.3 * atr5))
    front_run_tp = 5.0

    norm_reg = str(regime or "NEUTRAL").upper()
    is_long_gamma = "LONG" in norm_reg or "POSITIVE" in norm_reg
    is_short_gamma = "SHORT" in norm_reg or "NEGATIVE" in norm_reg
    z_flip = float(zero_gamma) if (zero_gamma is not None and float(zero_gamma) > 0) else float(spot)
    above_zg = float(spot) >= z_flip
    below_zg = float(spot) < z_flip
    session_open = str(session_tag or "").upper() != "GLOBEX_CLOSED"
    near_put_wall = (float(put_wall) > 0) and (abs(float(strike_below) - float(put_wall)) <= max(float(step), 50.0))

    # 1. BUY Squeeze
    entry_squeeze = _r2(strike_above + brk_off)
    sl_squeeze = _r2(entry_squeeze - sl_brk)
    raw_sq_tp = (major_up_wall - front_run_tp) if has_up_air_pocket else (next_above - front_run_tp)
    tp_squeeze = _r2(min(max(entry_squeeze + 25.0, raw_sq_tp), entry_squeeze + 1.6 * sl_brk))
    sq_active = session_open and is_short_gamma and bool(has_up_air_pocket) and (float(vpin_pct) >= 55.0 or float(call_wall_siege) >= 0.25)
    sq_reason = "SHORT_GAMMA + Air Pocket + Áp lực phá trần" if sq_active else ("GLOBEX ĐÓNG CỬA" if not session_open else "Chờ SHORT_GAMMA + Air Pocket + VPIN/Siege")
    sq_badge, sq_reason = _format_gate_meta(sq_active, True, sq_reason)

    # 2. SELL Fade
    entry_fade = _r2(strike_above - 5.0)
    sl_fade = _r2(entry_fade + sl_rev)
    cand_fade_tp = min(float(spot), strike_below + front_run_tp) if strike_below < entry_fade - 15.0 else (entry_fade - 30.0)
    tp_fade = _r2(max(entry_fade - 55.0, min(entry_fade - 20.0, cand_fade_tp)))
    fade_active = session_open and (float(vpin_pct) < 58.0) and (is_long_gamma or above_zg)
    fade_reason = "MM LONG_GAMMA / Trên Zero Gamma + VPIN an toàn" if fade_active else ("GLOBEX ĐÓNG CỬA" if not session_open else ("VPIN CAO (>=58%)" if float(vpin_pct) >= 58.0 else "Dưới Zero Gamma (Cấm chặn tàu)"))
    fade_badge, fade_reason = _format_gate_meta(fade_active, False, fade_reason)

    # 3. BUY Rebound
    entry_rebound = _r2(strike_below + 5.0)
    sl_rebound = _r2(entry_rebound - sl_rev)
    tp_rebound = _r2(min(entry_rebound + 60.0, max(entry_rebound + 20.0, strike_above - front_run_tp)))
    reb_active = session_open and (float(vpin_pct) < 55.0) and (is_long_gamma or above_zg or near_put_wall)
    reb_reason = ("Gần Put Wall + VPIN an toàn" if near_put_wall else "MM LONG_GAMMA / Trên Zero Gamma") if reb_active else ("GLOBEX ĐÓNG CỬA" if not session_open else ("VPIN ĐỘC HẠI (>=55%)" if float(vpin_pct) >= 55.0 else "SHORT_GAMMA xa Put Wall (Tránh bắt dao)"))
    reb_badge, reb_reason = _format_gate_meta(reb_active, False, reb_reason)

    # 4. SELL Breakdown
    entry_breakdown = _r2(strike_below - brk_off)
    sl_breakdown = _r2(entry_breakdown + sl_brk)
    raw_bd_tp = (major_down_wall + front_run_tp) if has_down_air_pocket else (next_below + front_run_tp)
    tp_breakdown = _r2(max(min(entry_breakdown - 25.0, raw_bd_tp), entry_breakdown - 1.6 * sl_brk))
    bd_active = session_open and is_short_gamma and bool(has_down_air_pocket) and below_zg and (float(vpin_pct) >= 50.0 or float(put_wall_siege) >= 0.20)
    bd_reason = "SHORT_GAMMA dưới ZG + Air Pocket + Áp lực xả" if bd_active else ("GLOBEX ĐÓNG CỬA" if not session_open else "Chờ SHORT_GAMMA dưới ZG + Air Pocket + VPIN/Siege")
    bd_badge, bd_reason = _format_gate_meta(bd_active, True, bd_reason)

    return {
        "atr_5m": atr5,
        "squeeze": {"entry": entry_squeeze, "sl": sl_squeeze, "sl_dist": _r2(entry_squeeze - sl_squeeze), "tp": tp_squeeze, "tp_dist": _r2(tp_squeeze - entry_squeeze), "active": bool(sq_active), "status_badge": sq_badge, "gate_reason": sq_reason},
        "fade": {"entry": entry_fade, "sl": sl_fade, "sl_dist": _r2(sl_fade - entry_fade), "tp": tp_fade, "tp_dist": _r2(entry_fade - tp_fade), "active": bool(fade_active), "status_badge": fade_badge, "gate_reason": fade_reason},
        "rebound": {"entry": entry_rebound, "sl": sl_rebound, "sl_dist": _r2(entry_rebound - sl_rebound), "tp": tp_rebound, "tp_dist": _r2(tp_rebound - entry_rebound), "active": bool(reb_active), "status_badge": reb_badge, "gate_reason": reb_reason},
        "breakdown": {"entry": entry_breakdown, "sl": sl_breakdown, "sl_dist": _r2(sl_breakdown - entry_breakdown), "tp": tp_breakdown, "tp_dist": _r2(entry_breakdown - tp_breakdown), "active": bool(bd_active), "status_badge": bd_badge, "gate_reason": bd_reason},
    }
