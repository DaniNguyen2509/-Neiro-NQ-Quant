"""Neiro-NQ-Quant Tactical HTML Dashboard & Dual-View Terminal Orchestrator.

Composes:
- Data Loader (`src.hud.data_loader`)
- Neiro Orderflow Canvas Component (`src.hud.neiro_terminal`)
- 3-Panel Plotly Price Ladder & Tactical Tables (`src.hud.plotly_panel`)
- Hot Tactical JSON Feed (`exports/nq_tactical_levels.json`)
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
import plotly.graph_objects as go

from src.hud.data_loader import clean_val, load_options_dataset
from src.hud.neiro_terminal import render_neiro_orderflow_component
from src.hud.plotly_panel import build_plotly_terminal, build_plotly_view_html
from src.quant_engine.state_machine import LevelStateMachine
from src.quant_engine.structure import detect_strike_air_pockets


def _normalize_air_pockets(df: pd.DataFrame, meta: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Collect and deduplicate air pocket zones between spot, walls, and wings."""
    strike_below = float(meta["strike_below"])
    strike_above = float(meta["strike_above"])
    put_wall = float(meta["put_wall"])
    call_wall = float(meta["call_wall"])

    raw_pockets = (
        list(meta.get("air_pockets", []))
        + detect_strike_air_pockets(df, strike_below, put_wall, threshold_ratio=0.40)
        + detect_strike_air_pockets(df, put_wall - 150.0, put_wall, threshold_ratio=0.40)
        + detect_strike_air_pockets(df, strike_above, call_wall, threshold_ratio=0.40)
        + detect_strike_air_pockets(df, call_wall, call_wall + 150.0, threshold_ratio=0.40)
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
                "severity": "HIGH" if avg_oi < 150.0 else "MEDIUM",
            })
    return normalized


def _compute_cost_of_carry(meta: Dict[str, Any]) -> Dict[str, Any]:
    """Compute theoretical Futures F0 and basis status vs Cash Index."""
    spot = float(meta["spot_price"])
    basis = float(meta["basis_offset"])
    r_rate = float(meta.get("risk_free_rate", 0.0397))
    div_yield_ndx = 0.0058
    t_carry = max(float(meta.get("dte_days", 1.0)), 0.5) / 365.0
    spot_underlying = float(meta.get("spot_underlying_ndx", spot - basis if abs(basis) > 0.01 else spot - 12.5))
    f0_theoretical = spot_underlying * math.exp((r_rate - div_yield_ndx) * t_carry)
    delta_f = spot - f0_theoretical

    if delta_f > 3.0:
        status, color = "PREMIUM &bull; MUA ĐUỔI", "#4ADE80"
    elif delta_f < -3.0:
        status, color = "DISCOUNT &bull; BÁN XẢ", "#F87171"
    else:
        status, color = "FAIR VALUE &bull; CÂN BẰNG", "#FACC15"

    return {
        "f0_theoretical": f0_theoretical,
        "delta_f": delta_f,
        "delta_status": status,
        "delta_color": color,
    }


