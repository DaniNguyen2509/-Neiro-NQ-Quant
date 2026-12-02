"""src/hud/neiro_terminal.py

All-in-One NEIRO Orderflow & Greeks Terminal Component for CME E-mini Nasdaq-100 (NQ / MNQ).
Synchronized with Neiro-Gold-Quant v4.0 architecture (ADR-030, ADR-031, ADR-032):
- 2-Panel Side-by-Side Layout (ADR-032):
    * Left Panel (~70%): Pure Full-Bleed Lightweight Charts 4.2 + Air Pockets, POC/VAH/VAL, Walls, FVGs
    * Right Panel (~30%): 6-Column Profile Matrix [VOL | FLOW | GEX | VEX | CHEX | THETA] + NQ Strikes
- Client-Side Vectorized Black-76 Greeks & Elastic GEX Engine (ADR-031):
    * `recomputeLiveGreeksAndWalls(liveSpot)` + Bisection Zero Gamma Flip (<1ms)
    * Client-side Session Volume Profile (`computeVolumeProfile`)
- Honest Feed Attribution (Zero-BS Policy):
    * Never fabricates random-walk candles (`generateRealisticNqCandles` returns single flat anchor)
    * Explicitly distinguishes 0s Cloud Worker feed vs ~10m delayed Yahoo NQ=F vs Static Snapshot
"""
from __future__ import annotations

import json
from typing import Any
import pandas as pd


