"""Same-DTE, same-time-of-day historical ATM IV rank."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import lru_cache
from threading import Lock
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
from tractatus.reader import CacheReader

from options_monitor.calc.vol_regime import compute_atm_iv

_CHICAGO = ZoneInfo("America/Chicago")


@lru_cache(maxsize=10000)
def _daily_atm_iv(
    uri: str, revision: str, sample_date: date, dte: int, minute: int
) -> float | None:
    """Select one exact-DTE snapshot within 30 minutes of the requested local time."""
    del revision
    reader = CacheReader()
    expiry = sample_date + timedelta(days=dte)
    with reader.query_connection() as conn:
        frame = conn.execute(
            """
            WITH chain AS MATERIALIZED (
                SELECT sampled_at, strike, volatility, contract_type, underlying_price
                FROM read_parquet(?)
                WHERE CAST(expiration_date AS DATE) = CAST(? AS DATE)
                  AND CAST(sampled_at AT TIME ZONE 'America/Chicago' AS DATE) = CAST(? AS DATE)
            ), selected AS (
                SELECT sampled_at FROM chain
                GROUP BY sampled_at
                HAVING abs(date_diff('second',
                                     CAST(sampled_at AT TIME ZONE 'America/Chicago' AS DATE),
                                     sampled_at AT TIME ZONE 'America/Chicago') - ?) <= 1800
                ORDER BY abs(date_diff('second',
                                       CAST(sampled_at AT TIME ZONE 'America/Chicago' AS DATE),
                                       sampled_at AT TIME ZONE 'America/Chicago') - ?), sampled_at
                LIMIT 1
            )
            SELECT chain.* FROM chain JOIN selected USING(sampled_at)
            """,
            [uri, expiry, sample_date, minute * 60, minute * 60],
        ).df()
    if frame.empty:
        return None
    for col in ("strike", "volatility", "underlying_price"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
        frame.loc[~np.isfinite(frame[col]), col] = np.nan
    frame = frame.loc[
        (frame["strike"] > 0)
        & (frame["volatility"] > 0)
        & frame["contract_type"].astype("string").str.upper().isin(["CALL", "PUT"])
    ].reset_index(drop=True)
    spots = frame.loc[frame["underlying_price"] > 0, "underlying_price"]
    return compute_atm_iv(frame, float(spots.iloc[0])) if not spots.empty else None


def iv_rank(current: float, historical: list[float]) -> tuple[float, float, float] | None:
    """Min-max rank, including the current value in the range; require two historical days."""
    valid = [x for x in historical if np.isfinite(x) and x > 0]
    if len(valid) < 2 or not np.isfinite(current) or current <= 0:
        return None
    low, high = min(*valid, current), max(*valid, current)
    if low == high:
        return None
    return 100 * (current - low) / (high - low), low, high


def _compute_history(symbol: str, anchor: date, dte: int, minute: int) -> list[tuple[date, float]]:
    reader = CacheReader()
    sources = reader.list_option_sources(
        symbol, anchor - timedelta(days=365), anchor - timedelta(days=1)
    )
    observations = []
    for source in sources:
        value = _daily_atm_iv(source.uri, source.revision, source.sample_date, dte, minute)
        if value is not None:
            observations.append((source.sample_date, value))
    return observations


class _RankJobs:
    def __init__(self) -> None:
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atm-iv-rank")
        self.lock = Lock()
        self.jobs: dict[tuple[str, date, int, int], Future[list[tuple[date, float]]]] = {}

    def request(
        self, symbol: str, anchor: date, dte: int, minute: int
    ) -> Future[list[tuple[date, float]]]:
        key = (symbol, anchor, dte, minute)
        with self.lock:
            future = self.jobs.get(key)
            if future is None:
                future = self.executor.submit(_compute_history, *key)
                self.jobs[key] = future
            return future


@st.cache_resource
def _jobs() -> _RankJobs:
    return _RankJobs()


def request_rank_history(
    symbol: str, sampled_at: datetime, expiry: date
) -> Future[list[tuple[date, float]]] | None:
    """Schedule a bounded one-year history for this snapshot's exact DTE."""
    sample = pd.Timestamp(sampled_at)
    if sample.tzinfo is None:
        sample = sample.tz_localize("UTC")
    local = sample.tz_convert(_CHICAGO)
    dte = (expiry - local.date()).days
    if dte < 0:
        return None
    # Bucket to 15 minutes to avoid launching a full-year scan on each 5-minute refresh.
    minute = (local.hour * 60 + local.minute) // 15 * 15
    return _jobs().request(symbol, local.date(), dte, minute)
