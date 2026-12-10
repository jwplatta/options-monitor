"""Same-DTE, same-time-of-day historical ATM IV rank."""

from __future__ import annotations

import sqlite3
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
from tractatus.reader import CacheReader, ReaderConfig

from options_monitor.calc.vol_regime import compute_atm_iv
from options_monitor.data.option_root_config import source_namespace
from options_monitor.data.sqlite_cache import cache_path

_CHICAGO = ZoneInfo("America/Chicago")


def _daily_atm_iv(
    uri: str, revision: str, sample_date: date, dte: int, minute: int
) -> float | None:
    """Select the last snapshot in the requested local-time window."""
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
                HAVING date_diff('second',
                                 CAST(sampled_at AT TIME ZONE 'America/Chicago' AS DATE),
                                 sampled_at AT TIME ZONE 'America/Chicago') >= ?
                   AND date_diff('second',
                                 CAST(sampled_at AT TIME ZONE 'America/Chicago' AS DATE),
                                 sampled_at AT TIME ZONE 'America/Chicago') < ?
                ORDER BY sampled_at DESC
                LIMIT 1
            )
            SELECT chain.* FROM chain JOIN selected USING(sampled_at)
            """,
            [uri, expiry, sample_date, minute * 60, (minute + (30 if dte == 0 else 60)) * 60],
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


class _ObservationCache:
    """Separate cache to avoid rebuilding the dashboard's shared SQLite schema."""

    def __init__(self, path: Path | None = None) -> None:
        db_path = path or cache_path().parent / "atm_iv_rank.sqlite3"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(db_path, timeout=30)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS observations ("
            "namespace TEXT NOT NULL, root TEXT NOT NULL, sample_date TEXT NOT NULL, "
            "dte INTEGER NOT NULL, minute INTEGER NOT NULL, revision TEXT NOT NULL, "
            "uri TEXT NOT NULL, calc_version INTEGER NOT NULL, iv REAL, "
            "PRIMARY KEY(namespace,root,sample_date,dte,minute))"
        )
        self.conn.commit()

    def get(
        self, namespace: str, root: str, day: date, dte: int, minute: int, uri: str, revision: str
    ) -> tuple[bool, float | None]:
        row = self.conn.execute(
            "SELECT iv FROM observations WHERE namespace=? AND root=? AND sample_date=? "
            "AND dte=? AND minute=? AND uri=? AND revision=? AND calc_version=1",
            (namespace, root, day.isoformat(), dte, minute, uri, revision),
        ).fetchone()
        return (
            (False, None) if row is None else (True, float(row[0]) if row[0] is not None else None)
        )

    def put(
        self,
        namespace: str,
        root: str,
        day: date,
        dte: int,
        minute: int,
        uri: str,
        revision: str,
        iv: float | None,
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO observations VALUES (?,?,?,?,?,?,?,?,?)",
                (namespace, root, day.isoformat(), dte, minute, revision, uri, 1, iv),
            )

    def close(self) -> None:
        self.conn.close()


def _compute_history(symbol: str, anchor: date, dte: int, minute: int) -> list[tuple[date, float]]:
    reader = CacheReader()
    config = ReaderConfig.load()
    namespace = source_namespace(config.minio_endpoint, config.minio_lakehouse_bucket)
    sources = reader.list_option_sources(
        symbol, anchor - timedelta(days=365), anchor - timedelta(days=1)
    )
    observations = []
    cache = _ObservationCache()
    try:
        for source in sources:
            found, value = cache.get(
                namespace, symbol, source.sample_date, dte, minute, source.uri, source.revision
            )
            if not found:
                value = _daily_atm_iv(source.uri, source.revision, source.sample_date, dte, minute)
                cache.put(
                    namespace,
                    symbol,
                    source.sample_date,
                    dte,
                    minute,
                    source.uri,
                    source.revision,
                    value,
                )
            if value is not None:
                observations.append((source.sample_date, value))
    finally:
        cache.close()
    return observations


class _RankJobs:
    def __init__(self) -> None:
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="atm-iv-rank")
        self.lock = Lock()
        self.jobs: dict[
            tuple[str, date, int, int], tuple[float, Future[list[tuple[date, float]]]]
        ] = {}

    def request(
        self, symbol: str, anchor: date, dte: int, minute: int
    ) -> Future[list[tuple[date, float]]]:
        key = (symbol, anchor, dte, minute)
        with self.lock:
            entry = self.jobs.get(key)
            if entry is None or (entry[1].done() and monotonic() - entry[0] >= 300):
                future = self.executor.submit(_compute_history, *key)
                self.jobs[key] = (monotonic(), future)
                return future
            return entry[1]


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
    # 0DTE uses the same 30-minute interval; all other expiries use the first hour.
    minute = (local.hour * 60 + local.minute) // 30 * 30 if dte == 0 else 8 * 60 + 30
    return _jobs().request(symbol, local.date(), dte, minute)
