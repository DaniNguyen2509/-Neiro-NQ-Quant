"""3-Panel Plotly Price Ladder & Tactical Playbook HTML builders for Neiro-NQ-Quant."""
from __future__ import annotations

from typing import Any, Dict

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots


def build_plotly_terminal(df_full: pd.DataFrame, meta: Dict[str, Any]) -> go.Figure:
    """Build 3-Panel Neiro-style dark terminal figure with anti-collision algorithm."""
    spot_price = meta["spot_price"]
    spot_mt5 = meta["spot_mt5"]
    atm_strike = meta["atm_strike"]
    call_wall = meta["call_wall"]
    call_wall_oi = meta["call_wall_oi"]
    put_wall = meta["put_wall"]
    put_wall_oi = meta["put_wall_oi"]
    step = meta["step"]
    buffer_val = meta["buffer_val"]
    strike_above = meta["strike_above"]
    next_above = meta["next_above"]
    strike_below = meta["strike_below"]
    next_below = meta["next_below"]
    secondary_support = meta["secondary_support"]

    atm_idx = (df_full["strike"] - atm_strike).abs().idxmin()
    half = 10
    s_idx = max(0, atm_idx - half)
    e_idx = min(len(df_full), atm_idx + half + 1)
    df = df_full.iloc[s_idx:e_idx].copy().reset_index(drop=True)
    strikes = df["strike"].values

    fig = make_subplots(
        rows=1, cols=3,
        shared_yaxes=True,
        horizontal_spacing=0.035,
        subplot_titles=(
            "<b>Panel 1: Net GEX ($M) & Mốc Chiến Thuật</b>",
            "<b>Panel 2: Dòng Tiền Volume vs Open Interest Nén</b>",
            "<b>Panel 3: Greeks Bậc 2 (Vanna & Charm)</b>",
        ),
        column_widths=[0.36, 0.36, 0.28],
    )

    colors_g = ["#4ADE80" if x >= 0 else "#F87171" for x in df["netGEX"]]
    fig.add_trace(
        go.Bar(
            y=df["strike"], x=df["netGEX"], orientation="h",
            marker_color=colors_g, name="Net GEX ($M)",
            hovertemplate="Strike: %{y:,.0f} pts<br>Net GEX: $%{x:+.2f}M<extra></extra>",
        ),
        row=1, col=1,
    )
    fig.add_vline(x=0, line_dash="solid", line_color="#475569", row=1, col=1)

    for col_idx in (1, 2, 3):
        fig.add_hline(y=spot_price, line_color="#38BDF8", line_width=2.2, row=1, col=col_idx)

    if strikes.min() <= call_wall <= strikes.max():
        fig.add_hline(y=call_wall, line_color="#A855F7", line_dash="dash", line_width=1.8, row=1, col=1)
    if strikes.min() <= put_wall <= strikes.max():
        fig.add_hline(y=put_wall, line_color="#34D399", line_dash="dash", line_width=1.8, row=1, col=1)

    spot_label = (
        f"◆ NQ FUTURES: {spot_price:,.1f}"
        if abs(spot_price - spot_mt5) < 0.1
        else f"◆ SPOT CME: {spot_price:,.1f} (MT5: ~{spot_mt5:,.1f})"
    )
    fig.add_annotation(
        x=0.98, y=spot_price,
        text=spot_label,
        showarrow=False, xanchor="right", xref="x domain", yref="y",
        font=dict(color="#FFFFFF", size=9.5, family="JetBrains Mono"),
        bgcolor="#0284C7", bordercolor="#38BDF8", borderwidth=1, borderpad=3,
        row=1, col=1,
    )

    if strikes.min() <= put_wall <= strikes.max():
        fig.add_annotation(
            x=0.03, y=put_wall - step * 0.15,
            text=f"<b>[PUT WALL {put_wall:,.0f}] ({put_wall_oi:,} OI)</b> &bull; Mua Rebound: {put_wall:,.0f}-{put_wall+15:,.0f} (SL: {put_wall-20:,.0f})",
            showarrow=True, arrowhead=2, arrowcolor="#EF4444", ax=0, ay=18,
            align="left", xref="x domain", yref="y",
            font=dict(color="#FEE2E2", size=8.5),
            bgcolor="rgba(127, 29, 29, 0.92)", bordercolor="#EF4444", borderwidth=1,
            row=1, col=1,
        )

    if strikes.min() <= strike_above <= strikes.max() and strike_above != call_wall:
        fig.add_annotation(
            x=0.03, y=strike_above + step * 0.15,
            text=f"<b>CỬA ẢI {strike_above:,.0f}</b> (Squeeze > {strike_above+buffer_val:,.1f} -> TP {next_above:,.0f})",
            showarrow=True, arrowhead=2, arrowcolor="#22C55E", ax=0, ay=-16,
            xref="x domain", yref="y", font=dict(color="#DCFCE7", size=8.5),
            bgcolor="rgba(20, 83, 45, 0.92)", bordercolor="#22C55E", borderwidth=1,
            row=1, col=1,
        )

    if strikes.min() <= strike_below <= strikes.max() and strike_below != put_wall and abs(strike_below - spot_price) > (step * 0.25):
        fig.add_annotation(
            x=0.03, y=strike_below - step * 0.15,
            text=f"<b>SÀN ĐỠ {strike_below:,.0f}</b> (Rebound: {strike_below-10:,.0f}-{strike_below+10:,.0f})",
            showarrow=True, arrowhead=2, arrowcolor="#38BDF8", ax=0, ay=16,
            xref="x domain", yref="y", font=dict(color="#E0F2FE", size=8.5),
            bgcolor="rgba(12, 74, 110, 0.92)", bordercolor="#38BDF8", borderwidth=1,
            row=1, col=1,
        )

    if strikes.min() <= secondary_support <= strikes.max() and secondary_support not in (put_wall, strike_below):
        fig.add_annotation(
            x=0.03, y=secondary_support - step * 0.15,
            text=f"<b>TRẠM NGHỈ {secondary_support:,.0f}</b> (TP Short / Đệm nấc 2 trước Put Wall {put_wall:,.0f})",
            showarrow=True, arrowhead=2, arrowcolor="#F59E0B", ax=0, ay=16,
            xref="x domain", yref="y", font=dict(color="#FEF3C7", size=8.5),
            bgcolor="rgba(180, 83, 9, 0.92)", bordercolor="#F59E0B", borderwidth=1,
            row=1, col=1,
        )

    fig.add_trace(go.Bar(y=df["strike"], x=df["callOpenInterest"], orientation="h", marker_color="#86EFAC", opacity=0.5, name="Call OI (Nền tích lũy)", hovertemplate="Strike: %{y:,.0f}<br>Call OI: %{x:,}<extra></extra>"), row=1, col=2)
    fig.add_trace(go.Bar(y=df["strike"], x=-df["putOpenInterest"], orientation="h", marker_color="#FCA5A5", opacity=0.5, name="Put OI (Nền tích lũy)", hovertemplate="Strike: %{y:,.0f}<br>Put OI: %{customdata:,}<extra></extra>", customdata=df["putOpenInterest"]), row=1, col=2)
    fig.add_trace(go.Bar(y=df["strike"], x=df["callVolume"], orientation="h", marker_color="#16A34A", name="Call Volume (Lực Mua)", hovertemplate="Strike: %{y:,.0f}<br>Call Vol: %{x:,}<extra></extra>"), row=1, col=2)
    fig.add_trace(go.Bar(y=df["strike"], x=-df["putVolume"], orientation="h", marker_color="#DC2626", name="Put Volume (Lực Bán)", hovertemplate="Strike: %{y:,.0f}<br>Put Vol: %{customdata:,}<extra></extra>", customdata=df["putVolume"]), row=1, col=2)
    fig.add_vline(x=0, line_dash="solid", line_color="#475569", row=1, col=2)

    fig.add_trace(go.Bar(y=df["strike"], x=df["netVEX"], orientation="h", marker_color="#FB923C", name="Net VEX ($M / 1% IV)", hovertemplate="Strike: %{y:,.0f}<br>Net VEX: $%{x:.2f}M<extra></extra>"), row=1, col=3)
    fig.add_trace(go.Bar(y=df["strike"], x=df["netCHEX"], orientation="h", marker_color="#22D3EE", name="Net CHEX ($M / ngày)", hovertemplate="Strike: %{y:,.0f}<br>Net CHEX: $%{x:.2f}M<extra></extra>"), row=1, col=3)
    fig.add_vline(x=0, line_dash="solid", line_color="#475569", row=1, col=3)

    top_vex_idx = df["netVEX"].abs().idxmax()
    top_vex_val = df.loc[top_vex_idx, "netVEX"]
    top_vex_stk = df.loc[top_vex_idx, "strike"]

    top_chex_idx = df["netCHEX"].abs().idxmax()
    top_chex_val = df.loc[top_chex_idx, "netCHEX"]
    top_chex_stk = df.loc[top_chex_idx, "strike"]

    if top_vex_stk == top_chex_stk:
        y_vex = top_vex_stk + step * 0.22
        y_chex = top_chex_stk - step * 0.22
    else:
        y_vex = top_vex_stk
        y_chex = top_chex_stk

    fig.add_annotation(
        x=top_vex_val, y=y_vex,
        text=f"◆ ĐỈNH VANNA ({top_vex_val:+.1f}M): V-Rebound",
        showarrow=False, xanchor="left" if top_vex_val >= 0 else "right",
        xref="x3", yref="y3", font=dict(color="#FDBA74", size=8.5),
        bgcolor="#1C1917", bordercolor="#FB923C", borderwidth=1, borderpad=2,
    )
    fig.add_annotation(
        x=top_chex_val, y=y_chex,
        text=f"ĐỈNH CHARM ({top_chex_val:+.1f}M): Ghìm giá đêm",
        showarrow=False, xanchor="right" if top_chex_val <= 0 else "left",
        xref="x3", yref="y3", font=dict(color="#67E8F9", size=8.5),
        bgcolor="#1C1917", bordercolor="#22D3EE", borderwidth=1, borderpad=2,
    )

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0A0E17",
        plot_bgcolor="#111827",
        font=dict(family="Inter, sans-serif", color="#F8FAFC"),
        height=740,
        margin=dict(l=75, r=30, t=115, b=45),
        legend=dict(orientation="h", yanchor="bottom", y=1.07, xanchor="center", x=0.5, font=dict(size=10)),
        barmode="relative",
    )

    tickvals = list(strikes)
    ticktext = [f"{s:,.0f}" for s in strikes]
    fig.update_yaxes(tickmode="array", tickvals=tickvals, ticktext=ticktext, gridcolor="#1E293B", row=1, col=1, title=dict(text="E-mini Nasdaq Strike Ladder (NQ pts)", font=dict(size=11)))
    fig.update_yaxes(tickmode="array", tickvals=tickvals, showticklabels=False, gridcolor="#1E293B", row=1, col=2)
    fig.update_yaxes(tickmode="array", tickvals=tickvals, showticklabels=False, gridcolor="#1E293B", row=1, col=3)

    fig.update_xaxes(gridcolor="#1E293B", title=dict(text="Net GEX ($M / 1% Move)", font=dict(size=10)), row=1, col=1)
    fig.update_xaxes(gridcolor="#1E293B", title=dict(text="Put OI/Vol (-) | Call OI/Vol (+)", font=dict(size=10)), row=1, col=2)

    max_vc = max(float(df["netVEX"].abs().max()), float(df["netCHEX"].abs().max()), 5.0)
    fig.update_xaxes(range=[-max_vc * 2.2, max_vc * 2.2], gridcolor="#1E293B", title=dict(text="Greeks Bậc 2 ($M Exposure)", font=dict(size=10)), row=1, col=3)

    return fig


