"""src/quant_engine/dealer.py

CME E-mini Nasdaq-100 Dealer Positioning, Pure-Python Brent Zero Gamma Flip,
Gamma-Weighted OTM Walls, Wall Siege Velocity, and Institutional Orderflow Reconstruction.
"""
from __future__ import annotations

import datetime
import math
from typing import Any
import numpy as np

from .black76 import _brentq, _ERF_VEC
from .models import OptionsSnapshot, Wall

DEFAULT_NQ_MULTIPLIER = 20.0


def resolve_cme_session_liquidity(now_utc: datetime.datetime | None = None) -> tuple[str, str]:
    """Resolves the active CME Equity Index Globex session."""
    if now_utc is None:
        now_utc = datetime.datetime.now(datetime.timezone.utc)
    elif now_utc.tzinfo is None:
        now_utc = now_utc.replace(tzinfo=datetime.timezone.utc)

    try:
        import zoneinfo
        et_dt = now_utc.astimezone(zoneinfo.ZoneInfo("America/New_York"))
    except Exception:
        et_dt = now_utc - datetime.timedelta(hours=5)

    wd = et_dt.weekday()
    hr = et_dt.hour
    mn = et_dt.minute
    if wd == 5 or (wd == 4 and hr >= 17) or (wd == 6 and hr < 18) or (wd in (0, 1, 2, 3) and hr == 17):
        return "GLOBEX_CLOSED", "CME GLOBEX ĐÓNG CỬA"
    if (9 <= hr < 16) or (hr == 8 and mn >= 30):
        return "NY_COMEX_DEEP", "PHIÊN MỸ RTH (THANH KHOẢN CAO NHẤT)"
    if 3 <= hr < 9:
        return "LONDON_DEEP", "PHIÊN ÂU / PRE-MARKET MỸ"
    return "ASIAN_THIN", "PHIÊN Á (THANH KHOẢN MỎNG)"


def solve_black76_iv(
    F: float,
    K: float,
    T: float,
    price: float,
    is_call: bool,
    r: float = 0.045,
    default_iv: float = 0.22,
) -> float:
    """Solves Black-76 implied volatility using pure-Python Dekker-Brent (_brentq)."""
    if price <= 0.0 or F <= 0.0 or K <= 0.0 or T <= 0.0:
        return default_iv

    df_disc = math.exp(-r * T)
    sqrt_t = math.sqrt(T)
    intrinsic = max(0.0, (F - K) if is_call else (K - F)) * df_disc
    if price <= intrinsic:
        return default_iv

    def b76_price(sigma: float) -> float:
        denom = max(1e-5, sigma * sqrt_t)
        d1 = (math.log(F / K) + 0.5 * (sigma ** 2) * T) / denom
        d2 = d1 - denom
        cdf_d1 = 0.5 * (1.0 + math.erf(d1 / math.sqrt(2.0)))
        cdf_d2 = 0.5 * (1.0 + math.erf(d2 / math.sqrt(2.0)))
        if is_call:
            return df_disc * (F * cdf_d1 - K * cdf_d2)
        return df_disc * (K * (1.0 - cdf_d2) - F * (1.0 - cdf_d1))

    try:
        f_low = b76_price(0.02) - price
        f_high = b76_price(2.00) - price
        if f_low * f_high <= 0:
            sol = float(_brentq(lambda s: b76_price(s) - price, 0.02, 2.00, xtol=0.001))
            return float(np.clip(sol, 0.035, 1.50))
        if f_high < 0:
            return 1.50
        if f_low > 0:
            return 0.035
    except Exception:
        pass
    return default_iv


def compute_wall_siege_ratio(volume: int, oi: int) -> float:
    """Compute Wall Siege / Turnover Ratio = Volume / max(1, OI)."""
    if oi <= 0:
        return 0.0 if volume <= 0 else 9.99
    return round(float(volume) / float(oi), 2)


def compute_exact_gamma_flip(
    snapshot: OptionsSnapshot | Any,
    spot_price: float,
    r: float = 0.045,
    dte_days: float = 1.0,
    default_iv: float = 0.22,
) -> float | None:
    """Compute continuous Zero Gamma Flip S* where sum_k [ n(d1(S, K_k)) * (OI_call - OI_put) ] = 0.

    Uses pure-Python Dekker-Brent root-finding and selects the crossing closest to spot_price.
    """
    import pandas as pd

    if isinstance(snapshot, pd.DataFrame):
        if snapshot.empty or "strike" not in snapshot.columns:
            return None
        valid_df = snapshot[
            (snapshot["strike"] > 0)
            & ((snapshot["callOpenInterest"].fillna(0) > 0) | (snapshot["putOpenInterest"].fillna(0) > 0))
        ]
        if len(valid_df) < 2:
            return None
        strikes_arr = valid_df["strike"].to_numpy(dtype=float)
        call_oi_arr = valid_df["callOpenInterest"].fillna(0).to_numpy(dtype=float)
        put_oi_arr = valid_df["putOpenInterest"].fillna(0).to_numpy(dtype=float)
    else:
        if not snapshot.strikes or len(snapshot.strikes) < 2:
            return None
        valid = [s for s in snapshot.strikes if s.strike > 0 and (s.call_oi > 0 or s.put_oi > 0)]
        if len(valid) < 2:
            return None
        strikes_arr = np.array([float(s.strike) for s in valid], dtype=float)
        call_oi_arr = np.array([float(s.call_oi) for s in valid], dtype=float)
        put_oi_arr = np.array([float(s.put_oi) for s in valid], dtype=float)

    diff_oi = call_oi_arr - put_oi_arr
    if np.all(diff_oi >= 0) or np.all(diff_oi <= 0):
        return None

    t_years = max(float(dte_days) / 365.0, 1.0 / (365.0 * 24.0))
    sigma = max(0.01, float(default_iv))
    denom = sigma * math.sqrt(t_years)
    half_sig2_t = 0.5 * (sigma ** 2) * t_years

    def g(s_val: float) -> float:
        if s_val <= 0:
            return -1e9
        d1 = (np.log(s_val / strikes_arr) + half_sig2_t) / denom
        pdf = np.exp(-0.5 * (d1 ** 2))
        return float(np.sum(pdf * diff_oi))

    span = max(500.0, float(spot_price) * 0.12)
    s_min = max(100.0, min(float(np.min(strikes_arr)), spot_price - span))
    s_max = max(float(np.max(strikes_arr)), spot_price + span)

    num_pts = max(80, len(strikes_arr) * 2)
    grid = np.linspace(s_min, s_max, num=num_pts)
    vals = np.array([g(float(p)) for p in grid])

    crossings: list[tuple[float, float]] = []
    for i in range(len(grid) - 1):
        if vals[i] == 0.0:
            crossings.append((float(grid[i]), float(grid[i])))
        elif vals[i] * vals[i + 1] < 0:
            crossings.append((float(grid[i]), float(grid[i + 1])))

    if not crossings:
        return None

    best_bracket = min(crossings, key=lambda b: abs(0.5 * (b[0] + b[1]) - spot_price))
    if best_bracket[0] == best_bracket[1]:
        return round(best_bracket[0], 2)

    try:
        root = _brentq(g, best_bracket[0], best_bracket[1], xtol=0.05, maxiter=100)
        return round(float(root), 2)
    except Exception:
        return round(0.5 * (best_bracket[0] + best_bracket[1]), 2)


def classify_wall_regime(
    side: str,
    net_gex_at_strike: float = 0.0,
    siege_ratio: float = 0.0,
    total_net_gex: float = 0.0,
) -> str:
    """Classify structural wall regime: BOUNCE_WALL vs MAGNET_WALL vs NEUTRAL."""
    side_lower = str(side).lower()
    if siege_ratio >= 0.8:
        return "MAGNET_WALL"
    if side_lower == "put":
        if total_net_gex < -10.0:
            return "MAGNET_WALL"
        if total_net_gex >= 0.0 or net_gex_at_strike >= 0.0:
            return "BOUNCE_WALL"
        return "NEUTRAL"
    if side_lower == "call":
        if total_net_gex < -10.0 or net_gex_at_strike < -5.0:
            return "MAGNET_WALL"
        if total_net_gex >= 0.0 or net_gex_at_strike > 5.0:
            return "BOUNCE_WALL"
        return "NEUTRAL"
    return "NEUTRAL"