def generate_html_terminal(df: pd.DataFrame, meta: Dict[str, Any], fig: go.Figure) -> str:
    """Generate standalone Dual-View HTML tactical terminal using single-source components."""
    meta["air_pockets"] = _normalize_air_pockets(df, meta)
    meta.setdefault("tactical_call_wall", meta["call_wall"])
    meta.setdefault("tactical_put_wall", meta["put_wall"])
    meta.setdefault("zero_gamma_flip", meta.get("abs_gex_strike", meta["atm_strike"]))

    carry = _compute_cost_of_carry(meta)
    neiro_comp = render_neiro_orderflow_component(meta, df)
    plotly_view_html = build_plotly_view_html(df, meta, fig, carry)

    return f"""<!DOCTYPE html>
<html lang="vi">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta http-equiv="Cache-Control" content="no-cache, no-store, must-revalidate">
    <meta http-equiv="Pragma" content="no-cache">
    <meta http-equiv="Expires" content="0">
    <title>NEIRO-NQ-QUANT TERMINAL &bull; NEIRO REALTIME QUANT ORDERFLOW</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&family=JetBrains+Mono:wght@400;500;600;700&display=swap" rel="stylesheet">
    <script src="https://unpkg.com/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"></script>
    <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        html, body {{
            width: 100%; height: 100%; overflow: hidden;
            background-color: #000000; color: #F8FAFC;
            font-family: 'Inter', -apple-system, sans-serif;
        }}
        .neiro-desktop-window {{
            display: flex; flex-direction: column;
            width: 100vw; height: 100vh; background-color: #000000; user-select: none;
        }}
        .neiro-body-container {{ height: calc(100vh - 58px) !important; margin-bottom: 0 !important; border: none !important; border-radius: 0 !important; }}
        .badge {{ display: inline-block; padding: 1px 5px; border-radius: 2px; font-size: 10px; font-weight: 700; font-family: 'JetBrains Mono', monospace; }}
        .badge-pos {{ background: rgba(74, 222, 128, 0.15); color: #4ADE80; border: 1px solid rgba(74, 222, 128, 0.4); }}
        .badge-neg {{ background: rgba(248, 113, 113, 0.15); color: #F87171; border: 1px solid rgba(248, 113, 113, 0.4); }}
        .badge-gold {{ background: rgba(250, 204, 21, 0.15); color: #FACC15; border: 1px solid rgba(250, 204, 21, 0.4); }}
        .row-spot {{ background: rgba(56, 189, 248, 0.12); }}
        {neiro_comp["neiro_css"]}
    </style>
</head>
<body>
<div class="neiro-desktop-window" id="sec-neiro">
    {neiro_comp["nav_topbar_html"]}
    {neiro_comp["neiro_container_html"]}
    {plotly_view_html}
</div>
{neiro_comp["neiro_js_script"]}
</body>
</html>
"""


def build_and_export_dashboard(
    csv_path: Optional[str] = "data/options_prices_NQZ26.csv",
    output_paths: Optional[List[str]] = None,
    basis: float = 0.0,
    multiplier: float = 20.0,
    source: str = "yfinance",
    spot: Optional[float] = None,
    json_output_path: str = "exports/nq_tactical_levels.json",
) -> str:
    """Build complete Dual-View terminal and export HTML + tactical JSON feeds."""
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
    html_content = generate_html_terminal(df_full, meta, fig)

    for out_p in output_paths:
        p = Path(out_p)
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(html_content)
        print(f"[+] [Dashboard] Exported standalone terminal to: {p} ({p.stat().st_size:,} bytes)")

    json_path = Path(json_output_path)
    try:
        json_path.parent.mkdir(parents=True, exist_ok=True)
        basis_ratio = max(1.0, float(meta.get("basis_ratio", 41.3)))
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
        json_feed = {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "symbol": "QQQ" if source == "yfinance" else "NQ",
            "futures_symbol": "NQ=F",
            "source": source,
            "metrics": meta,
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
        with open(json_path, "w", encoding="utf-8") as jf:
            json.dump(json_feed, jf, indent=2, default=str)
        print(f"[+] [Dashboard] Exported hot tactical JSON to: {json_path}")
    except Exception as e:
        print(f"[!] Warning: Could not export JSON feed: {e}")

    return output_paths[0]


def main() -> None:
    parser = argparse.ArgumentParser(description="Neiro-NQ-Quant Tactical HTML Dashboard Generator")
    parser.add_argument("--source", default="yfinance", choices=["yfinance", "csv"], help="Options data source (yfinance is fast, free, no browser)")
    parser.add_argument("--input", default="data/options_prices_NQZ26.csv", help="Input options CSV dataset (if using csv)")
    parser.add_argument("--output", nargs="+", default=["exports/latest_nq_dashboard.html", "exports/index.html"], help="Output HTML file path(s)")
    parser.add_argument("--basis", type=float, default=0.0, help="MT5 Spot Basis offset (Spot_MT5 = Spot_Futures - basis)")
    parser.add_argument("--spot", type=float, default=None, help="Explicit market futures price override")
    parser.add_argument("--multiplier", type=float, default=20.0, help="Options multiplier (20 for NQ, 2 for MNQ)")
    args = parser.parse_args()

    build_and_export_dashboard(
        csv_path=args.input,
        output_paths=args.output,
        basis=args.basis,
        multiplier=args.multiplier,
        source=args.source,
        spot=args.spot,
    )


if __name__ == "__main__":
    main()
