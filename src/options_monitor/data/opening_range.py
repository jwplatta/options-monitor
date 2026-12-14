"""Opening and pre-market implied ranges for a selected option expiration."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st

from options_monitor.calc.vol_regime import compute_atm_iv, implied_move_for_expiry
from options_monitor.data.candles import load_candles
from options_monitor.data.intraday_options import find_series_snapshots
from options_monitor.data.options import load_options_snapshot
from options_monitor.data.reader import get_reader

_CHICAGO = ZoneInfo("America/Chicago")


def opening_range_from_chain(
    frame: pd.DataFrame, sampled_at: datetime, expiry: date
) -> tuple[float, float, datetime] | None:
    """Compute pinned bounds using the chain's spot, IV, and batch start time."""
    required = {"strike", "volatility", "contract_type", "underlying_price"}
    if frame.empty or not required.issubset(frame.columns):
        return None
    chain = frame.copy()
    for col in ("strike", "volatility", "underlying_price"):
        chain[col] = pd.to_numeric(chain[col], errors="coerce")
    chain = chain.loc[
        np.isfinite(chain["strike"])
        & (chain["strike"] > 0)
        & np.isfinite(chain["volatility"])
        & (chain["volatility"] > 0)
        & np.isfinite(chain["underlying_price"])
        & (chain["underlying_price"] > 0)
        & chain["contract_type"].astype("string").str.upper().isin(["CALL", "PUT"])
    ]
    if chain.empty:
        return None
    spot = float(chain["underlying_price"].iloc[0])
    iv = compute_atm_iv(chain, spot)
    move, _ = implied_move_for_expiry(spot, iv, sampled_at, expiry)
    return (spot - move, spot + move, sampled_at) if move is not None else None


@st.cache_data(ttl=30, max_entries=100)
def load_opening_range(
    symbol: str, expiry: date, sample_day: date
) -> tuple[float, float, datetime] | None:
    """Find the earliest usable 08:40–08:50 CT batch, including archived days."""
    start = datetime.combine(sample_day, time(8, 40), tzinfo=_CHICAGO)
    end = start + timedelta(minutes=10)
    entries = find_series_snapshots(symbol, expiry, 0)
    candidates = []
    for entry in entries:
        stamp = pd.to_datetime(entry["sampled_at"], utc=True).to_pydatetime()
        if start <= stamp < end:
            candidates.append((stamp, str(entry["uri"])))
    for stamp, uri in sorted(candidates):
        try:
            frame = load_options_snapshot(uri)
        except FileNotFoundError:
            continue
        result = opening_range_from_chain(frame, stamp, expiry)
        if result is not None:
            return result

    reader = get_reader()
    sources = reader.list_option_sources(symbol, sample_day, sample_day)
    if not sources:
        return None
    with reader.query_connection() as conn:
        frame = conn.execute(
            """SELECT sampled_at, strike, volatility, contract_type, underlying_price
               FROM read_parquet(?)
               WHERE CAST(expiration_date AS DATE)=? AND sampled_at >= ? AND sampled_at < ?
               ORDER BY sampled_at""",
            [sources[-1].uri, expiry, start.astimezone(UTC), end.astimezone(UTC)],
        ).df()
    if frame.empty:
        return None
    for timestamp, chain in frame.groupby("sampled_at", sort=True):
        stamp = pd.Timestamp(timestamp).to_pydatetime()
        result = opening_range_from_chain(chain, stamp, expiry)
        if result is not None:
            return result
    return None


def _prior_close(candle_symbol: str, sample_day: date) -> float | None:
    """Return the most recent daily close strictly before *sample_day*."""
    try:
        df = load_candles(candle_symbol, "1d")
    except Exception:
        return None
    if df.empty or "close" not in df.columns or "datetime" not in df.columns:
        return None
    df = df.copy()
    df["_date"] = pd.to_datetime(df["datetime"], utc=True).dt.tz_convert(_CHICAGO).dt.date
    prior = df[df["_date"] < sample_day]
    if prior.empty:
        return None
    close = float(prior["close"].iloc[-1])
    return close if close > 0 else None


