"""Vanna and charm exposure calculations derived from Black-Scholes greeks.

Vanna (dDelta/dVol) and charm (dDelta/dTime) are not provided by the Schwab
data feed and must be derived from the available greeks (delta, IV, time-to-expiry).

Assumptions
-----------
- d1 is backed out from delta via the inverse normal CDF, avoiding the need to
  supply a risk-free rate or dividend yield explicitly.
- d2 = d1 - sigma*sqrt(T), where sigma = IV / 100 and T is calendar time in years to 15:00 CT
  on the expiration date (consistent with the convention in calc/vol_regime.py).
- risk-free rate r = 0 (absorbed into the delta-based d1 derivation).
- No dividend yield (correct for index options; an approximation for equities).
- exercise_style='american' currently falls back to the European approximation.
  When a proper American model (e.g. Barone-Adesi Whaley or binomial tree) is
  implemented, replace the stub in _d1_american() without changing any callers.
- Contract multiplier = 100 (standard for all supported option roots).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.stats import norm

_CHICAGO = ZoneInfo("America/Chicago")
_SECONDS_PER_YEAR = 365 * 24 * 3600
_MULTIPLIER = 100


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _time_to_expiry_years(expiration_date: date, as_of: datetime) -> float:
    """Return time to 15:00 CT on expiration_date in years from as_of.

    Returns 0.0 if at or past expiration.  Consistent with implied_move_for_expiry
    in calc/vol_regime.py.
    """
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=UTC)
    close = datetime.combine(expiration_date, time(15), tzinfo=_CHICAGO).astimezone(UTC)
    seconds = (close - as_of.astimezone(UTC)).total_seconds()
    return max(seconds, 0.0) / _SECONDS_PER_YEAR


def _d1_european(delta: np.ndarray, contract_type: np.ndarray) -> np.ndarray:
    """Back out d1 from delta using the inverse normal CDF (Black-Scholes).

    For calls: delta = N(d1)  ->  d1 = N-1(delta)
    For puts:  delta = N(d1) - 1  ->  d1 = N-1(delta + 1)
    """
    is_put = contract_type == "PUT"
    adjusted = np.where(is_put, delta + 1.0, delta)
    # Clip to (0, 1) to guard against floating-point edge cases.
    adjusted = np.clip(adjusted, 1e-9, 1 - 1e-9)
    return norm.ppf(adjusted)  # type: ignore[no-any-return]


def _d1_american(delta: np.ndarray, contract_type: np.ndarray) -> np.ndarray:
    """Placeholder for American-style d1 derivation.

    Currently falls back to the European Black-Scholes approximation.  Replace
    this function with a Barone-Adesi Whaley or binomial-tree implementation
    when accurate American greeks are needed (early exercise, rates, dividends).
    """
    return _d1_european(delta, contract_type)


# ---------------------------------------------------------------------------
# Public calc functions
# ---------------------------------------------------------------------------


def compute_d1_d2(df: pd.DataFrame, exercise_style: str = "european") -> pd.DataFrame:
    """Return *df* with 'd1', 'd2', and 'T_years' columns appended.

    Requires columns: delta, volatility (IV in %), expiration_date, contract_type.
    Rows where T_years == 0 or sigma == 0 are assigned NaN for d1/d2.

    Parameters
    ----------
    df:
        Options DataFrame with at least: delta, volatility, expiration_date,
        contract_type columns.
    exercise_style:
        'european'  -  Black-Scholes (correct for SPX/SPXW index options).
        'american'  -  Stub; currently uses European approximation.  Intended for
                     future implementation with early-exercise adjustment.
    """
    out = df.copy()
    out["delta"] = pd.to_numeric(out["delta"], errors="coerce")
    out["volatility"] = pd.to_numeric(out["volatility"], errors="coerce")
    out["contract_type"] = out["contract_type"].astype(str).str.upper()

    as_of = datetime.now(UTC)
    expiry_dates = pd.to_datetime(out["expiration_date"]).dt.date

    out["T_years"] = expiry_dates.apply(lambda e: _time_to_expiry_years(e, as_of))
    out["sigma"] = out["volatility"] / 100.0

    valid = (
        (out["T_years"] > 0)
        & out["sigma"].gt(0)
        & out["delta"].notna()
        & out["contract_type"].isin(["CALL", "PUT"])
    )

    d1 = np.full(len(out), np.nan)
    if valid.any():
        delta_arr = out.loc[valid, "delta"].to_numpy(dtype=float)
        ct_arr = out.loc[valid, "contract_type"].to_numpy()
        if exercise_style == "american":
            d1[valid] = _d1_american(delta_arr, ct_arr)
        else:
            d1[valid] = _d1_european(delta_arr, ct_arr)

    out["d1"] = d1
    out["d2"] = out["d1"] - out["sigma"] * np.sqrt(out["T_years"])
    return out


def compute_vanna(df: pd.DataFrame) -> pd.Series:
    """Return per-contract vanna: -N'(d1) * d2 / sigma.

    Requires columns produced by compute_d1_d2: d1, d2, sigma.
    Returns a Series of floats (NaN where inputs are invalid).

    Vanna = dDelta/dVol = dVega/dSpot.  A large positive vanna at a strike
    means dealer delta increases when IV rises (they must buy the underlying).
    """
    d1 = df["d1"].to_numpy(dtype=float)
    d2 = df["d2"].to_numpy(dtype=float)
    sigma = df["sigma"].to_numpy(dtype=float)

    with np.errstate(invalid="ignore", divide="ignore"):
        result = np.where(sigma > 0, -norm.pdf(d1) * d2 / sigma, np.nan)

    return pd.Series(result, index=df.index, name="vanna")


def compute_charm(df: pd.DataFrame) -> pd.Series:
    """Return per-contract charm: N'(d1) * d2 / (2 * T * 365).

    Requires columns produced by compute_d1_d2: d1, d2, T_years.
    Returns a Series of floats (NaN where inputs are invalid).

    Instantaneous dDelta/dt (calendar time advancing, r=0 approximation), divided
    by 365 to convert from per-year to per-day units.  Negative charm means delta
    decreases as expiry approaches; positive charm means delta increases.
    """
    d1 = df["d1"].to_numpy(dtype=float)
    d2 = df["d2"].to_numpy(dtype=float)
    T = df["T_years"].to_numpy(dtype=float)

    with np.errstate(invalid="ignore", divide="ignore"):
        result = np.where(T > 0, norm.pdf(d1) * d2 / (2.0 * T * 365.0), np.nan)

    return pd.Series(result, index=df.index, name="charm")


# ---------------------------------------------------------------------------
# Exposure aggregations
# ---------------------------------------------------------------------------


def net_vanna_by_strike(
    opts: pd.DataFrame,
    spot: float,
    strike_range: int,
    exercise_style: str = "european",
) -> pd.DataFrame:
    """Aggregate vanna exposure by strike.

    Exposure = vanna x open_interest x spot x multiplier.

    Returns DataFrame with columns [strike, net_vanna], filtered to
    [spot - strike_range, spot + strike_range], sorted by strike.
    """
    df = compute_d1_d2(opts, exercise_style=exercise_style)
    df["_vanna"] = compute_vanna(df)
    df["open_interest"] = pd.to_numeric(df["open_interest"], errors="coerce")
    df["K"] = pd.to_numeric(df["strike"], errors="coerce")

    valid = (
        df["_vanna"].notna()
        & df["open_interest"].gt(0)
        & df["K"].notna()
        & df["K"].between(spot - strike_range, spot + strike_range)
    )
    df = df[valid].copy()

    sign = df["contract_type"].str.upper().map({"CALL": 1.0, "PUT": -1.0})
    df["_exposure"] = df["_vanna"] * df["open_interest"] * spot * _MULTIPLIER * sign

    result = (
        df.groupby("K")["_exposure"]
        .sum()
        .reset_index()
        .rename(columns={"K": "strike", "_exposure": "net_vanna"})
        .sort_values("strike")
        .reset_index(drop=True)
    )
    return result


def net_charm_by_expiry(
    opts: pd.DataFrame,
    spot: float,
    strike_range: int,
    exercise_style: str = "european",
) -> pd.DataFrame:
    """Aggregate charm exposure by expiration date.

    Exposure = charm x open_interest x multiplier, summed across all strikes
    within [spot - strike_range, spot + strike_range] for each expiry.

    Returns DataFrame with columns [expiration_date, net_charm], sorted by date.
    """
    df = compute_d1_d2(opts, exercise_style=exercise_style)
    df["_charm"] = compute_charm(df)
    df["open_interest"] = pd.to_numeric(df["open_interest"], errors="coerce")
    df["K"] = pd.to_numeric(df["strike"], errors="coerce")

    valid = (
        df["_charm"].notna()
        & df["open_interest"].gt(0)
        & df["K"].notna()
        & df["K"].between(spot - strike_range, spot + strike_range)
    )
    df = df[valid].copy()

    sign = df["contract_type"].str.upper().map({"CALL": 1.0, "PUT": -1.0})
    df["_exposure"] = df["_charm"] * df["open_interest"] * _MULTIPLIER * sign

    df["expiration_date"] = pd.to_datetime(df["expiration_date"]).dt.date

    result = (
        df.groupby("expiration_date")["_exposure"]
        .sum()
        .reset_index()
        .rename(columns={"_exposure": "net_charm"})
        .sort_values("expiration_date")
        .reset_index(drop=True)
    )
    return result


def net_charm_by_strike(
    opts: pd.DataFrame,
    spot: float,
    strike_range: int,
    exercise_style: str = "european",
) -> pd.DataFrame:
    """Aggregate charm exposure by strike.

    Exposure = charm x open_interest x multiplier.

    Returns DataFrame with columns [strike, net_charm], filtered to
    [spot - strike_range, spot + strike_range], sorted by strike.
    """
    df = compute_d1_d2(opts, exercise_style=exercise_style)
    df["_charm"] = compute_charm(df)
    df["open_interest"] = pd.to_numeric(df["open_interest"], errors="coerce")
    df["K"] = pd.to_numeric(df["strike"], errors="coerce")

    valid = (
        df["_charm"].notna()
        & df["open_interest"].gt(0)
        & df["K"].notna()
        & df["K"].between(spot - strike_range, spot + strike_range)
    )
    df = df[valid].copy()

    sign = df["contract_type"].str.upper().map({"CALL": 1.0, "PUT": -1.0})
    df["_exposure"] = df["_charm"] * df["open_interest"] * _MULTIPLIER * sign

    result = (
        df.groupby("K")["_exposure"]
        .sum()
        .reset_index()
        .rename(columns={"K": "strike", "_exposure": "net_charm"})
        .sort_values("strike")
        .reset_index(drop=True)
    )
    return result
