"""Configuration loader for Neiro-NQ-Quant using Python's built-in tomllib."""
from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any, Dict

_DEFAULT_CONFIG: Dict[str, Any] = {
    "collector": {
        "underlying_symbol": "QQQ",
        "futures_symbol": "NQ=F",
        "target_dte_mode": "0DTE",
        "near_strikes_count": 25,
        "request_timeout": 20,
    },
    "engine": {
        "risk_free_rate": 0.045,
        "air_pocket_threshold": 0.35,
        "sigma_band_factor": 1.0,
        "qqq_multiplier": 100.0,
        "nq_point_value": 20.0,
    },
    "dashboard": {
        "theme": "dark",
        "render_engine": "plotly",
        "show_air_pockets": True,
        "auto_ai_prompt": True,
    },
}


def load_settings(config_path: str = "config/settings.toml") -> Dict[str, Any]:
    """Load settings from TOML config file with safe fallback defaults."""
    cfg = {section: dict(vals) for section, vals in _DEFAULT_CONFIG.items()}
    path = Path(config_path)
    if not path.exists():
        return cfg
    try:
        with open(path, "rb") as f:
            parsed = tomllib.load(f)
        for section, vals in parsed.items():
            if isinstance(vals, dict):
                cfg.setdefault(section, {}).update(vals)
            else:
                cfg[section] = vals
    except Exception:
        pass
    return cfg