def find_walls(
    snapshot: OptionsSnapshot,
    top_n: int = 2,
    spot_price: float | None = None,
) -> tuple[list[Wall], list[Wall]]:
    """Find top-N OTM Call Walls and OTM Put Walls by OI."""
    if not snapshot.strikes:
        return [], []

    if spot_price is not None and spot_price > 0:
        call_candidates = [s for s in snapshot.strikes if s.strike > spot_price and s.call_oi > 0]
        if not call_candidates:
            call_candidates = [s for s in snapshot.strikes if s.strike >= spot_price and s.call_oi > 0]
        put_candidates = [s for s in snapshot.strikes if s.strike < spot_price and s.put_oi > 0]
        if not put_candidates:
            put_candidates = [s for s in snapshot.strikes if s.strike <= spot_price and s.put_oi > 0]
        call_sorted = sorted(call_candidates or snapshot.strikes, key=lambda s: s.call_oi, reverse=True)
        put_sorted = sorted(put_candidates or snapshot.strikes, key=lambda s: s.put_oi, reverse=True)
    else:
        call_sorted = sorted(snapshot.strikes, key=lambda s: s.call_oi, reverse=True)
        put_sorted = sorted(snapshot.strikes, key=lambda s: s.put_oi, reverse=True)

    call_walls = [
        Wall(
            strike=s.strike, oi=s.call_oi, volume=s.call_volume, side="call", rank=i + 1,
            siege_ratio=compute_wall_siege_ratio(s.call_volume, s.call_oi),
            is_under_siege=compute_wall_siege_ratio(s.call_volume, s.call_oi) >= 0.8,
        )
        for i, s in enumerate(call_sorted[:top_n])
    ]
    put_walls = [
        Wall(
            strike=s.strike, oi=s.put_oi, volume=s.put_volume, side="put", rank=i + 1,
            siege_ratio=compute_wall_siege_ratio(s.put_volume, s.put_oi),
            is_under_siege=compute_wall_siege_ratio(s.put_volume, s.put_oi) >= 0.8,
        )
        for i, s in enumerate(put_sorted[:top_n])
    ]
    return call_walls, put_walls


def find_gamma_weighted_walls(
    data: Any,
    top_n: int = 2,
    spot_price: float | None = None,
    r: float = 0.045,
    dte_days: float = 1.0,
    default_iv: float = 0.22,
    multiplier: float = DEFAULT_NQ_MULTIPLIER,
) -> tuple[list[Wall], list[Wall]]:
    """Find top-N OTM Call & Put Walls scored by True Gamma Power = OI * Gamma (fixing ITM ghost walls)."""
    import pandas as pd

    if isinstance(data, pd.DataFrame):
        if data.empty or "strike" not in data.columns:
            return [], []
        strikes_raw = data["strike"].to_numpy(dtype=np.float64)
        valid = strikes_raw > 0
        if not valid.any():
            return [], []

        spot = spot_price if (spot_price is not None and spot_price > 0) else float(data["strike"].median())
        t_years = max(float(dte_days) / 365.0, 1.0 / (365.0 * 24.0))
        sigma = max(0.01, float(default_iv))
        denom = sigma * math.sqrt(t_years)
        half_sig2_t = 0.5 * (sigma ** 2) * t_years
        df_disc = math.exp(-r * t_years)
        scale = (spot ** 2) * 0.01 / 1e6

        strikes = strikes_raw if valid.all() else strikes_raw[valid]
        n_rows = len(strikes)

        def _col_arr(name: str, dtype: Any = np.float64) -> np.ndarray:
            if name not in data.columns:
                return np.zeros(n_rows, dtype=dtype)
            arr = data[name].fillna(0).to_numpy(dtype=np.float64)
            if not valid.all():
                arr = arr[valid]
            return arr.astype(dtype, copy=False)

        c_oi_arr = _col_arr("callOpenInterest", np.int64)
        p_oi_arr = _col_arr("putOpenInterest", np.int64)
        c_vol_arr = _col_arr("callVolume", np.int64)
        p_vol_arr = _col_arr("putVolume", np.int64)

        c_gamma_arr = _col_arr("callGamma")
        p_gamma_arr = _col_arr("putGamma")
        need_b76 = (c_gamma_arr <= 0.0) | (p_gamma_arr <= 0.0)
        if need_b76.any():
            d1 = (np.log(np.maximum(1e-4, spot / strikes)) + half_sig2_t) / denom
            pdf = (1.0 / math.sqrt(2.0 * math.pi)) * np.exp(-0.5 * (d1 ** 2))
            b76_gamma = (df_disc * pdf) / max(1e-4, spot * denom)
            c_gamma_arr = np.where(c_gamma_arr <= 0.0, b76_gamma, c_gamma_arr)
            p_gamma_arr = np.where(p_gamma_arr <= 0.0, b76_gamma, p_gamma_arr)

        c_power_arr = c_oi_arr * c_gamma_arr
        p_power_arr = p_oi_arr * p_gamma_arr
        c_gex_arr = _col_arr("callGEX") if "callGEX" in data.columns else (c_gamma_arr * c_oi_arr * multiplier * scale)
        p_gex_arr = _col_arr("putGEX") if "putGEX" in data.columns else (-(p_gamma_arr * p_oi_arr * multiplier * scale))
        net_gex_arr = _col_arr("netGEX") if "netGEX" in data.columns else (c_gex_arr + p_gex_arr)
        total_net_gex = float(np.sum(net_gex_arr))
    elif isinstance(data, OptionsSnapshot) or hasattr(data, "strikes"):
        valid_strikes = [s for s in data.strikes if s.strike > 0]
        if not valid_strikes:
            return [], []
        spot = spot_price if (spot_price is not None and spot_price > 0) else float(np.median([float(s.strike) for s in valid_strikes]))
        t_years = max(float(dte_days) / 365.0, 1.0 / (365.0 * 24.0))
        sigma = max(0.01, float(default_iv))
        denom = sigma * math.sqrt(t_years)
        half_sig2_t = 0.5 * (sigma ** 2) * t_years
        df_disc = math.exp(-r * t_years)
        scale = (spot ** 2) * 0.01 / 1e6

        strikes = np.array([float(s.strike) for s in valid_strikes], dtype=np.float64)
        c_oi_arr = np.array([int(s.call_oi) for s in valid_strikes], dtype=np.int64)
        p_oi_arr = np.array([int(s.put_oi) for s in valid_strikes], dtype=np.int64)
        c_vol_arr = np.array([int(s.call_volume) for s in valid_strikes], dtype=np.int64)
        p_vol_arr = np.array([int(s.put_volume) for s in valid_strikes], dtype=np.int64)

        d1 = (np.log(np.maximum(1e-4, spot / strikes)) + half_sig2_t) / denom
        pdf = (1.0 / math.sqrt(2.0 * math.pi)) * np.exp(-0.5 * (d1 ** 2))
        gamma_arr = (df_disc * pdf) / max(1e-4, spot * denom)

        c_power_arr = c_oi_arr * gamma_arr
        p_power_arr = p_oi_arr * gamma_arr
        c_gex_arr = gamma_arr * c_oi_arr * multiplier * scale
        p_gex_arr = -(gamma_arr * p_oi_arr * multiplier * scale)
        net_gex_arr = c_gex_arr + p_gex_arr
        total_net_gex = float(np.sum(net_gex_arr))
    else:
        return [], []

    n_valid = len(strikes)
    all_idx = list(range(n_valid))
    spot_val = spot_price if (spot_price is not None and spot_price > 0) else spot
    if spot_val is not None and spot_val > 0:
        c_mask = (strikes > spot_val) & (c_power_arr > 0)
        if not c_mask.any():
            c_mask = (strikes >= spot_val) & (c_oi_arr > 0)
        p_mask = (strikes < spot_val) & (p_power_arr > 0)
        if not p_mask.any():
            p_mask = (strikes <= spot_val) & (p_oi_arr > 0)
        c_cand_idx = np.flatnonzero(c_mask).tolist() or all_idx
        p_cand_idx = np.flatnonzero(p_mask).tolist() or all_idx
    else:
        c_cand_idx = all_idx
        p_cand_idx = all_idx

    # Fallback to OI if gamma_power is zero in wings
    call_sorted_idx = sorted(
        c_cand_idx,
        key=lambda idx: (float(c_power_arr[idx]), float(c_oi_arr[idx])),
        reverse=True,
    )[:top_n]
    put_sorted_idx = sorted(
        p_cand_idx,
        key=lambda idx: (float(p_power_arr[idx]), float(p_oi_arr[idx])),
        reverse=True,
    )[:top_n]

    call_walls = [
        Wall(
            strike=float(strikes[idx]),
            oi=int(c_oi_arr[idx]),
            volume=int(c_vol_arr[idx]),
            side="call",
            rank=i + 1,
            siege_ratio=compute_wall_siege_ratio(int(c_vol_arr[idx]), int(c_oi_arr[idx])),
            is_under_siege=compute_wall_siege_ratio(int(c_vol_arr[idx]), int(c_oi_arr[idx])) >= 0.8,
            gamma_power=round(float(c_power_arr[idx]), 4),
            regime=classify_wall_regime(
                side="call",
                net_gex_at_strike=float(net_gex_arr[idx]),
                siege_ratio=compute_wall_siege_ratio(int(c_vol_arr[idx]), int(c_oi_arr[idx])),
                total_net_gex=total_net_gex,
            ),
            net_gex=round(float(net_gex_arr[idx]), 2),
        )
        for i, idx in enumerate(call_sorted_idx)
    ]
    put_walls = [
        Wall(
            strike=float(strikes[idx]),
            oi=int(p_oi_arr[idx]),
            volume=int(p_vol_arr[idx]),
            side="put",
            rank=i + 1,
            siege_ratio=compute_wall_siege_ratio(int(p_vol_arr[idx]), int(p_oi_arr[idx])),
            is_under_siege=compute_wall_siege_ratio(int(p_vol_arr[idx]), int(p_oi_arr[idx])) >= 0.8,
            gamma_power=round(float(p_power_arr[idx]), 4),
            regime=classify_wall_regime(
                side="put",
                net_gex_at_strike=float(net_gex_arr[idx]),
                siege_ratio=compute_wall_siege_ratio(int(p_vol_arr[idx]), int(p_oi_arr[idx])),
                total_net_gex=total_net_gex,
            ),
            net_gex=round(float(net_gex_arr[idx]), 2),
        )
        for i, idx in enumerate(put_sorted_idx)
    ]
    return call_walls, put_walls


