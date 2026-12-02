"""CME E-mini Nasdaq-100 (NQ) Quarterly Rollover, Holiday Calendar & Dynamic DTE Engine.

CME Equity Index Futures (NQ) use quarterly anchor cycles:
  H (March), M (June), U (September), Z (December)
with standard quarterly expiration on the 3rd Friday of the contract month (08:30 CT / 09:30 ET),
while QQQ / ^NDX 0DTE & weekly options settle at 16:00 US Eastern Time.
"""
from __future__ import annotations

import calendar
import datetime
from typing import Any, Dict, Optional, Union

try:
    import zoneinfo
    CHI_ZONE = zoneinfo.ZoneInfo("America/Chicago")
    NY_ZONE = zoneinfo.ZoneInfo("America/New_York")
except Exception:
    CHI_ZONE = None
    NY_ZONE = None

CME_MONTH_CODES = {
    1: "F", 2: "G", 3: "H", 4: "J", 5: "K", 6: "M",
    7: "N", 8: "Q", 9: "U", 10: "V", 11: "X", 12: "Z",
}

# CME E-mini Nasdaq-100 (NQ) primary quarterly contract months: Mar(H), Jun(M), Sep(U), Dec(Z)
CME_QUARTERLY_NQ_MONTHS = (3, 6, 9, 12)


