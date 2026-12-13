"""Bounded DuckDB aggregation of historical Fixed Strike volatility buckets."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

import duckdb
import pandas as pd

from options_monitor.calc.iv_zscore import _DTE_EDGES, _MONEYNESS_WIDTH


def _bucket_case(column: str, edges: Sequence[float], suffix: str = "") -> str:
    parts = []
    for i, (left, right) in enumerate(zip(edges, edges[1:], strict=False)):
        label = f"{left:g}-{right:g}d" if suffix else f"{left:.2f}/{right:.2f}"
        lower = "TRUE" if i == 0 else f"{column} > {left}"
        upper = "TRUE" if right == float("inf") else f"{column} <= {right}"
        parts.append(f"WHEN {lower} AND {upper} THEN '{label}'")
    return "CASE " + " ".join(parts) + " END"


def aggregate_bucket_stats(
    conn: duckdb.DuckDBPyConnection,
    uris: list[str],
    start: date,
    interval_minutes: int,
    metric: str = "zscore",
) -> tuple[pd.DataFrame, int]:
    """Match the historical sampling and bucket rules without materializing chains in Python."""
    dte_case = _bucket_case("dte", _DTE_EDGES, "d")
    money_case = f"CAST(floor(log_moneyness / {_MONEYNESS_WIDTH}) AS INTEGER)"
    aggregates = (
        "min(volatility) AS iv_min, max(volatility) AS iv_max"
        if metric == "rank"
        else "avg(volatility) AS iv_mean, stddev_samp(volatility) AS iv_std"
    )
    query = f"""
        WITH ranked AS (
            SELECT sampled_at, expiration_date, strike, contract_type, volatility, underlying_price,
                row_number() OVER (
                    PARTITION BY floor(epoch_ms(sampled_at) / (? * 60000)),
                                 expiration_date, strike, contract_type
                    ORDER BY sampled_at DESC
                ) AS rn
            FROM read_parquet(?, union_by_name=true)
            WHERE CAST(sampled_at AS TIMESTAMPTZ) >= CAST(? AS TIMESTAMPTZ)
        ), sampled AS (SELECT * EXCLUDE (rn) FROM ranked WHERE rn=1),
        prepared AS (
            SELECT *, date_diff('day', CAST(sampled_at AT TIME ZONE 'America/Chicago' AS DATE),
                                CAST(expiration_date AS DATE)) AS dte,
                ln(CASE WHEN strike / NULLIF(underlying_price, 0) > 0
                        THEN strike / underlying_price END) AS log_moneyness,
                extract(hour FROM sampled_at AT TIME ZONE 'America/Chicago') AS local_hour
            FROM sampled
            WHERE strike IS NOT NULL AND volatility IS NOT NULL AND underlying_price IS NOT NULL
              AND expiration_date IS NOT NULL AND contract_type IS NOT NULL
              AND strike > 0 AND underlying_price > 0
        ), bucketed AS (
            SELECT upper(contract_type) AS contract_type, volatility,
                   {dte_case} AS dte_bucket, {money_case} AS moneyness_bucket
            FROM prepared WHERE dte >= 0 AND NOT (dte=0 AND local_hour>=13)
        ), stats AS (
            SELECT contract_type, dte_bucket, moneyness_bucket,
                   {aggregates}, count(*) AS count
            FROM bucketed WHERE dte_bucket IS NOT NULL AND moneyness_bucket IS NOT NULL
            GROUP BY ALL
        )
        SELECT *, (SELECT count(DISTINCT CAST(sampled_at AT TIME ZONE 'UTC' AS DATE))
                   FROM sampled) AS sample_days FROM stats
    """
    frame = conn.execute(query, [interval_minutes, uris, start.isoformat()]).df()
    if frame.empty:
        # Sample days are still displayed when all observations are filtered out.
        days = conn.execute(
            "SELECT count(DISTINCT CAST(sampled_at AT TIME ZONE 'UTC' AS DATE)) "
            "FROM read_parquet(?, union_by_name=true) "
            "WHERE CAST(sampled_at AS TIMESTAMPTZ) >= CAST(? AS TIMESTAMPTZ)",
            [uris, start.isoformat()],
        ).fetchone()
        if days is None:
            raise RuntimeError("Sample day count query returned no result")
        return pd.DataFrame(
            columns=(
                ["iv_min", "iv_max", "count"]
                if metric == "rank"
                else ["iv_mean", "iv_std", "count"]
            )
        ), int(days[0])
    sample_days = int(frame.pop("sample_days").iloc[0])
    return frame.set_index(["contract_type", "dte_bucket", "moneyness_bucket"]), sample_days
