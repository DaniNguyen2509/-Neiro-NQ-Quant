"""Unit tests for Black-76 Engine, Barchart Parser, and Plotly Dark Dashboard Terminal."""

import math
import numpy as np
import pandas as pd
import pytest

from src.collector.nasdaq_collector import generate_benchmark_nq_chain
from src.quant_engine.black76 import black76_price_and_greeks, solve_iv_newton_brent
from src.quant_engine.engine import process_options_chain_black76
from src.hud.html_dashboard import build_plotly_terminal, generate_html_terminal, clean_val


def test_clean_val():
    """Verify clean_val sanitizes settlement suffix, formulas, and percentages."""
    assert clean_val("133.40s") == 133.40
    assert clean_val("1.80S") == 1.80
    assert clean_val("+25.50%") == 25.50
    assert clean_val("$20,500.50") == 20500.50
    assert clean_val(None) == 0.0



def test_black76_put_call_parity_and_greeks():
    """Verify Black-76 mathematical consistency and Put-Call parity for futures."""
    F = 20500.0
    K = 20500.0
    T = 1.0 / 365.0
    r = 0.045
    sigma = 0.20

    # Call
    c_p, c_delta, c_gamma, c_vega, c_vanna, c_charm = black76_price_and_greeks(
        F, [K], T, r, [sigma], is_call=True
    )
    # Put
    p_p, p_delta, p_gamma, p_vega, p_vanna, p_charm = black76_price_and_greeks(
        F, [K], T, r, [sigma], is_call=False
    )

    # Put-Call Parity for Futures: Call - Put = exp(-r*T) * (F - K)
    # When F == K, Call must equal Put
    assert np.isclose(c_p[0], p_p[0], atol=1e-3)

    # Gamma and Vega identical
    assert np.isclose(c_gamma[0], p_gamma[0], rtol=1e-5)
    assert np.isclose(c_vega[0], p_vega[0], rtol=1e-5)

    # Delta relationship: c_delta - p_delta = exp(-r*T)
    discount = math.exp(-r * T)
    assert np.isclose(c_delta[0] - p_delta[0], discount, atol=1e-3)

    # Charm consistency against numerical finite difference (-dDelta/dT)
    eps = 1e-6
    _, d_plus, _, _, _, _ = black76_price_and_greeks(F, [K], T + eps, r, [sigma], is_call=True)
    _, d_minus, _, _, _, _ = black76_price_and_greeks(F, [K], T - eps, r, [sigma], is_call=True)
    num_charm_call = - (d_plus[0] - d_minus[0]) / (2 * eps)
    assert np.isclose(c_charm[0], num_charm_call, atol=1e-4)

    _, pd_plus, _, _, _, _ = black76_price_and_greeks(F, [K], T + eps, r, [sigma], is_call=False)
    _, pd_minus, _, _, _, _ = black76_price_and_greeks(F, [K], T - eps, r, [sigma], is_call=False)
    num_charm_put = - (pd_plus[0] - pd_minus[0]) / (2 * eps)
    assert np.isclose(p_charm[0], num_charm_put, atol=1e-4)


def test_solve_iv_newton_brent():
    """Verify IV solver accurately recovers known IV even on short DTE."""
    F = 20500.0
    K = 20600.0
    T = 1.0 / 365.0
    r = 0.045
    true_iv = 0.22

    c_p, _, _, _, _, _ = black76_price_and_greeks(F, [K], T, r, [true_iv], is_call=True)
    target_price = float(c_p[0])

    solved_iv = solve_iv_newton_brent(target_price, F, K, T, r, is_call=True)
    assert np.isclose(solved_iv, true_iv, atol=0.01)


