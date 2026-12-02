"""Verification suite for Neiro-NQ-Quant v4.0 synchronization with Neiro-Gold-Quant."""
from __future__ import annotations

import datetime
import json
from pathlib import Path
import re
import shutil
import subprocess
import pandas as pd
import pytest

from src.collector.nasdaq_collector import generate_benchmark_nq_chain
from src.collector.validator import clean_and_sanitize_options_dataset, validate_options_frame
from src.hud.html_dashboard import build_plotly_terminal, generate_html_terminal
from src.quant_engine.dealer import (
    compute_exact_gamma_flip,
    compute_rolling_kyle_lambda_ols,
    compute_vpin_bvc,
    find_gamma_weighted_walls,
    reconstruct_institutional_orderflow,
)
from src.quant_engine.engine import process_options_chain_black76
from src.quant_engine.institutional import SkewRegime, extract_rr_bf, size_nq_contracts
from src.quant_engine.models import OptionsSnapshot, OptionsStrike
from src.quant_engine.strategy import compute_tactical_intraday_matrix, precompute_squeeze_ladder
from src.quant_engine.synthetic import get_cme_nq_expiry_date, resolve_front_month_cme_option


def test_cme_nq_quarterly_rollover_and_expiry():
    """Verify CME NQ quarterly cycles (H, M, U, Z) resolve to 3rd Friday."""
    dec_exp = get_cme_nq_expiry_date(2026, 12)
    assert dec_exp == datetime.date(2026, 12, 18)
    assert dec_exp.weekday() == 4

    res = resolve_front_month_cme_option(now=datetime.datetime(2026, 12, 2, 8, 0, tzinfo=datetime.timezone.utc))
    assert res["option_symbol"] == "NQZ26"
    assert res["contract_month"] == 12

    res_next = resolve_front_month_cme_option(now=datetime.datetime(2026, 12, 19, 8, 0, tzinfo=datetime.timezone.utc))
    assert res_next["option_symbol"] == "NQH27"
    assert res_next["contract_month"] == 3


def test_validator_rejects_zero_oi_and_fixes_crossed_spreads():
    """Verify pre-market OI=0 chain is rejected by validator."""
    df_zero = generate_benchmark_nq_chain(spot=25000.0)
    df_zero["callOpenInterest"] = 0
    df_zero["putOpenInterest"] = 0
    res = validate_options_frame(df_zero, reference_price=25000.0)
    assert not res.ok
    assert any("zero" in e.lower() for e in res.errors)

    df_bad = generate_benchmark_nq_chain(spot=25000.0)
    df_bad.loc[0, "callBid"] = 500.0
    df_bad.loc[0, "callAsk"] = 490.0
    df_clean = clean_and_sanitize_options_dataset(df_bad)
    assert df_clean.loc[0, "callAsk"] >= df_clean.loc[0, "callBid"]


def test_otm_wall_lock_and_pure_python_brent_flip():
    """Verify Call Wall >= spot, Put Wall <= spot, and pure-Python Brent Zero Gamma Flip near spot."""
    df_raw = generate_benchmark_nq_chain(spot=25000.0)
    # Inject a huge ITM call OI below spot to ensure OTM Wall Lock ignores it
    df_raw.loc[df_raw["strike"] == 24000.0, "callOpenInterest"] = 999999
    df_clean, meta = process_options_chain_black76(df_raw, underlying_price=25000.0)

    assert meta["call_wall"] >= 25000.0
    assert meta["put_wall"] <= 25000.0
    assert abs(meta["zero_gamma_flip"] - 25000.0) < 1500.0

    cw, pw = find_gamma_weighted_walls(df_clean, spot_price=25000.0)
    assert cw and cw[0].strike >= 25000.0
    assert pw and pw[0].strike <= 25000.0


