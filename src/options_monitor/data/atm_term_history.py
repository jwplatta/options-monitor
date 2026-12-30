"""Constant-maturity IV from archived option chains."""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd
import streamlit as st
from tractatus.reader import CacheReader

from options_monitor.tabs.vol.atm_term import atm_term_points


def constant_maturity(points: pd.DataFrame, target: int = 30) -> tuple[float, int, int] | None:
    """Interpolate total variance; never extrapolate beyond available maturities."""
    if target < 0:
        raise ValueError("DTE must be nonnegative")
    valid = points.loc[
        (points["dte"] >= (0 if target == 0 else 1)) & (points["atm_iv"] > 0)
    ].sort_values("dte")
    lower, upper = valid[valid["dte"] <= target], valid[valid["dte"] >= target]
    if lower.empty or upper.empty:
        return None
    left, right = lower.iloc[-1], upper.iloc[0]
    lo, hi = int(left["dte"]), int(right["dte"])
    if lo == hi:
        return float(left["atm_iv"]), lo, hi
    w = (target - lo) / (hi - lo)
    var = (1 - w) * float(left["atm_iv"]) ** 2 * lo + w * float(right["atm_iv"]) ** 2 * hi
    return (var / target) ** 0.5, lo, hi


def calculate_day(
    frames: dict[date, pd.DataFrame], day: date, strike: float | None, target: int = 30
) -> dict[str, object] | None:
    """Calculate both interpolated IVs on the same expiry pair."""
    expiries = sorted(exp for exp in frames if exp >= day and (target == 0 or exp > day))
    lower = [d for d in expiries if (d - day).days <= target]
    upper = [d for d in expiries if (d - day).days >= target]
    if not lower or not upper:
        return None
    lo, hi = lower[-1], upper[0]
    pair = {exp: frames[exp] for exp in {lo, hi}}
    atm = constant_maturity(atm_term_points(pair, day, max_dte=None), target)
    if atm is None or atm[1:] != ((lo - day).days, (hi - day).days):
        return None
    put_rows = []
    fixed_rows = []
    for expiry, frame in pair.items():
        if {"contract_type", "delta", "volatility"}.issubset(frame.columns):
            puts = frame.loc[frame["contract_type"].astype("string").str.upper() == "PUT"].copy()
            puts["delta"] = pd.to_numeric(puts["delta"], errors="coerce")
            puts["volatility"] = pd.to_numeric(puts["volatility"], errors="coerce")
            puts = puts.loc[
                np.isfinite(puts["delta"])
                & np.isfinite(puts["volatility"])
                & (puts["volatility"] > 0)
            ].sort_values("delta")
            if not puts.empty and puts["delta"].iloc[0] <= -0.25 <= puts["delta"].iloc[-1]:
                val = float(
                    np.interp(
                        -0.25,
                        puts["delta"].to_numpy(dtype=float),
                        puts["volatility"].to_numpy(dtype=float),
                    )
                )
                put_rows.append({"dte": (expiry - day).days, "atm_iv": val})
        if strike is not None and "strike" in frame.columns:
            fixed = frame.loc[pd.to_numeric(frame["strike"], errors="coerce") == strike]
            pts = atm_term_points({expiry: fixed}, day, max_dte=None)
            if not pts.empty:
                fixed_rows.append(
                    {"dte": (expiry - day).days, "atm_iv": float(pts.iloc[0]["atm_iv"])}
                )
    put = constant_maturity(pd.DataFrame(put_rows, columns=["dte", "atm_iv"]), target)
    fixed_result = constant_maturity(pd.DataFrame(fixed_rows, columns=["dte", "atm_iv"]), target)
    return {
        "date": day,
        "atm_iv": atm[0],
        "put_spread": put[0] - atm[0] if put else None,
        "fixed_iv": fixed_result[0] if fixed_result else None,
        "lower_dte": atm[1],
        "upper_dte": atm[2],
    }