def build_plotly_view_html(df: pd.DataFrame, meta: Dict[str, Any], fig: go.Figure, carry: Dict[str, Any]) -> str:
    """Render the 3-Panel Plotly view, KPI cards, tactical playbook tables, and strike table."""
    spot = meta["spot_price"]
    basis = meta["basis_offset"]
    spot_mt5 = meta["spot_mt5"]
    regime = meta["regime"]
    total_gex = meta["total_net_gex"]
    total_vex = meta["total_net_vex"]
    total_chex = meta["total_net_chex"]
    expected_move = meta["expected_move_1s"]
    intraday_move = meta["intraday_rule16_move"]
    call_wall = meta["call_wall"]
    call_wall_oi = meta["call_wall_oi"]
    put_wall = meta["put_wall"]
    put_wall_oi = meta["put_wall_oi"]
    step = meta["step"]
    buffer_val = meta["buffer_val"]
    strike_above = meta["strike_above"]
    next_above = meta["next_above"]
    strike_below = meta["strike_below"]
    secondary_support = meta["secondary_support"]
    atm_pivot = meta.get("s_implied", meta["atm_strike"])

    hard_sl_pts = min(step * 0.35, 25.0)
    fade_sl_pts = min(step * 0.30, 20.0)

    plotly_div = fig.to_html(full_html=False, include_plotlyjs="cdn", config={"responsive": True, "displayModeBar": True})

    if "POSITIVE" in regime:
        regime_badge = '<span class="badge badge-pos" id="regime-badge">POSITIVE GAMMA (NÉN BIẾN ĐỘ / FADE)</span>'
        regime_color = "#4ADE80"
    elif "NEGATIVE" in regime:
        regime_badge = '<span class="badge badge-neg" id="regime-badge">NEGATIVE GAMMA (KHUẾCH ĐẠI / BREAKOUT)</span>'
        regime_color = "#F87171"
    else:
        regime_badge = '<span class="badge badge-gold" id="regime-badge">NEUTRAL TRANSITION (CÂN BẰNG)</span>'
        regime_color = "#FACC15"

    f0_theoretical = carry["f0_theoretical"]
    delta_f = carry["delta_f"]
    delta_color = carry["delta_color"]
    delta_status = carry["delta_status"]

    if abs(basis) < 0.01:
        kpi_card_1 = f"""
        <div class="kpi-card" style="background:#0F172A; border:1px solid #1E293B; border-radius:8px; padding:12px 16px;">
            <div class="kpi-label" style="font-size:11px; color:#94A3B8; font-weight:700;">SPOT CME FUTURES (F0) &mdash; CME GLOBEX</div>
            <div class="kpi-val" style="color:#60A5FA; font-size:22px; font-weight:800; font-family:'JetBrains Mono';" id="kpi-spot-display">NQ <span id="kpi-spot-num">{spot:,.1f}</span></div>
            <div class="kpi-sub" style="font-size:11px; color:#94A3B8; margin-top:4px;">F0 Lý Thuyết: <b id="kpi-fair-f0">{f0_theoretical:,.1f}</b> | Độ Lệch &Delta;F: <b id="kpi-delta-f" style="color:{delta_color};">{delta_f:+.1f} pts</b> (<span id="kpi-delta-status">{delta_status}</span>)</div>
        </div>"""
        th_mt5 = td_mt5_1 = td_mt5_2 = td_mt5_3 = td_mt5_4 = td_mt5_5 = td_mt5_6 = ""
        col_cme_act, col_cme_ent, col_cme_sl = "Vùng Kích Hoạt (NQ)", "Entry NQ", "Hard SL (NQ)"
        micro_header = "BẢNG DỮ LIỆU ĐỊNH LƯỢNG MICROSTRUCTURE TỪNG STRIKE (E-MINI NASDAQ FUTURES)"
    else:
        kpi_card_1 = f"""
        <div class="kpi-card" style="background:#0F172A; border:1px solid #1E293B; border-radius:8px; padding:12px 16px;">
            <div class="kpi-label" style="font-size:11px; color:#94A3B8; font-weight:700;">SPOT CME FUTURES &mdash; SPOT MT5 (Quy đổi)</div>
            <div class="kpi-val" style="color:#60A5FA; font-size:22px; font-weight:800; font-family:'JetBrains Mono';" id="kpi-spot-display">NQ <span id="kpi-spot-num">{spot:,.1f}</span> <span style="font-size:15px; color:#38BDF8;">(MT5: ~<span id="kpi-mt5-num">{spot_mt5:,.1f}</span>)</span></div>
            <div class="kpi-sub" style="font-size:11px; color:#94A3B8; margin-top:4px;">F0 Lý Thuyết: <b id="kpi-fair-f0">{f0_theoretical:,.1f}</b> | Độ Lệch &Delta;F: <b id="kpi-delta-f" style="color:{delta_color};">{delta_f:+.1f} pts</b> (<span id="kpi-delta-status">{delta_status}</span>)</div>
        </div>"""
        th_mt5 = "<th>MT5 Spot (~ Basis)</th>"
        td_mt5_1 = f'<td style="color:#38BDF8; font-weight:600;">~{strike_above + buffer_val + 2.0 - basis:,.1f}</td>'
        td_mt5_2 = f'<td style="color:#38BDF8; font-weight:600;">~{strike_above - 2.0 - basis:,.1f}</td>'
        td_mt5_3 = f'<td style="color:#38BDF8; font-weight:600;">~{strike_below + 3.0 - basis:,.1f}</td>'
        td_mt5_4 = f'<td style="color:#38BDF8; font-weight:600;">~{strike_below - buffer_val - 2.0 - basis:,.1f}</td>'
        td_mt5_5 = f'<td style="color:#38BDF8; font-weight:600;">~{call_wall - 3.0 - basis:,.1f}</td>'
        td_mt5_6 = f'<td style="color:#38BDF8; font-weight:600;">~{put_wall + 3.0 - basis:,.1f}</td>'
        col_cme_act, col_cme_ent, col_cme_sl = "Vùng Kích Hoạt (CME)", "Entry CME", "Hard SL (CME)"
        micro_header = "BẢNG DỮ LIỆU ĐỊNH LƯỢNG MICROSTRUCTURE TỪNG STRIKE (E-MINI NASDAQ & MT5 SPOT)"

    rows_html = []
    for _, row in df.sort_values("strike", ascending=False).iterrows():
        stk_val = float(row["strike"])
        gex_val = float(row.get("netGEX", 0.0))
        gex_color = "#4ADE80" if gex_val >= 0 else "#F87171"
        row_cls = ' class="row-spot"' if abs(stk_val - spot) <= (step * 0.5) else ""
        rows_html.append(
            f'<tr{row_cls} id="row-strike-{int(stk_val)}">'
            f'<td style="padding:6px 10px;"><b>NQ {stk_val:,.0f}</b></td>'
            f'<td style="padding:6px 10px; color:{gex_color}; font-weight:600;" id="cell-gex-{int(stk_val)}">${gex_val:+.2f}M</td>'
            f'<td style="padding:6px 10px; color:#86EFAC;">{int(row.get("callOpenInterest", 0)):,}</td>'
            f'<td style="padding:6px 10px; color:#FCA5A5;">{int(row.get("putOpenInterest", 0)):,}</td>'
            f'<td style="padding:6px 10px; color:#16A34A;">{int(row.get("callVolume", 0)):,}</td>'
            f'<td style="padding:6px 10px; color:#DC2626;">{int(row.get("putVolume", 0)):,}</td>'
            f'<td style="padding:6px 10px; color:#FB923C;">${float(row.get("netVEX", 0.0)):+.2f}M</td>'
            f'<td style="padding:6px 10px; color:#22D3EE;">${float(row.get("netCHEX", 0.0)):+.2f}M</td>'
            "</tr>"
        )
    table_rows_html = "\n".join(rows_html)

    return f"""
    <div id="plotly-view-container" style="display:none; flex:1; width:100%; height:calc(100vh - 56px); overflow-y:auto; padding:16px 20px; background:#0A0E17; box-sizing:border-box;">
        <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:12px; margin-bottom:16px;">
            {kpi_card_1}
            <div class="kpi-card" style="background:#0F172A; border:1px solid #1E293B; border-radius:8px; padding:12px 16px;">
                <div class="kpi-label" style="font-size:11px; color:#94A3B8; font-weight:700;">MARKET REGIME & NET GEX</div>
                <div class="kpi-val" style="color:{regime_color}; font-size:22px; font-weight:800; font-family:'JetBrains Mono';">${total_gex:+.1f}M GEX</div>
                <div class="kpi-sub" style="font-size:11px; margin-top:4px;">{regime_badge}</div>
            </div>
            <div class="kpi-card" style="background:#0F172A; border:1px solid #1E293B; border-radius:8px; padding:12px 16px;">
                <div class="kpi-label" style="font-size:11px; color:#94A3B8; font-weight:700;">BIÊN ĐỘ 1-SIGMA EXPECTED MOVE</div>
                <div class="kpi-val" style="color:#FACC15; font-size:22px; font-weight:800; font-family:'JetBrains Mono';">&plusmn;{expected_move:,.1f} pts</div>
                <div class="kpi-sub" style="font-size:11px; color:#94A3B8; margin-top:4px;">Intraday (Rule of 16): <b>&plusmn;{intraday_move:,.1f} pts</b> | {spot-intraday_move:,.0f} &ndash; {spot+intraday_move:,.0f}</div>
            </div>
            <div class="kpi-card" style="background:#0F172A; border:1px solid #1E293B; border-radius:8px; padding:12px 16px;">
                <div class="kpi-label" style="font-size:11px; color:#94A3B8; font-weight:700;">GREEKS BẬC 2 (VANNA & CHARM)</div>
                <div class="kpi-val" style="color:#22D3EE; font-size:22px; font-weight:800; font-family:'JetBrains Mono';">${total_vex:+.1f}M / ${total_chex:+.1f}M</div>
                <div class="kpi-sub" style="font-size:11px; color:#94A3B8; margin-top:4px;">Net VEX (1% IV) | Net CHEX (Ngày decay)</div>
            </div>
        </div>

        <div style="background:#0F172A; border:1px solid #1E293B; border-radius:8px; padding:8px; margin-bottom:18px;">
            {plotly_div}
        </div>

        <div class="table-box" style="background:#0F172A; border:1px solid #1E293B; border-radius:8px; padding:14px; margin-bottom:18px; overflow-x:auto;">
            <div style="font-weight:700; color:#38BDF8; margin-bottom:10px; font-size:12.5px; font-family:'JetBrains Mono';">
                PHẦN 1: BẢNG TÁC CHIẾN LƯỚT SÓNG TRONG NGÀY (INTRADAY SCALPING - ĂN 30-50 ĐIỂM NQ)
            </div>
            <table style="width:100%; border-collapse:collapse; font-size:11.5px; font-family:'JetBrains Mono';">
                <thead>
                    <tr style="background:#111C33; color:#94A3B8; text-align:left;">
                        <th style="padding:8px 10px;">Chiến Lược</th>
                        <th style="padding:8px 10px;">{col_cme_act}</th>
                        {th_mt5}
                        <th style="padding:8px 10px;">{col_cme_ent}</th>
                        <th style="padding:8px 10px;">{col_cme_sl}</th>
                        <th style="padding:8px 10px;">Take Profit (TP)</th>
                        <th style="padding:8px 10px;">Kịch Bản Tác Chiến</th>
                    </tr>
                </thead>
                <tbody>
                    <tr style="border-bottom:1px solid #162238;">
                        <td style="padding:8px 10px; color:#4ADE80; font-weight:700;">1. SQUEEZE BUY (Vượt Cửa Ải)</td>
                        <td style="padding:8px 10px;">Vượt &gt; {strike_above + buffer_val:,.1f}</td>
                        {td_mt5_1}
                        <td style="padding:8px 10px;">{strike_above + buffer_val + 2.0:,.1f}</td>
                        <td style="padding:8px 10px;">{strike_above + buffer_val - hard_sl_pts:,.1f}</td>
                        <td style="padding:8px 10px;">{next_above:,.1f}</td>
                        <td style="padding:8px 10px; color:#94A3B8; font-family:sans-serif;">Breakout nén biến độ -> MM quét lệnh Short Gamma.</td>
                    </tr>
                    <tr style="border-bottom:1px solid #162238;">
                        <td style="padding:8px 10px; color:#F87171; font-weight:700;">2. FADE SHORT (Cản Tiền Tuyến)</td>
                        <td style="padding:8px 10px;">Chạm {strike_above - buffer_val:,.1f} - {strike_above:,.1f}</td>
                        {td_mt5_2}
                        <td style="padding:8px 10px;">{strike_above - 2.0:,.1f}</td>
                        <td style="padding:8px 10px;">{strike_above + fade_sl_pts:,.1f}</td>
                        <td style="padding:8px 10px;">{atm_pivot:,.1f}</td>
                        <td style="padding:8px 10px; color:#94A3B8; font-family:sans-serif;">Đỉnh Gamma nén giá, chặn đà tăng quay về trục Pivot.</td>
                    </tr>
                    <tr style="border-bottom:1px solid #162238;">
                        <td style="padding:8px 10px; color:#38BDF8; font-weight:700;">3. REBOUND BUY (Bắt Sàn Đỡ)</td>
                        <td style="padding:8px 10px;">Chạm {strike_below:,.1f} - {strike_below + buffer_val:,.1f}</td>
                        {td_mt5_3}
                        <td style="padding:8px 10px;">{strike_below + 3.0:,.1f}</td>
                        <td style="padding:8px 10px;">{strike_below - fade_sl_pts:,.1f}</td>
                        <td style="padding:8px 10px;">{atm_pivot:,.1f}</td>
                        <td style="padding:8px 10px; color:#94A3B8; font-family:sans-serif;">Đệm Put hấp thụ lực bán, hồi phục kỹ thuật trong phiên.</td>
                    </tr>
                    <tr style="border-bottom:1px solid #162238;">
                        <td style="padding:8px 10px; color:#EF4444; font-weight:700;">4. BREAKDOWN SHORT (Thủng Sàn Đỡ)</td>
                        <td style="padding:8px 10px;">Thủng &lt; {strike_below - buffer_val:,.1f}</td>
                        {td_mt5_4}
                        <td style="padding:8px 10px;">{strike_below - buffer_val - 2.0:,.1f}</td>
                        <td style="padding:8px 10px;">{strike_below + hard_sl_pts:,.1f}</td>
                        <td style="padding:8px 10px;">{secondary_support:,.1f}</td>
                        <td style="padding:8px 10px; color:#94A3B8; font-family:sans-serif;">Vỡ đệm hỗ trợ -> Trượt chân không về trạm nghỉ kế tiếp.</td>
                    </tr>
                </tbody>
            </table>
        </div>

        <div class="table-box" style="background:#0F172A; border:1px solid #1E293B; border-radius:8px; padding:14px; margin-bottom:18px; overflow-x:auto;">
            <div style="font-weight:700; color:#F59E0B; margin-bottom:10px; font-size:12.5px; font-family:'JetBrains Mono';">
                PHẦN 2: BẢNG TÁC CHIẾN PHỤC KÍCH THÀNH TRÌ (STRUCTURAL SWING WALLS - ĐÁNH SÓNG LỚN)
            </div>
            <table style="width:100%; border-collapse:collapse; font-size:11.5px; font-family:'JetBrains Mono';">
                <thead>
                    <tr style="background:#111C33; color:#94A3B8; text-align:left;">
                        <th style="padding:8px 10px;">Thành Trì</th>
                        <th style="padding:8px 10px;">Vị Trí Mốc Cản</th>
                        {th_mt5}
                        <th style="padding:8px 10px;">Hành Động Khuyên Dùng</th>
                        <th style="padding:8px 10px;">Hard SL</th>
                        <th style="padding:8px 10px;">Mục Tiêu TP (Swing)</th>
                        <th style="padding:8px 10px;">Bản Chất Dòng Tiền Tổ Chức</th>
                    </tr>
                </thead>
                <tbody>
                    <tr style="border-bottom:1px solid #162238;">
                        <td style="padding:8px 10px; color:#A855F7; font-weight:700;">CALL WALL ({call_wall_oi:,} OI)</td>
                        <td style="padding:8px 10px;">NQ {call_wall:,.1f}</td>
                        {td_mt5_5}
                        <td style="padding:8px 10px; color:#F87171; font-weight:600;">SELL SWING (Fade Call Wall)</td>
                        <td style="padding:8px 10px;">{call_wall + 25.0:,.1f}</td>
                        <td style="padding:8px 10px;">{atm_pivot:,.1f} &rarr; {put_wall:,.1f}</td>
                        <td style="padding:8px 10px; color:#94A3B8; font-family:sans-serif;">Trần bê tông cốt thép của quỹ lớn.</td>
                    </tr>
                    <tr style="border-bottom:1px solid #162238;">
                        <td style="padding:8px 10px; color:#34D399; font-weight:700;">PUT WALL ({put_wall_oi:,} OI)</td>
                        <td style="padding:8px 10px;">NQ {put_wall:,.1f}</td>
                        {td_mt5_6}
                        <td style="padding:8px 10px; color:#4ADE80; font-weight:600;">BUY SWING (Bắt Đáy Bệ Đỡ)</td>
                        <td style="padding:8px 10px;">{put_wall - 25.0:,.1f}</td>
                        <td style="padding:8px 10px;">{atm_pivot:,.1f} &rarr; {call_wall:,.1f}</td>
                        <td style="padding:8px 10px; color:#94A3B8; font-family:sans-serif;">Đáy thép phòng hộ tối cao của Market Makers.</td>
                    </tr>
                </tbody>
            </table>
        </div>

        <div class="table-box" style="background:#0F172A; border:1px solid #1E293B; border-radius:8px; padding:14px; margin-bottom:18px; overflow-x:auto;">
            <div style="font-weight:700; color:#E2E8F0; margin-bottom:10px; font-size:12.5px; font-family:'JetBrains Mono';">
                {micro_header}
            </div>
            <table style="width:100%; border-collapse:collapse; font-size:11px; font-family:'JetBrains Mono';">
                <thead>
                    <tr style="background:#111C33; color:#94A3B8; text-align:left;">
                        <th style="padding:6px 10px;">NQ Strike</th>
                        <th style="padding:6px 10px;">Net GEX ($M)</th>
                        <th style="padding:6px 10px;">Call OI</th>
                        <th style="padding:6px 10px;">Put OI</th>
                        <th style="padding:6px 10px;">Call Vol</th>
                        <th style="padding:6px 10px;">Put Vol</th>
                        <th style="padding:6px 10px;">Net VEX ($M)</th>
                        <th style="padding:6px 10px;">Net CHEX ($M/d)</th>
                    </tr>
                </thead>
                <tbody>
                    {table_rows_html}
                </tbody>
            </table>
        </div>
    </div>
    """