def test_nasdaq_institutional_skew_sizing_and_orderflow():
    """Verify Put Skew classification, MNQ/NQ sizing, VPIN, Kyle OLS, and Strategy Matrix."""
    df_raw = generate_benchmark_nq_chain(spot=25000.0)
    df_raw["callIV"] = 0.19
    df_raw["putIV"] = 0.24  # Equity index Put Skew
    df_clean, meta = process_options_chain_black76(df_raw, underlying_price=25000.0)

    skew = extract_rr_bf(df_clean, atm_strike=meta["atm_strike"])
    assert skew.regime == SkewRegime.BEARISH_PUT_SKEW
    assert skew.rr25 < 0

    sz_long = size_nq_contracts(equity_usd=10000.0, risk_pct=1.0, sl_pts=25.0, gex_regime="LONG_GAMMA")
    sz_short = size_nq_contracts(equity_usd=10000.0, risk_pct=1.0, sl_pts=25.0, gex_regime="SHORT_GAMMA")
    assert sz_long.recommended_mnq == 2
    assert sz_short.recommended_mnq == 1

    candles = [
        {"time": 1700000000 + i * 60, "open": 25000 + i * 2, "high": 25010 + i * 2, "low": 24995 + i * 2, "close": 25008 + i * 2, "volume": 500 + i * 20}
        for i in range(30)
    ]
    vpin = compute_vpin_bvc(candles)
    kyle = compute_rolling_kyle_lambda_ols(candles)
    assert 5.0 <= vpin["vpin_pct"] <= 99.0
    assert kyle["kyle_lambda_ols"] > 0

    flow = reconstruct_institutional_orderflow(df_clean, spot_price=25000.0, m5_tape={"chart_candles": candles})
    assert "vpin_pct" in flow and "flip_integrity_label" in flow

    mat = compute_tactical_intraday_matrix(
        spot=25000.0, strike_above=25050.0, next_above=25100.0,
        strike_below=24950.0, next_below=24900.0, step=50.0,
        call_wall=25500.0, put_wall=24500.0, zero_gamma=24980.0,
        major_up_wall=25500.0, major_down_wall=24500.0,
        has_up_air_pocket=False, has_down_air_pocket=False,
        regime="LONG_GAMMA", atr_5m=22.0,
    )
    assert mat["fade"]["sl_dist"] >= 20.0
    assert mat["squeeze"]["sl_dist"] >= 20.0

    ladder = precompute_squeeze_ladder(df_clean["strike"].tolist(), call_wall=meta["call_wall"], put_wall=meta["put_wall"])
    assert len(ladder) == len(df_clean)


def test_adr031_adr032_v4_cockpit_and_zero_bs_node_runtime():
    """Verify 2-Panel Side-by-Side (ADR-032), JS Vectorized Greeks (ADR-031), and Zero-BS candles."""
    df_raw = generate_benchmark_nq_chain(spot=25000.0)
    df_clean, meta = process_options_chain_black76(df_raw, underlying_price=25000.0)
    meta["feed_honesty"] = "DELAYED_YAHOO_10M"
    meta["options_source_label"] = "YFINANCE_QQQ_PROXY"
    meta["m5_tape"] = {
        "chart_candles": [{"time": 1700000000, "open": 24950.0, "high": 25010.0, "low": 24940.0, "close": 25000.0, "volume": 500}],
        "tf_candles": {
            "1d": [
                {"time": 1699913600, "open": 24750.0, "high": 24820.0, "low": 24700.0, "close": 24800.0, "volume": 10000},
                {"time": 1700000000, "open": 24810.0, "high": 25020.0, "low": 24800.0, "close": 25000.0, "volume": 12000},
            ]
        },
        "candles": [],
        "market_open": True,
    }
    fig = build_plotly_terminal(df_clean, meta)
    html = generate_html_terminal(df_clean, meta, fig)

    # Clear Futures label & real daily change & HUD toggle & subbar nowrap
    assert "NQ=F FUT:" in html
    assert "SPOT CME:" not in html
    assert "+200.00 (+0.81%)" in html
    assert "toggleFloatingHud" in html
    assert "white-space:nowrap;" in html

    # ADR-032 2-Panel Side-by-Side & Volume Profile
    assert "neiro-profile-wrapper" in html
    assert "neiro-profile-canvas" in html
    assert "computeVolumeProfile" in html
    assert "tactical-3s-command-bar" in html
    assert "YAHOO NQ=F (~10m DELAY)" in html

    # ADR-031 Client-side Black-76 Vectorized Engine
    assert "recomputeLiveGreeksAndWalls" in html

    # Zero-BS Policy: no Math.random() in generateRealisticNqCandles
    m_gen = re.search(r"function generateRealisticNqCandles\(.*?\n    \}", html, re.DOTALL)
    assert m_gen is not None
    assert "Math.random" not in m_gen.group(0)

    node_path = shutil.which("node")
    if node_path:
        scripts = re.findall(r"<script>(.*?)</script>", html, re.DOTALL)
        js_main = scripts[-1]
        # Execute recomputeLiveGreeksAndWalls and computeVolumeProfile in Node.js sandbox
        harness = """
        const window = {};
        const document = {
            getElementById: () => null,
            querySelectorAll: () => [],
            addEventListener: () => {},
        };
        window.addEventListener = () => {};
        """ + js_main + """
        const t0 = performance.now();
        for (let i = 0; i < 200; i++) recomputeLiveGreeksAndWalls(25000 + (i % 50));
        const dt = performance.now() - t0;
        computeVolumeProfile([
            {time: 1700000000, open: 25000, high: 25020, low: 24990, close: 25015, volume: 1200},
            {time: 1700000060, open: 25015, high: 25030, low: 25005, close: 25025, volume: 900},
        ]);
        if (!Number.isFinite(window.INITIAL_META.total_net_gex)) throw new Error('NaN total_net_gex');
        if (sessionPocPrice === null) throw new Error('POC not computed');
        console.log(JSON.stringify({ok: true, ms200: dt, poc: sessionPocPrice, gex: window.INITIAL_META.total_net_gex}));
        """
        res = subprocess.run([node_path, "-"], input=harness, capture_output=True, text=True)
        assert res.returncode == 0, f"Node runtime failed: {res.stderr}"
        out = json.loads(res.stdout.strip().splitlines()[-1])
        assert out["ok"] is True
        assert out["ms200"] < 500.0