def compute_net_delta_positions(
    snapshot: OptionsSnapshot | Any,
    spot_price: float,
    r: float = 0.045,
    dte_days: float = 1.0,
    default_iv: float = 0.22,
    multiplier: float = DEFAULT_NQ_MULTIPLIER,
) -> dict[str, Any]:
    """Compute Black-76 Net Delta Position (DEX) per strike and aggregate dealer book tilt."""
    import pandas as pd

    rows: list[tuple[float, int, int]] = []
    if isinstance(snapshot, pd.DataFrame):
        if not snapshot.empty and "strike" in snapshot.columns:
            for _, row in snapshot.iterrows():
                k = float(row.get("strike", 0.0) or 0.0)
                if k > 0:
                    rows.append((k, int(row.get("callOpenInterest", 0) or 0), int(row.get("putOpenInterest", 0) or 0)))
    elif hasattr(snapshot, "strikes"):
        for s in snapshot.strikes:
            if s.strike > 0:
                rows.append((float(s.strike), int(s.call_oi), int(s.put_oi)))

    if not rows or spot_price <= 0:
        return {
            "strikes": {},
            "total_net_delta": 0.0,
            "max_tilt_strike": spot_price,
            "max_tilt_contracts": 0.0,
            "regime": "NEUTRAL",
            "regime_label": "CÂN BẰNG (DELTA NEUTRAL)",
            "total_dex_usd": 0.0,
        }

    t_years = max(float(dte_days) / 365.0, 1.0 / (365.0 * 24.0))
    sigma = max(0.01, float(default_iv))
    denom = sigma * math.sqrt(t_years)
    half_sig2_t = 0.5 * (sigma ** 2) * t_years
    df_disc = math.exp(-r * t_years)

    strike_records: dict[float, dict[str, Any]] = {}
    total_net = 0.0
    for k, c_oi, p_oi in rows:
        d1 = (math.log(spot_price / k) + half_sig2_t) / denom
        cdf_d1 = 0.5 * (1.0 + math.erf(d1 / math.sqrt(2.0)))
        c_delta = df_disc * cdf_d1
        p_delta = c_delta - df_disc
        c_contracts = round(c_oi * c_delta, 1)
        p_contracts = round(p_oi * p_delta, 1)
        net_contracts = round(c_contracts + p_contracts, 1)
        total_net += net_contracts
        strike_records[k] = {
            "strike": k,
            "call_oi": c_oi,
            "put_oi": p_oi,
            "call_delta": round(c_delta, 4),
            "put_delta": round(p_delta, 4),
            "call_contracts": c_contracts,
            "put_contracts": p_contracts,
            "net_contracts": net_contracts,
            "dex_usd": round(net_contracts * multiplier * spot_price, 2),
        }

    total_net = round(total_net, 1)
    max_strike = max(strike_records.values(), key=lambda x: abs(x["net_contracts"]))
    if total_net > 500.0:
        regime, regime_label = "BULLISH_CALL_TILT", "NGHIÊNG CALL (BULLISH)"
    elif total_net < -500.0:
        regime, regime_label = "BEARISH_PUT_TILT", "NGHIÊNG PUT (BEARISH)"
    else:
        regime, regime_label = "NEUTRAL", "CÂN BẰNG (DELTA NEUTRAL)"

    return {
        "strikes": strike_records,
        "total_net_delta": total_net,
        "max_tilt_strike": max_strike["strike"],
        "max_tilt_contracts": max_strike["net_contracts"],
        "regime": regime,
        "regime_label": regime_label,
        "total_dex_usd": round(total_net * multiplier * spot_price, 2),
    }


def evaluate_gamma_flip_integrity(
    spot_price: float,
    zero_gamma_flip: float | None,
    dealer_hedge_flow: float,
    forward_dislocation_pts: float,
    bvc_buy_pct: float,
    kyle_lambda_regime: str = "NORMAL_LIQUIDITY",
) -> dict[str, str]:
    """Classifies whether a Nasdaq Gamma Flip breakout is TRUE or FAKEOUT (Bull/Bear Trap)."""
    z_flip = float(zero_gamma_flip) if (zero_gamma_flip is not None and zero_gamma_flip > 0) else float(spot_price)
    dist_to_flip = float(spot_price) - z_flip

    if dist_to_flip >= 0.0:
        if (
            dealer_hedge_flow >= 35.0
            and forward_dislocation_pts >= -5.0
            and bvc_buy_pct >= 52.0
            and kyle_lambda_regime != "ICEBERG_ABSORPTION"
        ):
            return {
                "flip_integrity_regime": "TRUE_BULLISH_FLIP",
                "flip_integrity_label": "🟢 FLIP THẬT (TRUE BREAKOUT): OPTIONS + MM ĐỒNG THUẬN MUA ĐUỔI",
                "flip_integrity_color": "#4ADE80",
            }
        return {
            "flip_integrity_regime": "FAKE_BULL_TRAP",
            "flip_integrity_label": "🚨 BẪY FAKEOUT (BULL TRAP): VƯỢT GAMMA NHƯNG MM ĐANG XẢ ĐÈ (DỄ BỊ ĐẠP SẬP)",
            "flip_integrity_color": "#F87171",
        }

    if dist_to_flip >= -100.0:
        if (
            dealer_hedge_flow >= 45.0
            and forward_dislocation_pts >= 2.0
            and bvc_buy_pct >= 55.0
            and kyle_lambda_regime != "ICEBERG_ABSORPTION"
        ):
            return {
                "flip_integrity_regime": "TRUE_APPROACH_IMPULSE",
                "flip_integrity_label": "🟢 XUNG LỰC THẬT: DÒNG TIỀN OPTIONS ÉP VƯỢT TRỤC GAMMA FLIP",
                "flip_integrity_color": "#4ADE80",
            }
        if (
            dealer_hedge_flow < 20.0
            or forward_dislocation_pts < -4.0
            or bvc_buy_pct < 50.0
            or kyle_lambda_regime == "ICEBERG_ABSORPTION"
        ):
            return {
                "flip_integrity_regime": "FAKE_RALLY_REJECT",
                "flip_integrity_label": "🚨 RƯỚN GIẢ (FAKE FLIP): THIẾU LỰC OPTIONS — CẨN TRỌNG BỊ ĐẠP TẠI GAMMA FLIP",
                "flip_integrity_color": "#FACC15",
            }
        return {
            "flip_integrity_regime": "CONTESTED_FLIP_ZONE",
            "flip_integrity_label": "⚖️ TRANH CHẤP SÁT GAMMA FLIP: CHỜ XÁC NHẬN DÒNG TIỀN QUYỀN CHỌN",
            "flip_integrity_color": "#38BDF8",
        }

    if dealer_hedge_flow <= -40.0 and bvc_buy_pct <= 46.0:
        return {
            "flip_integrity_regime": "TRUE_SHORT_GAMMA_CASCADE",
            "flip_integrity_label": "🔴 SẬP THẬT (SHORT GAMMA): MM BÁN ĐUỔI THUẬN XU HƯỚNG",
            "flip_integrity_color": "#F87171",
        }
    if dealer_hedge_flow >= 40.0 and bvc_buy_pct >= 54.0 and forward_dislocation_pts >= -3.0:
        return {
            "flip_integrity_regime": "BULLISH_ABSORPTION_DIVERGENCE",
            "flip_integrity_label": "🟢 HẤP THỤ ĐÁY (BEAR TRAP): CÁ MẬP GOM CALL ÉP MM MUA ĐỠ GIÁ",
            "flip_integrity_color": "#4ADE80",
        }
    return {
        "flip_integrity_regime": "NEGATIVE_GAMMA_CHOP",
        "flip_integrity_label": "⚡ VÙNG ÂM GAMMA (DƯỚI FLIP): MM KHUẾCH ĐẠI BIẾN ĐỘNG — CHỜ ĐỒNG THUẬN",
        "flip_integrity_color": "#FACC15",
    }