def render_neiro_orderflow_component(meta: dict[str, Any], df: pd.DataFrame) -> dict[str, str]:
    """Generates HTML, CSS, and JS artifacts for Neiro-NQ-Quant v4.0 Tactical Cockpit."""
    spot = float(meta.get("spot_price", 25000.0))
    spot_mt5 = float(meta.get("spot_mt5", spot))
    basis_offset = float(meta.get("basis_offset", 0.0) or 0.0)
    atm_strike = float(meta.get("atm_strike", spot))
    call_wall = float(meta.get("tactical_call_wall") or meta.get("call_wall", spot + 300.0))
    put_wall = float(meta.get("tactical_put_wall") or meta.get("put_wall", spot - 300.0))
    call_wall_oi = int(meta.get("call_wall_oi", 0))
    put_wall_oi = int(meta.get("put_wall_oi", 0))
    call_wall_siege = float(meta.get("call_wall_siege", 0.0))
    put_wall_siege = float(meta.get("put_wall_siege", 0.0))
    total_gex = float(meta.get("total_net_gex", 0.0))
    total_vex = float(meta.get("total_net_vex", 0.0))
    total_chex = float(meta.get("total_net_chex", 0.0))
    total_thex = float(
        meta.get("total_net_thex") if meta.get("total_net_thex") is not None else (meta.get("total_theta") or -25.0)
    )
    total_thex_display = f"${total_thex:+.1f}M/d" if abs(total_thex) >= 1.0 else f"${total_thex * 1000:+.0f}k/d"
    atm_delta = float(meta.get("atm_delta", 0.505) or 0.505)
    atm_gamma = float(meta.get("atm_gamma", 0.00042) or 0.00042)
    expected_move = float(meta.get("expected_move_1s", 220.0))
    strike_above = float(meta.get("strike_above", spot + 50.0))
    next_above = float(meta.get("next_above", strike_above + 50.0))
    strike_below = float(meta.get("strike_below", spot - 50.0))
    next_below = float(meta.get("next_below", strike_below - 50.0))
    zero_gamma = float(meta.get("zero_gamma_flip") or meta.get("gex_react") or spot)
    raw_iv = meta.get("vxn_iv") or meta.get("sigma_atm", 0.22)
    iv_pct = float(raw_iv * 100.0 if float(raw_iv) < 1.5 else raw_iv)
    air_pockets = meta.get("air_pockets", [])
    contract_symbol = str(meta.get("contract_symbol") or "NQZ26")
    option_symbol_val = str(meta.get("option_symbol") or contract_symbol)
    expiration_date_val = str(meta.get("expiration_date") or "")
    multiplier_val = float(meta.get("multiplier", 20.0) or 20.0)
    feed_honesty = str(meta.get("feed_honesty") or "OFFLINE_SNAPSHOT")

    regime_color = "#4ADE80" if total_gex >= 0 else "#F87171"

    inst_flow = meta.get("institutional_orderflow") or {}
    per_strike_flow = inst_flow.get("per_strike_flow") or {}
    f_opt_val = float(inst_flow.get("implied_forward_price", spot))
    delta_f_val = float(inst_flow.get("forward_dislocation_pts", 0.0))
    dealer_hedge_val = float(inst_flow.get("dealer_hedge_futures_flow", 0.0))
    bvc_cvd_val = float(inst_flow.get("bvc_cvd_contracts", 0.0))
    bvc_buy_pct = float(inst_flow.get("bvc_buy_pct", 50.0))
    kyle_label = str(inst_flow.get("kyle_lambda_label", "THANH KHOẢN BÌNH THƯỜNG"))
    vpin_pct = float(inst_flow.get("vpin_pct", 32.0))
    vpin_label = str(inst_flow.get("vpin_label", f"🟢 VPIN {vpin_pct:.1f}% [NHIỄU ĐÁM ĐÔNG — AN TOÀN FADE WALL]"))
    vpin_col = "#F87171" if vpin_pct >= 65.0 else ("#FACC15" if vpin_pct >= 40.0 else "#4ADE80")
    flip_verdict_lbl = str(inst_flow.get("flip_integrity_label", "⚖️ ĐANG KIỂM ĐỊNH TRỤC GAMMA FLIP"))
    flip_verdict_col = str(inst_flow.get("flip_integrity_color", "#FACC15"))
    post_sweep = inst_flow.get("post_sweep_execution") or {}
    post_sweep_regime = str(post_sweep.get("post_sweep_regime", "MONITORING"))
    post_sweep_dir = str(post_sweep.get("direction") or "").strip().upper()
    v_shape_lbl = f"V-SHAPE {post_sweep_dir}" if post_sweep_dir and post_sweep_dir != "NONE" else "V-SHAPE ĐẢO CHIỀU"
    post_sweep_compact = (
        "CẤM CẢN TÀU (VPIN CAO)" if post_sweep_regime == "TOXIC_CASCADE_BLOCKED"
        else (v_shape_lbl if post_sweep_regime == "POST_SWEEP_V_SHAPE"
              else ("CHỜ HỒI FVG 50%–75%" if post_sweep_regime == "POST_SWEEP_PULLBACK" else "CHỜ TÍN HIỆU SWEEP"))
    )
    post_sweep_col = (
        "#F87171" if post_sweep_regime == "TOXIC_CASCADE_BLOCKED"
        else ("#4ADE80" if post_sweep_regime == "POST_SWEEP_V_SHAPE"
              else ("#38BDF8" if post_sweep_regime == "POST_SWEEP_PULLBACK" else "#94A3B8"))
    )
    kyle_compact = (
        kyle_label.replace(" (ICEBERG LIMIT ABSORPTION)", " (ICEBERG)")
        .replace(" (VACUUM MARKET SWEEP)", " (VACUUM)")
        .replace("THANH KHOẢN SỔ LỆNH BÌNH THƯỜNG", "SỔ LỆNH BÌNH THƯỜNG")
    )
    hedge_color = "#4ADE80" if dealer_hedge_val > 50.0 else ("#F87171" if dealer_hedge_val < -50.0 else "#FACC15")
    cvd_color = "#4ADE80" if bvc_cvd_val >= 0 else "#F87171"

    # Peak Vanna & Peak Charm
    vanna_peak_strike = float(meta.get("vanna_peak_strike") or 0.0)
    vanna_peak_val = float(meta.get("vanna_peak_val") or 0.0)
    charm_peak_strike = float(meta.get("charm_peak_strike") or 0.0)
    charm_peak_val = float(meta.get("charm_peak_val") or 0.0)

    if (vanna_peak_strike == 0.0 or charm_peak_strike == 0.0) and not df.empty:
        if "netVEX" in df.columns:
            vex_s = df["netVEX"].abs()
            if not vex_s.empty and vex_s.max() > 0:
                v_idx = vex_s.idxmax()
                vanna_peak_strike = float(df.loc[v_idx, "strike"])
                vanna_peak_val = float(df.loc[v_idx, "netVEX"])
        if "netCHEX" in df.columns:
            chex_s = df["netCHEX"].abs()
            if not chex_s.empty and chex_s.max() > 0:
                ch_idx = chex_s.idxmax()
                charm_peak_strike = float(df.loc[ch_idx, "strike"])
                charm_peak_val = float(df.loc[ch_idx, "netCHEX"])

    key_landmarks = (
        call_wall, put_wall, zero_gamma, atm_strike,
        vanna_peak_strike, charm_peak_strike,
        float(meta.get("major_call_oi_wall") or 0.0),
        float(meta.get("major_put_oi_wall") or 0.0),
    )

    def _in_active_corridor(k_val: float) -> bool:
        return abs(k_val - spot) <= 2500.0 or any(lm > 0.0 and abs(k_val - lm) <= 150.0 for lm in key_landmarks)

    compact_ladder = []
    for k_raw, lvl in sorted((meta.get("squeeze_ladder") or {}).items(), key=lambda kv: float(kv[0])):
        k_flt = float(k_raw)
        if not _in_active_corridor(k_flt):
            continue
        sq_tr = getattr(lvl, "squeeze_trigger", lvl.get("squeeze_trigger") if isinstance(lvl, dict) else 0.0)
        sq_tp = getattr(lvl, "squeeze_tp", lvl.get("squeeze_tp") if isinstance(lvl, dict) else 0.0)
        wf_tr = getattr(lvl, "waterfall_trigger", lvl.get("waterfall_trigger") if isinstance(lvl, dict) else 0.0)
        wf_tp = getattr(lvl, "waterfall_tp", lvl.get("waterfall_tp") if isinstance(lvl, dict) else 0.0)
        compact_ladder.append({
            "k": round(k_flt, 1),
            "sq_tr": round(float(sq_tr), 1),
            "sq_tp": round(float(sq_tp), 1),
            "wf_tr": round(float(wf_tr), 1),
            "wf_tp": round(float(wf_tp), 1),
        })

    if feed_honesty == "LIVE_CTRADER_0S":
        sync_badge_txt = "● LIVE WORKER (0s)"
        sync_badge_style = "background:rgba(34,197,94,0.16); border-color:rgba(34,197,94,0.45); color:#4ADE80;"
    elif feed_honesty == "DELAYED_YAHOO_10M":
        sync_badge_txt = "● YAHOO NQ=F (~10m DELAY)"
        sync_badge_style = "background:rgba(245,158,11,0.16); border-color:rgba(245,158,11,0.45); color:#FACC15;"
    else:
        sync_badge_txt = "● SNAPSHOT BUILD"
        sync_badge_style = "background:rgba(148,163,184,0.16); border-color:rgba(148,163,184,0.4); color:#CBD5E1;"

    neiro_css = """
    .neiro-win-topbar {
        min-height: 36px; background: #161A22; border-bottom: 1px solid #232A37;
        display: flex; align-items: center; justify-content: space-between;
        padding: 4px 8px; font-family: 'JetBrains Mono', monospace; font-size: 11px;
        flex-shrink: 0; flex-wrap: wrap; gap: 6px;
    }
    .neiro-top-left, .neiro-top-center, .neiro-top-right {
        display: flex; align-items: center; gap: 5px; flex-wrap: wrap;
    }
    .neiro-blue-indicator { width: 4px; height: 18px; background: #0284C7; border-radius: 2px; margin-right: 3px; }
    .neiro-tab {
        background: #202632; border: 1px solid #2F3849; color: #FFFFFF;
        padding: 3px 9px; border-radius: 4px; font-weight: 700; font-size: 11px; cursor: pointer;
    }
    .neiro-tab.active { background: #252D3C; border-color: #38BDF8; color: #FFFFFF; }
    .neiro-win-sep { color: #3A4556; margin: 0 2px; font-size: 11px; }
    .neiro-tf-group { display: flex; align-items: center; gap: 2px; }
    .timeframe-pill {
        background: transparent; color: #94A3B8; border: 1px solid #1E293B;
        padding: 2px 6px; border-radius: 3px; font-size: 10.5px; cursor: pointer; font-weight: 600;
        font-family: 'JetBrains Mono', monospace;
    }
    .timeframe-pill.active, .timeframe-pill:hover { background: #2A3444; color: #38BDF8; border-color: #38BDF8; }
    .neiro-badge-contract {
        background: rgba(56, 189, 248, 0.15); border: 1px solid rgba(56, 189, 248, 0.4);
        color: #38BDF8; padding: 2px 6px; border-radius: 3px; font-size: 10px; font-weight: 700;
    }
    .neiro-quant-pill {
        display: flex; align-items: center; gap: 6px; background: #10141C;
        border: 1px solid #1E2635; padding: 2px 8px; border-radius: 4px; font-size: 10.5px;
    }
    .neiro-sym-label { color: #64748B; font-size: 10px; font-weight: 600; }
    .neiro-price-val { font-size: 12px; font-weight: 800; }
    .ticker-change { font-size: 10px; font-weight: 600; padding: 1px 4px; border-radius: 2px; }
    .change-up { color: #4ADE80; background: rgba(34, 197, 94, 0.12); }
    .change-down { color: #F87171; background: rgba(239, 68, 68, 0.12); }
    .neiro-pill-lbl { color: #64748B; font-size: 9.5px; }
    .neiro-win-subbar {
        min-height: 22px; background: #0B0E14; border-bottom: 1px solid #161D29;
        display: flex; align-items: center; justify-content: space-between;
        padding: 2px 10px; font-family: 'JetBrains Mono', monospace; font-size: 10px;
        flex-shrink: 0; flex-wrap: wrap; gap: 6px;
    }
    .neiro-watermark-text { color: #475569; font-size: 9.5px; }

    /* ADR-032: 2-Panel Side-by-Side Architecture */
    .neiro-body-container {
        display: flex; flex-direction: row; width: 100%; height: 640px;
        position: relative; overflow: hidden; background: #000000;
        border: 1px solid #1E293B; border-radius: 6px; margin-bottom: 12px;
        transition: height 0.2s ease;
    }
    .neiro-body-container.expanded { height: calc(100vh - 96px); min-height: 680px; }
    #tv-chart-wrapper {
        position: relative; flex: 1 1 auto; min-width: 0; height: 100%; background-color: #000000;
    }
    #neiro-tv-chart { width: 100%; height: 100%; }
    #neiro-canvas {
        position: absolute; top: 0; left: 0; width: 100%; height: 100%;
        pointer-events: none; z-index: 5;
    }
    #neiro-profile-wrapper {
        width: 340px; flex-shrink: 0; height: 100%;
        background: #080B12; border-left: 1px solid #1E293B;
        display: flex; flex-direction: column; position: relative;
    }
    #neiro-profile-wrapper.collapsed { display: none; }
    .neiro-profile-header {
        height: 24px; background: #0D121D; border-bottom: 1px solid #1E293B;
        display: flex; align-items: center; justify-content: space-between;
        padding: 0 8px; font-family: 'JetBrains Mono', monospace; font-size: 9.5px; font-weight: 700;
        flex-shrink: 0;
    }
    .neiro-profile-title { color: #CBD5E1; }
    .neiro-profile-canvas-box { flex: 1; position: relative; width: 100%; height: calc(100% - 24px); }
    #neiro-profile-canvas { width: 100%; height: 100%; display: block; }

    @media (max-width: 900px) {
        .neiro-body-container { height: 480px; }
        #neiro-profile-wrapper { display: none; }
        #neiro-profile-wrapper.mobile-open {
            display: flex; position: absolute; right: 0; top: 0; bottom: 0; z-index: 25;
            width: 310px; box-shadow: -6px 0 24px rgba(0,0,0,0.85);
        }
    }

    .neiro-floating-hud {
        position: absolute; top: 10px; left: 12px; z-index: 10;
        display: flex; flex-direction: column; gap: 3px;
        background: rgba(8, 11, 18, 0.92); border: 1px solid #1E293B; border-radius: 4px;
        box-shadow: 0 4px 16px rgba(0, 0, 0, 0.6);
        padding: 7px 28px 7px 11px; font-family: 'JetBrains Mono', monospace; font-size: 10.5px;
        pointer-events: none; max-width: calc(100% - 90px);
    }
    .neiro-floating-hud.collapsed { display: none; }
    .hud-close-btn {
        position: absolute; top: 5px; right: 6px;
        pointer-events: auto; background: transparent; border: 1px solid #334155; color: #94A3B8;
        border-radius: 3px; padding: 0 5px; font-size: 10px; line-height: 14px; cursor: pointer;
    }
    .hud-close-btn:hover { color: #F8FAFC; border-color: #38BDF8; }
    .hud-item { display: flex; align-items: center; gap: 7px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .hud-label { color: #94A3B8; font-weight: 700; font-size: 10px; min-width: 128px; }
    """

    raw_m5_tape = meta.get("m5_tape")
    m5_tape = raw_m5_tape if isinstance(raw_m5_tape, dict) else {}
    chart_candles = m5_tape.get("chart_candles") or []
    tf_candles = m5_tape.get("tf_candles") or meta.get("real_candles") or {}
    market_open_flag = bool(m5_tape.get("market_open", True))

    candles_1d = tf_candles.get("1d") or []
    if len(candles_1d) >= 2 and float(candles_1d[-2].get("close", 0.0) or 0.0) > 0:
        prev_close_val = float(candles_1d[-2]["close"])
    elif len(candles_1d) == 1 and float(candles_1d[0].get("open", 0.0) or 0.0) > 0:
        prev_close_val = float(candles_1d[0]["open"])
    elif len(chart_candles) >= 2 and float(chart_candles[0].get("open", 0.0) or 0.0) > 0:
        prev_close_val = float(chart_candles[0]["open"])
    else:
        prev_close_val = spot
    day_chg_pts = spot - prev_close_val
    day_chg_pct = (day_chg_pts / prev_close_val * 100.0) if prev_close_val > 0 else 0.0
    day_chg_cls = "change-up" if day_chg_pts >= 0 else "change-down"
    day_chg_str = f"{day_chg_pts:+.2f} ({day_chg_pct:+.2f}%)"

    mt5_pill = (
        f'<span class="neiro-mt5-tag" style="color:#64748B; font-size:10px;">(MT5: ~<span id="kpi-mt5-num">{spot_mt5:,.1f}</span>)</span>'
        if abs(basis_offset) >= 0.01
        else '<span class="neiro-mt5-tag" style="color:#64748B; font-size:10px;">(Pure CME NQ)</span>'
    )

    nav_topbar_html = f"""
    <div class="neiro-win-topbar">
        <div class="neiro-top-left">
            <span class="neiro-blue-indicator"></span>
            <div class="neiro-tab active" id="tab-neiro" onclick="switchTerminalView('neiro')"><span class="neiro-tab-text">NEIRO ORDERFLOW</span></div>
            <div class="neiro-tab" id="tab-plotly" onclick="switchTerminalView('plotly')"><span class="neiro-tab-text">3-PANEL QUANT LADDER</span></div>
            <span class="neiro-win-sep">|</span>
            <div class="neiro-tf-group">
                <button class="timeframe-pill active" onclick="setTimeframe('1m')">1M</button>
                <button class="timeframe-pill" onclick="setTimeframe('5m')">5M</button>
                <button class="timeframe-pill" onclick="setTimeframe('15m')">15M</button>
                <button class="timeframe-pill" onclick="setTimeframe('1h')">1H</button>
                <button class="timeframe-pill" onclick="setTimeframe('d')">1D</button>
            </div>
            <span class="neiro-badge-contract" id="neiro-tf-badge">M1 INTRADAY</span>
        </div>

        <div class="neiro-top-center">
            <div class="neiro-quant-pill">
                <span class="neiro-sym-label">NQ=F FUT:</span>
                <b class="neiro-price-val" id="top-ticker-price" style="color: #38BDF8;">{spot:,.2f}</b>
                <span class="ticker-change {day_chg_cls}" id="top-ticker-change">{day_chg_str}</span>
                {mt5_pill}
                <span class="neiro-win-sep">|</span>
                <span class="neiro-pill-lbl">GEX:</span> <b id="kpi-gex-val" style="color:{regime_color};">${total_gex:+.1f}M</b>
                <span class="neiro-pill-lbl">VPIN:</span> <b id="top-vpin-val" style="color:{vpin_col};">{vpin_pct:.1f}%</b>
                <span class="neiro-pill-lbl" style="color:#38BDF8; font-weight:800;">CVD:</span> <b id="top-cvd-val" style="color:{cvd_color};">{bvc_cvd_val:+.0f} ({bvc_buy_pct:.0f}%B)</b>
                <span class="neiro-pill-lbl">MM HEDGE:</span> <b id="top-hedge-val" style="color:{hedge_color};">{dealer_hedge_val:+.0f} NQ</b>
            </div>
        </div>

        <div class="neiro-top-right">
            <button id="btn-toggle-hud" class="timeframe-pill active" onclick="toggleFloatingHud()" title="Ẩn/hiện hộp HUD góc trái để nhìn rõ nến">
                HUD: Hiện
            </button>
            <button id="btn-overlay-mode" class="timeframe-pill" onclick="toggleOverlayMode()" title="Chuyển lớp phủ Chart: Tinh gọn hoặc Đầy đủ (Vanna, Charm, FVG)">
                Lớp phủ: Tinh gọn
            </button>
            <button id="btn-toggle-profile" class="timeframe-pill" onclick="toggleProfilePanel()" title="Ẩn/hiện Panel 6 cột Profile [VOL | FLOW | GEX | VEX | CHEX | THETA]">
                Ẩn Profile
            </button>
            <button id="btn-chart-height" class="timeframe-pill" onclick="toggleChartHeight()" title="Phóng to hoặc thu gọn chiều cao biểu đồ">
                Mở rộng Chart
            </button>
            <button id="btn-cloud-worker" class="timeframe-pill" onclick="promptCloudFeedUrl()" title="Cài đặt URL Cloudflare Worker cho Nasdaq">
                Cloud Feed
            </button>
            <button id="btn-sync-cme" class="timeframe-pill" onclick="triggerRemoteCmeSync()" title="Kích hoạt sync Nasdaq Options trên GitHub Actions">
                ⚡ Sync NQ
            </button>
            <span class="neiro-badge-contract" id="cloud-sync-badge" style="{sync_badge_style} font-size:10px; cursor:pointer;" onclick="checkCloudSyncNow(true)">
                {sync_badge_txt}
            </span>
            <span style="color:#64748B; font-size:10px; font-weight:600;">CME GLOBEX &bull; {contract_symbol} NASDAQ</span>
            <button onclick="clearHistoryAndCache()" style="background:rgba(239,68,68,0.15); border:1px solid rgba(239,68,68,0.4); color:#F87171; border-radius:3px; padding:2px 6px; font-size:10px; cursor:pointer; font-family:'JetBrains Mono',monospace; font-weight:600;" title="Dọn RAM & Cache">
                Dọn RAM
            </button>
        </div>
    </div>

    <div class="neiro-win-subbar">
        <div class="neiro-subbar-left">
            <span id="subbar-contract-label" class="neiro-watermark-text" style="color:#38BDF8; font-weight:700;">NEIRO-NQ-QUANT TERMINAL &bull; CME E-MINI NASDAQ-100 [{contract_symbol}]</span>
        </div>
        <div class="neiro-subbar-right">
            <span style="color:#38BDF8; font-weight:700;">⚡ LIVE BLACK-76 REALTIME GREEKS RADAR:</span>
            <span id="live-greeks-radar" style="margin-left:4px; color:#CBD5E1;">
                &Delta;: <b>{atm_delta:.3f}</b> | &Gamma;: <b>{atm_gamma:.5f}</b> | VANNA (VEX): <b id="sub-vex-val">${total_vex:+.1f}M</b> | CHARM (CHEX): <b id="sub-chex-val">${total_chex:+.1f}M/d</b> | THETA: <b>{total_thex_display}</b>
            </span>
            <span style="color:#64748B; margin-left:6px;">
                <span style="white-space:nowrap;">| ATM: <b id="top-ticker-atm">{atm_strike:,.0f}</b></span>
                <span style="white-space:nowrap;">| IV: <b id="top-ticker-iv">{iv_pct:.1f}%</b></span>
                <span style="white-space:nowrap;">| Zero Gamma: <b id="sub-zg-val" style="color:#FACC15;">{zero_gamma:,.1f}</b></span>
                <span style="white-space:nowrap;">| 1-&sigma;: <b id="kpi-move-val" style="color:#FACC15;">&plusmn;{expected_move:,.1f}p</b></span>
            </span>
        </div>
    </div>
    """

    regime_val = str(meta.get("regime") or ("LONG_GAMMA" if total_gex > 5.0 else ("SHORT_GAMMA" if total_gex < -5.0 else "NEUTRAL")))
    dte_days_val = float(meta.get("dte_days") or 1.0)
    step_val = float(meta.get("step") or 50.0)
    atr_5m_val = float(meta.get("atr_5m") or 22.0)
    major_up_wall_val = float(meta.get("major_up_wall") or call_wall)
    major_down_wall_val = float(meta.get("major_down_wall") or put_wall)
    has_up_ap_val = bool(meta.get("has_up_air_pocket", bool(air_pockets)))
    has_down_ap_val = bool(meta.get("has_down_air_pocket", bool(air_pockets)))
    session_name_val = str(inst_flow.get("session_name") or ("GLOBEX_CLOSED" if not market_open_flag else "NY_COMEX_DEEP"))

    neiro_container_html = f"""
    <div class="neiro-body-container" id="neiro-view-container">
        <div id="tv-chart-wrapper">
            <div class="neiro-floating-hud" id="neiro-floating-hud">
                <button class="hud-close-btn" onclick="toggleFloatingHud()" title="Thu gọn hộp HUD">×</button>
                <div class="hud-item">
                    <span class="hud-label">NET GEX (Trục ATM):</span>
                    <b id="hud-gex-val" style="color:{regime_color};">${total_gex:+.1f}M</b>
                    <span style="color:#64748B;">&bull;</span>
                    <b id="hud-flip-verdict" style="color:{flip_verdict_col}; font-size:10px;">{flip_verdict_lbl}</b>
                </div>
                <div class="hud-item">
                    <span class="hud-label">GAMMA SQUEEZE:</span>
                    <b id="hud-sqz-up" style="color:#4ADE80;">&gt; {strike_above:,.0f} &rarr; TP {next_above:,.0f}</b>
                    <span style="color:#64748B;">&bull;</span>
                    <b id="hud-sqz-down" style="color:#F87171;">&lt; {strike_below:,.0f} &rarr; TP {next_below:,.0f}</b>
                </div>
                <div class="hud-item">
                    <span class="hud-label">VPIN TOXIC:</span>
                    <b id="hud-vpin-val" style="color:{vpin_col}; font-size:10px;">{vpin_label}</b>
                </div>
                <div class="hud-item" style="display:flex; align-items:center; gap:8px;">
                    <span class="hud-label" style="color:#38BDF8; font-weight:800;">CVD ORDERFLOW:</span>
                    <b id="hud-cvd-val" style="color:{cvd_color}; font-size:10.5px; font-weight:800;">CVD {bvc_cvd_val:+,.0f} HĐ ({bvc_buy_pct:.0f}% Mua)</b>
                    <div style="flex:1; max-width:90px; height:5px; background:#EF4444; border-radius:2px; overflow:hidden;">
                        <div id="hud-bvc-bar" style="width:{bvc_buy_pct:.1f}%; height:100%; background:#22C55E; transition:width 0.12s linear;"></div>
                    </div>
                </div>
                <div class="hud-item">
                    <span class="hud-label">POST-SWEEP / KYLE:</span>
                    <b id="hud-post-sweep-val" style="color:{post_sweep_col}; font-size:10px;">{post_sweep_compact}</b>
                    <span style="color:#64748B;">&bull;</span>
                    <b id="hud-kyle-val" style="color:#38BDF8; font-size:9.5px;">{kyle_compact}</b>
                </div>
                <div class="hud-item">
                    <span class="hud-label">VANNA (VEX):</span>
                    <b id="hud-vanna-val" style="color:#22D3EE;">${total_vex:+.1f}M</b>
                    <span style="color:#64748B;">&bull;</span>
                    <span style="color:#94A3B8; font-weight:700; font-size:10px;">CHARM (CHEX):</span>
                    <b id="hud-charm-val" style="color:#C084FC;">${total_chex:+.1f}M/d</b>
                </div>
            </div>
            <div id="neiro-tv-chart"></div>
            <canvas id="neiro-canvas"></canvas>
        </div>
        <div id="neiro-profile-wrapper">
            <div class="neiro-profile-header">
                <span class="neiro-profile-title"><span style="color:#FACC15;">⚡</span> MATRIX PROFILE &amp; ORDERFLOW</span>
                <span id="profile-poc-tag" style="color:#FACC15; font-size:9.5px; font-weight:800;">POC ---</span>
            </div>
            <div class="neiro-profile-canvas-box" id="neiro-profile-box">
                <canvas id="neiro-profile-canvas"></canvas>
            </div>
        </div>
    </div>
    """

    js_options_data = []
    if not df.empty and "strike" in df.columns:
        for r in df.sort_values("strike").to_dict("records"):
            try:
                stk_num = float(r["strike"])
                if not _in_active_corridor(stk_num):
                    continue
                c_oi_val = int(r.get("callOpenInterest", 0) or 0)
                p_oi_val = int(r.get("putOpenInterest", 0) or 0)
                c_vol_val = int(r.get("callVolume", 0) or 0)
                p_vol_val = int(r.get("putVolume", 0) or 0)
                c_delta_val = float(r.get("callDelta", 0.0) or 0.0)
                p_delta_val = float(r.get("putDelta", 0.0) or 0.0)
                net_delta_val = float(r.get("netDeltaContracts", 0.0) or (c_oi_val * c_delta_val + p_oi_val * p_delta_val))
                gex_val = float(r.get("netGEX", 0.0) or 0.0)
                vex_val = float(r.get("netVEX", 0.0) or 0.0)
                chex_val = float(r.get("netCHEX", 0.0) or 0.0)
                theta_val = float(r.get("netTEX", 0.0) or r.get("totalTheta", 0.0) or 0.0)

                sf = per_strike_flow.get(round(stk_num, 1)) or {}
                dh_nq_val = float(sf.get("dealer_hedge_nq", 0.0) or 0.0)
                is_whale_val = bool(sf.get("is_whale_new_oi", False))

                js_options_data.append({
                    "strike": round(stk_num, 1),
                    "c_oi": c_oi_val, "p_oi": p_oi_val,
                    "c_vol": c_vol_val, "p_vol": p_vol_val,
                    "c_iv": round(float(r.get("callIV", 0.22) or 0.22), 4),
                    "p_iv": round(float(r.get("putIV", 0.22) or 0.22), 4),
                    "c_delta": round(c_delta_val, 4), "p_delta": round(p_delta_val, 4),
                    "c_gamma": round(float(r.get("callGamma", 0.0) or 0.0), 6),
                    "p_gamma": round(float(r.get("putGamma", 0.0) or 0.0), 6),
                    "netGEX": round(gex_val, 4), "netDelta": round(net_delta_val, 2),
                    "netVEX": round(vex_val, 4), "netCHEX": round(chex_val, 4),
                    "currentNetGEX": round(gex_val, 4), "currentNetVEX": round(vex_val, 4),
                    "currentNetCHEX": round(chex_val, 4), "currentNetTEX": round(theta_val, 4),
                    "currentNetFLOW": round(dh_nq_val, 1),
                    "isWhale": is_whale_val,
                })
            except Exception:
                continue

    json_options_str = json.dumps(js_options_data)
    json_meta_str = json.dumps({
        "spot": spot,
        "prev_close": prev_close_val,
        "basis": basis_offset,
        "spot_mt5": spot_mt5,
        "step": step_val,
        "atm_strike": atm_strike,
        "call_wall": call_wall, "call_wall_oi": call_wall_oi, "call_wall_siege": call_wall_siege,
        "put_wall": put_wall, "put_wall_oi": put_wall_oi, "put_wall_siege": put_wall_siege,
        "major_up_wall": major_up_wall_val, "major_down_wall": major_down_wall_val,
        "has_up_air_pocket": has_up_ap_val, "has_down_air_pocket": has_down_ap_val,
        "total_net_gex": total_gex, "total_net_vex": total_vex, "total_net_chex": total_chex,
        "regime": regime_val, "expected_move_1s": expected_move,
        "strike_above": strike_above, "next_above": next_above,
        "strike_below": strike_below, "next_below": next_below,
        "zero_gamma_flip": zero_gamma,
        "vanna_peak_strike": vanna_peak_strike, "vanna_peak_val": vanna_peak_val,
        "charm_peak_strike": charm_peak_strike, "charm_peak_val": charm_peak_val,
        "dte_days": dte_days_val,
        "risk_free_rate": float(meta.get("risk_free_rate", 0.045) or 0.045),
        "effective_multiplier": float(meta.get("effective_multiplier", multiplier_val) or multiplier_val),
        "multiplier": multiplier_val,
        "atr_5m": atr_5m_val,
        "vpin_pct": vpin_pct,
        "bvc_cvd_contracts": bvc_cvd_val, "bvc_buy_pct": bvc_buy_pct,
        "dealer_hedge_futures_flow": dealer_hedge_val,
        "implied_forward_price": f_opt_val, "forward_dislocation_pts": delta_f_val,
        "kyle_lambda_label": kyle_label,
        "flip_integrity_label": flip_verdict_lbl, "flip_integrity_color": flip_verdict_col,
        "institutional_fvgs": inst_flow.get("institutional_fvgs") or [],
        "squeeze_ladder": compact_ladder,
        "contract_symbol": contract_symbol, "option_symbol": option_symbol_val,
        "expiration_date": expiration_date_val,
        "feed_honesty": feed_honesty,
        "session_name": session_name_val,
        "market_open": market_open_flag,
        "air_pockets": air_pockets,
        "default_cloud_worker_url": str(meta.get("cloud_worker_url") or ""),
    })

    json_candles_str = json.dumps(chart_candles)
    json_real_candles_str = json.dumps(tf_candles)

    neiro_js_script = f"""
    <script>
    window.INITIAL_OPTIONS = {json_options_str};
    window.INITIAL_META = {json_meta_str};
    window.INITIAL_CANDLES = {json_candles_str};
    window.REAL_CANDLES_BY_TF = {json_real_candles_str};

    let neiroChart = null;
    let candleSeries = null;
    let livePriceLine = null;
    let secondaryPriceLines = [];
    let currentNqPrice = window.INITIAL_META.spot;
    let currentTf = '1m';
    let currentPeriodSec = 60;
    let overlayCompactMode = true;
    let hoveredOption = null;
    let hoveredY = null;
    let hoveredMx = null;

    let sessionPocPrice = null;
    let sessionVahPrice = null;
    let sessionValPrice = null;
    let sessionPocVol = 0;
    let sessionVolByStrike = {{}};

    function normCdf(x) {{
        const t = 1 / (1 + 0.2316419 * Math.abs(x));
        const d = 0.3989423 * Math.exp(-x * x / 2);
        const p = d * t * (0.3193815 + t * (-0.3565638 + t * (1.781478 + t * (-1.821256 + t * 1.330274))));
        return x > 0 ? 1 - p : p;
    }}

    function r2(v) {{
        const s = v < 0 ? -1 : 1;
        const av = Math.abs(v) * 100.0;
        const fl = Math.floor(av);
        if ((av - fl) === 0.5) return s * ((fl % 2 === 0 ? fl : fl + 1) / 100.0);
        return s * (Math.floor(av + 0.5) / 100.0);
    }}

    function switchTerminalView(view) {{
        const neiroView = document.getElementById('neiro-view-container');
        const plotlyView = document.getElementById('plotly-view-container');
        const tabNeiro = document.getElementById('tab-neiro');
        const tabPlotly = document.getElementById('tab-plotly');
        if (!neiroView) return;
        if (view === 'plotly' && plotlyView) {{
            neiroView.style.display = 'none';
            plotlyView.style.display = 'block';
            if (tabPlotly) tabPlotly.classList.add('active');
            if (tabNeiro) tabNeiro.classList.remove('active');
            window.dispatchEvent(new Event('resize'));
        }} else {{
            if (plotlyView) plotlyView.style.display = 'none';
            neiroView.style.display = 'flex';
            if (tabNeiro) tabNeiro.classList.add('active');
            if (tabPlotly) tabPlotly.classList.remove('active');
            if (neiroChart) neiroChart.timeScale().fitContent();
            drawNeiroOverlay();
            drawNeiroProfilePanel();
        }}
    }}

    window.clearHistoryAndCache = function() {{
        try {{
            if (window.caches) caches.keys().then(names => names.forEach(n => caches.delete(n)));
            if (window.sessionStorage) sessionStorage.clear();
            if (window.localStorage) localStorage.clear();
        }} catch(e) {{}}
        if (window.location.protocol === "file:") window.location.reload();
        else window.location.replace(window.location.href.split('?')[0]);
    }};

    function toggleFloatingHud() {{
        const hud = document.getElementById('neiro-floating-hud');
        const btn = document.getElementById('btn-toggle-hud');
        if (!hud) return;
        hud.classList.toggle('collapsed');
        const hidden = hud.classList.contains('collapsed');
        if (btn) {{
            btn.innerText = hidden ? 'HUD: Ẩn' : 'HUD: Hiện';
            btn.classList.toggle('active', !hidden);
        }}
    }}

    function toggleOverlayMode() {{
        overlayCompactMode = !overlayCompactMode;
        const btn = document.getElementById('btn-overlay-mode');
        if (btn) btn.innerText = overlayCompactMode ? 'Lớp phủ: Tinh gọn' : 'Lớp phủ: Đầy đủ';
        drawNeiroOverlay();
    }}

    function toggleProfilePanel() {{
        const panel = document.getElementById('neiro-profile-wrapper');
        const btn = document.getElementById('btn-toggle-profile');
        if (!panel) return;
        const isMobile = window.innerWidth <= 900;
        if (isMobile) {{
            panel.classList.toggle('mobile-open');
        }} else {{
            panel.classList.toggle('collapsed');
        }}
        const hidden = isMobile ? !panel.classList.contains('mobile-open') : panel.classList.contains('collapsed');
        if (btn) btn.innerText = hidden ? 'Hiện Profile' : 'Ẩn Profile';
        setTimeout(() => window.dispatchEvent(new Event('resize')), 40);
    }}

    function toggleChartHeight() {{
        const cont = document.getElementById('neiro-view-container');
        const btn = document.getElementById('btn-chart-height');
        if (!cont) return;
        cont.classList.toggle('expanded');
        if (btn) btn.innerText = cont.classList.contains('expanded') ? 'Thu gọn Chart' : 'Mở rộng Chart';
        setTimeout(() => window.dispatchEvent(new Event('resize')), 60);
    }}

    function normalizeCloudWorkerUrl(raw) {{
        const s = String(raw || '').trim().replace(/\\/+$/, '');
        if (!s) return '';
        if (s.startsWith('https://') || s.startsWith('http://127.0.0.1') || s.startsWith('http://localhost')) return s;
        return '';
    }}

    function getCloudFeedWorkerUrl() {{
        try {{
            const qs = new URLSearchParams(window.location.search);
            const qUrl = normalizeCloudWorkerUrl(qs.get('worker'));
            if (qUrl) {{
                localStorage.setItem('neiro_nq_worker_url', qUrl);
                return qUrl;
            }}
            const saved = normalizeCloudWorkerUrl(localStorage.getItem('neiro_nq_worker_url'));
            if (saved) return saved;
        }} catch(e) {{}}
        return normalizeCloudWorkerUrl((window.INITIAL_META && window.INITIAL_META.default_cloud_worker_url) || '');
    }}

    function promptCloudFeedUrl() {{
        const cur = getCloudFeedWorkerUrl();
        const val = window.prompt('Nhập URL Cloudflare Worker cho Nasdaq (bỏ trống để dùng snapshot/Yahoo):', cur);
        if (val === null) return;
        const norm = normalizeCloudWorkerUrl(val);
        try {{
            if (norm) localStorage.setItem('neiro_nq_worker_url', norm);
            else localStorage.removeItem('neiro_nq_worker_url');
        }} catch(e) {{}}
        checkCloudSyncNow(true);
    }}

    async function triggerRemoteCmeSync() {{
        const wUrl = getCloudFeedWorkerUrl();
        if (!wUrl) {{
            window.alert('Chưa cấu hình Cloudflare Worker cho Nasdaq (/api/trigger_sync). Bấm nút "Cloud Feed" để nhập URL Worker sau khi deploy.');
            return;
        }}
        try {{
            const res = await fetch(wUrl + '/api/trigger_sync', {{ method: 'POST' }});
            const data = await res.json();
            window.alert(data.ok ? 'Đã gửi lệnh Sync Nasdaq trên GitHub Actions!' : ('Lỗi Sync: ' + (data.error || res.status)));
        }} catch(e) {{
            window.alert('Không kết nối được Worker: ' + e.message);
        }}
    }}

    function setTimeframe(tf) {{
        currentTf = tf;
        document.querySelectorAll('.timeframe-pill').forEach(b => {{
            if (['1m','5m','15m','1h','1d'].includes(b.innerText.trim().toLowerCase())) b.classList.remove('active');
        }});
        const activeBtn = Array.from(document.querySelectorAll('.timeframe-pill')).find(b => b.innerText.trim().toLowerCase() === tf.toLowerCase());
        if (activeBtn) activeBtn.classList.add('active');
        currentPeriodSec = tf === '5m' ? 300 : (tf === '15m' ? 900 : (tf === '1h' ? 3600 : ((tf === 'd' || tf === '1d') ? 86400 : 60)));
        const badge = document.getElementById('neiro-tf-badge');
        if (badge) badge.innerText = tf.toUpperCase() + ' INTRADAY';
        buildHistoricalNqBars(currentPeriodSec);
    }}

    function resampleBars(candles, targetPeriodSec) {{
        if (!candles || candles.length === 0) return [];
        if (targetPeriodSec <= 60) {{
            return candles.map(c => ({{ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close, volume: c.volume || 0 }}));
        }}
        const resampled = [];
        let currentBar = null;
        for (let i = 0; i < candles.length; i++) {{
            const c = candles[i];
            const bucketTime = c.time - (c.time % targetPeriodSec);
            if (!currentBar || currentBar.time !== bucketTime) {{
                if (currentBar) resampled.push(currentBar);
                currentBar = {{ time: bucketTime, open: c.open, high: c.high, low: c.low, close: c.close, volume: c.volume || 0 }};
            }} else {{
                currentBar.high = Math.max(currentBar.high, c.high);
                currentBar.low = Math.min(currentBar.low, c.low);
                currentBar.close = c.close;
                currentBar.volume += (c.volume || 0);
            }}
        }}
        if (currentBar) resampled.push(currentBar);
        return resampled;
    }}

    function generateRealisticNqCandles(currentP, numBars = 60, periodSec = 60) {{
        // Zero-BS Policy: Never fabricate synthetic random-walk candles.
        const nowSec = Math.floor(Date.now() / 1000);
        const barTime = nowSec - (nowSec % periodSec);
        return [{{ time: barTime, open: currentP, high: currentP, low: currentP, close: currentP, volume: 0 }}];
    }}

    function computeVolumeProfile(candles) {{
        if (!Array.isArray(candles) || candles.length === 0) return;
        const binSize = 10.0;
        const volByBin = {{}};
        let totalVol = 0;
        for (let i = 0; i < candles.length; i++) {{
            const c = candles[i];
            const v = Number(c.volume || 0);
            if (v <= 0) continue;
            const h = Number(c.high), l = Number(c.low);
            totalVol += v;
            if (h <= l) {{
                const b = Math.round(c.close / binSize) * binSize;
                volByBin[b] = (volByBin[b] || 0) + v;
                continue;
            }}
            const bStart = Math.floor(l / binSize) * binSize;
            const bEnd = Math.floor(h / binSize) * binSize;
            const span = h - l;
            for (let b = bStart; b <= bEnd; b += binSize) {{
                const ov = Math.max(0.0, Math.min(h, b + binSize) - Math.max(l, b));
                volByBin[b] = (volByBin[b] || 0) + v * (ov / span);
            }}
        }}
        if (totalVol <= 0 || Object.keys(volByBin).length === 0) return;
        let maxV = 0, poc = null;
        const bins = [];
        for (const bStr in volByBin) {{
            const b = parseFloat(bStr);
            bins.push(b);
            if (volByBin[b] > maxV) {{ maxV = volByBin[b]; poc = b; }}
        }}
        bins.sort((a, b) => a - b);
        sessionPocPrice = poc;
        sessionPocVol = maxV;

        const targetVa = totalVol * 0.70;
        const vaBins = new Set([poc]);
        let curVaVol = maxV;
        let upIdx = bins.indexOf(poc) + 1, dnIdx = bins.indexOf(poc) - 1;
        while (curVaVol < targetVa && (upIdx < bins.length || dnIdx >= 0)) {{
            const upBin = upIdx < bins.length ? bins[upIdx] : null;
            const dnBin = dnIdx >= 0 ? bins[dnIdx] : null;
            const upV = upBin !== null ? (volByBin[upBin] || 0) : -1;
            const dnV = dnBin !== null ? (volByBin[dnBin] || 0) : -1;
            if (upV >= dnV && upBin !== null) {{ vaBins.add(upBin); curVaVol += upV; upIdx++; }}
            else if (dnBin !== null) {{ vaBins.add(dnBin); curVaVol += dnV; dnIdx--; }}
            else break;
        }}
        let minVa = Infinity, maxVa = -Infinity;
        vaBins.forEach(b => {{ if (b < minVa) minVa = b; if (b > maxVa) maxVa = b; }});
        sessionVahPrice = maxVa;
        sessionValPrice = minVa;

        const opts = window.INITIAL_OPTIONS || [];
        sessionVolByStrike = {{}};
        for (let j = 0; j < opts.length; j++) {{
            const stk = opts[j].strike;
            let aggV = 0;
            for (let b = stk - 25.0; b <= stk + 25.0; b += binSize) {{
                const bRounded = Math.round(b / binSize) * binSize;
                if (volByBin[bRounded]) aggV += volByBin[bRounded];
            }}
            sessionVolByStrike[stk] = aggV;
        }}
        const pocTag = document.getElementById('profile-poc-tag');
        if (pocTag && sessionPocPrice) pocTag.innerText = 'POC ' + Math.round(sessionPocPrice) + ' (' + Math.round(sessionPocVol) + ' HĐ)';
    }}

    function recomputeLiveGreeksAndWalls(liveSpot) {{
        if (!liveSpot || isNaN(liveSpot) || liveSpot <= 0) return;
        const opts = window.INITIAL_OPTIONS;
        if (!Array.isArray(opts) || opts.length === 0) return;
        const m = window.INITIAL_META || {{}};

        const dteDays = Math.max(0.01, Number(m.dte_days || 1.0));
        const T = Math.max(dteDays / 365.0, 1.0 / (365.0 * 24.0));
        const r = Number(m.risk_free_rate || 0.045);
        const mult = Number(m.effective_multiplier || m.multiplier || 20.0);
        const sqrtT = Math.sqrt(T);
        const dfDisc = Math.exp(-r * T);
        const scaleGex = (liveSpot * liveSpot) * 0.01 / 1e6 * mult;
        const scaleVex = liveSpot * 0.01 / 1e6 * mult;
        const scaleChex = liveSpot / 1e6 * mult;

        let totalGex = 0.0, totalVex = 0.0, totalChex = 0.0;
        for (let i = 0; i < opts.length; i++) {{
            const o = opts[i];
            const K = Number(o.strike || 0);
            if (K <= 0) continue;
            const cOi = Number(o.c_oi || 0), pOi = Number(o.p_oi || 0);
            const iv = Math.max(0.01, Math.min(1.5, Number(o.c_iv || o.p_iv || 0.22)));
            const denom = Math.max(1e-5, iv * sqrtT);
            const d1 = (Math.log(liveSpot / K) + 0.5 * iv * iv * T) / denom;
            const d2 = d1 - denom;
            const pdf = (1.0 / Math.sqrt(2.0 * Math.PI)) * Math.exp(-0.5 * d1 * d1);
            const gamma = (dfDisc * pdf) / Math.max(1e-4, liveSpot * denom);

            const netGex = (gamma * cOi * scaleGex) - (gamma * pOi * scaleGex);
            o.currentNetGEX = netGex;
            o.c_gamma = gamma;
            o.p_gamma = gamma;
            totalGex += netGex;

            const vanna = -dfDisc * pdf * (d2 / iv);
            const netVex = vanna * (cOi - pOi) * scaleVex;
            o.currentNetVEX = netVex;
            totalVex += netVex;

            const charm = dfDisc * pdf * (d2 / (2.0 * T));
            const netChex = (charm / 365.0) * (cOi - pOi) * scaleChex;
            o.currentNetCHEX = netChex;
            totalChex += netChex;
        }}

        m.total_net_gex = totalGex;
        m.total_net_vex = totalVex;
        m.total_net_chex = totalChex;
        m.regime = totalGex >= 5.0 ? 'LONG_GAMMA' : (totalGex <= -5.0 ? 'SHORT_GAMMA' : 'NEUTRAL');

        // Bisection Zero Gamma Flip within [liveSpot - 1500, liveSpot + 1500]
        function netGexAt(s) {{
            let sumG = 0.0;
            const sc = (s * s) * 0.01 / 1e6 * mult;
            for (let j = 0; j < opts.length; j++) {{
                const oj = opts[j];
                const k = Number(oj.strike);
                if (k <= 0) continue;
                const iv = Math.max(0.01, Number(oj.c_iv || oj.p_iv || 0.22));
                const den = Math.max(1e-5, iv * sqrtT);
                const d1v = (Math.log(s / k) + 0.5 * iv * iv * T) / den;
                const p = (1.0 / Math.sqrt(2.0 * Math.PI)) * Math.exp(-0.5 * d1v * d1v);
                const gam = (dfDisc * p) / Math.max(1e-4, s * den);
                sumG += (gam * Number(oj.c_oi || 0) * sc) - (gam * Number(oj.p_oi || 0) * sc);
            }}
            return sumG;
        }}
        let loS = Math.max(1000.0, liveSpot - 1500.0), hiS = liveSpot + 1500.0;
        let fLo = netGexAt(loS), fHi = netGexAt(hiS);
        if (fLo * fHi <= 0) {{
            for (let it = 0; it < 24; it++) {{
                const midS = 0.5 * (loS + hiS);
                const fMid = netGexAt(midS);
                if (Math.abs(fMid) < 0.1 || (hiS - loS) < 1.0) {{
                    m.zero_gamma_flip = Math.round(midS * 10) / 10;
                    break;
                }}
                if (fLo * fMid < 0) {{ hiS = midS; fHi = fMid; }}
                else {{ loS = midS; fLo = fMid; }}
            }}
        }}

        const gCol = totalGex >= 0 ? '#4ADE80' : '#F87171';
        const gTxt = '$' + (totalGex >= 0 ? '+' : '') + totalGex.toFixed(1) + 'M';
        const elKpi = document.getElementById('kpi-gex-val');
        const elHud = document.getElementById('hud-gex-val');
        if (elKpi) {{ elKpi.innerText = gTxt; elKpi.style.color = gCol; }}
        if (elHud) {{ elHud.innerText = gTxt; elHud.style.color = gCol; }}
        const elZg = document.getElementById('sub-zg-val');
        if (elZg && m.zero_gamma_flip) elZg.innerText = Number(m.zero_gamma_flip).toLocaleString('en-US', {{ maximumFractionDigits: 1 }});
    }}

    function buildHistoricalNqBars(periodSec = 60) {{
        if (!candleSeries) return;
        const tfKey = currentTf === 'd' ? '1d' : currentTf;
        let bars = [];
        if (window.REAL_CANDLES_BY_TF && window.REAL_CANDLES_BY_TF[tfKey] && window.REAL_CANDLES_BY_TF[tfKey].length > 0) {{
            bars = window.REAL_CANDLES_BY_TF[tfKey];
        }} else if (window.INITIAL_CANDLES && window.INITIAL_CANDLES.length > 0) {{
            bars = resampleBars(window.INITIAL_CANDLES, periodSec);
        }} else {{
            bars = generateRealisticNqCandles(currentNqPrice, 60, periodSec);
        }}

        if (bars && bars.length > 0) {{
            candleSeries.setData(bars);
            if (neiroChart) {{
                neiroChart.timeScale().setVisibleLogicalRange({{
                    from: Math.max(0, bars.length - 120),
                    to: bars.length + 8,
                }});
            }}
        }}
        computeVolumeProfile((window.INITIAL_CANDLES && window.INITIAL_CANDLES.length) ? window.INITIAL_CANDLES : bars);
        setTimeout(() => {{ drawNeiroOverlay(); drawNeiroProfilePanel(); }}, 50);
    }}

    function applyLiveTick(newPrice) {{
        if (!newPrice || isNaN(newPrice) || !candleSeries) return;
        const prevPrice = currentNqPrice;
        currentNqPrice = Math.round(newPrice * 100) / 100;
        if (livePriceLine) livePriceLine.applyOptions({{ price: currentNqPrice }});

        const topSpotEl = document.getElementById('top-ticker-price');
        if (topSpotEl) {{
            topSpotEl.innerText = currentNqPrice.toLocaleString('en-US', {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }});
            topSpotEl.style.color = currentNqPrice >= prevPrice ? '#4ADE80' : '#F87171';
        }}
        const chgEl = document.getElementById('top-ticker-change');
        const baseClose = Number((window.INITIAL_META && window.INITIAL_META.prev_close) || 0);
        if (chgEl && baseClose > 0) {{
            const diff = currentNqPrice - baseClose;
            const pct = (diff / baseClose) * 100.0;
            chgEl.innerText = (diff >= 0 ? '+' : '') + diff.toFixed(2) + ' (' + (pct >= 0 ? '+' : '') + pct.toFixed(2) + '%)';
            chgEl.className = 'ticker-change ' + (diff >= 0 ? 'change-up' : 'change-down');
        }}
        const spinePxEl = document.getElementById('spine-current-price');
        if (spinePxEl) spinePxEl.innerText = currentNqPrice.toLocaleString('en-US', {{ minimumFractionDigits: 2, maximumFractionDigits: 2 }});

        recomputeLiveGreeksAndWalls(currentNqPrice);
        drawNeiroOverlay();
        drawNeiroProfilePanel();
    }}

    window.onLiveTick = function(data) {{
        if (data && data.price) applyLiveTick(data.price);
    }};

    function initNeiroNqChart() {{
        const container = document.getElementById('neiro-tv-chart');
        const canvas = document.getElementById('neiro-canvas');
        const pBox = document.getElementById('neiro-profile-box');
        const pCanvas = document.getElementById('neiro-profile-canvas');
        if (!container || !window.LightweightCharts) return;

        neiroChart = LightweightCharts.createChart(container, {{
            width: container.clientWidth,
            height: container.clientHeight || 640,
            layout: {{ background: {{ type: 'solid', color: '#000000' }}, textColor: '#94A3B8', fontFamily: 'JetBrains Mono, monospace', fontSize: 11 }},
            grid: {{ vertLines: {{ color: '#0A0F18' }}, horzLines: {{ color: '#0A0F18' }} }},
            crosshair: {{ mode: LightweightCharts.CrosshairMode.Normal, vertLine: {{ color: '#38BDF8', width: 1, style: 3 }}, horzLine: {{ color: '#38BDF8', width: 1, style: 3 }} }},
            rightPriceScale: {{ borderColor: '#1E293B', scaleMargins: {{ top: 0.10, bottom: 0.10 }} }},
            timeScale: {{ borderColor: '#1E293B', timeVisible: true, secondsVisible: false, barSpacing: 16, minBarSpacing: 6, rightOffset: 10 }},
        }});

        candleSeries = neiroChart.addCandlestickSeries({{
            upColor: '#22C55E', downColor: '#EF4444',
            borderVisible: true, borderUpColor: '#22C55E', borderDownColor: '#EF4444',
            wickUpColor: '#22C55E', wickDownColor: '#EF4444',
        }});

        buildHistoricalNqBars(60);

        livePriceLine = candleSeries.createPriceLine({{
            price: currentNqPrice, color: '#F43F5E', lineWidth: 2,
            lineStyle: LightweightCharts.LineStyle.Solid, axisLabelVisible: true, title: 'F0 LIVE',
        }});

        if (window.INITIAL_META.vanna_peak_strike) {{
            candleSeries.createPriceLine({{
                price: window.INITIAL_META.vanna_peak_strike, color: '#22D3EE', lineWidth: 1.5,
                lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: 'VANNA (VEX)',
            }});
        }}
        if (window.INITIAL_META.charm_peak_strike) {{
            candleSeries.createPriceLine({{
                price: window.INITIAL_META.charm_peak_strike, color: '#C084FC', lineWidth: 1.5,
                lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: 'CHARM (CHEX)',
            }});
        }}

        const handleResize = () => {{
            if (!container || !neiroChart) return;
            const newW = container.clientWidth;
            const newH = container.clientHeight || 640;
            neiroChart.applyOptions({{ width: newW, height: newH }});
            if (canvas) {{ canvas.width = newW; canvas.height = newH; }}
            if (pCanvas && pBox) {{ pCanvas.width = pBox.clientWidth || 340; pCanvas.height = pBox.clientHeight || newH; }}
            drawNeiroOverlay();
            drawNeiroProfilePanel();
        }};

        window.addEventListener('resize', handleResize);
        neiroChart.timeScale().subscribeVisibleTimeRangeChange(() => {{ drawNeiroOverlay(); drawNeiroProfilePanel(); }});
        neiroChart.timeScale().subscribeVisibleLogicalRangeChange(() => {{ drawNeiroOverlay(); drawNeiroProfilePanel(); }});
        neiroChart.subscribeCrosshairMove(() => {{ drawNeiroOverlay(); drawNeiroProfilePanel(); }});

        function handleHoverMove(e, targetCanvas) {{
            const rect = targetCanvas.getBoundingClientRect();
            const mx = e.clientX - rect.left;
            const my = e.clientY - rect.top;
            const opts = window.INITIAL_OPTIONS || [];
            let closest = null, minDist = 16, closestY = null;
            opts.forEach(o => {{
                const y = candleSeries.priceToCoordinate(o.strike);
                if (y !== null) {{
                    const d = Math.abs(y - my);
                    if (d < minDist) {{ minDist = d; closest = o; closestY = y; }}
                }}
            }});
            hoveredOption = closest;
            hoveredY = closestY;
            hoveredMx = mx;
            drawNeiroProfilePanel();
        }}
        function handleHoverLeave() {{
            hoveredOption = null; hoveredY = null; hoveredMx = null;
            drawNeiroProfilePanel();
        }}
        if (pCanvas) {{
            pCanvas.addEventListener('mousemove', (e) => handleHoverMove(e, pCanvas));
            pCanvas.addEventListener('mouseleave', handleHoverLeave);
        }}
        if (canvas) {{
            canvas.addEventListener('mousemove', (e) => handleHoverMove(e, canvas));
            canvas.addEventListener('mouseleave', handleHoverLeave);
        }}

        handleResize();
        recomputeLiveGreeksAndWalls(currentNqPrice);
        drawNeiroOverlay();
        drawNeiroProfilePanel();
    }}

    function drawNeiroOverlay() {{
        const canvas = document.getElementById('neiro-canvas');
        if (!canvas || !neiroChart || !candleSeries) return;
        const ctx = canvas.getContext('2d');
        const w = canvas.width, h = canvas.height;
        ctx.clearRect(0, 0, w, h);

        const m = window.INITIAL_META || {{}};
        const chartW = Math.max(100, w - 68);

        // 1. Air Pocket Vacuum Zones across chart canvas
        const airPockets = m.air_pockets || [];
        airPockets.forEach(ap => {{
            const pFrom = parseFloat(ap.from || 0), pTo = parseFloat(ap.to || 0);
            if (!pFrom || !pTo) return;
            const y1 = candleSeries.priceToCoordinate(Math.max(pFrom, pTo));
            const y2 = candleSeries.priceToCoordinate(Math.min(pFrom, pTo));
            if (y1 !== null && y2 !== null) {{
                const topY = Math.min(y1, y2), botY = Math.max(y1, y2);
                const bandH = Math.max(14, botY - topY);
                if (topY <= h && botY >= 0) {{
                    ctx.fillStyle = 'rgba(245, 158, 11, 0.10)';
                    ctx.fillRect(0, topY, chartW, bandH);
                    ctx.strokeStyle = 'rgba(245, 158, 11, 0.72)';
                    ctx.setLineDash([4, 4]);
                    ctx.lineWidth = 1;
                    ctx.strokeRect(0, topY, chartW, bandH);
                    ctx.setLineDash([]);
                    ctx.font = 'bold 9px "JetBrains Mono", monospace';
                    ctx.textAlign = 'left';
                    ctx.fillStyle = '#FACC15';
                    const lx = (topY < 135 && chartW > 520) ? 430 : 16;
                    ctx.fillText('⚠️ AIR POCKET VACUUM [NQ ' + Math.min(pFrom, pTo).toFixed(0) + ' - ' + Math.max(pFrom, pTo).toFixed(0) + '] · CẤM ĐỠ DAO', lx, topY + Math.min(bandH - 3, 12));
                }}
            }}
        }});

        // 2. Session Volume Profile Lines (POC, VAH, VAL)
        const vpLines = [
            {{ p: sessionPocPrice, c: '#FACC15', d: [5, 3], lw: 1.6, txt: '★ POC NQ ' + Math.round(sessionPocPrice || 0) }},
            {{ p: sessionVahPrice, c: '#4ADE80', d: [3, 4], lw: 1.0, txt: 'VAH ' + Math.round(sessionVahPrice || 0) }},
            {{ p: sessionValPrice, c: '#F87171', d: [3, 4], lw: 1.0, txt: 'VAL ' + Math.round(sessionValPrice || 0) }},
        ];
        vpLines.forEach(vl => {{
            if (!vl.p) return;
            const y = candleSeries.priceToCoordinate(vl.p);
            if (y !== null && y >= 10 && y <= h - 10) {{
                ctx.strokeStyle = vl.c;
                ctx.setLineDash(vl.d);
                ctx.lineWidth = vl.lw;
                ctx.beginPath();
                ctx.moveTo(0, y);
                ctx.lineTo(chartW, y);
                ctx.stroke();
                ctx.setLineDash([]);
                ctx.font = 'bold 8.5px "JetBrains Mono", monospace';
                ctx.textAlign = 'left';
                ctx.fillStyle = vl.c;
                ctx.fillText(vl.txt, 14, y - 3);
            }}
        }});

        // 3. Key Quant Options Levels
        const keyLevels = [
            {{ p: m.call_wall, c: '#EF4444', d: [6, 4], txt: 'CALL WALL NQ ' + Math.round(m.call_wall) + ' · OI ' + (m.call_wall_oi || 0).toLocaleString() + ' · Siege ' + (m.call_wall_siege || 0).toFixed(2) + 'x' }},
            {{ p: m.put_wall,  c: '#22C55E', d: [6, 4], txt: 'PUT WALL NQ ' + Math.round(m.put_wall) + ' · OI ' + (m.put_wall_oi || 0).toLocaleString() + ' · Siege ' + (m.put_wall_siege || 0).toFixed(2) + 'x' }},
            {{ p: m.zero_gamma_flip, c: '#FACC15', d: [4, 4], txt: 'GAMMA FLIP ' + Math.round(m.zero_gamma_flip) }},
            {{ p: m.strike_above, c: '#4ADE80', d: [2, 3], txt: 'CẢN TRÊN ' + Math.round(m.strike_above) }},
            {{ p: m.strike_below, c: '#38BDF8', d: [2, 3], txt: 'SÀN DƯỚI ' + Math.round(m.strike_below) }},
        ];
        if (!overlayCompactMode) {{
            keyLevels.push(
                {{ p: m.vanna_peak_strike, c: '#22D3EE', d: [4, 4], txt: 'VANNA (VEX) ' + (m.vanna_peak_val || 0).toFixed(1) + 'M' }},
                {{ p: m.charm_peak_strike, c: '#C084FC', d: [4, 4], txt: 'CHARM (CHEX) ' + (m.charm_peak_val || 0).toFixed(1) + 'M/d' }}
            );
        }}

        keyLevels.forEach(L => {{
            if (!L.p) return;
            const y = candleSeries.priceToCoordinate(L.p);
            if (y !== null && y >= 0 && y <= h) {{
                ctx.strokeStyle = L.c;
                ctx.setLineDash(L.d);
                ctx.lineWidth = 1.25;
                ctx.beginPath();
                ctx.moveTo(0, y);
                ctx.lineTo(chartW, y);
                ctx.stroke();
                ctx.setLineDash([]);

                ctx.font = 'bold 9px "JetBrains Mono", monospace';
                ctx.textAlign = 'right';
                const tw = ctx.measureText(L.txt).width;
                ctx.fillStyle = 'rgba(6, 8, 14, 0.90)';
                ctx.fillRect(chartW - tw - 14, y - 12, tw + 10, 14);
                ctx.strokeStyle = L.c;
                ctx.lineWidth = 1;
                ctx.strokeRect(chartW - tw - 14, y - 12, tw + 10, 14);
                ctx.fillStyle = L.c;
                ctx.fillText(L.txt, chartW - 9, y - 2);
            }}
        }});
    }}

    // ADR-032: Dedicated Right Panel 6-Column Matrix [VOL | FLOW | GEX | VEX | CHEX | THETA]
    function drawNeiroProfilePanel() {{
        const canvas = document.getElementById('neiro-profile-canvas');
        if (!canvas || !neiroChart || !candleSeries) return;
        const ctx = canvas.getContext('2d');
        const w = canvas.width, h = canvas.height;
        ctx.clearRect(0, 0, w, h);

        const m = window.INITIAL_META || {{}};
        const opts = window.INITIAL_OPTIONS || [];
        if (!opts.length) return;

        ctx.fillStyle = '#080B12';
        ctx.fillRect(0, 0, w, h);

        const cols = [
            {{ key: 'currentVol',     name: 'VOL',   unit: 'HĐ',  pos: '#FBBF24', neg: '#FBBF24', bPos: '#F59E0B', bNeg: '#F59E0B' }},
            {{ key: 'currentNetFLOW', name: 'FLOW',  unit: 'NQ',  pos: '#22C55E', neg: '#F43F5E', bPos: '#4ADE80', bNeg: '#FB7185' }},
            {{ key: 'currentNetGEX',  name: 'GEX',   unit: 'M',   pos: '#10B981', neg: '#EF4444', bPos: '#34D399', bNeg: '#F87171' }},
            {{ key: 'currentNetVEX',  name: 'VEX',   unit: 'M',   pos: '#06B6D4', neg: '#0284C7', bPos: '#22D3EE', bNeg: '#38BDF8' }},
            {{ key: 'currentNetCHEX', name: 'CHEX',  unit: 'M/d', pos: '#A855F7', neg: '#7E22CE', bPos: '#C084FC', bNeg: '#D8B4FE' }},
            {{ key: 'currentNetTEX',  name: 'THETA', unit: 'M/d', pos: '#F59E0B', neg: '#D97706', bPos: '#FBBF24', bNeg: '#FCD34D' }},
        ];

        const strikeColW = 50;
        const matrixW = Math.max(120, w - strikeColW);
        const colW = matrixW / cols.length;

        // Cross-Canvas Air Pockets in Profile Panel
        (m.air_pockets || []).forEach(ap => {{
            const pFrom = parseFloat(ap.from || 0), pTo = parseFloat(ap.to || 0);
            if (!pFrom || !pTo) return;
            const y1 = candleSeries.priceToCoordinate(Math.max(pFrom, pTo));
            const y2 = candleSeries.priceToCoordinate(Math.min(pFrom, pTo));
            if (y1 !== null && y2 !== null) {{
                const topY = Math.min(y1, y2), botY = Math.max(y1, y2);
                const bandH = Math.max(12, botY - topY);
                if (topY <= h && botY >= 0) {{
                    ctx.fillStyle = 'rgba(245, 158, 11, 0.18)';
                    ctx.fillRect(0, topY, w, bandH);
                    ctx.strokeStyle = 'rgba(245, 158, 11, 0.65)';
                    ctx.lineWidth = 1;
                    ctx.strokeRect(0, topY, w, bandH);
                    ctx.fillStyle = '#FDE047';
                    ctx.font = 'bold 8px "JetBrains Mono", monospace';
                    ctx.textAlign = 'center';
                    ctx.fillText('⚠️ AIR POCKET (CẤM ĐỠ)', matrixW / 2, topY + Math.min(bandH - 2, 10));
                }}
            }}
        }});

        cols.forEach((c, ci) => {{
            const cx = ci * colW + colW / 2;
            let visibleMaxAbs = 1e-9, globalMaxAbs = 1e-9;
            opts.forEach(o => {{
                const val = c.key === 'currentVol' ? Number(sessionVolByStrike[o.strike] || 0) : Math.abs(Number(o[c.key] || 0));
                globalMaxAbs = Math.max(globalMaxAbs, val);
                const y = candleSeries.priceToCoordinate(o.strike);
                if (y !== null && y >= 24 && y <= h - 4) visibleMaxAbs = Math.max(visibleMaxAbs, val);
            }});
            if (visibleMaxAbs < 1e-6) visibleMaxAbs = globalMaxAbs > 1e-6 ? globalMaxAbs : 1.0;

            ctx.strokeStyle = 'rgba(148, 163, 184, 0.14)';
            ctx.beginPath();
            ctx.moveTo(cx, 24);
            ctx.lineTo(cx, h);
            ctx.stroke();

            ctx.fillStyle = c.name === 'VOL' ? '#FACC15' : (c.name === 'FLOW' ? '#4ADE80' : (c.name === 'VEX' ? '#22D3EE' : (c.name === 'CHEX' ? '#C084FC' : (c.name === 'GEX' ? '#34D399' : '#FBBF24'))));
            ctx.font = 'bold 9px "JetBrains Mono", monospace';
            ctx.textAlign = 'center';
            ctx.fillText(c.name, cx, 11);

            const scaleTxt = c.name === 'VOL'
                ? (visibleMaxAbs >= 1000 ? (visibleMaxAbs / 1000).toFixed(1) + 'k' : String(Math.round(visibleMaxAbs)))
                : ('±' + (visibleMaxAbs >= 10 ? visibleMaxAbs.toFixed(0) : (visibleMaxAbs >= 1 ? visibleMaxAbs.toFixed(1) : visibleMaxAbs.toFixed(2))) + c.unit);
            ctx.fillStyle = 'rgba(148, 163, 184, 0.65)';
            ctx.font = '7.5px "JetBrains Mono", monospace';
            ctx.fillText(scaleTxt, cx, 21);

            const maxBarW = colW / 2 - 2;
            opts.forEach(o => {{
                const y = candleSeries.priceToCoordinate(o.strike);
                if (y === null || y < 24 || y > h - 4) return;
                const v = c.key === 'currentVol' ? Number(sessionVolByStrike[o.strike] || 0) : Number(o[c.key] || 0);
                if (v === 0) return;

                const norm = Math.min(1.0, Math.abs(v) / visibleMaxAbs);
                const scaled = Math.pow(norm, 0.50);
                let len = scaled * maxBarW;
                if (Math.abs(v) > 0.0001) len = Math.max(3.0, len);
                const barH = c.name === 'VOL' ? 7 : 6;

                if (c.name === 'VOL') {{
                    const isPoc = sessionPocPrice && Math.abs(o.strike - sessionPocPrice) <= 25.0;
                    const barX = cx - len / 2;
                    ctx.fillStyle = isPoc ? 'rgba(250, 204, 21, 0.95)' : 'rgba(251, 191, 36, 0.65)';
                    ctx.fillRect(barX, y - barH / 2, len, barH);
                }} else {{
                    const barX = v >= 0 ? cx : cx - len;
                    ctx.fillStyle = v >= 0 ? c.pos : c.neg;
                    ctx.fillRect(barX, y - barH / 2, len, barH);
                    ctx.strokeStyle = v >= 0 ? c.bPos : c.bNeg;
                    ctx.lineWidth = 0.8;
                    ctx.strokeRect(barX, y - barH / 2, len, barH);
                }}
            }});
        }});

        // Strike Labels Column
        ctx.fillStyle = 'rgba(15, 23, 42, 0.78)';
        ctx.fillRect(matrixW, 0, strikeColW, h);
        ctx.fillStyle = '#64748B';
        ctx.font = 'bold 8px "JetBrains Mono", monospace';
        ctx.textAlign = 'center';
        ctx.fillText('NQ STK', matrixW + strikeColW / 2, 16);

        let lastLabelY = -99;
        opts.forEach(o => {{
            const y = candleSeries.priceToCoordinate(o.strike);
            if (y === null || y < 26 || y > h - 4 || Math.abs(y - lastLabelY) < 13) return;
            lastLabelY = y;
            ctx.fillStyle = 'rgba(226, 232, 240, 0.85)';
            ctx.font = '8px "JetBrains Mono", monospace';
            ctx.textAlign = 'center';
            ctx.fillText(String(Math.round(o.strike)), matrixW + strikeColW / 2, y + 3);
        }});

        if (hoveredOption && hoveredY !== null && hoveredY >= 24 && hoveredY <= h - 4) {{
            ctx.strokeStyle = 'rgba(250, 204, 21, 0.7)';
            ctx.setLineDash([2, 2]);
            ctx.beginPath();
            ctx.moveTo(0, hoveredY);
            ctx.lineTo(w, hoveredY);
            ctx.stroke();
            ctx.setLineDash([]);

            const gexV = hoveredOption.currentNetGEX || 0;
            const vexV = hoveredOption.currentNetVEX || 0;
            const chexV = hoveredOption.currentNetCHEX || 0;
            const ttW = 155, ttH = 74;
            const ttX = Math.max(8, Math.min(w - ttW - 8, (hoveredMx || 90) - ttW / 2));
            const ttY = Math.min(h - ttH - 8, Math.max(8, hoveredY - ttH / 2));
            ctx.fillStyle = 'rgba(15, 23, 42, 0.96)';
            ctx.fillRect(ttX, ttY, ttW, ttH);
            ctx.strokeStyle = '#38BDF8';
            ctx.strokeRect(ttX, ttY, ttW, ttH);
            ctx.textAlign = 'left';
            ctx.font = 'bold 9px "JetBrains Mono", monospace';
            ctx.fillStyle = '#F8FAFC';
            ctx.fillText('NQ Strike ' + Math.round(hoveredOption.strike), ttX + 6, ttY + 13);
            ctx.font = '8.5px "JetBrains Mono", monospace';
            ctx.fillStyle = gexV >= 0 ? '#4ADE80' : '#F87171';
            ctx.fillText('GEX: ' + (gexV >= 0 ? '+' : '') + gexV.toFixed(1) + 'M', ttX + 6, ttY + 27);
            ctx.fillStyle = '#22D3EE';
            ctx.fillText('VEX: ' + (vexV >= 0 ? '+' : '') + vexV.toFixed(2) + 'M', ttX + 6, ttY + 41);
            ctx.fillStyle = '#C084FC';
            ctx.fillText('CHEX: ' + (chexV >= 0 ? '+' : '') + chexV.toFixed(2) + 'M/d', ttX + 6, ttY + 55);
            ctx.fillStyle = '#FACC15';
            ctx.fillText('OI C/P: ' + (hoveredOption.c_oi || 0) + '/' + (hoveredOption.p_oi || 0), ttX + 6, ttY + 68);
        }}
    }}

    async function checkCloudSyncNow(isManual = false) {{
        const wUrl = getCloudFeedWorkerUrl();
        const badge = document.getElementById('cloud-sync-badge');
        if (wUrl) {{
            try {{
                const res = await fetch(wUrl + '/api/yahoo_nq?tf=' + encodeURIComponent(currentTf), {{ cache: 'no-store' }});
                if (res && res.ok) {{
                    const data = await res.json();
                    if (data && Array.isArray(data.candles) && data.candles.length > 0 && candleSeries) {{
                        candleSeries.setData(data.candles);
                        computeVolumeProfile(data.candles);
                    }}
                    if (data && data.latest_price > 0) applyLiveTick(data.latest_price);
                    if (badge) {{
                        const isLive0s = String(data.source || '').indexOf('ctrader') !== -1;
                        badge.innerText = isLive0s ? '● LIVE WORKER (0s)' : '● WORKER YAHOO (~10m)';
                        badge.style.color = isLive0s ? '#4ADE80' : '#FACC15';
                    }}
                }}
            }} catch(e) {{
                if (isManual && badge) badge.innerText = '● WORKER OFFLINE';
            }}
            return;
        }}
        if (window.location.protocol !== 'file:') {{
            try {{
                const vRes = await fetch('version.json?_t=' + Date.now(), {{ cache: 'no-store' }});
                if (vRes && vRes.ok) {{
                    const v = await vRes.json();
                    if (v && v.spot_price > 0) applyLiveTick(v.spot_price);
                }}
            }} catch(e) {{}}
        }}
    }}

    window.addEventListener('DOMContentLoaded', () => {{
        setTimeout(initNeiroNqChart, 80);
        setInterval(() => checkCloudSyncNow(false), getCloudFeedWorkerUrl() ? 3000 : 30000);
    }});
    </script>
    """

    return {
        "neiro_css": neiro_css,
        "nav_topbar_html": nav_topbar_html,
        "neiro_container_html": neiro_container_html,
        "neiro_js_script": neiro_js_script,
        "atas_css": neiro_css,
        "atas_container_html": neiro_container_html,
        "atas_js_script": neiro_js_script,
    }