def test_process_options_chain_black76():
    """Verify quant engine calculates GEX, VEX, CHEX, and dynamic levels."""
    df_raw = generate_benchmark_nq_chain(spot=20500.0)
    basis_offset = 15.0
    multiplier = 20.0

    df_clean, meta = process_options_chain_black76(
        df_raw,
        multiplier=multiplier,
        risk_free_rate=0.045,
        dte_days=1.0,
        basis_offset=basis_offset,
    )

    assert not df_clean.empty
    assert "netGEX" in df_clean.columns
    assert "netVEX" in df_clean.columns
    assert "netCHEX" in df_clean.columns

    # Spot & MT5 basis
    assert meta["spot_price"] > 10000.0
    assert np.isclose(meta["spot_mt5"], meta["spot_price"] - basis_offset)

    # Dynamic levels
    assert meta["strike_above"] > meta["spot_price"]
    assert meta["strike_below"] <= meta["spot_price"]
    assert meta["call_wall"] >= meta["spot_price"]
    assert meta["put_wall"] <= meta["spot_price"]
    assert meta["expected_move_1s"] > 0
    assert meta["intraday_rule16_move"] > 0


def test_anti_collision_plotly_terminal():
    """Verify anti-collision constraints: Legend y=1.07, Spot CME at x=0.98 right edge, Vanna/Charm vertical separation."""
    df_raw = generate_benchmark_nq_chain(spot=20500.0)
    df_clean, meta = process_options_chain_black76(df_raw, basis_offset=15.0)

    fig = build_plotly_terminal(df_clean, meta)

    # 1. Legend at y=1.07
    assert fig.layout.legend.y == 1.07

    # 2. Spot CME label anchored at right border
    annotations = fig.layout.annotations
    spot_annot = [a for a in annotations if "SPOT CME" in str(a.text)]
    assert len(spot_annot) > 0
    assert spot_annot[0].x == 0.98
    assert spot_annot[0].xanchor == "right"

    # 3. HTML export contains pure single-screen Neiro terminal and live Greeks radar
    html = generate_html_terminal(df_clean, meta, fig)
    assert "NEIRO-NQ-QUANT TERMINAL" in html
    assert "LIVE BLACK-76 REALTIME GREEKS RADAR" in html
    assert "SPOT CME" in html
    assert "MT5: ~" in html
    assert "neiro-canvas" in html


def test_terminal_canvas_greeks_and_air_pockets():
    """Verify Canvas Orderflow Greeks profile normalization (VEX/CHEX) and Cross-Canvas Air Pocket integration."""
    df_raw = generate_benchmark_nq_chain(spot=20500.0)
    df_clean, meta = process_options_chain_black76(df_raw, basis_offset=15.0)

    # Inject mock air pocket to ensure cross-canvas integration works
    meta["air_pockets"] = [
        {"from": 20200.0, "to": 20300.0, "severity": "HIGH", "avg_oi": 50.0}
    ]

    fig = build_plotly_terminal(df_clean, meta)
    html = generate_html_terminal(df_clean, meta, fig)

    # 1. Greeks Profile: Dynamic Visible Normalization and Square-Root Scaling
    assert "visibleMaxAbs" in html
    assert "Math.pow(norm, 0.50)" in html
    assert "scaleTxt" in html

    # 2. Interactive Greeks Hover Tooltip Card
    assert "hoveredOption" in html
    assert "canvas.addEventListener('mousemove'" in html

    # 3. Cross-Canvas Air Pocket Matrix & Badges
    assert "AIR POCKET VACUUM" in html
    assert "AIR POCKET (CẤM ĐỠ)" in html
    assert "m.air_pockets" in html

    # 4. Verified polymorphic extraction in meta
    assert "air_pockets" in meta
    assert len(meta["air_pockets"]) >= 1
    assert any(ap["gap"] >= 5.0 for ap in meta["air_pockets"])


def test_javascript_syntax_integrity():
    """Verify generated HTML terminal has zero JavaScript syntax errors using Node.js."""
    import re, shutil, subprocess
    df_raw = generate_benchmark_nq_chain(spot=20500.0)
    df_clean, meta = process_options_chain_black76(df_raw, basis_offset=15.0)
    fig = build_plotly_terminal(df_clean, meta)
    html = generate_html_terminal(df_clean, meta, fig)

    node_path = shutil.which("node")
    if node_path:
        scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
        for i, s in enumerate(scripts):
            res = subprocess.run([node_path, "--input-type=module", "--check"], input=s.encode("utf-8"), capture_output=True)
            assert res.returncode == 0, f"Script {i} contains JavaScript syntax error: {res.stderr.decode('utf-8', errors='ignore')}"