def _compute_easter_sunday(year: int) -> datetime.date:
    """Computes Easter Sunday using the Anonymous Gregorian algorithm (for Good Friday)."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l_val = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_val) // 451
    month = (h + l_val - 7 * m + 114) // 31
    day = ((h + l_val - 7 * m + 114) % 31) + 1
    return datetime.date(year, month, day)


def get_cme_holidays(year: int) -> set[datetime.date]:
    """Returns official US / CME Group Equity Index market holidays for a given year."""
    holidays: set[datetime.date] = set()

    def _observe(dt: datetime.date) -> datetime.date:
        if dt.weekday() == 5:
            return dt - datetime.timedelta(days=1)
        if dt.weekday() == 6:
            return dt + datetime.timedelta(days=1)
        return dt

    ny = datetime.date(year, 1, 1)
    holidays.add(ny if ny.weekday() != 6 else datetime.date(year, 1, 2))

    jan1 = datetime.date(year, 1, 1)
    holidays.add(jan1 + datetime.timedelta(days=(0 - jan1.weekday()) % 7 + 14))  # MLK

    feb1 = datetime.date(year, 2, 1)
    holidays.add(feb1 + datetime.timedelta(days=(0 - feb1.weekday()) % 7 + 14))  # Presidents

    holidays.add(_compute_easter_sunday(year) - datetime.timedelta(days=2))     # Good Friday

    may31 = datetime.date(year, 5, 31)
    holidays.add(may31 - datetime.timedelta(days=(may31.weekday() - 0) % 7))    # Memorial Day

    holidays.add(_observe(datetime.date(year, 6, 19)))                          # Juneteenth
    holidays.add(_observe(datetime.date(year, 7, 4)))                           # Independence Day

    sep1 = datetime.date(year, 9, 1)
    holidays.add(sep1 + datetime.timedelta(days=(0 - sep1.weekday()) % 7))      # Labor Day

    nov1 = datetime.date(year, 11, 1)
    holidays.add(nov1 + datetime.timedelta(days=(3 - nov1.weekday()) % 7 + 21)) # Thanksgiving

    holidays.add(_observe(datetime.date(year, 12, 25)))                         # Christmas
    return holidays


def is_cme_business_day(d: datetime.date, adjust_holidays: bool = True) -> bool:
    """Checks if a date is a valid CME equity-index business day."""
    if d.weekday() >= 5:
        return False
    if adjust_holidays and d in get_cme_holidays(d.year):
        return False
    return True


def get_cme_nq_expiry_date(year: int, contract_month: int) -> datetime.date:
    """Computes the 3rd Friday of contract_month (official CME NQ Futures/Quarterly Options expiry).

    If that Friday is a CME holiday (e.g., Good Friday), shifts back to the prior business day.
    """
    first_day = datetime.date(year, contract_month, 1)
    days_to_first_fri = (4 - first_day.weekday()) % 7
    third_friday = first_day + datetime.timedelta(days=days_to_first_fri + 14)
    while not is_cme_business_day(third_friday, adjust_holidays=True):
        third_friday -= datetime.timedelta(days=1)
    return third_friday


def get_cme_cutoff_dt(exp: datetime.date) -> datetime.datetime:
    """Computes the CME NQ quarterly settlement cutoff (08:30 Chicago Time / 09:30 ET)."""
    if CHI_ZONE is not None:
        try:
            exp_ct = datetime.datetime.combine(exp, datetime.time(8, 30), tzinfo=CHI_ZONE)
            return exp_ct.astimezone(datetime.timezone.utc)
        except Exception:
            pass
    utc_hour = 14 if (exp.month in (11, 12, 1, 2) or (exp.month == 3 and exp.day < 10)) else 13
    return datetime.datetime(exp.year, exp.month, exp.day, utc_hour, 30, tzinfo=datetime.timezone.utc)


def resolve_front_month_cme_option(
    now: Optional[Union[datetime.date, datetime.datetime]] = None,
    underlying_futures: str = "AUTO",
) -> Dict[str, Any]:
    """Dynamically resolves the active quarterly CME E-mini Nasdaq (NQ) contract & Barchart URL."""
    if now is None:
        now_dt = datetime.datetime.now(datetime.timezone.utc)
    elif isinstance(now, datetime.datetime):
        now_dt = now if now.tzinfo is not None else now.replace(tzinfo=datetime.timezone.utc)
    else:
        now_dt = datetime.datetime.combine(now, datetime.time(0, 0), tzinfo=datetime.timezone.utc)

    now_date = now_dt.date()
    y = now_date.year
    m = now_date.month

    for offset in range(0, 14):
        target_m = ((m - 1 + offset) % 12) + 1
        target_y = y + ((m - 1 + offset) // 12)
        if target_m not in CME_QUARTERLY_NQ_MONTHS:
            continue
        exp = get_cme_nq_expiry_date(target_y, target_m)
        exp_cutoff_dt = get_cme_cutoff_dt(exp)
        if exp_cutoff_dt >= now_dt:
            month_code = CME_MONTH_CODES[target_m]
            yr_code = str(target_y)[-2:]
            active_contract = f"NQ{month_code}{yr_code}"
            underlying = active_contract if not underlying_futures or underlying_futures in ("AUTO", "NQZ26") else underlying_futures

            # Roll active futures 4 calendar days before 3rd Friday (Monday of expiry week)
            active_futures = underlying
            if now_date >= (exp - datetime.timedelta(days=4)):
                for q_off in range(1, 6):
                    qm = ((target_m - 1 + q_off) % 12) + 1
                    qy = target_y + ((target_m - 1 + q_off) // 12)
                    if qm in CME_QUARTERLY_NQ_MONTHS:
                        active_futures = f"NQ{CME_MONTH_CODES[qm]}{str(qy)[-2:]}"
                        break

            return {
                "option_symbol": active_contract,
                "underlying": underlying,
                "active_futures": active_futures,
                "yahoo_symbol": f"{active_futures}.CME",
                "expiration_date": exp.isoformat(),
                "contract_month": target_m,
                "contract_year": target_y,
                "barchart_url": f"https://www.barchart.com/futures/quotes/{underlying}/options?futuresOptionsView=merged",
            }

    fb_m = 3
    fb_y = y + 1
    fb_exp = get_cme_nq_expiry_date(fb_y, fb_m)
    fb_sym = f"NQH{str(fb_y)[-2:]}"
    return {
        "option_symbol": fb_sym,
        "underlying": fb_sym,
        "active_futures": fb_sym,
        "yahoo_symbol": f"{fb_sym}.CME",
        "expiration_date": fb_exp.isoformat(),
        "contract_month": fb_m,
        "contract_year": fb_y,
        "barchart_url": f"https://www.barchart.com/futures/quotes/{fb_sym}/options?futuresOptionsView=merged",
    }


def resolve_active_cme_futures(
    now: Optional[Union[datetime.date, datetime.datetime]] = None,
    underlying_futures: str = "AUTO",
) -> str:
    """Returns the currently liquid CME E-mini Nasdaq Futures contract symbol (e.g. NQZ26 / NQH27)."""
    front = resolve_front_month_cme_option(now=now, underlying_futures=underlying_futures)
    return str(front.get("active_futures") or front.get("underlying") or "NQZ26")


def compute_dynamic_dte(
    expiration_date_str: Optional[str] = None,
    now_utc: Optional[datetime.datetime] = None,
    default_dte: float = 1.0,
) -> float:
    """Computes dynamic fractional Days-to-Expiration relative to 16:00 US Eastern Time."""
    if not expiration_date_str:
        return default_dte
    try:
        exp_date = datetime.datetime.strptime(str(expiration_date_str).strip()[:10], "%Y-%m-%d").date()
    except Exception:
        return default_dte

    ref_utc = now_utc or datetime.datetime.now(datetime.timezone.utc)
    if ref_utc.tzinfo is None:
        ref_utc = ref_utc.replace(tzinfo=datetime.timezone.utc)

    if NY_ZONE is not None:
        now_et = ref_utc.astimezone(NY_ZONE)
        exp_close_et = datetime.datetime.combine(exp_date, datetime.time(16, 0), tzinfo=NY_ZONE)
        exp_utc = exp_close_et.astimezone(datetime.timezone.utc)
    else:
        now_et = ref_utc - datetime.timedelta(hours=5)
        exp_utc = datetime.datetime.combine(exp_date, datetime.time(21, 0), tzinfo=datetime.timezone.utc)

    diff_sec = (exp_utc - ref_utc).total_seconds()
    if diff_sec <= 0:
        # Past 16:00 ET or post-cutoff: floor at 5 minutes (~0.0035 days) for numerical stability
        return 0.0035
    dte_days = diff_sec / 86400.0
    if exp_date == now_et.date():
        return max(0.0035, dte_days)
    return max(0.01, round(dte_days, 4))