@st.cache_data(ttl=3600, max_entries=200, show_spinner=False)
def _load_all_expiry_frames(
    uri: str, revision: str, sample_date: date, use_first: bool = False
) -> dict[date, pd.DataFrame]:
    """Load a snapshot for every expiry >= sample_date from a full daily parquet.

    Args:
        use_first: If True, pick the earliest snapshot per expiry (open); otherwise latest (close).
    """
    del revision
    agg = "min" if use_first else "max"
    reader = CacheReader()
    with reader.query_connection() as conn:
        frame = conn.execute(
            f"""
            WITH raw AS MATERIALIZED (
                SELECT sampled_at, expiration_date, strike, volatility, delta, contract_type,
                       underlying_price FROM read_parquet(?)
            ), times AS (
                SELECT CAST(expiration_date AS DATE) AS d, {agg}(sampled_at) AS ts
                FROM raw
                WHERE CAST(expiration_date AS DATE) >= CAST(? AS DATE)
                GROUP BY 1
            )
            SELECT raw.* FROM raw JOIN times
              ON CAST(raw.expiration_date AS DATE)=times.d AND raw.sampled_at=times.ts
            """,
            [uri, sample_date],
        ).df()
    return {pd.Timestamp(exp).date(): chain for exp, chain in frame.groupby("expiration_date")}


@st.cache_data(ttl=3600, max_entries=500, show_spinner=False)
def _load_day(
    uri: str, revision: str, sample_date: date, target: int = 30
) -> dict[date, pd.DataFrame]:
    """Read the final snapshots for the expiry pair bracketing 30 DTE."""
    del revision
    reader = CacheReader()
    with reader.query_connection() as conn:
        frame = conn.execute(
            """
            WITH raw AS MATERIALIZED (
                SELECT sampled_at, expiration_date, strike, volatility, delta, contract_type,
                       underlying_price FROM read_parquet(?)
            ), expiry AS (
                SELECT DISTINCT CAST(expiration_date AS DATE) AS d FROM raw
                WHERE CAST(expiration_date AS DATE) >= CAST(? AS DATE) + CAST(? AS INTEGER)
            ), selected AS (
                SELECT max(d) FILTER (WHERE d <= CAST(? AS DATE) + CAST(? AS INTEGER)) AS lo,
                       min(d) FILTER (WHERE d >= CAST(? AS DATE) + CAST(? AS INTEGER)) AS hi
                FROM expiry
            ), times AS (
                SELECT CAST(expiration_date AS DATE) AS d,
                       CASE WHEN ? = 0 THEN min(sampled_at) ELSE max(sampled_at) END AS ts
                FROM raw, selected WHERE CAST(expiration_date AS DATE) IN (lo,hi)
                  AND (? <> 0 OR CAST(sampled_at AT TIME ZONE 'America/Chicago' AS DATE)
                       = CAST(? AS DATE))
                GROUP BY 1
            )
            SELECT raw.* FROM raw JOIN times
              ON CAST(raw.expiration_date AS DATE)=times.d AND raw.sampled_at=times.ts
            """,
            [
                uri,
                sample_date,
                0 if target == 0 else 1,
                sample_date,
                target,
                sample_date,
                target,
                target,
                target,
                sample_date,
            ],
        ).df()
    return {pd.Timestamp(exp).date(): chain for exp, chain in frame.groupby("expiration_date")}


def load_history(symbol: str, today: date, strike: float | None, target: int = 30) -> pd.DataFrame:
    reader = CacheReader()
    sources = reader.list_option_sources(symbol, today - timedelta(days=29), today)
    rows = []
    for source in sources:
        result = calculate_day(
            _load_day(source.uri, source.revision, source.sample_date, target),
            source.sample_date,
            strike,
            target,
        )
        if result is not None:
            rows.append(result)
        else:
            rows.append(
                {
                    "date": source.sample_date,
                    "atm_iv": None,
                    "put_spread": None,
                    "fixed_iv": None,
                    "lower_dte": None,
                    "upper_dte": None,
                }
            )
    return pd.DataFrame(
        rows, columns=["date", "atm_iv", "put_spread", "fixed_iv", "lower_dte", "upper_dte"]
    )