def compute_vpin_bvc(candles: list[dict[str, Any]], window: int = 24) -> dict[str, Any]:
    """Computes Bulk Volume Classification (BVC) CVD and 5-bucket VPIN Toxicity."""
    if not candles or len(candles) < 3:
        return {
            "bvc_cvd_contracts": 0.0,
            "bvc_buy_pct": 50.0,
            "vpin_pct": 32.0,
            "vpin_regime": "SAFE_MEAN_REVERSION",
            "vpin_label": "🟢 VPIN 32.0% [NHIỄU ĐÁM ĐÔNG — AN TOÀN FADE WALL]",
        }

    if len(candles) >= window + 20:
        bg_dp = np.asarray([float(c.get("close", 0.0)) - float(c.get("open", 0.0)) for c in candles[:-6]], dtype=float)
        q60 = float(np.percentile(np.abs(bg_dp), 60.0))
        med_bg = float(np.median(bg_dp))
        mad_bg = float(np.median(np.abs(bg_dp - med_bg))) * 1.4826
        std_dp = max(1.5, 0.5 * (q60 / 0.8416) + 0.5 * mad_bg)
        recent_c = candles[-12:]
    else:
        recent_c = candles[-window:]
        dp_list = [float(c.get("close", 0.0)) - float(c.get("open", 0.0)) for c in recent_c]
        std_dp = max(1.5, float(np.std(dp_list)) if len(dp_list) > 1 else 4.0)

    bvc_cvd = 0.0
    bvc_buy_vol = 0.0
    bvc_total_vol = 0.0
    bar_slices: list[tuple[float, float]] = []

    for c in recent_c:
        vol = float(c.get("volume", 0.0) or 0.0)
        if vol <= 0:
            continue
        dp = float(c.get("close", 0.0)) - float(c.get("open", 0.0))
        buy_frac = 0.5 * (1.0 + math.erf((dp / std_dp) / math.sqrt(2.0)))
        v_buy = vol * buy_frac
        signed_ratio = 2.0 * buy_frac - 1.0
        bvc_cvd += (2.0 * v_buy - vol)
        bvc_buy_vol += v_buy
        bvc_total_vol += vol
        bar_slices.append((vol, signed_ratio))

    if bvc_total_vol <= 0 or not bar_slices:
        return {
            "bvc_cvd_contracts": 0.0,
            "bvc_buy_pct": 50.0,
            "vpin_pct": 32.0,
            "vpin_regime": "SAFE_MEAN_REVERSION",
            "vpin_label": "🟢 VPIN 32.0% [CHƯA CÓ VOLUME KHỚP TRÊN NẾN]",
        }

    bvc_buy_pct = round((bvc_buy_vol / bvc_total_vol) * 100.0, 1)
    n_buckets = min(5, len(bar_slices))
    target_bucket_vol = max(1.0, bvc_total_vol / n_buckets)
    bucket_imbalances: list[float] = []
    cur_signed = 0.0
    cur_vol = 0.0
    for vol, signed_ratio in bar_slices:
        rem = vol
        while rem > 1e-9:
            need = target_bucket_vol - cur_vol
            take = min(rem, need) if need > 1e-9 else rem
            cur_signed += take * signed_ratio
            cur_vol += take
            rem -= take
            if cur_vol >= target_bucket_vol - 1e-6 and len(bucket_imbalances) < n_buckets:
                bucket_imbalances.append(abs(cur_signed) / max(1.0, cur_vol))
                cur_signed = 0.0
                cur_vol = 0.0
    if cur_vol > 1e-6 and len(bucket_imbalances) < n_buckets:
        bucket_imbalances.append(abs(cur_signed) / max(1.0, cur_vol))

    vpin_raw = float(np.mean(bucket_imbalances)) if bucket_imbalances else (abs(bvc_cvd) / bvc_total_vol)
    vpin_pct = round(max(5.0, min(99.0, vpin_raw * 100.0)), 1)

    if vpin_pct >= 65.0:
        vpin_regime = "TOXIC_INFORMED_FLOW"
        vpin_label = f"🚨 VPIN {vpin_pct:.1f}% [ĐỘC TÍNH >=65% — CẤM CHẶN TÀU]"
    elif vpin_pct >= 40.0:
        vpin_regime = "ELEVATED_IMBALANCE"
        vpin_label = f"⚠️ VPIN {vpin_pct:.1f}% [LỆCH DÒNG LỆNH — GIẢM SIZE LIMIT]"
    else:
        vpin_regime = "SAFE_MEAN_REVERSION"
        vpin_label = f"🟢 VPIN {vpin_pct:.1f}% [NHIỄU ĐÁM ĐÔNG — AN TOÀN FADE WALL]"

    return {
        "bvc_cvd_contracts": round(bvc_cvd, 1),
        "bvc_buy_pct": bvc_buy_pct,
        "vpin_pct": vpin_pct,
        "vpin_regime": vpin_regime,
        "vpin_label": vpin_label,
    }


def compute_rolling_kyle_lambda_ols(candles: list[dict[str, Any]], window: int = 24) -> dict[str, Any]:
    """Computes Kyle (1985) Price Impact Coefficient via Rolling OLS Regression on NQ candles."""
    if not candles or len(candles) < 3:
        return {
            "kyle_lambda_ols": 1.25,
            "kyle_lambda_regime": "NORMAL_LIQUIDITY",
            "kyle_lambda_label": "THANH KHOẢN SỔ LỆNH BÌNH THƯỜNG (λ=1.25)",
        }

    recent_c = candles[-window:]
    dp_list = [float(c.get("close", 0.0)) - float(c.get("open", 0.0)) for c in recent_c]
    std_dp = max(1.5, float(np.std(dp_list)) if len(dp_list) > 1 else 4.0)

    dps: list[float] = []
    ys_k: list[float] = []
    bar_lambdas: list[float] = []
    vols: list[float] = []

    for c in recent_c:
        vol = float(c.get("volume", 0.0) or 0.0)
        if vol <= 0:
            continue
        dp = float(c.get("close", 0.0)) - float(c.get("open", 0.0))
        buy_frac = 0.5 * (1.0 + math.erf((dp / std_dp) / math.sqrt(2.0)))
        signed_y = vol * (2.0 * buy_frac - 1.0)
        dps.append(dp)
        ys_k.append(signed_y / 1000.0)
        bar_lambdas.append(abs(dp) / vol * 1000.0)
        vols.append(vol)

    if not bar_lambdas or sum(vols) <= 0:
        return {
            "kyle_lambda_ols": 1.25,
            "kyle_lambda_regime": "NORMAL_LIQUIDITY",
            "kyle_lambda_label": "THANH KHOẢN SỔ LỆNH BÌNH THƯỜNG (λ=1.25)",
        }

    if len(ys_k) >= 3:
        y_arr = np.array(ys_k, dtype=float)
        dp_arr = np.array(dps, dtype=float)
        var_y = float(np.var(y_arr))
        if var_y > 1e-9:
            cov_dp_y = float(np.mean((dp_arr - np.mean(dp_arr)) * (y_arr - np.mean(y_arr))))
            lambda_ols = max(0.01, round(abs(cov_dp_y / var_y), 2))
        else:
            lambda_ols = round(float(np.mean(bar_lambdas)), 2)
    else:
        lambda_ols = round(float(np.mean(bar_lambdas)), 2)

    avg_lam = float(np.mean(bar_lambdas))
    last_lam = bar_lambdas[-1]
    last_vol = vols[-1]
    avg_v = sum(vols) / len(vols)

    if last_vol >= 1.3 * avg_v and last_lam <= 0.55 * max(1e-6, avg_lam):
        kyle_regime = "ICEBERG_ABSORPTION"
        kyle_label = f"HẤP THỤ TẢNG BĂNG (ICEBERG LIMIT ABSORPTION • λ={lambda_ols:.2f})"
    elif len(bar_lambdas) >= 3 and bar_lambdas[-2] >= 1.75 * max(1e-6, avg_lam) and last_lam <= 0.85 * bar_lambdas[-2] and vols[-2] >= 1.5 * avg_v:
        kyle_regime = "PREDATORY_SWEEP_EXHAUSTION"
        kyle_label = f"🟢 CẠN KIỆT QUÉT SĂN MỒI (SWEEP EXHAUSTION • λ={lambda_ols:.2f})"
    elif last_lam >= 1.75 * max(1e-6, avg_lam):
        kyle_regime = "LIQUIDITY_VACUUM_SWEEP"
        kyle_label = f"TRƯỢT GIÁ RỖNG SỔ LỆNH (VACUUM MARKET SWEEP • λ={lambda_ols:.2f})"
    else:
        kyle_regime = "NORMAL_LIQUIDITY"
        kyle_label = f"THANH KHOẢN SỔ LỆNH BÌNH THƯỜNG (λ_OLS={lambda_ols:.2f})"

    return {"kyle_lambda_ols": lambda_ols, "kyle_lambda_regime": kyle_regime, "kyle_lambda_label": kyle_label}


