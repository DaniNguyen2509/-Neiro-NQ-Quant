"""Neiro-NQ-Quant Tactical HTML Dashboard & v4.0 Cockpit Orchestrator.

Synchronized with Neiro-Gold-Quant v4.0 architecture:
- 2-Panel Side-by-Side Terminal (ADR-032) + Client-Side Vectorized Greeks (ADR-031)
- 3-Second Tactical Command Bar (Regime, Wall, Flow, Action)
- KHỐI 4 Visual Level Spine (NQ Index Points)
- KHỐI 6 4-Scenario Intraday Matrix (Squeeze, Fade, Rebound, Breakdown)
- Collapsible Drawers: ±10 Strikes Matrix, Malz SVI Volatility Smile, 7 KPIs, M5 Orderflow & Lee-Ready, Glossary
- Tab 2: 3-Panel Plotly Price Ladder (`plotly_panel.py`)
- Honest Data Banners + JSON Feeds (`version.json`, `nq_tactical_levels.json`, `tactical_levels.json`)
"""
from __future__ import annotations

import argparse
import datetime
import gc
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd
import plotly.graph_objects as go

from src.hud.data_loader import clean_val, load_options_dataset
from src.hud.neiro_terminal import render_neiro_orderflow_component
from src.hud.plotly_panel import build_plotly_terminal, build_plotly_view_html
from src.quant_engine.institutional import size_nq_contracts
from src.quant_engine.level_state import detect_strike_air_pockets
from src.quant_engine.state_machine import LevelStateMachine
from src.quant_engine.strategy import compute_tactical_intraday_matrix


