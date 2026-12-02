"""Neiro-NQ-Quant Level State Engine & Air Pocket Detector.

Implements:
- State Machine: DORMANT -> TESTING -> ABSORPTION_DEFENDED / SLICED_VACUUM_RUN
- Air Pocket Detection: Identifies low-liquidity strike corridors
- Major Wall Finder: Finds true structural defense clusters in Nasdaq NQ points
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal
import numpy as np
import pandas as pd


class LevelState(str, Enum):
    DORMANT = "DORMANT"
    TESTING = "TESTING"
    ABSORPTION_DEFENDED = "ABSORPTION_DEFENDED"
    SLICED_VACUUM_RUN = "SLICED_VACUUM_RUN"
    WALL_DEFENDED = "WALL_DEFENDED"


@dataclass(frozen=True, slots=True)
class AirPocketZone:
    """Represents a low-liquidity air pocket between two structural walls."""
    start_strike: float
    end_strike: float
    gap_size: float
    avg_oi: float
    avg_volume: float
    direction: Literal["DOWN", "UP"] = "DOWN"


@dataclass(frozen=True, slots=True)
class LevelEvaluation:
    """Evaluated state and tactical directive for a specific level."""
    level_name: str
    strike: float
    state: LevelState
    distance_pts: float
    net_gex_at_strike: float
    is_air_pocket_adjacent: bool
    vacuum_target: float | None = None
    recommended_action: str = ""
    entry_trigger: str = ""
    hard_sl: float = 0.0
    take_profit: float = 0.0
    notes: str = ""


def find_next_major_wall(
    df: pd.DataFrame,
    current_strike: float,
    direction: Literal["DOWN", "UP"] = "DOWN",
    oi_percentile: float = 65.0,
    min_distance: float = 50.0,
) -> tuple[float, int]:
    """Finds the next substantial defense strike with high Open Interest / Volume for Nasdaq."""
    if df.empty or "strike" not in df.columns:
        fallback = current_strike - 100.0 if direction == "DOWN" else current_strike + 100.0
        return fallback, 0

    work_df = df.copy()
    if "total_oi" not in work_df.columns:
        work_df["total_oi"] = work_df["callOpenInterest"].fillna(0) + work_df["putOpenInterest"].fillna(0)

    local_active = work_df[abs(work_df["strike"] - current_strike) <= 600.0]
    if len(local_active) < 3:
        local_active = work_df

    side_oi_col = "putOpenInterest" if direction == "DOWN" else "callOpenInterest"
    if side_oi_col not in work_df.columns:
        side_oi_col = "total_oi"

    if direction == "DOWN":
        candidates = local_active[local_active["strike"] < current_strike].sort_values("strike", ascending=False)
    else:
        candidates = local_active[local_active["strike"] > current_strike].sort_values("strike", ascending=True)

    if candidates.empty:
        if direction == "DOWN":
            candidates = work_df[work_df["strike"] < current_strike].sort_values("strike", ascending=False)
        else:
            candidates = work_df[work_df["strike"] > current_strike].sort_values("strike", ascending=True)

    if candidates.empty:
        fallback = current_strike - 100.0 if direction == "DOWN" else current_strike + 100.0
        return fallback, 0

    local_threshold = float(local_active[side_oi_col].quantile(oi_percentile / 100.0))
    first_neighbor_oi = float(candidates.iloc[0][side_oi_col])

    for i in range(len(candidates)):
        row = candidates.iloc[i]
        s = float(row["strike"])
        oi = float(row[side_oi_col])
        dist = abs(s - current_strike)
        if oi >= local_threshold and (dist >= min_distance or oi > first_neighbor_oi * 1.25):
            return s, int(row["total_oi"])

    best = candidates.sort_values(side_oi_col, ascending=False).iloc[0]
    return float(best["strike"]), int(best["total_oi"])


def detect_strike_air_pockets(
    df: pd.DataFrame,
    start_strike: float,
    end_strike: float,
    threshold_ratio: float = 0.40,
    baseline_mean_oi: float | None = None,
) -> list[AirPocketZone]:
    """Detects air pocket zones between start_strike and end_strike where total OI < threshold_ratio * mean_oi."""
    if df.empty or "strike" not in df.columns:
        return []

    lo, hi = min(start_strike, end_strike), max(start_strike, end_strike)
    direction: Literal["DOWN", "UP"] = "DOWN" if start_strike > end_strike else "UP"

    sub = df[(df["strike"] >= lo) & (df["strike"] <= hi)].sort_values("strike")
    if len(sub) < 2:
        return []

    total_oi = (sub["callOpenInterest"].fillna(0) + sub["putOpenInterest"].fillna(0)).values
    total_vol = (
        (sub["callVolume"].fillna(0) + sub["putVolume"].fillna(0)).values
        if "callVolume" in sub.columns and "putVolume" in sub.columns
        else np.zeros(len(sub))
    )
    strikes = sub["strike"].values

    if baseline_mean_oi is not None and baseline_mean_oi > 0:
        mean_activity = float(baseline_mean_oi)
        activity_values = total_oi
    else:
        if "callOpenInterest" in df.columns and "putOpenInterest" in df.columns:
            all_oi = (df["callOpenInterest"].fillna(0) + df["putOpenInterest"].fillna(0)).values
            mean_oi = float(np.mean(all_oi)) if len(all_oi) > 0 and np.sum(all_oi) > 0 else 0.0
        else:
            mean_oi = float(np.mean(total_oi)) if len(total_oi) > 0 and np.sum(total_oi) > 0 else 0.0

        if mean_oi > 0:
            mean_activity = mean_oi
            activity_values = total_oi
        else:
            if "callVolume" in df.columns and "putVolume" in df.columns:
                all_vol = (df["callVolume"].fillna(0) + df["putVolume"].fillna(0)).values
                mean_vol = float(np.mean(all_vol)) if len(all_vol) > 0 else 0.0
            else:
                mean_vol = float(np.mean(total_vol)) if len(total_vol) > 0 else 0.0
            mean_activity = mean_vol
            activity_values = total_vol

    if mean_activity <= 0:
        return []

    threshold = mean_activity * threshold_ratio
    pockets: list[AirPocketZone] = []
    in_pocket = False
    p_start = 0.0
    pocket_ois: list[float] = []
    pocket_vols: list[float] = []

    for s, act, oi, vol in zip(strikes, activity_values, total_oi, total_vol):
        if act < threshold:
            if not in_pocket:
                in_pocket = True
                p_start = float(s)
            pocket_ois.append(float(oi))
            pocket_vols.append(float(vol))
        else:
            if in_pocket:
                in_pocket = False
                pockets.append(AirPocketZone(
                    start_strike=p_start,
                    end_strike=float(s),
                    gap_size=float(abs(float(s) - p_start)),
                    avg_oi=float(np.mean(pocket_ois)) if pocket_ois else 0.0,
                    avg_volume=float(np.mean(pocket_vols)) if pocket_vols else 0.0,
                    direction=direction,
                ))
                pocket_ois = []
                pocket_vols = []

    if in_pocket and len(pocket_ois) > 0:
        end_s = float(strikes[-1])
        pockets.append(AirPocketZone(
            start_strike=p_start,
            end_strike=end_s,
            gap_size=float(abs(end_s - p_start)),
            avg_oi=float(np.mean(pocket_ois)),
            avg_volume=float(np.mean(pocket_vols)),
            direction=direction,
        ))

    return pockets


def evaluate_tactical_level_states(
    spot_price: float,
    df: pd.DataFrame,
    meta: dict[str, Any],
    slice_buffer: float = 12.0,
    testing_range: float = 20.0,
    dormant_distance: float = 60.0,
) -> list[LevelEvaluation]:
    """Applies the Level State Machine to all primary tactical Nasdaq levels."""
    evaluations: list[LevelEvaluation] = []
    atm_pivot = float(meta.get("atm_strike", spot_price))
    call_wall = float(meta.get("call_wall", atm_pivot + 200.0))
    put_wall = float(meta.get("put_wall", atm_pivot - 200.0))
    total_gex = float(meta.get("total_net_gex", 0.0))
    is_short_gamma = total_gex < 0

    raw_strikes = df["strike"].dropna().values.astype(float) if "strike" in df.columns else np.array([atm_pivot])
    strikes = np.unique(np.sort(raw_strikes)) if len(raw_strikes) > 0 else np.array([atm_pivot])
    pos_diffs = np.diff(strikes)
    pos_diffs = pos_diffs[pos_diffs > 0]
    step = float(pos_diffs.min()) if len(pos_diffs) > 0 else 50.0

    atr_5m = max(8.0, min(80.0, float(meta.get("atr_5m", 22.0) or 22.0)))
    sl_rev = max(20.0, round(1.4 * atr_5m, 2))
    sl_brk = max(20.0, round(1.5 * atr_5m, 2))

    strikes_above = strikes[strikes > spot_price]
    strike_above = float(strikes_above[0]) if len(strikes_above) > 0 else call_wall
    strikes_below = strikes[strikes <= spot_price]
    strike_below = float(strikes_below[-1]) if len(strikes_below) > 0 else put_wall

    key_levels = [
        ("Call Wall", call_wall, "RESISTANCE"),
        ("Cản Gần Nhất (Immediate Resistance)", strike_above, "RESISTANCE"),
        ("ATM Pivot", atm_pivot, "PIVOT"),
        ("Đệm Gần Nhất (Immediate Support)", strike_below, "SUPPORT"),
        ("Major Put Wall", put_wall, "SUPPORT"),
    ]

    seen_strikes = set()
    for name, lvl, role in key_levels:
        if round(lvl, 2) in seen_strikes:
            continue
        seen_strikes.add(round(lvl, 2))
        dist = abs(spot_price - lvl)

        match_row = df[abs(df["strike"] - lvl) < 1.0] if not df.empty else pd.DataFrame()
        net_gex_k = float(match_row["netGEX"].iloc[0]) if (not match_row.empty and "netGEX" in match_row.columns) else 0.0

        dir_search: Literal["DOWN", "UP"] = "UP" if role == "RESISTANCE" else "DOWN"
        target_wall, _ = find_next_major_wall(df, lvl, direction=dir_search)
        pockets = detect_strike_air_pockets(df, lvl, target_wall)
        has_pocket = len(pockets) > 0

        if dist > dormant_distance:
            state = LevelState.DORMANT
            action = "MONITORING"
            trigger = f"Cách {dist:.1f} pts NQ"
            sl = lvl + sl_rev if role == "RESISTANCE" else lvl - sl_rev
            tp = target_wall
            notes = "Ngoài vùng kích hoạt."
        elif dist > testing_range:
            state = LevelState.TESTING
            action = "WAIT_CONFIRMATION"
            trigger = f"Tiếp cận {lvl:,.0f} (±{testing_range:.0f} pts)"
            sl = lvl + sl_rev if role == "RESISTANCE" else lvl - sl_rev
            tp = atm_pivot
            notes = "Chờ nến M5 xác nhận."
        elif is_short_gamma and has_pocket:
            state = LevelState.SLICED_VACUUM_RUN
            action = "BREAKOUT_RUNNER"
            trigger = f"Phá vỡ {lvl:,.0f} qua Air Pocket -> {target_wall:,.0f}"
            sl = lvl - sl_brk if role == "RESISTANCE" else lvl + sl_brk
            tp = target_wall
            notes = "Short Gamma + Air Pocket! Cấm chặn đầu."
        else:
            state = LevelState.ABSORPTION_DEFENDED
            action = "FADE_REVERSAL"
            trigger = f"Fade tại {lvl:,.0f}"
            sl = lvl + sl_rev if role == "RESISTANCE" else lvl - sl_rev
            tp = atm_pivot
            notes = "MM hấp thụ bảo vệ Wall."

        evaluations.append(LevelEvaluation(
            level_name=name,
            strike=round(lvl, 2),
            state=state,
            distance_pts=round(dist, 2),
            net_gex_at_strike=round(net_gex_k, 2),
            is_air_pocket_adjacent=has_pocket,
            vacuum_target=round(target_wall, 2) if has_pocket else None,
            recommended_action=action,
            entry_trigger=trigger,
            hard_sl=round(sl, 2),
            take_profit=round(tp, 2),
            notes=notes,
        ))
    return evaluations