def compute_rogers_satchell_bar(open_p: float, high_p: float, low_p: float, close_p: float) -> float:
    """Drift-independent Rogers-Satchell (1991) bar volatility."""
    if open_p <= 0.0 or high_p <= 0.0 or low_p <= 0.0 or close_p <= 0.0 or high_p < low_p:
        return 0.0
    h = max(high_p, open_p, close_p)
    lo = min(low_p, open_p, close_p)
    rs_var = math.log(h / close_p) * math.log(h / open_p) + math.log(lo / close_p) * math.log(lo / open_p)
    return math.sqrt(max(0.0, rs_var))


def compute_dynamic_liquidity_vacuum(
    candles: list[dict[str, Any]],
    session_tag: str | None = None,
    window: int = 60,
) -> dict[str, Any]:
    """Detects OHLCV-based Dynamic Liquidity Vacuum gated by deep Nasdaq sessions."""
    session_name = session_tag or resolve_cme_session_liquidity()[0]
    valid: list[dict[str, float]] = []
    prev_c = 0.0
    for c in (candles or [])[-window:]:
        o_p = float(c.get("open", 0.0) or 0.0)
        h_p = float(c.get("high", 0.0) or 0.0)
        l_p = float(c.get("low", 0.0) or 0.0)
        c_p = float(c.get("close", 0.0) or 0.0)
        vol = float(c.get("volume", 0.0) or 0.0)
        ts = int(c.get("time", 0) or 0)
        if vol <= 0.0 or o_p <= 0.0 or h_p <= 0.0 or l_p <= 0.0 or c_p <= 0.0 or h_p < l_p:
            if c_p > 0.0:
                prev_c = c_p
            continue
        ref_c = prev_c if prev_c > 0.0 else o_p
        valid.append({
            "time": ts,
            "illiq": abs(math.log(c_p / ref_c)) / vol,
            "rs": compute_rogers_satchell_bar(o_p, h_p, l_p, c_p),
            "bar_lam": abs(c_p - o_p) / vol * 1000.0,
            "range": h_p - l_p,
        })
        prev_c = c_p

    base_res = {
        "vacuum_active": False,
        "regime": ("GLOBEX_CLOSED" if session_name == "GLOBEX_CLOSED" else ("THIN_SESSION_GUARDED" if session_name == "ASIAN_THIN" else "NORMAL_DEPTH")),
        "label_vi": "ĐỘ SÂU THỊ TRƯỜNG ỔN ĐỊNH",
        "illiq_latest": 0.0,
        "illiq_q95": 0.0,
        "illiq_percentile": 0.0,
        "rs_latest": 0.0,
        "rs_z_score": 0.0,
        "session_tag": session_name,
        "vacuum_bar_times": [],
    }
    if len(valid) < 6:
        return base_res

    illiqs = [b["illiq"] for b in valid]
    rs_vals = [b["rs"] for b in valid]
    bar_lams = [b["bar_lam"] for b in valid]
    ranges = [b["range"] for b in valid]
    is_deep_session = session_name in {"LONDON_DEEP", "NY_COMEX_DEEP"}

    vacuum_times: list[int] = []
    last_q95 = 0.0
    last_rs_z = 0.0
    last_vac = False
    for i in range(5, len(valid)):
        q95_illiq = float(np.percentile(illiqs[:i], 95))
        q95_lam = float(np.percentile(bar_lams[:i], 95))
        mu_rs = float(np.mean(rs_vals[:i]))
        std_rs = max(1e-6, float(np.std(rs_vals[:i])))
        rs_z = (rs_vals[i] - mu_rs) / std_rs
        atr = max(1e-4, float(np.mean(ranges[:i])))
        is_vac = is_deep_session and illiqs[i] >= q95_illiq and rs_z >= 2.0 and (bar_lams[i] >= q95_lam or ranges[i] >= 1.8 * atr)
        if is_vac and valid[i]["time"] > 0:
            vacuum_times.append(int(valid[i]["time"]))
        if i == len(valid) - 1:
            last_q95 = q95_illiq
            last_rs_z = rs_z
            last_vac = is_vac

    latest_illiq = illiqs[-1]
    pct_rank = float(np.mean([1.0 if x <= latest_illiq else 0.0 for x in illiqs[:-1]])) * 100.0
    if session_name == "GLOBEX_CLOSED":
        regime, label_vi = "GLOBEX_CLOSED", "SÀN CME ĐÓNG CỬA — KHÓA QUÉT VACUUM"
    elif not is_deep_session:
        regime, label_vi = "THIN_SESSION_GUARDED", "PHIÊN Á THANH KHOẢN MỎNG — CHẶN CẢNH BÁO VACUUM GIẢ"
    elif last_vac:
        regime, label_vi = "DYNAMIC_LIQUIDITY_VACUUM", f"CHÂN KHÔNG THANH KHOẢN ĐỘNG (Amihud Q95+ • RS Z={last_rs_z:.1f})"
    else:
        regime, label_vi = "NORMAL_DEPTH", f"ĐỘ SÂU THỊ TRƯỜNG ỔN ĐỊNH (RS Z={last_rs_z:+.1f})"

    return {
        "vacuum_active": bool(last_vac and is_deep_session),
        "regime": regime,
        "label_vi": label_vi,
        "illiq_latest": round(latest_illiq, 8),
        "illiq_q95": round(last_q95, 8),
        "illiq_percentile": round(pct_rank, 1),
        "rs_latest": round(rs_vals[-1], 6),
        "rs_z_score": round(last_rs_z, 2),
        "session_tag": session_name,
        "vacuum_bar_times": vacuum_times,
    }