def test_cloudflare_worker_syntax_and_contracts():
    """Verify cloud/cloudflare-worker/worker.js executes cleanly and enforces cTrader/basis/503 contracts."""
    node_path = shutil.which("node")
    if not node_path:
        return

    worker_path = Path(__file__).resolve().parents[1] / "cloud" / "cloudflare-worker" / "worker.js"
    src = worker_path.read_text(encoding="utf-8")
    # Strip Cloudflare-specific module import/export for Node VM verification
    body = re.sub(r'^\s*import\s+\{\s*DurableObject\s*\}\s+from\s+"cloudflare:workers";\s*', "", src, flags=re.MULTILINE)
    body = re.sub(r'export\s+class\s+CTraderFeedDO\s+extends\s+DurableObject', "class CTraderFeedDO extends DurableObject", body)
    body = re.sub(r'export\s+default\s+\{', "const WorkerDefault = {", body)
    body = re.sub(r'export\s+\{[\s\S]*?\};\s*$', "", body)

    harness = """
    class DurableObject { constructor(ctx, env) { this.ctx = ctx; this.env = env; } }
    """ + body + """
    (async () => {
        const bar = decodeCTraderTrendbar({ low: 2720000000, deltaOpen: 500000, deltaHigh: 1500000, deltaClose: 1000000, utcTimestampInMinutes: 29000000, volume: 12 }, 2, -193.0);
        if (!bar || Math.abs(bar.low - 27007.0) > 1e-6 || Math.abs(bar.close - 27017.0) > 1e-6) {
            throw new Error('decodeCTraderTrendbar basis offset failed: ' + JSON.stringify(bar));
        }
        const matched = findMatchingCTraderSymbol([
            { symbolId: 1, symbolName: 'NAS100', digits: 2 },
            { symbolId: 2, symbolName: 'NAS100F', digits: 2 },
        ], 'AUTO');
        if (!matched || matched.symbolName !== 'NAS100F' || !isNasdaqFuturesCfd('NAS100F') || isNasdaqFuturesCfd('NAS100')) {
            throw new Error('findMatchingCTraderSymbol priority check failed');
        }
        const r503 = await WorkerDefault.fetch(new Request('https://example.workers.dev/?tf=1m'), { FEED_MODE: 'ctrader_only' });
        if (r503.status !== 503) throw new Error('Expected 503 when ctrader_only has no secrets, got ' + r503.status);

        const rAuth = await WorkerDefault.fetch(new Request('https://neiro-nq-feed.example.workers.dev/auth/url'), { CTRADER_CLIENT_ID: 'demo_id' });
        const authJson = await rAuth.json();
        if (rAuth.status !== 200 || !authJson.authorize_url.includes('scope=accounts')) {
            throw new Error('Unexpected /auth/url response: ' + JSON.stringify(authJson));
        }

        const rHealth = await WorkerDefault.fetch(new Request('https://neiro-nq-feed.example.workers.dev/health'), { FEED_MODE: 'auto', BASIS_OFFSET: '-193.0' });
        const healthJson = await rHealth.json();
        if (rHealth.status !== 200 || healthJson.basis_offset !== -193.0) {
            throw new Error('Unexpected /health response: ' + JSON.stringify(healthJson));
        }
        console.log(JSON.stringify({ ok: true, symbol: matched.symbolName, status503: r503.status }));
    })().catch(e => { console.error(e); process.exit(1); });
    """
    res = subprocess.run([node_path, "--input-type=module", "-"], input=harness, capture_output=True, text=True)
    assert res.returncode == 0, f"Worker contract test failed: {res.stderr}"
    out = json.loads(res.stdout.strip().splitlines()[-1])
    assert out["ok"] is True
    assert out["symbol"] == "NAS100F"
    assert out["status503"] == 503