def _premarket_range_from_chain(
    frame: pd.DataFrame, sampled_at: datetime, expiry: date, prior_close: float
) -> tuple[float, float, datetime] | None:
    """Compute pre-market implied range anchored at *prior_close*.

    ATM IV is sourced from the pre-market chain (strikes near the chain's own
    underlying_price), but the move is centered on the prior session's close so
    that any gap at the open is immediately visible as consumed implied move.
    """
    required = {"strike", "volatility", "contract_type", "underlying_price"}
    if frame.empty or not required.issubset(frame.columns):
        return None
    chain = frame.copy()
    for col in ("strike", "volatility", "underlying_price"):
        chain[col] = pd.to_numeric(chain[col], errors="coerce")
    chain = chain.loc[
        np.isfinite(chain["strike"])
        & (chain["strike"] > 0)
        & np.isfinite(chain["volatility"])
        & (chain["volatility"] > 0)
        & np.isfinite(chain["underlying_price"])
        & (chain["underlying_price"] > 0)
        & chain["contract_type"].astype("string").str.upper().isin(["CALL", "PUT"])
    ]
    if chain.empty:
        return None
    # Use the chain's pre-market spot to find ATM IV (best available ATM strike).
    premarket_spot = float(chain["underlying_price"].iloc[0])
    iv = compute_atm_iv(chain, premarket_spot)
    # Scale the move by prior close so the range is centered on the prior settlement.
    move, _ = implied_move_for_expiry(prior_close, iv, sampled_at, expiry)
    if move is None:
        return None
    return (prior_close - move, prior_close + move, sampled_at)


@st.cache_data(ttl=30, max_entries=100)
def load_premarket_range(
    symbol: str, expiry: date, sample_day: date, candle_symbol: str
) -> tuple[float, float, datetime] | None:
    """Return ±1σ bounds centered on the prior close, IV from the 08:10–08:20 CT batch.

    Uses the last available snapshot in the 08:10–08:20 CT window (14:10–14:20 UTC).
    Falls back to the Parquet archive when no intraday CSV entry is found.
    Returns None if either the pre-market snapshot or prior close is unavailable.
    """
    start = datetime.combine(sample_day, time(8, 10), tzinfo=_CHICAGO)
    end = start + timedelta(minutes=10)

    prior_close = _prior_close(candle_symbol, sample_day)
    if prior_close is None:
        return None

    entries = find_series_snapshots(symbol, expiry, 0)
    candidates = []
    for entry in entries:
        stamp = pd.to_datetime(entry["sampled_at"], utc=True).to_pydatetime()
        if start <= stamp < end:
            candidates.append((stamp, str(entry["uri"])))
    # Use the latest snapshot in the window (most representative pre-market quote).
    for stamp, uri in sorted(candidates, reverse=True):
        try:
            frame = load_options_snapshot(uri)
        except FileNotFoundError:
            continue
        result = _premarket_range_from_chain(frame, stamp, expiry, prior_close)
        if result is not None:
            return result

    reader = get_reader()
    sources = reader.list_option_sources(symbol, sample_day, sample_day)
    if not sources:
        return None
    with reader.query_connection() as conn:
        frame = conn.execute(
            """SELECT sampled_at, strike, volatility, contract_type, underlying_price
               FROM read_parquet(?)
               WHERE CAST(expiration_date AS DATE)=? AND sampled_at >= ? AND sampled_at < ?
               ORDER BY sampled_at DESC""",
            [sources[-1].uri, expiry, start.astimezone(UTC), end.astimezone(UTC)],
        ).df()
    if frame.empty:
        return None
    for timestamp, chain in frame.groupby("sampled_at", sort=False):
        stamp = pd.Timestamp(timestamp).to_pydatetime()
        result = _premarket_range_from_chain(chain, stamp, expiry, prior_close)
        if result is not None:
            return result
    return None
