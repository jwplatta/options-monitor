"""Opening implied range for a selected option expiration."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st

from options_monitor.calc.vol_regime import compute_atm_iv, implied_move_for_expiry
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
