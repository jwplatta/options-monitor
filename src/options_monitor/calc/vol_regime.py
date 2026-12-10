"""Vol regime percentile-rank computation for IV and risk reversal."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from typing import NamedTuple
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from options_monitor.utils import calendar_days_to_expiry


class VolRegimePoint(NamedTuple):
    """Single ticker's position on the vol regime scatter."""

    iv_rank: float  # 0–100 percentile
    rr_rank: float  # 0–100 percentile
    current_iv: float
    current_rr: float
    iv_mean: float
    rr_mean: float


def percentile_rank(
    current: float,
    history: Sequence[float],
    min_obs: int = 3,
) -> float | None:
    """Percentile rank (0–100) of *current* within *history*.

    Returns the percentage of historical values that are ≤ current.
    0 = current is at the historical minimum, 100 = at or above the max.
    Returns None when there are fewer than *min_obs* finite observations.
    """
    vals = [v for v in history if math.isfinite(v)]
    if len(vals) < min_obs:
        return None
    count_le = sum(1 for v in vals if v <= current)
    return 100.0 * count_le / len(vals)


def implied_daily_move(spot: float, atm_iv: float | None) -> float | None:
    """Approximate one-trading-day, one-sigma underlying move from annualized IV."""
    if atm_iv is None or not math.isfinite(spot) or not math.isfinite(atm_iv):
        return None
    if spot <= 0 or atm_iv <= 0:
        return None
    return spot * (atm_iv / 100) / math.sqrt(252)


def implied_move_for_expiry(
    spot: float, atm_iv: float | None, as_of: datetime | None, expiry: date
) -> tuple[float | None, bool]:
    """Return the implied move through expiration using the selected chain IV.

    For 0DTE assume 15:00 Chicago expiration and a 6.5-hour regular session.
    Before the 08:30 open the remaining fraction is capped at one full session;
    after expiration no estimate is returned. Naive as-of times are UTC.
    """
    daily = implied_daily_move(spot, atm_iv)
    if as_of is None:
        return None, False
    if as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=UTC)
    local = as_of.astimezone(ZoneInfo("America/Chicago"))
    dte = calendar_days_to_expiry(expiry, local.date())
    if dte < 0:
        return None, False
    if dte > 0:
        if daily is None:
            return None, False
        # Later expiries use whole calendar days; retain today-to-tomorrow as 1 DTE.
        assert atm_iv is not None
        return spot * (atm_iv / 100) * math.sqrt(dte / 365), False
    if daily is None:
        return None, True
    close = datetime.combine(expiry, time(15), tzinfo=local.tzinfo)
    seconds = (close - local).total_seconds()
    if seconds <= 0:
        return None, True
    fraction = min(seconds / (6.5 * 3600), 1.0)
    return daily * math.sqrt(fraction), True


def compute_atm_iv(snapshot: pd.DataFrame, spot: float) -> float | None:
    """Return ATM implied volatility from a single-expiry options snapshot.

    Finds the strike nearest to *spot* and averages call + put IV when both
    are available.  The ``volatility`` column is expected to be in percentage
    points (e.g. 25.0 for 25%).

    Parameters
    ----------
    snapshot:
        Options chain DataFrame with at least ``strike``, ``volatility``, and
        ``contract_type`` columns.
    spot:
        Current underlying price.
    """
    required = {"strike", "volatility", "contract_type"}
    if not required.issubset(snapshot.columns):
        return None

    df = snapshot.dropna(subset=["strike", "volatility"]).copy()
    df = df[df["volatility"] > 0]
    if df.empty or spot <= 0:
        return None

    df["contract_type"] = df["contract_type"].str.upper()
    df["dist"] = (df["strike"] - spot).abs()
    nearest_strike = df.loc[df["dist"].idxmin(), "strike"]  # type: ignore[index]

    atm = df[df["strike"] == nearest_strike]
    call_iv = atm.loc[atm["contract_type"] == "CALL", "volatility"]
    put_iv = atm.loc[atm["contract_type"] == "PUT", "volatility"]

    ivs: list[float] = []
    if not call_iv.empty:
        ivs.append(float(call_iv.iloc[0]))
    if not put_iv.empty:
        ivs.append(float(put_iv.iloc[0]))

    return float(np.mean(ivs)) if ivs else None


def atm_straddle_mid(snapshot: pd.DataFrame, spot: float) -> float | None:
    """Sum call and put bid/ask midpoints at the same strike used for ATM IV."""
    required = {"strike", "volatility", "contract_type", "bid", "ask"}
    if not required.issubset(snapshot.columns) or not math.isfinite(spot) or spot <= 0:
        return None
    frame = snapshot.copy()
    for column in ("strike", "volatility", "bid", "ask"):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["contract_type"] = frame["contract_type"].astype("string").str.upper()
    valid_atm = frame.loc[
        np.isfinite(frame["strike"])
        & (frame["strike"] > 0)
        & np.isfinite(frame["volatility"])
        & (frame["volatility"] > 0)
        & frame["contract_type"].isin(["CALL", "PUT"])
    ].reset_index(drop=True)
    if valid_atm.empty:
        return None
    nearest_index = int(np.argmin((valid_atm["strike"] - spot).abs().to_numpy()))
    strike = float(valid_atm["strike"].iloc[nearest_index])
    at_strike = frame.loc[frame["strike"] == strike]
    mids = []
    for side in ("CALL", "PUT"):
        quotes = at_strike.loc[
            (at_strike["contract_type"] == side)
            & np.isfinite(at_strike["bid"])
            & np.isfinite(at_strike["ask"])
            & (at_strike["bid"] > 0)
            & (at_strike["ask"] >= at_strike["bid"])
        ]
        if quotes.empty:
            return None
        mids.append((float(quotes["bid"].iloc[0]) + float(quotes["ask"].iloc[0])) / 2)
    return sum(mids)


def build_vol_regime_row(
    current_iv: float,
    current_rr: float,
    hist_ivs: Sequence[float],
    hist_rrs: Sequence[float],
) -> VolRegimePoint | None:
    """Build a single ticker's vol-regime point from current and historical values.

    Returns None if either percentile rank cannot be computed (insufficient history).
    """
    iv_pct = percentile_rank(current_iv, hist_ivs)
    rr_pct = percentile_rank(current_rr, hist_rrs)
    if iv_pct is None or rr_pct is None:
        return None

    iv_vals = [v for v in hist_ivs if math.isfinite(v)]
    rr_vals = [v for v in hist_rrs if math.isfinite(v)]

    return VolRegimePoint(
        iv_rank=iv_pct,
        rr_rank=rr_pct,
        current_iv=current_iv,
        current_rr=current_rr,
        iv_mean=float(np.mean(iv_vals)) if iv_vals else 0.0,
        rr_mean=float(np.mean(rr_vals)) if rr_vals else 0.0,
    )
