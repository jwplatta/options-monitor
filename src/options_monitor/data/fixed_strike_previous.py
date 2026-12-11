"""Prior-day IV observations matched to current snapshot times."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

from options_monitor.data.reader import get_reader

_CHICAGO = ZoneInfo("America/Chicago")


@st.cache_data(ttl=300, max_entries=20)
def load_previous_iv(
    symbol: str, current_day: date, sample_times: tuple[tuple[date, datetime], ...]
) -> tuple[pd.DataFrame, date | None]:
    """Median prior-day IV in matching trailing 15-minute batch windows."""
    reader = get_reader()
    sources = reader.list_option_sources(
        symbol, current_day - timedelta(days=14), current_day - timedelta(days=1)
    )
    if not sources or not sample_times:
        return pd.DataFrame(), None
    source = max(sources, key=lambda item: item.sample_date)
    windows = []
    for expiry, sampled_at in sample_times:
        local = sampled_at.astimezone(_CHICAGO)
        target = datetime.combine(source.sample_date, time(local.hour, local.minute, local.second))
        windows.append(
            (
                expiry,
                max(
                    target - timedelta(minutes=15),
                    datetime.combine(source.sample_date, time(8, 30)),
                ),
                target,
            )
        )
    frame = pd.DataFrame(windows, columns=["expiration_date", "window_start", "target"])
    with reader.query_connection() as conn:
        conn.register("fixed_strike_windows", frame)
        try:
            result = conn.execute(
                """
                SELECT CAST(t.expiration_date AS DATE) AS expiration_date, t.strike,
                       upper(t.contract_type) AS contract_type, median(t.volatility) AS volatility,
                       min(t.sampled_at) AS first_sample, max(t.sampled_at) AS last_sample
                FROM read_parquet(?) t JOIN fixed_strike_windows w
                  ON CAST(t.expiration_date AS DATE) = w.expiration_date
                WHERE CAST(t.sampled_at AS TIMESTAMPTZ) AT TIME ZONE 'America/Chicago'
                      BETWEEN w.window_start AND w.target
                  AND t.volatility IS NOT NULL AND t.strike IS NOT NULL
                GROUP BY 1, 2, 3
                """,
                [source.uri],
            ).df()
        finally:
            conn.unregister("fixed_strike_windows")
    return result, source.sample_date


def previous_iv_matrix(previous: pd.DataFrame, contract_type: str, spot: float) -> pd.DataFrame:
    """Match the current contract selection, including OTM using current spot."""
    if previous.empty:
        return pd.DataFrame()
    frame = previous.copy()
    frame["expiration_date"] = pd.to_datetime(frame["expiration_date"]).dt.date
    if contract_type == "OTM":
        frame = frame[
            ((frame.contract_type == "CALL") & (frame.strike >= spot))
            | ((frame.contract_type == "PUT") & (frame.strike < spot))
        ]
    else:
        frame = frame[frame.contract_type == contract_type]
    if frame.empty:
        return pd.DataFrame()
    return frame.pivot_table(
        index="expiration_date", columns="strike", values="volatility", aggfunc="mean"
    )