def detect_institutional_fvgs(
    candles: list[dict[str, Any]],
    vacuum_bar_times: set[int] | list[int] | None = None,
    structural_levels: list[float] | None = None,
    air_pockets: list[dict[str, Any]] | None = None,
    session_tag: str | None = None,
    max_fvgs: int = 4,
    min_gap_pts: float = 4.0,
) -> list[dict[str, Any]]:
    """Extracts unmitigated 3-bar Institutional Fair Value Gaps calibrated for Nasdaq NQ points."""
    if not candles or len(candles) < 3:
        return []
    session_name = session_tag or resolve_cme_session_liquidity()[0]
    vac_set = {int(t) for t in (vacuum_bar_times or []) if t}
    levels = list(structural_levels or [])
    pockets = list(air_pockets or [])
    recent = candles[-120:]
    fvgs: list[dict[str, Any]] = []

    def _backed(gap_lo: float, gap_hi: float) -> bool:
        for lvl in levels:
            if (gap_lo - 25.0) <= float(lvl) <= (gap_hi + 25.0):
                return True
        for ap in pockets:
            p_from = float(ap.get("from", getattr(ap, "start_strike", 0.0)) or 0.0)
            p_to = float(ap.get("to", getattr(ap, "end_strike", 0.0)) or 0.0)
            if p_from > 0 and p_to > 0 and min(p_from, p_to) <= gap_hi + 15.0 and max(p_from, p_to) >= gap_lo - 15.0:
                return True
        return False

    for idx in range(len(recent) - 2):
        b1, b2, b3 = recent[idx], recent[idx + 1], recent[idx + 2]
        b1_hi, b1_lo = float(b1.get("high", 0.0) or 0.0), float(b1.get("low", 0.0) or 0.0)
        b3_hi, b3_lo = float(b3.get("high", 0.0) or 0.0), float(b3.get("low", 0.0) or 0.0)
        if min(b1_hi, b1_lo, b3_hi, b3_lo) <= 0.0:
            continue
        if (b3_lo - b1_hi) >= min_gap_pts:
            direction, gap_low, gap_high = "BULLISH", round(b1_hi, 2), round(b3_lo, 2)
        elif (b1_lo - b3_hi) >= min_gap_pts:
            direction, gap_low, gap_high = "BEARISH", round(b3_hi, 2), round(b1_lo, 2)
        else:
            continue

        trailing = recent[idx + 3:]
        if direction == "BULLISH" and any(float(tb.get("low", 9e9) or 9e9) <= gap_low for tb in trailing):
            continue
        if direction == "BEARISH" and any(float(tb.get("high", 0.0) or 0.0) >= gap_high for tb in trailing):
            continue

        b2_ts = int(b2.get("time", 0) or 0)
        vacuum_backed = (b2_ts in vac_set) and (session_name in {"LONDON_DEEP", "NY_COMEX_DEEP"})
        level_backed = _backed(gap_low, gap_high)
        if session_name in {"ASIAN_THIN", "GLOBEX_CLOSED"} and not level_backed:
            continue
        if not (vacuum_backed or level_backed):
            continue

        width = gap_high - gap_low
        fvgs.append({
            "direction": direction,
            "time": b2_ts,
            "low": gap_low,
            "high": gap_high,
            "midpoint_50": round(gap_low + 0.5 * width, 2),
            "zone_75": round(gap_high - 0.75 * width, 2) if direction == "BULLISH" else round(gap_low + 0.75 * width, 2),
            "vacuum_backed": vacuum_backed,
            "level_backed": level_backed,
        })
    return fvgs[-max_fvgs:]


def classify_post_sweep_execution(
    candles: list[dict[str, Any]],
    spot_price: float,
    call_wall: float,
    put_wall: float,
    vpin_pct: float,
    kyle_regime: str,
    parity_z_score: float = 0.0,
    vrp_spread_pct: float = 0.0,
    active_fvgs: list[dict[str, Any]] | None = None,
    session_tag: str | None = None,
    delta_pts: float = 25.0,
) -> dict[str, Any]:
    """Classifies Post-Sweep Execution (V-Shape vs Pullback 50%-75%) for Nasdaq NQ."""
    session_name = session_tag or resolve_cme_session_liquidity()[0]
    if vpin_pct >= 65.0:
        return {
            "post_sweep_regime": "TOXIC_CASCADE_BLOCKED",
            "allow_reversal": False,
            "direction": "NONE",
            "entry_style": "BLOCKED_HIGH_VPIN",
            "target_zone": [],
            "label_vi": f"CẤM CẢN TÀU — VPIN ĐỘC HẠI ({vpin_pct:.1f}% >= 65%)",
        }

    default_wait = {
        "post_sweep_regime": "MONITORING",
        "allow_reversal": False,
        "direction": "NONE",
        "entry_style": "WAIT_SWEEP_CONFIRMATION",
        "target_zone": [],
        "label_vi": "THEO DÕI — CHỜ TÍN HIỆU QUÉT & HẤP THỤ TẠI WALL",
    }
    if not candles or len(candles) < 3 or spot_price <= 0.0:
        return default_wait

    bar_abs, bar_last = candles[-2], candles[-1]
    abs_o, abs_h = float(bar_abs.get("open", 0.0) or 0.0), float(bar_abs.get("high", 0.0) or 0.0)
    abs_l, abs_c = float(bar_abs.get("low", 0.0) or 0.0), float(bar_abs.get("close", 0.0) or 0.0)
    last_o, last_c = float(bar_last.get("open", 0.0) or 0.0), float(bar_last.get("close", 0.0) or 0.0)
    last_v = float(bar_last.get("volume", 0.0) or 0.0)

    near_put_wall = put_wall > 0.0 and (abs(spot_price - put_wall) <= delta_pts or (abs_l > 0.0 and abs_l <= put_wall + delta_pts and last_c >= put_wall - delta_pts))
    near_call_wall = call_wall > 0.0 and (abs(spot_price - call_wall) <= delta_pts or (abs_h > 0.0 and abs_h >= call_wall - delta_pts and last_c <= call_wall + delta_pts))

    is_absorption = kyle_regime in {"ICEBERG_ABSORPTION", "PREDATORY_SWEEP_EXHAUSTION"}
    abs_range = max(1e-6, abs_h - abs_l)
    bull_pinbar = (min(abs_o, abs_c) - abs_l) >= 0.40 * abs_range and abs_c >= abs_o - 3.0
    bear_pinbar = (abs_h - max(abs_o, abs_c)) >= 0.40 * abs_range and abs_c <= abs_o + 3.0

    dir_bias = "NONE"
    if near_put_wall and (is_absorption or bull_pinbar):
        dir_bias = "BULLISH"
    elif near_call_wall and (is_absorption or bear_pinbar):
        dir_bias = "BEARISH"
    if dir_bias == "NONE":
        return default_wait

    hist_lams = [
        abs(float(hb.get("close", 0.0) or 0.0) - float(hb.get("open", 0.0) or 0.0)) / float(hb["volume"]) * 1000.0
        for hb in candles[-24:-2]
        if float(hb.get("volume", 0.0) or 0.0) > 0.0
    ]
    avg_lam = sum(hist_lams) / len(hist_lams) if hist_lams else 0.0
    lam_post = (abs(last_c - last_o) / last_v * 1000.0) if last_v > 0.0 else 0.0

    breaks_extreme = (dir_bias == "BULLISH" and last_c > abs_h and last_c > last_o) or (dir_bias == "BEARISH" and last_c < abs_l and last_c < last_o)
    deep_or_vega = session_name in {"LONDON_DEEP", "NY_COMEX_DEEP"} or vrp_spread_pct >= 4.0
    if breaks_extreme and deep_or_vega and (lam_post >= 1.25 * max(1e-6, avg_lam) or vrp_spread_pct >= 4.0 or abs(parity_z_score) >= 1.2):
        return {
            "post_sweep_regime": "POST_SWEEP_V_SHAPE",
            "allow_reversal": True,
            "direction": dir_bias,
            "entry_style": "MARKET_OR_STOP_BREAK",
            "target_zone": [round(last_c, 2), round(last_c, 2)],
            "label_vi": f"V-SHAPE {dir_bias}: VÀO LỆNH XÁC NHẬN SAU HẤP THỤ ({last_c:,.1f})",
        }

    matching_fvgs = [f for f in (active_fvgs or []) if f.get("direction") == dir_bias]
    if matching_fvgs:
        fvg = matching_fvgs[-1]
        z_lo = round(min(float(fvg["midpoint_50"]), float(fvg["zone_75"])), 2)
        z_hi = round(max(float(fvg["midpoint_50"]), float(fvg["zone_75"])), 2)
        return {
            "post_sweep_regime": "POST_SWEEP_PULLBACK",
            "allow_reversal": True,
            "direction": dir_bias,
            "entry_style": "LIMIT_FVG_50_75",
            "target_zone": [z_lo, z_hi],
            "label_vi": f"CHỜ HỒI FVG 50%–75% [{z_lo:,.1f}–{z_hi:,.1f}]",
        }
    return default_wait


