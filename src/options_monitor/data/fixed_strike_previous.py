"""Prior-day IV observations matched to current snapshot times."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import exchange_calendars as xcals
import pandas as pd
import streamlit as st

from options_monitor.data.reader import get_reader

_CHICAGO = ZoneInfo("America/Chicago")
_XNYS = xcals.get_calendar("XNYS")


def _prior_trading_day(d: date) -> date:
    """Return the last NYSE trading session before *d*."""
    return date.fromisoformat(str(_XNYS.previous_close(pd.Timestamp(d)).date()))


@st.cache_data(ttl=300, max_entries=20)
def load_previous_iv(
    symbol: str, current_day: date, sample_times: tuple[tuple[date, datetime], ...]
) -> tuple[pd.DataFrame, date | None]:
    """Median prior-day IV in matching trailing 15-minute batch windows."""
    reader = get_reader()
    prior_day = _prior_trading_day(current_day)
    sources = reader.list_option_sources(symbol, prior_day - timedelta(days=7), prior_day)
    if not sources or not sample_times:
        return pd.DataFrame(), None
    # Pick the parquet closest to (and not after) the last trading day before today.
    eligible = [s for s in sources if s.sample_date <= prior_day]
    if not eligible:
        return pd.DataFrame(), None
    source = max(eligible, key=lambda item: item.sample_date)
    windows = []
    for expiry, sampled_at in sample_times:
        local = sampled_at.astimezone(_CHICAGO)
        target = datetime.combine(source.sample_date, time(local.hour, local.minute, local.second))
        window_start = target - timedelta(minutes=15)
        windows.append((expiry, window_start, target))
    values_rows = ", ".join(
        f"(DATE '{expiry}', TIMESTAMP '{ws}', TIMESTAMP '{tgt}')"
        for expiry, ws, tgt in windows
    )
    with reader.query_connection() as conn:
        result = conn.execute(
            f"""
            WITH fixed_strike_windows(expiration_date, window_start, target) AS (
                VALUES {values_rows}
            ), last_per_expiry AS (
                -- Fallback anchor: last snapshot time per expiry on the prior day.
                SELECT CAST(expiration_date AS DATE) AS expiration_date,
                       MAX(CAST(sampled_at AS TIMESTAMPTZ) AT TIME ZONE 'America/Chicago')
                           AS last_ct
                FROM read_parquet(?)
                WHERE volatility IS NOT NULL AND strike IS NOT NULL
                GROUP BY 1
            ), effective_windows AS (
                -- Shift the window back to the prior day's last snapshot when the
                -- matched window falls after close (e.g. early-close days).
                SELECT w.expiration_date,
                       CASE WHEN l.last_ct < w.window_start
                            THEN l.last_ct - INTERVAL 15 MINUTES
                            ELSE w.window_start END AS window_start,
                       CASE WHEN l.last_ct < w.window_start
                            THEN l.last_ct
                            ELSE w.target END AS target
                FROM fixed_strike_windows w
                JOIN last_per_expiry l ON w.expiration_date = l.expiration_date
            )
            SELECT CAST(t.expiration_date AS DATE) AS expiration_date, t.strike,
                   upper(t.contract_type) AS contract_type, median(t.volatility) AS volatility,
                   min(t.sampled_at) AS first_sample, max(t.sampled_at) AS last_sample
            FROM read_parquet(?) t JOIN effective_windows w
              ON CAST(t.expiration_date AS DATE) = w.expiration_date
            WHERE CAST(t.sampled_at AS TIMESTAMPTZ) AT TIME ZONE 'America/Chicago'
                  BETWEEN w.window_start AND w.target
              AND t.volatility IS NOT NULL AND t.strike IS NOT NULL
            GROUP BY 1, 2, 3
            """,
            [source.uri, source.uri],
        ).df()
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