def _normalize_air_pockets(df: pd.DataFrame, meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Collect and deduplicate air pocket zones between spot, walls, and wings."""
    strike_below = float(meta["strike_below"])
    strike_above = float(meta["strike_above"])
    put_wall = float(meta["put_wall"])
    call_wall = float(meta["call_wall"])

    raw_pockets = (
        list(meta.get("air_pockets", []))
        + detect_strike_air_pockets(df, strike_below, put_wall, threshold_ratio=0.40)
        + detect_strike_air_pockets(df, put_wall - 500.0, put_wall, threshold_ratio=0.40)
        + detect_strike_air_pockets(df, strike_above, call_wall, threshold_ratio=0.40)
        + detect_strike_air_pockets(df, call_wall, call_wall + 500.0, threshold_ratio=0.40)
    )

    normalized: List[Dict[str, Any]] = []
    seen = set()
    for p in raw_pockets:
        if isinstance(p, dict):
            p_from = float(p.get("from_strike", p.get("start_strike", p.get("from", 0.0))))
            p_to = float(p.get("to_strike", p.get("end_strike", p.get("to", 0.0))))
            avg_oi = float(p.get("avg_oi", 0.0))
        else:
            p_from = float(getattr(p, "start_strike", 0.0))
            p_to = float(getattr(p, "end_strike", 0.0))
            avg_oi = float(getattr(p, "avg_oi", 0.0))

        gap = abs(p_to - p_from)
        lo, hi = min(p_from, p_to), max(p_from, p_to)
        key = (round(lo, 1), round(hi, 1))
        if gap >= 5.0 and key not in seen:
            seen.add(key)
            normalized.append({
                "from": lo,
                "to": hi,
                "strike_nq": round((lo + hi) / 2.0, 2),
                "avg_oi": avg_oi,
                "gap": round(gap, 2),
                "severity": "CRITICAL" if avg_oi < 50.0 else ("HIGH" if avg_oi < 200.0 else "MEDIUM"),
            })
    return normalized


def _compute_cost_of_carry(meta: Dict[str, Any]) -> Dict[str, Any]:
    """Compute theoretical Futures F0 = S_NDX * exp((r - q)*T) and basis status."""
    spot = float(meta["spot_price"])
    basis = float(meta["basis_offset"])
    r_rate = float(meta.get("risk_free_rate", 0.045))
    div_yield_ndx = 0.0058
    t_carry = max(float(meta.get("dte_days", 1.0)), 0.5) / 365.0
    spot_underlying = float(meta.get("spot_underlying_ndx", spot - basis if abs(basis) > 0.01 else spot - 150.0))
    f0_theoretical = spot_underlying * math.exp((r_rate - div_yield_ndx) * t_carry)
    delta_f = spot - f0_theoretical

    if delta_f > 8.0:
        status, color = "PREMIUM &bull; MUA ĐUỔI", "#4ADE80"
    elif delta_f < -8.0:
        status, color = "DISCOUNT &bull; BÁN XẢ", "#F87171"
    else:
        status, color = "FAIR VALUE &bull; CÂN BẰNG", "#FACC15"

    return {
        "f0_theoretical": f0_theoretical,
        "delta_f": delta_f,
        "delta_status": status,
        "delta_color": color,
    }


def summarize_strike_oi(df: pd.DataFrame, strike: float, spot: float) -> tuple[int, str, str]:
    """Classifies total Open Interest at a strike against the active Nasdaq corridor mean."""
    if df.empty or "strike" not in df.columns:
        return 0, "MỎNG", "OI 0 (MỎNG)"

    strikes_arr = pd.to_numeric(df["strike"], errors="coerce").fillna(0.0)
    c_oi = pd.to_numeric(df.get("callOpenInterest", 0), errors="coerce").fillna(0.0)
    p_oi = pd.to_numeric(df.get("putOpenInterest", 0), errors="coerce").fillna(0.0)
    total_series = c_oi + p_oi

    match_mask = (strikes_arr - float(strike)).abs() < 2.0
    total_oi = int(round(float(total_series[match_mask].sum()))) if match_mask.any() else 0

    pos_mask = total_series > 0
    corridor_mask = pos_mask & ((strikes_arr - float(spot)).abs() <= 1000.0)
    if int(corridor_mask.sum()) >= 3:
        mean_oi = float(total_series[corridor_mask].mean())
    elif pos_mask.any():
        mean_oi = float(total_series[pos_mask].mean())
    else:
        mean_oi = 0.0

    tier = "MỎNG"
    if total_oi > 0 and mean_oi > 0:
        if total_oi >= mean_oi * 0.85:
            tier = "DÀY"
        elif total_oi >= mean_oi * 0.40:
            tier = "VỪA"
    return total_oi, tier, f"OI {total_oi:,} ({tier})"


def build_volatility_smile_figure(df_full: pd.DataFrame, meta: Dict[str, Any]) -> go.Figure:
    """Builds the Malz SVI Volatility Smile & Skew chart for Nasdaq Options."""
    spot = float(meta["spot_price"])
    sigma_atm = float(meta.get("sigma_atm", 0.22))
    rr25 = float(meta.get("rr25", -0.02))
    bf25 = float(meta.get("bf25", 0.02))
    dte_days = max(0.1, float(meta.get("dte_days", 1.0)))

    df_sub = df_full[(df_full["strike"] >= spot - 2500.0) & (df_full["strike"] <= spot + 2500.0)].copy()
    if df_sub.empty:
        df_sub = df_full.copy()

    strikes = df_sub["strike"].to_numpy(dtype=float)
    call_ivs = (df_sub["callIV"].to_numpy(dtype=float) * 100.0) if "callIV" in df_sub.columns else np.full(len(strikes), sigma_atm * 100.0)
    put_ivs = (df_sub["putIV"].to_numpy(dtype=float) * 100.0) if "putIV" in df_sub.columns else np.full(len(strikes), sigma_atm * 100.0)

    # Smooth Malz parabolic smile fit
    t_yr = max(dte_days / 365.0, 1.0 / 365.0)
    denom = max(0.05, sigma_atm * math.sqrt(t_yr))
    x_grid = np.linspace(float(strikes.min()), float(strikes.max()), 60) if len(strikes) >= 2 else np.array([spot])
    m_grid = np.log(np.maximum(1.0, x_grid) / max(1.0, spot)) / denom
    # Malz formula in delta-space approx: sigma(m) = sigma_atm + 0.5*rr25*m + 2*bf25*m^2
    smile_curve = np.clip((sigma_atm + 0.35 * rr25 * m_grid + 0.65 * bf25 * (m_grid ** 2)) * 100.0, 5.0, 120.0)

    fig = go.Figure()
    fig.add_trace(go.Scatter(x=strikes, y=np.where(put_ivs > 1.0, put_ivs, np.nan), mode="markers", name="Put IV (%)", marker=dict(color="#F87171", size=7)))
    fig.add_trace(go.Scatter(x=strikes, y=np.where(call_ivs > 1.0, call_ivs, np.nan), mode="markers", name="Call IV (%)", marker=dict(color="#4ADE80", size=7)))
    fig.add_trace(go.Scatter(x=x_grid, y=smile_curve, mode="lines", name="Malz SVI Fit", line=dict(color="#38BDF8", width=2.5)))
    fig.add_vline(x=spot, line_dash="dash", line_color="#FACC15", annotation_text=f"NQ {spot:,.0f}", annotation_font_color="#FACC15")

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0A0E17",
        plot_bgcolor="#0F172A",
        height=320,
        margin=dict(l=50, r=20, t=35, b=40),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="center", x=0.5),
        xaxis_title="Nasdaq Strike (NQ pts)",
        yaxis_title="Implied Volatility (%)",
    )
    return fig


def build_microstructure_pinning_table_html(df: pd.DataFrame, meta: Dict[str, Any]) -> str:
    """Builds the ±10 Strikes Microstructure Matrix table in Vietnamese."""
    spot = float(meta["spot_price"])
    atm_idx = (df["strike"] - spot).abs().idxmin()
    s_idx = max(0, int(atm_idx) - 10)
    e_idx = min(len(df), int(atm_idx) + 11)
    df_sub = df.iloc[s_idx:e_idx].sort_values("strike", ascending=False)

    rows = []
    for _, r in df_sub.iterrows():
        stk = float(r["strike"])
        gex = float(r.get("netGEX", 0.0))
        vex = float(r.get("netVEX", 0.0))
        chex = float(r.get("netCHEX", 0.0))
        c_oi = int(r.get("callOpenInterest", 0))
        p_oi = int(r.get("putOpenInterest", 0))
        c_vol = int(r.get("callVolume", 0))
        p_vol = int(r.get("putVolume", 0))
        g_col = "#4ADE80" if gex >= 0 else "#F87171"
        row_cls = "row-spot" if abs(stk - spot) <= float(meta.get("step", 50.0)) * 0.5 else ""
        rows.append(
            f"<tr class='{row_cls}'>"
            f"<td><b>NQ {stk:,.0f}</b></td>"
            f"<td style='color:{g_col}; font-weight:700;'>${gex:+.2f}M</td>"
            f"<td style='color:#86EFAC;'>{c_oi:,}</td>"
            f"<td style='color:#FCA5A5;'>{p_oi:,}</td>"
            f"<td style='color:#4ADE80;'>{c_vol:,}</td>"
            f"<td style='color:#F87171;'>{p_vol:,}</td>"
            f"<td style='color:#22D3EE;'>${vex:+.2f}M</td>"
            f"<td style='color:#C084FC;'>${chex:+.2f}M/d</td>"
            f"</tr>"
        )
    return (
        "<div style='overflow-x:auto;'><table><thead><tr>"
        "<th>Strike NQ</th><th>Net GEX ($M)</th><th>Call OI</th><th>Put OI</th>"
        "<th>Call Vol</th><th>Put Vol</th><th>Net VEX ($M)</th><th>Net CHEX ($M/d)</th>"
        "</tr></thead><tbody>" + "".join(rows) + "</tbody></table></div>"
    )


def generate_html_terminal(
    df: pd.DataFrame,
    meta: Dict[str, Any],
    fig: Optional[go.Figure] = None,
    fig_smile: Optional[go.Figure] = None,
) -> str:
    """Generate standalone v4.0 Cockpit + Dual-View HTML Terminal for Nasdaq."""
    meta["air_pockets"] = _normalize_air_pockets(df, meta)
    meta.setdefault("tactical_call_wall", meta["call_wall"])
    meta.setdefault("tactical_put_wall", meta["put_wall"])
    meta.setdefault("zero_gamma_flip", meta.get("abs_gex_strike", meta["atm_strike"]))

    if fig is None:
        fig = build_plotly_terminal(df, meta)
    if fig_smile is None:
        fig_smile = build_volatility_smile_figure(df, meta)

    carry = _compute_cost_of_carry(meta)
    neiro_comp = render_neiro_orderflow_component(meta, df)
    plotly_view_html = build_plotly_view_html(df, meta, fig, carry)
    pinning_table_html = build_microstructure_pinning_table_html(df, meta)
    smile_plotly_div = fig_smile.to_html(full_html=False, include_plotlyjs="cdn", config={"responsive": True, "displayModeBar": True}, div_id="plotly-smile-chart")

    spot = float(meta["spot_price"])
    atm_strike = float(meta["atm_strike"])
    call_wall = float(meta["call_wall"])
    call_wall_oi = int(meta["call_wall_oi"])
    put_wall = float(meta["put_wall"])
    put_wall_oi = int(meta["put_wall_oi"])
    call_wall_siege = float(meta.get("call_wall_siege", 0.0))
    put_wall_siege = float(meta.get("put_wall_siege", 0.0))
    call_wall_power = float(meta.get("call_wall_power", 0.0))
    put_wall_power = float(meta.get("put_wall_power", 0.0))
    total_gex = float(meta["total_net_gex"])
    total_vex = float(meta["total_net_vex"])
    total_chex = float(meta["total_net_chex"])
    expected_move = float(meta["expected_move_1s"])
    intraday_move = float(meta["intraday_rule16_move"])
    strike_above = float(meta["strike_above"])
    next_above = float(meta["next_above"])
    strike_below = float(meta["strike_below"])
    next_below = float(meta["next_below"])
    zero_gamma = float(meta.get("zero_gamma_flip", spot))
    sigma_atm = float(meta.get("sigma_atm", 0.22))
    rr25 = float(meta.get("rr25", 0.0))
    bf25 = float(meta.get("bf25", 0.02))
    skew_label = str(meta.get("skew_label", "CÂN BẰNG"))
    regime = str(meta.get("regime", "NEUTRAL"))
    contract_symbol = str(meta.get("contract_symbol") or "NQZ26")
    total_net_delta_contracts = float(meta.get("total_net_delta_contracts", 0.0))
    delta_tilt_label = str(meta.get("delta_tilt_label", "CÂN BẰNG"))
    max_tilt_strike = float(meta.get("max_tilt_strike", atm_strike))
    max_tilt_contracts = float(meta.get("max_tilt_contracts", 0.0))
    delta_tilt_color = "#4ADE80" if total_net_delta_contracts > 500 else ("#F87171" if total_net_delta_contracts < -500 else "#38BDF8")

    inst_flow = meta.get("institutional_orderflow") or {}
    bvc_cvd_val = float(inst_flow.get("bvc_cvd_contracts", 0.0))
    bvc_buy_pct = float(inst_flow.get("bvc_buy_pct", 50.0))
    vpin_pct = float(inst_flow.get("vpin_pct", 32.0))
    kyle_label = str(inst_flow.get("kyle_lambda_label", "THANH KHOẢN BÌNH THƯỜNG"))
    flip_verdict_lbl = str(inst_flow.get("flip_integrity_label", "⚖️ ĐANG KIỂM ĐỊNH TRỤC GAMMA FLIP"))
    delta_f_val = float(inst_flow.get("forward_dislocation_pts", 0.0))
    disloc_label = str(inst_flow.get("dislocation_label", "CÂN BẰNG PARITY"))
    dealer_hedge_val = float(inst_flow.get("dealer_hedge_futures_flow", 0.0))
    opt_flow_label = str(inst_flow.get("options_flow_label", "CÂN BẰNG HEDGING"))
    f_opt_val = float(inst_flow.get("implied_forward_price", spot))
    session_name = str(inst_flow.get("session_name", "NY_COMEX_DEEP"))
    atr_5m = float(meta.get("atr_5m", 22.0))

    # Calibrated KHỐI 6 Strategy Matrix
    k6_mat = compute_tactical_intraday_matrix(
        spot=spot,
        strike_above=strike_above,
        next_above=next_above,
        strike_below=strike_below,
        next_below=next_below,
        step=float(meta.get("step", 50.0)),
        call_wall=call_wall,
        put_wall=put_wall,
        zero_gamma=zero_gamma,
        major_up_wall=float(meta.get("major_up_wall", call_wall)),
        major_down_wall=float(meta.get("major_down_wall", put_wall)),
        has_up_air_pocket=bool(meta.get("has_up_air_pocket", False)),
        has_down_air_pocket=bool(meta.get("has_down_air_pocket", False)),
        regime=regime,
        vpin_pct=vpin_pct,
        call_wall_siege=call_wall_siege,
        put_wall_siege=put_wall_siege,
        session_tag=session_name,
        atr_5m=atr_5m,
    )
    sq, fd, rb, bd = k6_mat["squeeze"], k6_mat["fade"], k6_mat["rebound"], k6_mat["breakdown"]
    sz_sq = size_nq_contracts(sl_pts=sq["sl_dist"], gex_regime=regime)
    sz_fd = size_nq_contracts(sl_pts=fd["sl_dist"], gex_regime=regime)
    sz_rb = size_nq_contracts(sl_pts=rb["sl_dist"], gex_regime=regime)
    sz_bd = size_nq_contracts(sl_pts=bd["sl_dist"], gex_regime=regime)

    def _k6_gate_pill(item: dict[str, Any]) -> str:
        col = "#4ADE80" if item["active"] else "#94A3B8"
        bg = "rgba(34,197,94,0.16)" if item["active"] else "rgba(100,116,139,0.16)"
        bdr = "#22C55E" if item["active"] else "#475569"
        return f"<span class='badge' style='background:{bg}; color:{col}; border:1px solid {bdr}; margin-left:6px; font-size:9.5px;'>{item['status_badge']}</span>"

    # 3-Second Command Bar values
    is_pos = total_gex >= 5.0
    is_neg = total_gex <= -5.0
    cmd_reg_col = "#4ADE80" if is_pos else ("#F87171" if is_neg else "#FACC15")
    cmd_reg_txt = "LONG GAMMA (ƯU TIÊN FADE)" if is_pos else ("SHORT GAMMA (PHÁ CẢN)" if is_neg else "NEUTRAL GAMMA (CHỜ FLOW)")
    cmd_reg_sub = f"Net GEX ${total_gex:+.1f}M | Zero Gamma {zero_gamma:,.1f}"

    dist_cw, dist_pw = call_wall - spot, spot - put_wall
    nearest_wall_str = f"CW {call_wall:,.0f} (+{dist_cw:.0f}p)" if dist_cw <= dist_pw else f"PW {put_wall:,.0f} (-{dist_pw:.0f}p)"
    cmd_wall_col = "#FACC15" if meta.get("air_pockets") else "#38BDF8"
    cmd_wall_sub = f"Cản trên {strike_above:,.0f} | Sàn dưới {strike_below:,.0f} | AP: {len(meta.get('air_pockets', []))}"

    cmd_flow_col = "#F87171" if vpin_pct >= 65.0 else ("#4ADE80" if bvc_buy_pct >= 53.0 else "#FACC15")
    cmd_flow_txt = f"VPIN {vpin_pct:.1f}% | BVC {bvc_buy_pct:.0f}% Mua"
    cmd_flow_sub = f"MM Hedge: {dealer_hedge_val:+.0f} NQ | ΔF: {delta_f_val:+.1f}p"

    active_k6 = [k for k, v in [("BUY SQUEEZE", sq), ("SELL FADE", fd), ("BUY REBOUND", rb), ("SELL BREAKDOWN", bd)] if v["active"]]
    cmd_act_txt = " / ".join(active_k6) if active_k6 else "CHỜ TÍN HIỆU XÁC NHẬN"
    cmd_act_col = "#4ADE80" if active_k6 else "#94A3B8"
    cmd_act_sub = f"ATR M5: {atr_5m:.1f}p | MNQ Risk $100 (1% / $10k)"

    # Honesty Badges
    honesty_banners = []
    if meta.get("is_benchmark_fallback", False):
        honesty_banners.append('<span class="badge" style="background:#7F1D1D; color:#FCA5A5; border:1px solid #EF4444;">⚠️ CẢNH BÁO: ĐANG DÙNG BENCHMARK DỰ PHÒNG (KHÔNG PHẢI OPTIONS CHAIN LIVE)</span>')
    if meta.get("is_data_stale", False):
        honesty_banners.append(f'<span class="badge" style="background:#78350F; color:#FDE68A; border:1px solid #F59E0B;">⚠️ OPTIONS SNAPSHOT CŨ ({meta.get("file_age_hours", 0.0):.1f}h)</span>')
    if meta.get("feed_honesty") == "DELAYED_YAHOO_10M":
        honesty_banners.append('<span class="badge" style="background:rgba(245,158,11,0.16); color:#FACC15; border:1px solid #F59E0B;">⏱️ NẾN NQ=F TỪ YAHOO FINANCE (TRỄ ~10 PHÚT — CHƯA CÓ WORKER 0s)</span>')
    if meta.get("options_source_label") == "YFINANCE_QQQ_PROXY":
        honesty_banners.append('<span class="badge" style="background:rgba(56,189,248,0.14); color:#7DD3FC; border:1px solid #0284C7;">ℹ️ OPTIONS PROXY: QQQ × (NQ/QQQ) — KHÔNG PHẢI CME NQ OPTIONS TRỰC TIẾP</span>')
    honesty_bar_html = (
        f'<div style="display:flex; flex-wrap:wrap; gap:8px; justify-content:center; margin-bottom:8px;">{"".join(honesty_banners)}</div>'
        if honesty_banners else ""
    )

    _, _below_tier, _below_oi_tag = summarize_strike_oi(df, strike_below, spot)
    _, _above_tier, _above_oi_tag = summarize_strike_oi(df, strike_above, spot)
    _below_oi_col = "#64748B" if _below_tier == "MỎNG" else ("#4ADE80" if _below_tier == "DÀY" else "#FACC15")
    _above_oi_col = "#64748B" if _above_tier == "MỎNG" else ("#F87171" if _above_tier == "DÀY" else "#FACC15")

    m5_candles = (meta.get("m5_tape") or {}).get("candles") or []
    m5_rows = "".join(
        f"<tr><td>{c['time_vn']}</td><td>{c['open']:,.2f}</td><td style='color:#38BDF8;'>{c['high']:,.2f}</td>"
        f"<td style='color:#FACC15;'>{c['low']:,.2f}</td><td style='font-weight:700;'>{c['close']:,.2f}</td>"
        f"<td>{c['volume']:,}</td><td>{c['ratio']:.1f}x</td><td>{c['note']}</td></tr>"
        for c in reversed(m5_candles[-20:])
    ) or "<tr><td colspan='8' style='text-align:center; color:#64748B;'>Chưa có băng nến M1/M5 trực tiếp (Offline Snapshot).</td></tr>"

    top_flow_strikes = inst_flow.get("top_flow_strikes") or []
    opt_tape_rows = "".join(
        f"<tr><td style='color:#FACC15; font-weight:700;'>NQ {tf['strike']:,.0f}</td>"
        f"<td>{tf['call_vol']:,} / {tf['call_oi']:,}</td><td>{tf['put_vol']:,} / {tf['put_oi']:,}</td>"
        f"<td style='color:#38BDF8;'>{tf['signed_call']:+,.1f}</td><td style='color:#F59E0B;'>{tf['signed_put']:+,.1f}</td>"
        f"<td style='font-weight:700;'>{tf['dealer_hedge_nq']:+,.1f} HĐ</td><td>{tf['dominant_flow']}</td></tr>"
        for tf in top_flow_strikes[:5]
    ) or "<tr><td colspan='7' style='text-align:center; color:#64748B;'>Chưa ghi nhận đột biến Volume Options trong vùng tác chiến.</td></tr>"

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
    <link rel="icon" href="data:,">
    <title>NEIRO-NQ-QUANT v4.0 &bull; {contract_symbol} NASDAQ TACTICAL TERMINAL</title>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600;700;800&display=swap" rel="stylesheet">
    <script src="https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>
    <style>
{neiro_comp["neiro_css"]}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{ background-color: #070B12; color: #F8FAFC; font-family: 'Inter', sans-serif; padding: 10px; font-size: 13px; line-height: 1.45; }}
        .container {{ display: flex; flex-direction: column; width: 100%; max-width: 100%; margin: 0 auto; }}
        .cockpit-stage {{ display: flex; flex-direction: column; width: 100%; }}
        .cmd-3s-grid {{ display: grid; grid-template-columns: repeat(4, minmax(210px, 1fr)); gap: 10px; margin-bottom: 12px; }}
        @media (max-width: 1180px) {{ .cmd-3s-grid {{ grid-template-columns: repeat(2, minmax(210px, 1fr)); }} }}
        @media (max-width: 640px) {{
            .cmd-3s-grid {{ grid-template-columns: 1fr; }}
            .spine-track {{ flex-wrap: wrap; justify-content: center; gap: 8px; }}
            .spine-track > div:not(.spine-node) {{ display: none; }}
        }}
        .cmd-3s-card {{ background: #0B1220; border: 1px solid #1E293B; border-left: 4px solid #38BDF8; border-radius: 8px; padding: 10px 12px; }}
        .cmd-3s-lbl {{ font-size: 10px; font-weight: 700; color: #94A3B8; text-transform: uppercase; margin-bottom: 3px; }}
        .cmd-3s-val {{ font-size: 14px; font-weight: 800; font-family: 'JetBrains Mono', monospace; }}
        .cmd-3s-sub {{ font-size: 11px; color: #CBD5E1; font-family: 'JetBrains Mono', monospace; margin-top: 3px; }}
        .spine-container, .table-box, .chart-box {{ background: #0F172A; border: 1px solid #1E293B; border-radius: 10px; padding: 12px 14px; margin-bottom: 12px; }}
        .spine-track {{ display: flex; justify-content: space-between; align-items: center; padding: 8px 0; }}
        .spine-node {{ text-align: center; font-family: 'JetBrains Mono', monospace; }}
        .spine-node-title {{ font-size: 10px; color: #94A3B8; text-transform: uppercase; }}
        .spine-node-price {{ font-size: 13.5px; font-weight: 700; }}
        .spine-node-current {{ background: #FACC15; color: #000; padding: 4px 10px; border-radius: 6px; font-weight: 800; }}
        .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin-top: 10px; }}
        .kpi-card {{ background: #0B1220; border: 1px solid #1E293B; border-radius: 8px; padding: 10px 12px; }}
        .kpi-label {{ font-size: 10px; color: #94A3B8; text-transform: uppercase; font-weight: 700; }}
        .kpi-val {{ font-size: 19px; font-weight: 700; font-family: 'JetBrains Mono', monospace; }}
        .kpi-sub {{ font-size: 10.5px; color: #64748B; margin-top: 2px; }}
        .drawer-summary {{ cursor: pointer; list-style: none; display: flex; justify-content: space-between; align-items: center; font-family: 'JetBrains Mono', monospace; font-size: 12px; font-weight: 700; color: #CBD5E1; }}
        .drawer-hint {{ font-size: 10.5px; color: #38BDF8; font-weight: 600; }}
        .section-header {{ font-size: 13px; font-weight: 700; margin-bottom: 10px; color: #E2E8F0; display: flex; justify-content: space-between; align-items: center; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 12px; text-align: left; }}
        th {{ background: #111C33; color: #94A3B8; padding: 8px 10px; border-bottom: 1px solid #1E293B; }}
        td {{ padding: 8px 10px; border-bottom: 1px solid #162238; font-family: 'JetBrains Mono', monospace; }}
        .k6-row-active td {{ background: rgba(34, 197, 94, 0.08); }}
        .k6-row-locked td {{ opacity: 0.62; }}
        .row-spot {{ background: rgba(56, 189, 248, 0.12); }}
        .tag-buy {{ color: #4ADE80; font-weight: 700; }}
        .tag-sell {{ color: #F87171; font-weight: 700; }}
        .badge {{ display: inline-block; padding: 2px 7px; border-radius: 4px; font-size: 10.5px; font-weight: 700; font-family: 'JetBrains Mono', monospace; }}
        .badge-pos {{ background: rgba(74, 222, 128, 0.15); color: #4ADE80; border: 1px solid rgba(74, 222, 128, 0.4); }}
        .badge-neg {{ background: rgba(248, 113, 113, 0.15); color: #F87171; border: 1px solid rgba(248, 113, 113, 0.4); }}
        .badge-gold {{ background: rgba(250, 204, 21, 0.15); color: #FACC15; border: 1px solid rgba(250, 204, 21, 0.4); }}
        .glossary-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(280px, 1fr)); gap: 10px; margin-top: 8px; }}
        .glossary-item {{ background: #0B1120; border: 1px solid #1E293B; border-radius: 6px; padding: 9px 11px; font-size: 11.5px; }}
        .glossary-term {{ font-weight: 700; color: #38BDF8; font-family: 'JetBrains Mono', monospace; margin-bottom: 2px; }}
        .footer {{ text-align: center; font-size: 11px; color: #64748B; padding: 12px 0; border-top: 1px solid #1E293B; }}
    </style>
</head>
<body>
<div class="container">
    <div style="order: 0;">{honesty_bar_html}</div>
    <div class="cockpit-stage" style="order: 1;">
        {neiro_comp["nav_topbar_html"]}
        {neiro_comp["neiro_container_html"]}
        {plotly_view_html}
    </div>

    <!-- 3-SECOND TACTICAL COMMAND BAR -->
    <div id="tactical-3s-command-bar" class="cmd-3s-grid" style="order: 2;">
        <div class="cmd-3s-card" style="border-left-color: {cmd_reg_col};">
            <div class="cmd-3s-lbl">1. CHẾ ĐỘ THỊ TRƯỜNG (MM GAMMA)</div>
            <div class="cmd-3s-val" style="color: {cmd_reg_col};">{cmd_reg_txt}</div>
            <div class="cmd-3s-sub">{cmd_reg_sub}</div>
        </div>
        <div class="cmd-3s-card" style="border-left-color: {cmd_wall_col};">
            <div class="cmd-3s-lbl">2. BẪY &amp; BỨC TƯỜNG GẦN NHẤT</div>
            <div class="cmd-3s-val" style="color: {cmd_wall_col};">{nearest_wall_str}</div>
            <div class="cmd-3s-sub">{cmd_wall_sub}</div>
        </div>
        <div class="cmd-3s-card" style="border-left-color: {cmd_flow_col};">
            <div class="cmd-3s-lbl">3. ĐÁNH GIÁ ORDERFLOW (ĐỠ HAY PHÁ)</div>
            <div class="cmd-3s-val" style="color: {cmd_flow_col};">{cmd_flow_txt}</div>
            <div class="cmd-3s-sub">{cmd_flow_sub}</div>
        </div>
        <div class="cmd-3s-card" style="border-left-color: {cmd_act_col};">
            <div class="cmd-3s-lbl">4. LỆNH TÁC CHIẾN NGAY</div>
            <div class="cmd-3s-val" style="color: {cmd_act_col};">{cmd_act_txt}</div>
            <div class="cmd-3s-sub">{cmd_act_sub}</div>
        </div>
    </div>

    <!-- KHỐI 4: VISUAL LEVEL SPINE -->
    <div class="spine-container" style="order: 3;">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
            <div style="font-size:11px; font-weight:700; color:#94A3B8; text-transform:uppercase;">THƯỚC ĐO VỊ TRÍ GIÁ SO VỚI CÁC BỨC TƯỜNG MARKET MAKER:</div>
            <div style="font-size:11px; font-family:'JetBrains Mono', monospace; color:#64748B;">Đơn vị: CME E-mini Nasdaq (NQ pts)</div>
        </div>
        <div class="spine-track">
            <div class="spine-node">
                <div class="spine-node-title" style="color:#22C55E;">PUT WALL ({meta.get('put_wall_regime', 'NEUTRAL')})</div>
                <div class="spine-node-price" style="color:#22C55E;">{put_wall:,.0f}</div>
                <div style="font-size:10px; color:#64748B;">({put_wall_oi:,} OI | Siege: {put_wall_siege:.2f}x)</div>
            </div>
            <div style="flex:1; height:2px; background:#1E293B; margin:0 8px; position:relative;">
                <div style="position:absolute; top:-8px; left:50%; transform:translateX(-50%); font-size:10px; color:#64748B;">{spot - put_wall:+.0f}p</div>
            </div>
            <div class="spine-node">
                <div class="spine-node-title" style="color:#4ADE80;">SÀN DƯỚI</div>
                <div class="spine-node-price" style="color:#4ADE80;">{strike_below:,.0f}</div>
                <div style="font-size:10px; color:{_below_oi_col};">({_below_oi_tag})</div>
            </div>
            <div style="flex:1; height:2px; background:#FACC15; margin:0 8px; position:relative;">
                <div style="position:absolute; top:-8px; left:50%; transform:translateX(-50%); font-size:10px; color:#FACC15;">{spot - strike_below:+.0f}p</div>
            </div>
            <div class="spine-node">
                <div class="spine-node-title" style="color:#FACC15; font-weight:800;">GIÁ HIỆN TẠI</div>
                <div id="spine-current-price" class="spine-node-current">{spot:,.2f}</div>
            </div>
            <div style="flex:1; height:2px; background:#FACC15; margin:0 8px; position:relative;">
                <div style="position:absolute; top:-8px; left:50%; transform:translateX(-50%); font-size:10px; color:#FACC15;">{strike_above - spot:+.0f}p</div>
            </div>
            <div class="spine-node">
                <div class="spine-node-title" style="color:#F87171;">CẢN TRÊN</div>
                <div class="spine-node-price" style="color:#F87171;">{strike_above:,.0f}</div>
                <div style="font-size:10px; color:{_above_oi_col};">({_above_oi_tag})</div>
            </div>
            <div style="flex:1; height:2px; background:#1E293B; margin:0 8px; position:relative;">
                <div style="position:absolute; top:-8px; left:50%; transform:translateX(-50%); font-size:10px; color:#64748B;">{call_wall - spot:+.0f}p</div>
            </div>
            <div class="spine-node">
                <div class="spine-node-title" style="color:#EF4444;">CALL WALL ({meta.get('call_wall_regime', 'NEUTRAL')})</div>
                <div class="spine-node-price" style="color:#EF4444;">{call_wall:,.0f}</div>
                <div style="font-size:10px; color:#64748B;">({call_wall_oi:,} OI | Siege: {call_wall_siege:.2f}x)</div>
            </div>
        </div>
    </div>

    <!-- KHỐI 6: 4-SCENARIO INTRADAY TACTICAL MATRIX -->
    <details open class="table-box" style="order: 4;">
        <summary class="section-header" style="cursor:pointer; list-style:none;">
            <span>BẢNG TÁC CHIẾN LƯỚT SÓNG TRONG NGÀY (NASDAQ NQ / MNQ — 4 KỊCH BẢN)</span>
            <span class="drawer-hint">[Bấm để mở/thu gọn]</span>
        </summary>
        <div style="overflow-x:auto;">
            <table>
                <thead>
                    <tr>
                        <th>Chiến Lược</th>
                        <th>Vùng Kích Hoạt (NQ)</th>
                        <th>Entry NQ</th>
                        <th>Hard SL (NQ)</th>
                        <th>Take Profit (TP)</th>
                        <th>Size ($10K, 1% Risk)</th>
                        <th>Lý Do Cổng (Gate)</th>
                    </tr>
                </thead>
                <tbody>
                    <tr class="{'k6-row-active' if sq['active'] else 'k6-row-locked'}">
                        <td class="tag-buy">1. THUẬN CHIỀU BUY (Phá {strike_above:,.0f}){_k6_gate_pill(sq)}</td>
                        <td>Vượt &gt; {sq['entry'] - 2.0:,.1f}</td>
                        <td>{sq['entry']:,.1f}</td>
                        <td style="color:#F87171;">{sq['sl']:,.1f} (-{sq['sl_dist']:.1f}p)</td>
                        <td style="color:#4ADE80;">{sq['tp']:,.1f}</td>
                        <td style="color:#FACC15;">{sz_sq.recommended_mnq} MNQ ({sz_sq.recommended_nq} NQ)</td>
                        <td>{sq['gate_reason']}</td>
                    </tr>
                    <tr class="{'k6-row-active' if fd['active'] else 'k6-row-locked'}">
                        <td class="tag-sell">2. ĐẢO CHIỀU SELL (Fade {strike_above:,.0f}){_k6_gate_pill(fd)}</td>
                        <td>{strike_above - 8.0:,.1f} - {strike_above:,.1f}</td>
                        <td>{fd['entry']:,.1f}</td>
                        <td style="color:#F87171;">{fd['sl']:,.1f} (-{fd['sl_dist']:.1f}p)</td>
                        <td style="color:#4ADE80;">{fd['tp']:,.1f}</td>
                        <td style="color:#FACC15;">{sz_fd.recommended_mnq} MNQ ({sz_fd.recommended_nq} NQ)</td>
                        <td>{fd['gate_reason']}</td>
                    </tr>
                    <tr class="{'k6-row-active' if rb['active'] else 'k6-row-locked'}">
                        <td class="tag-buy">3. ĐẢO CHIỀU BUY (Sàn {strike_below:,.0f}){_k6_gate_pill(rb)}</td>
                        <td>{strike_below:,.1f} - {strike_below + 8.0:,.1f}</td>
                        <td>{rb['entry']:,.1f}</td>
                        <td style="color:#F87171;">{rb['sl']:,.1f} (-{rb['sl_dist']:.1f}p)</td>
                        <td style="color:#4ADE80;">{rb['tp']:,.1f}</td>
                        <td style="color:#FACC15;">{sz_rb.recommended_mnq} MNQ ({sz_rb.recommended_nq} NQ)</td>
                        <td>{rb['gate_reason']}</td>
                    </tr>
                    <tr class="{'k6-row-active' if bd['active'] else 'k6-row-locked'}">
                        <td class="tag-sell">4. THUẬN CHIỀU SELL (Thủng {strike_below:,.0f}){_k6_gate_pill(bd)}</td>
                        <td>Thủng &lt; {bd['entry'] + 2.0:,.1f}</td>
                        <td>{bd['entry']:,.1f}</td>
                        <td style="color:#F87171;">{bd['sl']:,.1f} (-{bd['sl_dist']:.1f}p)</td>
                        <td style="color:#4ADE80;">{bd['tp']:,.1f}</td>
                        <td style="color:#FACC15;">{sz_bd.recommended_mnq} MNQ ({sz_bd.recommended_nq} NQ)</td>
                        <td>{bd['gate_reason']}</td>
                    </tr>
                </tbody>
            </table>
        </div>
    </details>

    <!-- DRAWER: ±10 STRIKES MATRIX -->
    <details class="table-box" style="order: 6;">
        <summary class="drawer-summary">
            <span>BẢNG DỮ LIỆU VI CẤU TRÚC ±10 STRIKES NASDAQ</span>
            <span class="drawer-hint">[Bấm để mở/thu gọn]</span>
        </summary>
        <div style="margin-top: 10px;">{pinning_table_html}</div>
    </details>

    <!-- DRAWER: VOLATILITY SMILE & SKEW -->
    <details class="chart-box" style="order: 7;" ontoggle="if(this.open){{window.dispatchEvent(new Event('resize'));}}">
        <summary class="drawer-summary">
            <span>NASDAQ VOLATILITY SMILE &amp; SKEW (MALZ SVI • 25Δ RR: {rr25*100:+.2f}v)</span>
            <span class="drawer-hint">[Bấm để mở/thu gọn]</span>
        </summary>
        <div style="margin-top: 8px;">{smile_plotly_div}</div>
    </details>

    <!-- DRAWER: 7 KPIs -->
    <details class="table-box" style="order: 8;">
        <summary class="drawer-summary">
            <span>KPI TOÀN CẢNH CME E-MINI NASDAQ (GEX · DEX · SKEW · EXPECTED MOVE)</span>
            <span class="drawer-hint">[Bấm để mở/thu gọn]</span>
        </summary>
        <div class="kpi-grid">
            <div class="kpi-card">
                <div class="kpi-label">CME NQ Futures ({contract_symbol})</div>
                <div class="kpi-val" style="color:#FACC15;">{spot:,.2f}</div>
                <div class="kpi-sub">ATM: {atm_strike:,.0f} | Nguồn: {meta.get('futures_feed', 'SNAPSHOT')}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Market Regime &amp; Net GEX</div>
                <div class="kpi-val" style="color:{'#4ADE80' if total_gex >= 0 else '#F87171'};">{total_gex:+.1f}M</div>
                <div class="kpi-sub">{regime}</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Sổ Sách Dealer (Net Delta / DEX)</div>
                <div class="kpi-val" style="color:{delta_tilt_color};">{total_net_delta_contracts:+,.0f} HĐ</div>
                <div class="kpi-sub">{delta_tilt_label} (Tâm {max_tilt_strike:,.0f}: {max_tilt_contracts:+,.0f})</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Zero Gamma Flip ($S^*$) &amp; Siege</div>
                <div class="kpi-val" style="color:#F59E0B;">{zero_gamma:,.2f}</div>
                <div class="kpi-sub">CW Siege: {call_wall_siege:.2f}x | PW Siege: {put_wall_siege:.2f}x</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">1-Sigma Expected Move</div>
                <div class="kpi-val" style="color:#F59E0B;">&plusmn;{expected_move:,.1f}p</div>
                <div class="kpi-sub">Rule 16 Ngày: &plusmn;{intraday_move:,.1f}p</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Greeks Bậc 2 (VEX / CHEX)</div>
                <div class="kpi-val" style="color:#38BDF8;">{total_vex:+.1f}M / {total_chex:+.1f}M</div>
                <div class="kpi-sub">VEX / CHEX hàng ngày</div>
            </div>
            <div class="kpi-card">
                <div class="kpi-label">Dòng Tiền Quỹ (25Δ Skew)</div>
                <div class="kpi-val" style="color:{'#4ADE80' if rr25 > 0.005 else ('#F87171' if rr25 < -0.005 else '#38BDF8')};">{rr25*100:+.2f}v (Fly {bf25*100:+.2f}v)</div>
                <div class="kpi-sub">{skew_label}</div>
            </div>
        </div>
    </details>

    <!-- DRAWER: ORDERFLOW RECONSTRUCTION & M5 TAPE -->
    <details class="table-box" style="order: 9;">
        <summary class="drawer-summary">
            <span>BĂNG GIÁ M1/M5 &amp; ORDERFLOW TỔ CHỨC (LEE-READY / BVC / KYLE LAMBDA)</span>
            <span class="drawer-hint">[Bấm để mở/thu gọn]</span>
        </summary>
        <div style="margin-top:10px; font-size:11.5px; color:#94A3B8;">
            Parity F0: <b style="color:#38BDF8;">{f_opt_val:,.2f}</b> | {disloc_label} | {opt_flow_label} | {kyle_label}
        </div>
        <div style="overflow-x:auto; margin-top:8px;">
            <table>
                <thead><tr><th>Strike</th><th>Call Vol/OI</th><th>Put Vol/OI</th><th>Signed Call</th><th>Signed Put</th><th>Ép MM Hedge</th><th>Hành Vi</th></tr></thead>
                <tbody>{opt_tape_rows}</tbody>
            </table>
        </div>
        <div style="overflow-x:auto; margin-top:10px;">
            <table>
                <thead><tr><th>Giờ VN</th><th>Open</th><th>High</th><th>Low</th><th>Close</th><th>Vol</th><th>Ratio</th><th>Nhận Diện</th></tr></thead>
                <tbody>{m5_rows}</tbody>
            </table>
        </div>
    </details>

    <!-- DRAWER: GLOSSARY -->
    <details class="table-box" style="order: 10;">
        <summary class="drawer-summary">
            <span>TỪ ĐIỂN THUẬT NGỮ QUANT NASDAQ (BỎ TÚI)</span>
            <span class="drawer-hint">[Bấm để mở/thu gọn]</span>
        </summary>
        <div class="glossary-grid">
            <div class="glossary-item"><div class="glossary-term">Net GEX (Gamma Exposure)</div><div>Lực phòng hộ của Market Maker. Dương = ghìm biên độ (ưu tiên Fade); Âm = khuếch đại sóng (ưu tiên Breakout).</div></div>
            <div class="glossary-item"><div class="glossary-term">Call Wall / Put Wall (OTM Locked)</div><div>Trần kháng cự (Call >= Spot) và sàn đỡ (Put <= Spot) xếp hạng theo Gamma Power = OI × Gamma.</div></div>
            <div class="glossary-item"><div class="glossary-term">Zero Gamma Flip ($S^*$)</div><div>Ranh giới giải bằng Dekker-Brent thuần Python phân tách vùng Long Gamma vs Short Gamma.</div></div>
            <div class="glossary-item"><div class="glossary-term">Air Pocket (Túi chân không)</div><div>Vùng OI mỏng (&lt; 40% trung bình). Giá xuyên qua rất nhanh, tuyệt đối không chặn đầu dao rơi.</div></div>
            <div class="glossary-item"><div class="glossary-term">VPIN &amp; BVC CVD</div><div>Xấp xỉ độc tính dòng lệnh từ nến (Bulk Volume Classification), không phải Tick Level 2 CME.</div></div>
            <div class="glossary-item"><div class="glossary-term">25Δ Put Skew (Nasdaq)</div><div>Chỉ số chứng khoán Mỹ thường có Put Skew âm do quỹ mua Put bảo hiểm sập chỉ số.</div></div>
        </div>
    </details>

    <div class="footer" style="order: 11;">
        NEIRO-NQ-QUANT v4.0 &bull; NASDAQ-100 MICROSTRUCTURE TERMINAL &bull; ZERO-WASTE &amp; HONEST DATA ARCHITECTURE
    </div>
</div>
{neiro_comp["neiro_js_script"]}
</body>
</html>
"""


def _write_live_json_artifacts(version_data: dict[str, Any], targets: list[str]) -> list[str]:
    version_json_str = json.dumps(version_data, indent=2, default=str)
    written: list[str] = []
    for json_out in targets:
        jp = Path(json_out)
        jp.parent.mkdir(parents=True, exist_ok=True)
        jp.write_text(version_json_str, encoding="utf-8")
        written.append(str(jp))
    return written


def build_and_export_dashboard(
    csv_path: Optional[str] = "data/options_prices_NQZ26.csv",
    output_paths: Optional[List[str]] = None,
    basis: float = 0.0,
    multiplier: float = 20.0,
    source: str = "yfinance",
    spot: Optional[float] = None,
    json_output_path: str = "exports/nq_tactical_levels.json",
    write_root_artifacts: bool = False,
) -> str:
    """Build complete v4.0 Dual-View terminal and export HTML + tactical JSON feeds."""
    if not output_paths:
        output_paths = ["exports/latest_nq_dashboard.html", "exports/index.html"]

    df_full, meta = load_options_dataset(
        csv_path=csv_path,
        basis=basis,
        multiplier=multiplier,
        source=source,
        spot_override=spot,
    )
    fig = build_plotly_terminal(df_full, meta)
    fig_smile = build_volatility_smile_figure(df_full, meta)
    html_content = generate_html_terminal(df_full, meta, fig, fig_smile=fig_smile)

    all_html_targets = list(output_paths)
    if write_root_artifacts and "index.html" not in all_html_targets:
        all_html_targets.append("index.html")

    for out_p in all_html_targets:
        p = Path(out_p)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(html_content, encoding="utf-8")
        print(f"[+] [Dashboard] Exported terminal to: {p} ({p.stat().st_size:,} bytes)")

    json_path = Path(json_output_path)
    try:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        basis_ratio = max(1.0, float(meta.get("basis_ratio", 41.0)))
        pivot_nq = float(meta.get("s_implied", meta["atm_strike"]))
        gamma_flip_nq = float(meta.get("zero_gamma_flip", meta["strike_below"]))
        pin_nq = float(meta.get("pin_risk_magnet", meta["atm_strike"]))

        sm = LevelStateMachine()
        tactical_recs = sm.evaluate(
            current_nq_price=meta["spot_price"],
            metrics={
                "regime": meta["regime"],
                "total_net_gex_millions": meta["total_net_gex"],
                "nq_levels": {
                    "call_wall": meta["call_wall"],
                    "put_wall": meta["put_wall"],
                    "atm_synthetic_pivot": pivot_nq,
                    "pin_risk_magnet": pin_nq,
                    "gamma_flip": gamma_flip_nq,
                },
                "qqq_levels": {
                    "call_wall": round(meta["call_wall"] / basis_ratio, 2),
                    "put_wall": round(meta["put_wall"] / basis_ratio, 2),
                    "atm_synthetic_pivot": round(pivot_nq / basis_ratio, 2),
                    "pin_risk_magnet": round(pin_nq / basis_ratio, 2),
                    "gamma_flip": round(gamma_flip_nq / basis_ratio, 2),
                },
                "air_pockets": meta.get("air_pockets", []),
            },
        )
        now_utc = datetime.datetime.now(datetime.timezone.utc)
        now_vn = now_utc.astimezone(datetime.timezone(datetime.timedelta(hours=7)))
        inst_flow_v = meta.get("institutional_orderflow") or {}
        meta_safe = {k: v for k, v in meta.items() if k not in ("m5_tape", "real_candles", "squeeze_ladder")}

        json_feed = {
            "timestamp": now_utc.isoformat(),
            "synced_at_vn": now_vn.strftime("%d/%m/%Y %H:%M:%S VN"),
            "symbol": "QQQ" if source == "yfinance" else "NQ",
            "futures_symbol": "NQ=F",
            "source": source,
            "feed_honesty": meta.get("feed_honesty", "OFFLINE_SNAPSHOT"),
            "is_benchmark_fallback": bool(meta.get("is_benchmark_fallback", False)),
            "metrics": meta_safe,
            "tactical_recommendations": [
                {
                    "level_name": r.level_name,
                    "level_price_nq": r.level_price_nq,
                    "state": r.state.value,
                    "action": r.action,
                    "entry_guide": r.entry_guide,
                    "stop_loss_nq": r.stop_loss_nq,
                    "take_profit_nq": r.take_profit_nq,
                    "risk_warning": r.risk_warning,
                }
                for r in tactical_recs
            ],
        }
        json_path.write_text(json.dumps(json_feed, indent=2, default=str), encoding="utf-8")

        version_data = {
            "timestamp_utc": now_utc.isoformat(),
            "synced_at_vn": now_vn.strftime("%d/%m/%Y %H:%M:%S VN"),
            "spot_price": float(meta.get("spot_price", 0.0)),
            "atm_strike": float(meta.get("atm_strike", 0.0)),
            "call_wall": float(meta.get("call_wall", 0.0)),
            "put_wall": float(meta.get("put_wall", 0.0)),
            "call_wall_siege": float(meta.get("call_wall_siege", 0.0)),
            "put_wall_siege": float(meta.get("put_wall_siege", 0.0)),
            "zero_gamma_flip": float(meta.get("zero_gamma_flip", 0.0)),
            "regime": str(meta.get("regime", "NEUTRAL")),
            "total_net_gex": float(meta.get("total_net_gex", 0.0)),
            "total_net_vex": float(meta.get("total_net_vex", 0.0)),
            "total_net_chex": float(meta.get("total_net_chex", 0.0)),
            "strike_above": float(meta.get("strike_above", 0.0)),
            "next_above": float(meta.get("next_above", 0.0)),
            "strike_below": float(meta.get("strike_below", 0.0)),
            "next_below": float(meta.get("next_below", 0.0)),
            "step": float(meta.get("step", 50.0)),
            "dte_days": float(meta.get("dte_days", 1.0)),
            "contract_symbol": str(meta.get("contract_symbol") or "NQZ26"),
            "feed_honesty": str(meta.get("feed_honesty") or "OFFLINE_SNAPSHOT"),
            "vpin_pct": float(inst_flow_v.get("vpin_pct", 32.0)),
            "bvc_cvd_contracts": float(inst_flow_v.get("bvc_cvd_contracts", 0.0)),
            "bvc_buy_pct": float(inst_flow_v.get("bvc_buy_pct", 50.0)),
            "atr_5m": float(meta.get("atr_5m", 22.0)),
            "recent_candles": ((meta.get("m5_tape") if isinstance(meta.get("m5_tape"), dict) else {}).get("chart_candles") or [])[-60:],
        }
        v_targets = [str(json_path.parent / "version.json")]
        if write_root_artifacts:
            v_targets.extend(["exports/version.json", "version.json", "tactical_levels.json"])
        _write_live_json_artifacts(version_data, targets=list(dict.fromkeys(v_targets)))
        print(f"[+] [Dashboard] Exported JSON feeds to: {json_path}")
    except Exception as e:
        print(f"[!] Warning: Could not export JSON feed: {e}")

    del df_full, meta, fig, fig_smile, html_content
    gc.collect()
    return output_paths[0]


def main() -> None:
    parser = argparse.ArgumentParser(description="Neiro-NQ-Quant v4.0 Tactical HTML Dashboard Generator")
    parser.add_argument("--source", default="yfinance", choices=["yfinance", "csv"], help="Options data source")
    parser.add_argument("--input", default="data/options_prices_NQZ26.csv", help="Input options CSV dataset")
    parser.add_argument("--output", nargs="+", default=["exports/latest_nq_dashboard.html", "exports/index.html", "index.html"], help="Output HTML file path(s)")
    parser.add_argument("--basis", type=float, default=0.0, help="MT5 Spot Basis offset")
    parser.add_argument("--spot", type=float, default=None, help="Explicit market futures price override")
    parser.add_argument("--multiplier", type=float, default=20.0, help="Options multiplier (20 for NQ, 2 for MNQ)")
    parser.add_argument("--json-output", default="exports/nq_tactical_levels.json", help="Output JSON feed path")
    args = parser.parse_args()

    build_and_export_dashboard(
        csv_path=args.input,
        output_paths=args.output,
        basis=args.basis,
        multiplier=args.multiplier,
        source=args.source,
        spot=args.spot,
        json_output_path=args.json_output,
        write_root_artifacts=True,
    )


if __name__ == "__main__":
    main()