def reconstruct_institutional_orderflow(
    df: Any,
    spot_price: float,
    r: float = 0.045,
    dte_days: float = 1.0,
    m5_tape: dict[str, Any] | None = None,
    zero_gamma_flip: float | None = None,
    call_wall: float | None = None,
    put_wall: float | None = None,
    air_pockets: list[dict[str, Any]] | None = None,
    vrp_spread_pct: float = 0.0,
    session_tag: str | None = None,
) -> dict[str, Any]:
    """Reconstructs real-time Nasdaq institutional orderflow proxies (without paid CME MDP 3.0)."""
    empty_res: dict[str, Any] = {
        "implied_forward_price": round(float(spot_price or 0.0), 2),
        "forward_dislocation_pts": 0.0,
        "parity_z_score": 0.0,
        "dislocation_regime": "SYNCHRONIZED_PARITY",
        "dislocation_label": "CÂN BẰNG PARITY (ARB LOCKED)",
        "signed_call_flow": 0.0,
        "signed_put_flow": 0.0,
        "dealer_hedge_futures_flow": 0.0,
        "options_flow_regime": "NEUTRAL_FLOW",
        "options_flow_label": "DÒNG LỆNH QUYỀN CHỌN CÂN BẰNG",
        "whale_initiations": [],
        "top_flow_strikes": [],
        "per_strike_flow": {},
        "bvc_cvd_contracts": 0.0,
        "bvc_buy_pct": 50.0,
        "vpin_pct": 32.0,
        "vpin_regime": "SAFE_MEAN_REVERSION",
        "vpin_label": "🟢 VPIN 32.0% [NHIỄU ĐÁM ĐÔNG — AN TOÀN FADE WALL]",
        "kyle_lambda_ols": 1.25,
        "kyle_lambda_regime": "NORMAL_LIQUIDITY",
        "kyle_lambda_label": "THANH KHOẢN SỔ LỆNH BÌNH THƯỜNG",
        "flip_integrity_regime": "CONTESTED_FLIP_ZONE",
        "flip_integrity_label": "⚖️ ĐANG ĐỒNG BỘ DỮ LIỆU TRỤC GAMMA FLIP",
        "flip_integrity_color": "#38BDF8",
        "dynamic_vacuum": compute_dynamic_liquidity_vacuum([], session_tag=session_tag),
        "institutional_fvgs": [],
        "post_sweep_execution": classify_post_sweep_execution([], spot_price, 0.0, 0.0, 32.0, "NORMAL_LIQUIDITY"),
    }
    if df is None or getattr(df, "empty", True) or spot_price <= 0:
        return empty_res

    t_years = max(float(dte_days) / 365.0, 1.0 / (365.0 * 24.0))
    sqrt_t = math.sqrt(t_years)
    df_disc = math.exp(-r * t_years)
    exp_rt = math.exp(r * t_years)

    # 1. Put-Call Parity Implied Forward Dislocation (Nasdaq ±1000 pts near ATM)
    near_mask = (df["strike"].astype(float) - spot_price).abs() <= 1000.0
    near_df = df[near_mask] if near_mask.any() else df
    n_near = len(near_df)

    def _near_arr(col: str) -> np.ndarray:
        return near_df[col].fillna(0).to_numpy(dtype=np.float64) if col in near_df.columns else np.zeros(n_near, dtype=np.float64)

    k_n = _near_arr("strike")
    c_mid_n, p_mid_n = _near_arr("callMid"), _near_arr("putMid")
    c_bid_n, p_bid_n = _near_arr("callBid"), _near_arr("putBid")
    c_vol_n, p_vol_n = _near_arr("callVolume"), _near_arr("putVolume")

    valid_n = (k_n > 0) & (c_mid_n > 0) & (p_mid_n > 0) & ((c_bid_n > 0) | (p_bid_n > 0))
    if valid_n.any():
        k_v = k_n[valid_n]
        f_k = k_v + exp_rt * (c_mid_n[valid_n] - p_mid_n[valid_n])
        in_rng = np.abs(f_k - spot_price) <= 1200.0
        f_sel = f_k[in_rng]
    else:
        f_sel = np.empty(0, dtype=np.float64)
        k_v = f_sel
        in_rng = np.empty(0, dtype=bool)

    if len(f_sel) > 0:
        vol_v = (c_vol_n[valid_n] + p_vol_n[valid_n])[in_rng]
        w_sel = np.maximum(1.0, vol_v + 10.0) / (1.0 + np.abs(k_v[in_rng] - spot_price))
        f_opt = float(np.sum(f_sel * w_sel)) / max(1e-9, float(np.sum(w_sel)))
        std_spread = max(5.0, float(np.std(f_sel - spot_price)) if len(f_sel) > 1 else 10.0)
    else:
        f_opt = float(spot_price)
        std_spread = 10.0

    delta_f = round(f_opt - spot_price, 2)
    parity_z_score = round(delta_f / std_spread, 2)
    if delta_f >= 8.0 or parity_z_score >= 2.0:
        disloc_regime = "OPTIONS_LEADING_BULLISH"
        disloc_label = f"OPTIONS DẪN SÓNG MUA (+{delta_f:.1f} pts | Z={parity_z_score:+.2f}σ)"
    elif delta_f <= -8.0 or parity_z_score <= -2.0:
        disloc_regime = "OPTIONS_LEADING_BEARISH"
        disloc_label = f"OPTIONS DẪN SÓNG BÁN ({delta_f:.1f} pts | Z={parity_z_score:+.2f}σ)"
    else:
        disloc_regime = "SYNCHRONIZED_PARITY"
        disloc_label = f"CÂN BẰNG PARITY ({delta_f:+.1f} pts | Z={parity_z_score:+.2f}σ)"

    # 2. Lee-Ready Quote Rule + Whale Initiation
    atm_idx = (df["strike"].astype(float) - spot_price).abs().idxmin()
    atm_c_iv = float(df.loc[atm_idx, "callIV"]) if "callIV" in df.columns else 0.22
    atm_p_iv = float(df.loc[atm_idx, "putIV"]) if "putIV" in df.columns else 0.22
    if atm_c_iv > 2.0:
        atm_c_iv /= 100.0
    if atm_p_iv > 2.0:
        atm_p_iv /= 100.0

    signed_call_flow = 0.0
    signed_put_flow = 0.0
    dealer_hedge_flow = 0.0
    whale_initiations: list[dict[str, Any]] = []
    flow_candidates: list[dict[str, Any]] = []
    per_strike_flow: dict[float, dict[str, Any]] = {}

    n_df = len(df)
    k_all = df["strike"].to_numpy(dtype=np.float64)
    c_vol_all = df["callVolume"].fillna(0).to_numpy(dtype=np.float64).astype(np.int64) if "callVolume" in df.columns else np.zeros(n_df, dtype=np.int64)
    p_vol_all = df["putVolume"].fillna(0).to_numpy(dtype=np.float64).astype(np.int64) if "putVolume" in df.columns else np.zeros(n_df, dtype=np.int64)
    active_mask = (k_all > 0) & ((c_vol_all > 0) | (p_vol_all > 0))

    if active_mask.any():
        act_idx = np.flatnonzero(active_mask)

        def _act_arr(col: str, default: float = 0.0) -> np.ndarray:
            if col not in df.columns:
                return np.full(len(act_idx), default, dtype=np.float64)
            return df[col].fillna(default).to_numpy(dtype=np.float64)[act_idx]

        k_act = k_all[act_idx]
        c_vol_act, p_vol_act = c_vol_all[act_idx], p_vol_all[act_idx]
        c_oi_act = _act_arr("callOpenInterest").astype(np.int64)
        p_oi_act = _act_arr("putOpenInterest").astype(np.int64)

        c_bid, c_ask = _act_arr("callBid"), _act_arr("callAsk")
        c_last = _act_arr("callLatest") if "callLatest" in df.columns else _act_arr("callMid")
        c_iv = np.clip(np.where(_act_arr("callIV", atm_c_iv) > 2.0, _act_arr("callIV", atm_c_iv) / 100.0, _act_arr("callIV", atm_c_iv)), 0.05, 1.50)

        p_bid, p_ask = _act_arr("putBid"), _act_arr("putAsk")
        p_last = _act_arr("putLatest") if "putLatest" in df.columns else _act_arr("putMid")
        p_iv = np.clip(np.where(_act_arr("putIV", atm_p_iv) > 2.0, _act_arr("putIV", atm_p_iv) / 100.0, _act_arr("putIV", atm_p_iv)), 0.05, 1.50)

        c_spread = np.where(c_ask > c_bid, c_ask - c_bid, 1.0)
        w_c = np.where((c_bid > 0) & (c_ask > c_bid) & (c_last > 0), np.clip((2.0 * c_last - (c_bid + c_ask)) / c_spread, -1.0, 1.0), 0.0)
        p_spread = np.where(p_ask > p_bid, p_ask - p_bid, 1.0)
        w_p = np.where((p_bid > 0) & (p_ask > p_bid) & (p_last > 0), np.clip((2.0 * p_last - (p_bid + p_ask)) / p_spread, -1.0, 1.0), 0.0)

        log_sk = np.log(spot_price / k_act)
        d1_c = (log_sk + 0.5 * (c_iv ** 2) * t_years) / np.maximum(1e-5, c_iv * sqrt_t)
        d1_p = (log_sk + 0.5 * (p_iv ** 2) * t_years) / np.maximum(1e-5, p_iv * sqrt_t)
        inv_sqrt2 = 1.0 / math.sqrt(2.0)
        delta_c = df_disc * 0.5 * (1.0 + _ERF_VEC(d1_c * inv_sqrt2).astype(np.float64))
        delta_p = np.abs(df_disc * (0.5 * (1.0 + _ERF_VEC(d1_p * inv_sqrt2).astype(np.float64)) - 1.0))

        s_c_arr = c_vol_act * w_c
        s_p_arr = p_vol_act * w_p
        hedge_arr = (s_c_arr * delta_c) - (s_p_arr * delta_p)
        in_band_arr = np.abs(k_act - spot_price) <= 2500.0

        signed_call_flow = float(np.sum(s_c_arr[in_band_arr]))
        signed_put_flow = float(np.sum(s_p_arr[in_band_arr]))
        dealer_hedge_flow = float(np.sum(hedge_arr[in_band_arr]))

        for k, c_vol, p_vol, c_oi, p_oi, w_ci, w_pi, s_c, s_p, strike_hedge, in_band in zip(
            k_act.tolist(), c_vol_act.tolist(), p_vol_act.tolist(),
            c_oi_act.tolist(), p_oi_act.tolist(),
            w_c.tolist(), w_p.tolist(), s_c_arr.tolist(), s_p_arr.tolist(),
            hedge_arr.tolist(), in_band_arr.tolist(),
        ):
            is_whale_call = c_vol > c_oi and c_vol >= 50
            is_whale_put = p_vol > p_oi and p_vol >= 50
            if in_band and is_whale_call:
                whale_initiations.append({
                    "strike": k, "side": "CALL", "volume": c_vol, "oi": c_oi,
                    "new_contracts_min": c_vol - c_oi,
                    "siege_ratio": round(c_vol / max(1, c_oi), 2),
                    "aggressor": "BUY_TO_OPEN (LIFT ASK)" if w_ci >= 0 else "SELL_TO_OPEN (HIT BID)",
                })
            if in_band and is_whale_put:
                whale_initiations.append({
                    "strike": k, "side": "PUT", "volume": p_vol, "oi": p_oi,
                    "new_contracts_min": p_vol - p_oi,
                    "siege_ratio": round(p_vol / max(1, p_oi), 2),
                    "aggressor": "BUY_TO_OPEN (LIFT ASK)" if w_pi >= 0 else "SELL_TO_OPEN (HIT BID)",
                })

            item_dict = {
                "strike": k, "call_vol": c_vol, "put_vol": p_vol, "total_vol": c_vol + p_vol,
                "call_oi": c_oi, "put_oi": p_oi,
                "signed_call": round(s_c, 1), "signed_put": round(s_p, 1),
                "dealer_hedge_nq": round(strike_hedge, 1),
                "is_whale_new_oi": bool(is_whale_call or is_whale_put),
                "whale_side": "CALL" if is_whale_call else ("PUT" if is_whale_put else ""),
                "dominant_flow": (
                    "MUA CALL CHỦ ĐỘNG (Ép MM Mua NQ)" if strike_hedge > 25.0
                    else ("MUA PUT / XẢ CALL (Ép MM Bán NQ)" if strike_hedge < -25.0
                          else ("MUA NHẸ (MM Mua NQ)" if strike_hedge > 5.0
                                else ("BÁN NHẸ (MM Bán NQ)" if strike_hedge < -5.0 else "CÂN BẰNG / HAI CHIỀU")))
                ),
            }
            per_strike_flow[round(k, 1)] = item_dict
            if in_band:
                flow_candidates.append(item_dict)

    whale_initiations.sort(key=lambda x: x["new_contracts_min"], reverse=True)
    flow_candidates.sort(key=lambda x: x["total_vol"], reverse=True)

    if dealer_hedge_flow > 50.0:
        opt_regime, opt_label = "DEALER_FORCED_BUYING", f"ÉP DEALER MUA FUTURES (+{dealer_hedge_flow:,.0f} HĐ NQ)"
    elif dealer_hedge_flow < -50.0:
        opt_regime, opt_label = "DEALER_FORCED_SELLING", f"ÉP DEALER BÁN FUTURES ({dealer_hedge_flow:,.0f} HĐ NQ)"
    else:
        opt_regime, opt_label = "NEUTRAL_FLOW", f"CÂN BẰNG HEDGING ({dealer_hedge_flow:+,.0f} HĐ NQ)"

    candles = (m5_tape or {}).get("chart_candles") or (m5_tape or {}).get("candles") or []
    vpin_res = compute_vpin_bvc(candles)
    ols_res = compute_rolling_kyle_lambda_ols(candles)

    flip_integrity = evaluate_gamma_flip_integrity(
        spot_price=spot_price,
        zero_gamma_flip=zero_gamma_flip,
        dealer_hedge_flow=dealer_hedge_flow,
        forward_dislocation_pts=delta_f,
        bvc_buy_pct=float(vpin_res["bvc_buy_pct"]),
        kyle_lambda_regime=str(ols_res["kyle_lambda_regime"]),
    )

    resolved_session = session_tag or resolve_cme_session_liquidity()[0]
    eff_call_wall = float(call_wall or 0.0)
    eff_put_wall = float(put_wall or 0.0)
    dynamic_vacuum = compute_dynamic_liquidity_vacuum(candles, session_tag=resolved_session)
    struct_levels = [lvl for lvl in (eff_call_wall, eff_put_wall, zero_gamma_flip) if lvl is not None and float(lvl) > 0.0]
    institutional_fvgs = detect_institutional_fvgs(
        candles,
        vacuum_bar_times=dynamic_vacuum["vacuum_bar_times"],
        structural_levels=struct_levels,
        air_pockets=air_pockets,
        session_tag=resolved_session,
    )
    post_sweep_exec = classify_post_sweep_execution(
        candles=candles,
        spot_price=spot_price,
        call_wall=eff_call_wall,
        put_wall=eff_put_wall,
        vpin_pct=float(vpin_res["vpin_pct"]),
        kyle_regime=str(ols_res["kyle_lambda_regime"]),
        parity_z_score=parity_z_score,
        vrp_spread_pct=vrp_spread_pct,
        active_fvgs=institutional_fvgs,
        session_tag=resolved_session,
    )

    return {
        "implied_forward_price": round(f_opt, 2),
        "forward_dislocation_pts": delta_f,
        "parity_z_score": parity_z_score,
        "dislocation_regime": disloc_regime,
        "dislocation_label": disloc_label,
        "signed_call_flow": round(signed_call_flow, 1),
        "signed_put_flow": round(signed_put_flow, 1),
        "dealer_hedge_futures_flow": round(dealer_hedge_flow, 1),
        "options_flow_regime": opt_regime,
        "options_flow_label": opt_label,
        "whale_initiations": whale_initiations[:5],
        "top_flow_strikes": flow_candidates[:6],
        "per_strike_flow": per_strike_flow,
        "bvc_cvd_contracts": float(vpin_res["bvc_cvd_contracts"]),
        "bvc_buy_pct": float(vpin_res["bvc_buy_pct"]),
        "vpin_pct": float(vpin_res["vpin_pct"]),
        "vpin_regime": str(vpin_res["vpin_regime"]),
        "vpin_label": str(vpin_res["vpin_label"]),
        "kyle_lambda_ols": float(ols_res["kyle_lambda_ols"]),
        "kyle_lambda_regime": str(ols_res["kyle_lambda_regime"]),
        "kyle_lambda_label": str(ols_res["kyle_lambda_label"]),
        "flip_integrity_regime": flip_integrity["flip_integrity_regime"],
        "flip_integrity_label": flip_integrity["flip_integrity_label"],
        "flip_integrity_color": flip_integrity["flip_integrity_color"],
        "dynamic_vacuum": dynamic_vacuum,
        "institutional_fvgs": institutional_fvgs,
        "post_sweep_execution": post_sweep_exec,
    }