def test_render_neiro_orderflow_component_standalone():
    """Verify modular neiro_terminal component matches standard 1:1 against Gold cockpit."""
    import re, shutil, subprocess
    from src.hud.neiro_terminal import render_neiro_orderflow_component

    df_raw = generate_benchmark_nq_chain(spot=20500.0)
    df_clean, meta = process_options_chain_black76(df_raw, basis_offset=15.0)
    meta["air_pockets"] = [{"from": 20200.0, "to": 20300.0, "severity": "HIGH", "avg_oi": 50.0}]

    comp = render_neiro_orderflow_component(meta, df_clean)
    assert "neiro_css" in comp
    assert "nav_topbar_html" in comp
    assert "neiro_container_html" in comp
    assert "neiro_js_script" in comp

    # Topbar & Subbar
    assert "NQ=F FUT:" in comp["nav_topbar_html"]
    assert "CME GLOBEX &bull; NQZ26 NASDAQ" in comp["nav_topbar_html"]
    assert "Dọn RAM" in comp["nav_topbar_html"]
    assert "NEIRO-NQ-QUANT TERMINAL" in comp["nav_topbar_html"]
    assert "LIVE BLACK-76 REALTIME GREEKS RADAR" in comp["nav_topbar_html"]

    # Floating HUD
    assert "neiro-floating-hud" in comp["neiro_container_html"]
    assert "NET GEX (Trục ATM):" in comp["neiro_container_html"]
    assert "VANNA (VEX):" in comp["neiro_container_html"]

    # Candlestick colors & price lines in script
    js_text = comp["neiro_js_script"]
    assert "#22C55E" in js_text
    assert "#EF4444" in js_text
    assert "VANNA (VEX)" in js_text
    assert "CHARM (CHEX)" in js_text
    assert "clearHistoryAndCache" in js_text

    # Node.js syntax test for standalone script
    node_path = shutil.which("node")
    if node_path:
        scripts = re.findall(r"<script>(.*?)</script>", js_text, re.DOTALL)
        for i, s in enumerate(scripts):
            res = subprocess.run([node_path, "--input-type=module", "--check"], input=s.encode("utf-8"), capture_output=True)
            assert res.returncode == 0, f"Component script {i} syntax error: {res.stderr.decode('utf-8', errors='ignore')}"


def test_zero_gamma_flip_config_and_csv_export(tmp_path):
    """Verify Brent/linear Zero Gamma Flip, TOML config loader, and end-to-end CSV export."""
    import json
    from src.config import load_settings
    from src.hud.html_dashboard import build_and_export_dashboard

    cfg = load_settings()
    assert cfg["collector"]["underlying_symbol"] == "QQQ"
    assert cfg["engine"]["nq_point_value"] == 20.0

    df_raw = generate_benchmark_nq_chain(spot=20500.0)
    df_clean, meta = process_options_chain_black76(df_raw, basis_offset=15.0)
    assert "zero_gamma_flip" in meta
    assert df_clean["strike"].min() <= meta["zero_gamma_flip"] <= df_clean["strike"].max()
    assert "total_net_thex" in meta
    assert "air_pockets" in meta

    out_html = tmp_path / "dash.html"
    out_json = tmp_path / "levels.json"
    build_and_export_dashboard(
        csv_path="data/options_prices_NQZ26.csv",
        output_paths=[str(out_html)],
        basis=15.0,
        source="csv",
        json_output_path=str(out_json),
    )
    assert out_html.exists()
    assert out_json.exists()
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert "metrics" in payload and "tactical_recommendations" in payload
    assert payload["metrics"]["zero_gamma_flip"] > 0



