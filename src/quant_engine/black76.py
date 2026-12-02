"""Black-76 Valuation & Vectorized Greeks Engine for Options on Futures (E-mini Nasdaq NQ).

Implements Black-76 analytical formulas, Greeks (Delta, Gamma, Vega, Vanna, Charm),
and pure-Python Dekker-Brent + Newton-Raphson IV solver (zero scipy requirement).
Zero-waste, high performance, and ASCII/UTF-8 compliant.
"""
from __future__ import annotations

import math
from typing import Tuple, Union
import numpy as np

try:
    from scipy.stats import norm
    from scipy.optimize import brentq
    SCIPY_AVAILABLE = True
except ImportError:
    SCIPY_AVAILABLE = False

_ERF_VEC = np.frompyfunc(math.erf, 1, 1)


def _brentq(f, a: float, b: float, xtol: float = 0.01, maxiter: int = 100) -> float:
    """Self-contained Dekker-Brent root finder (zero scipy dependency)."""
    fa = f(a)
    fb = f(b)
    if fa * fb > 0:
        raise ValueError(f"Root not bracketed: f({a})={fa}, f({b})={fb}")
    if abs(fa) < abs(fb):
        a, b = b, a
        fa, fb = fb, fa

    c = a
    fc = fa
    mflag = True
    d = 0.0

    for _ in range(maxiter):
        if abs(fb) < 1e-12 or abs(b - a) < xtol:
            return b

        if fa != fc and fb != fc:
            s = (
                a * fb * fc / ((fa - fb) * (fa - fc))
                + b * fa * fc / ((fb - fa) * (fb - fc))
                + c * fa * fb / ((fc - fa) * (fc - fb))
            )
        else:
            s = b - fb * (b - a) / (fb - fa)

        cond1 = not (((3 * a + b) / 4 <= s <= b) or (b <= s <= (3 * a + b) / 4))
        cond2 = mflag and abs(s - b) >= abs(b - c) / 2
        cond3 = (not mflag) and abs(s - b) >= abs(c - d) / 2
        cond4 = mflag and abs(b - c) < xtol
        cond5 = (not mflag) and abs(c - d) < xtol

        if cond1 or cond2 or cond3 or cond4 or cond5:
            s = (a + b) / 2.0
            mflag = True
        else:
            mflag = False

        fs = f(s)
        d = c
        c = b
        fc = fb

        if fa * fs < 0:
            b = s
            fb = fs
        else:
            a = s
            fa = fs

        if abs(fa) < abs(fb):
            a, b = b, a
            fa, fb = fb, fa

    return b


def norm_cdf(x: Union[float, np.ndarray]) -> Union[float, np.ndarray]:
    """Standard normal cumulative distribution function (CDF)."""
    if SCIPY_AVAILABLE:
        return norm.cdf(x)
    if isinstance(x, np.ndarray):
        return 0.5 * (1.0 + _ERF_VEC(x / math.sqrt(2.0)).astype(np.float64))
    return 0.5 * (1.0 + math.erf(float(x) / math.sqrt(2.0)))


def norm_pdf(x: Union[float, np.ndarray]) -> Union[float, np.ndarray]:
    """Standard normal probability density function (PDF)."""
    if SCIPY_AVAILABLE:
        return norm.pdf(x)
    return np.exp(-0.5 * (np.asarray(x, dtype=np.float64) ** 2)) / math.sqrt(2.0 * math.pi)


def black76_price_and_greeks(
    F: float,
    K: Union[float, np.ndarray, list],
    T: float,
    r: float,
    sigma: Union[float, np.ndarray, list],
    is_call: bool = True,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Vectorized Black-76 calculation for Options on Futures.

    Returns:
        (price, delta, gamma, vega, vanna, charm)
    """
    K_arr = np.asarray(K, dtype=float)
    sig_arr = np.clip(np.asarray(sigma, dtype=float), 0.005, 5.0)
    T_val = max(float(T), 1e-5)
    F_val = max(float(F), 1e-4)

    sqrt_T = np.sqrt(T_val)
    denom = sig_arr * sqrt_T

    d1 = (np.log(np.maximum(1e-4, F_val / K_arr)) + 0.5 * (sig_arr ** 2) * T_val) / denom
    d2 = d1 - denom

    pdf_d1 = norm_pdf(d1)
    cdf_d1 = norm_cdf(d1)
    cdf_d2 = norm_cdf(d2)
    discount = np.exp(-r * T_val)

    if is_call:
        price = discount * (F_val * cdf_d1 - K_arr * cdf_d2)
        delta = discount * cdf_d1
    else:
        price = discount * (K_arr * norm_cdf(-d2) - F_val * norm_cdf(-d1))
        delta = discount * (cdf_d1 - 1.0)

    gamma = discount * pdf_d1 / (F_val * denom)
    vega = F_val * discount * pdf_d1 * sqrt_T * 0.01
    vanna = -discount * pdf_d1 * (d2 / sig_arr)

    term_d2 = pdf_d1 * (d2 / (2.0 * T_val))
    if is_call:
        charm = discount * (r * cdf_d1 + term_d2)
    else:
        charm = discount * (-r * norm_cdf(-d1) + term_d2)

    return price, delta, gamma, vega, vanna, charm


def solve_iv_newton_brent(
    target_price: float,
    F: float,
    K: float,
    T: float,
    r: float,
    is_call: bool = True,
    initial_iv: float = 0.20,
    tol: float = 1e-4,
    max_iter: int = 30,
) -> float:
    """Solve Implied Volatility (IV) for Black-76 using Newton-Raphson + pure-Python Dekker-Brent."""
    if target_price <= 0.01:
        return 0.18

    discount = math.exp(-r * max(T, 1e-5))
    intrinsic = max(0.0, discount * (F - K)) if is_call else max(0.0, discount * (K - F))
    if target_price <= intrinsic:
        return 0.18

    sigma = initial_iv
    for _ in range(max_iter):
        p, _, _, vega, _, _ = black76_price_and_greeks(F, [K], T, r, [sigma], is_call=is_call)
        diff = p[0] - target_price
        if abs(diff) < tol:
            return float(np.clip(sigma, 0.01, 3.0))
        v_unit = vega[0] / 0.01
        if v_unit < 1e-5:
            break
        sigma -= diff / v_unit
        if sigma <= 0.005 or sigma >= 5.0:
            break

    def obj(sig: float) -> float:
        p, _, _, _, _, _ = black76_price_and_greeks(F, [K], T, r, [sig], is_call=is_call)
        return float(p[0] - target_price)

    try:
        if SCIPY_AVAILABLE:
            return float(brentq(obj, 0.005, 4.0, xtol=tol))
        f_lo = obj(0.005)
        f_hi = obj(4.0)
        if f_lo * f_hi <= 0:
            return float(_brentq(obj, 0.005, 4.0, xtol=tol))
    except Exception:
        pass

    low, high = 0.01, 3.5
    for _ in range(35):
        mid = 0.5 * (low + high)
        diff = obj(mid)
        if abs(diff) < tol:
            return float(mid)
        if diff > 0:
            high = mid
        else:
            low = mid

    return float(0.5 * (low + high))
