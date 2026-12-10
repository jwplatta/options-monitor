"""Persistent source-validated bucket statistics for Fixed Strike Vol."""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
from tractatus.reader import OptionSource

from options_monitor.data.sqlite_cache import connect_cache

_CALC_VERSION = 2


def _source_stamps(sources: list[OptionSource], namespace: tuple[str, str]) -> list[list[str]]:
    """Identify remote objects and their revisions within their storage namespace."""
    return [
        [*namespace, source.uri, source.revision] for source in sorted(sources, key=lambda s: s.uri)
    ]


def _serialize_stats(stats: pd.DataFrame) -> str:
    frame = stats.reset_index()
    frame = frame.astype(object).mask(pd.isna(frame), None)
    rows = frame.to_dict(orient="records")
    return json.dumps(rows)


def _deserialize_stats(payload: str, metric: str = "zscore") -> pd.DataFrame:
    rows = json.loads(payload)
    columns = ["iv_min", "iv_max", "count"] if metric == "rank" else ["iv_mean", "iv_std", "count"]
    if not rows:
        return pd.DataFrame(columns=columns)
    frame = pd.DataFrame.from_records(rows)
    for column in columns[:-1]:
        frame[column] = pd.to_numeric(frame[column], errors="coerce")
    frame["count"] = pd.to_numeric(frame["count"], errors="coerce").astype("int64")
    return frame.set_index(["contract_type", "dte_bucket", "moneyness_bucket"])[columns]


class FixedStrikeBucketStore:
    """Cache one bucket-stat result for a parameter set and exact Parquet sources."""

    def __init__(self, path: Path | None = None, metric: str = "zscore") -> None:
        if metric not in {"rank", "zscore"}:
            raise ValueError(f"Unknown metric: {metric}")
        self._metric = metric
        self._table = "iv_rank_bucket_stats" if metric == "rank" else "bucket_stats"
        self._conn = connect_cache(path)

    def __enter__(self) -> FixedStrikeBucketStore:
        return self

    def __exit__(self, *_args: object) -> None:
        self._conn.close()

    def delete(self, symbol: str, lookback_days: int, interval_minutes: int) -> None:
        """Invalidate one parameter set before an explicit refresh."""
        with self._conn:
            self._conn.execute(
                f"DELETE FROM {self._table} "
                "WHERE symbol=? AND lookback_days=? AND interval_minutes=?",
                (symbol, lookback_days, interval_minutes),
            )

    def get(
        self,
        symbol: str,
        lookback_days: int,
        interval_minutes: int,
        sources: list[OptionSource],
        namespace: tuple[str, str],
    ) -> tuple[pd.DataFrame, int] | None:
        stamps = _source_stamps(sources, namespace)
        row = self._conn.execute(
            f"""SELECT calc_version, source_stamps_json, stats_json, sample_days FROM {self._table}
               WHERE symbol=? AND lookback_days=? AND interval_minutes=?""",
            (symbol, lookback_days, interval_minutes),
        ).fetchone()
        if row is None or row[0] != _CALC_VERSION:
            return None
        if json.loads(row[1]) != stamps:
            return None
        return _deserialize_stats(row[2], self._metric), int(row[3])

    def put(
        self,
        symbol: str,
        lookback_days: int,
        interval_minutes: int,
        sources: list[OptionSource],
        namespace: tuple[str, str],
        stats: pd.DataFrame,
        sample_days: int,
    ) -> None:
        stamps = _source_stamps(sources, namespace)
        with self._conn:
            self._conn.execute(
                f"""INSERT INTO {self._table}
                   (symbol, lookback_days, interval_minutes, calc_version,
                    source_stamps_json, stats_json, sample_days)
                   VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(symbol, lookback_days, interval_minutes) DO UPDATE SET
                     calc_version=excluded.calc_version,
                     source_stamps_json=excluded.source_stamps_json,
                     stats_json=excluded.stats_json,
                     sample_days=excluded.sample_days""",
                (
                    symbol,
                    lookback_days,
                    interval_minutes,
                    _CALC_VERSION,
                    json.dumps(stamps),
                    _serialize_stats(stats),
                    sample_days,
                ),
            )
