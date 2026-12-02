"""Options chain validator and Data Analyst sanitizer for Neiro-NQ-Quant.

Enforces structural invariants before data is accepted into the engine or saved to CSV:
- Non-empty dataframe with required columns (strike, callOpenInterest, putOpenInterest)
- Minimum strike count and coverage surrounding reference NQ futures price
- Strict positive total open interest (blocks Yahoo pre-market OI=0 overwrites!)
- Non-negative open interest, volume, IV bounds & Ask >= Bid spread sanity
"""
from __future__ import annotations

from dataclasses import dataclass, field
import pandas as pd


@dataclass
class ValidationResult:
    ok: bool
    errors: list[str] = field(default_factory=list)

    def __bool__(self) -> bool:
        return self.ok


def validate_options_frame(
    df: pd.DataFrame,
    reference_price: float | None = 25000.0,
    min_strike_count: int = 10,
    required_columns: tuple[str, ...] = ("strike", "callOpenInterest", "putOpenInterest"),
) -> ValidationResult:
    """Validate that an options dataframe satisfies structural and OI invariants."""
    errors: list[str] = []
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        return ValidationResult(ok=False, errors=["Options dataframe is empty or None"])

    for col in required_columns:
        if col not in df.columns:
            errors.append(f"Missing required column: '{col}'")
    if errors:
        return ValidationResult(ok=False, errors=errors)

    strikes = pd.to_numeric(df["strike"], errors="coerce").dropna()
    strikes = strikes[strikes > 0]
    if len(strikes) < min_strike_count:
        errors.append(f"Strike count {len(strikes)} is below required minimum {min_strike_count}")

    if not strikes.empty and reference_price is not None and reference_price > 0:
        min_k = float(strikes.min())
        max_k = float(strikes.max())
        if min_k > reference_price * 0.97:
            errors.append(f"Min strike ({min_k:.1f}) is too high to cover reference NQ price ({reference_price:.1f})")
        if max_k < reference_price * 1.03:
            errors.append(f"Max strike ({max_k:.1f}) is too low to cover reference NQ price ({reference_price:.1f})")

    try:
        c_oi = pd.to_numeric(df["callOpenInterest"], errors="coerce").fillna(0.0).astype(float)
        p_oi = pd.to_numeric(df["putOpenInterest"], errors="coerce").fillna(0.0).astype(float)
        if (c_oi < 0).any() or (p_oi < 0).any():
            errors.append("Negative Open Interest detected in chain")
        total_oi = float(c_oi.sum() + p_oi.sum())
        if total_oi <= 0:
            errors.append("Total Open Interest across all strikes is zero or non-positive")
    except Exception as e:
        errors.append(f"Failed to calculate Open Interest sums: {e}")

    return ValidationResult(ok=len(errors) == 0, errors=errors)


def clean_and_sanitize_options_dataset(
    df: pd.DataFrame,
    min_strike: float = 3000.0,
    max_strike: float = 80000.0,
) -> pd.DataFrame:
    """Data Analyst cleaning & normalization pipeline for Nasdaq options datasets."""
    if df is None or not isinstance(df, pd.DataFrame):
        return pd.DataFrame()

    clean_df = df.copy()
    clean_df.columns = [str(c).strip() for c in clean_df.columns]
    if clean_df.empty or "strike" not in clean_df.columns:
        return clean_df

    clean_df["strike"] = pd.to_numeric(clean_df["strike"], errors="coerce").fillna(0.0)
    clean_df = clean_df[(clean_df["strike"] >= min_strike) & (clean_df["strike"] <= max_strike)]
    clean_df = clean_df.drop_duplicates(subset=["strike"], keep="first").sort_values("strike").reset_index(drop=True)

    numeric_cols = [
        "callOpenInterest", "putOpenInterest", "callVolume", "putVolume",
        "callBid", "callAsk", "callMid", "callLatest", "callIV", "callGamma",
        "putBid", "putAsk", "putMid", "putLatest", "putIV", "putGamma",
        "callGEX", "putGEX", "netGEX", "callVEX", "putVEX", "netVEX",
        "callCHEX", "putCHEX", "netCHEX",
    ]
    for col in numeric_cols:
        if col in clean_df.columns:
            clean_df[col] = pd.to_numeric(clean_df[col], errors="coerce").fillna(0.0)

    if "callBid" in clean_df.columns and "callAsk" in clean_df.columns:
        crossed_c = (clean_df["callBid"] > 0) & (clean_df["callAsk"] > 0) & (clean_df["callAsk"] < clean_df["callBid"])
        if crossed_c.any():
            clean_df.loc[crossed_c, ["callBid", "callAsk"]] = clean_df.loc[crossed_c, ["callAsk", "callBid"]].values

    if "putBid" in clean_df.columns and "putAsk" in clean_df.columns:
        crossed_p = (clean_df["putBid"] > 0) & (clean_df["putAsk"] > 0) & (clean_df["putAsk"] < clean_df["putBid"])
        if crossed_p.any():
            clean_df.loc[crossed_p, ["putBid", "putAsk"]] = clean_df.loc[crossed_p, ["putAsk", "putBid"]].values

    for non_neg in ("callOpenInterest", "putOpenInterest", "callVolume", "putVolume", "callIV", "putIV"):
        if non_neg in clean_df.columns:
            clean_df[non_neg] = clean_df[non_neg].clip(lower=0.0)

    return clean_df
