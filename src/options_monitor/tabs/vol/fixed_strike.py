"""Fixed Strike Vol subtab: IV matrix with z-score heatmap overlay."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
from tractatus.calc.fixed_strike_vol import build_iv_matrix

from options_monitor.calc.iv_zscore import compute_zscore_matrix
from options_monitor.data.fixed_strike_cache import _CALC_VERSION, FixedStrikeBucketStore
from options_monitor.data.fixed_strike_previous import load_previous_iv, previous_iv_matrix
from options_monitor.data.fixed_strike_query import aggregate_bucket_stats
from options_monitor.data.intraday_options import find_latest_snapshots, find_series_snapshots
from options_monitor.data.options import load_options_snapshot
from options_monitor.data.reader import get_reader
from options_monitor.data.symbol_selector import symbol_selector

_CHICAGO = ZoneInfo("America/Chicago")


def _format_strike(strike: float) -> str:
    """Keep fractional strikes distinct while avoiding trailing .0 for whole strikes."""
    return f"{strike:g}"


@st.cache_data(ttl=3600, max_entries=10)
def _load_bucket_stats(
    symbol: str,
    lookback_days: int,
    interval_minutes: int,
    metric: str = "zscore",
    cache_version: int = _CALC_VERSION,
) -> pd.DataFrame:
    """Reuse source-validated historical bucket statistics when available."""
    del cache_version  # Included in the Streamlit cache key.
    today = date.today()
    lookback_start = today - timedelta(days=lookback_days)
    reader = get_reader()
    sources = reader.list_option_sources(symbol, lookback_start, today)
    if not sources:
        empty = pd.DataFrame(columns=["iv_mean", "iv_std", "count"])
        empty.attrs["sample_days"] = 0
        return empty

    with FixedStrikeBucketStore(metric=metric) as store:
        cached = store.get(
            symbol, lookback_days, interval_minutes, sources, reader.source_namespace
        )
        if cached is not None:
            stats, sample_days = cached
            stats.attrs["sample_days"] = sample_days
            return stats

        with reader.query_connection() as conn:
            stats, sample_days = aggregate_bucket_stats(
                conn, [source.uri for source in sources], lookback_start, interval_minutes, metric
            )
        stats.attrs["sample_days"] = sample_days
        store.put(
            symbol,
            lookback_days,
            interval_minutes,
            sources,
            reader.source_namespace,
            stats,
            int(stats.attrs["sample_days"]),
        )
        return stats


def _select_regular_hours_snapshots(
    entries: list[dict[str, Any]], current_day: date
) -> dict[date, str]:
    """Select the latest sample per expiry from 8:30 through 15:00 CT."""
    selected: dict[date, tuple[datetime, str]] = {}
    for entry in entries:
        sampled_at = pd.to_datetime(entry["sampled_at"], utc=True).to_pydatetime()
        local = sampled_at.astimezone(_CHICAGO)
        if local.date() != current_day or not time(8, 30) <= local.time() <= time(15, 0):
            continue
        expiry = date.fromisoformat(str(entry["expiration_date"]))
        if expiry not in selected or sampled_at > selected[expiry][0]:
            selected[expiry] = (sampled_at, str(entry["uri"]))
    return {expiry: sample[1] for expiry, sample in selected.items()}


def _current_window_medians(
    entries: list[dict[str, Any]], sample_times: tuple[tuple[date, datetime], ...]
) -> pd.DataFrame:
    """Median IV per contract in the trailing 15-minute batch window."""
    ends = dict(sample_times)
    frames = []
    for entry in entries:
        expiry = date.fromisoformat(str(entry["expiration_date"]))
        end = ends.get(expiry)
        if end is None:
            continue
        sampled_at = pd.to_datetime(entry["sampled_at"], utc=True).to_pydatetime()
        local = sampled_at.astimezone(_CHICAGO)
        if not end - timedelta(minutes=15) <= sampled_at <= end or local.time() < time(8, 30):
            continue
        try:
            frame = load_options_snapshot(str(entry["uri"]))
        except FileNotFoundError:
            continue
        if frame.empty:
            continue
        rows = frame[["strike", "contract_type", "volatility"]].copy()
        rows["expiration_date"] = expiry
        rows["contract_type"] = rows["contract_type"].str.upper()
        frames.append(rows)
    if not frames:
        return pd.DataFrame()
    result = (
        pd.concat(frames, ignore_index=True)
        .groupby(["expiration_date", "strike", "contract_type"], as_index=False)["volatility"]
        .median()
    )
    return cast(pd.DataFrame, result)


def render_fixed_strike_tab() -> None:
    """Render the Fixed Strike Vol subtab."""
    symbol = symbol_selector("fixed_strike")
    c1, c2, c3, c4, c5, c6 = st.columns([1, 1, 1, 1, 1, 1])
    with c1:
        fsv_days_out = int(
            st.radio("Days Out", [7, 14, 21, 30], index=3, horizontal=True, key="fsv_days_out")
        )
    with c2:
        fsv_contract_type = str(
            st.radio("Contract", ["Call", "Put", "OTM"], index=2, horizontal=True, key="fsv_ct")
        ).upper()
    with c3:
        fsv_otm_pct = float(
            st.selectbox(
                "Strike Range (+/-% OTM)", [2, 5, 10, 15, 20, 25], index=1, key="fsv_otm_pct"
            )
        )
        strike_spacing = st.selectbox("Strike spacing", ["All", "5", "10", "25"])
    with c4:
        fsv_lookback = int(
            st.selectbox("Lookback (days)", [10, 20, 30, 60, 90], index=2, key="fsv_lookback")
        )
        fsv_interval = int(st.selectbox("Interval (min)", [30, 60], index=1, key="fsv_interval"))
    with c5:
        fsv_include_0dte = st.toggle("Include 0DTE", value=False, key="fsv_include_0dte")
        metric_label = st.radio(
            "Heatmap", ["IV rank", "Z-score", "Prior day change"], horizontal=True
        )
        metric = {"IV rank": "rank", "Z-score": "zscore", "Prior day change": "change"}[
            metric_label
        ]
        refresh_stats = st.button("Refresh historical stats", key="fsv_refresh_stats")

    current_day = datetime.now(_CHICAGO).date()
    if metric == "change":
        entries = find_series_snapshots(symbol, current_day, fsv_days_out, fsv_include_0dte)
        snapshot_paths = _select_regular_hours_snapshots(entries, current_day)
    else:
        snapshot_paths = find_latest_snapshots(
            symbol,
            start_date=current_day,
            days_out=fsv_days_out,
            include_0dte=fsv_include_0dte,
        )

    if not snapshot_paths:
        st.warning(f"No {symbol} snapshots found.")
        return

    loaded: dict[date, pd.DataFrame] = {}
    spot: float = 0.0
    for expiry, path in snapshot_paths.items():
        try:
            snap = load_options_snapshot(path)
            loaded[expiry] = snap
            if spot == 0.0 and not snap["underlying_price"].empty:
                spot = float(snap["underlying_price"].iloc[0])
        except FileNotFoundError:
            continue

    with c6:
        if spot:
            st.metric("Spot (SPXW)", f"{spot:,.2f}")

    iv_matrix = build_iv_matrix(loaded, contract_type=fsv_contract_type, spot=spot)

    if iv_matrix.empty:
        st.warning("No IV data available for the selected parameters.")
        return

    zscore_matrix: pd.DataFrame | None = None
    sample_days = 0
    previous_day = None
    if metric == "change":
        with st.spinner("Loading previous day IV..."):
            sample_times = tuple(
                (expiry, pd.to_datetime(frame["sampled_at"].iloc[0], utc=True).to_pydatetime())
                for expiry, frame in sorted(loaded.items())
                if "sampled_at" in frame
                and not frame.empty
                and pd.notna(frame["sampled_at"].iloc[0])
            )
            previous, previous_day = load_previous_iv(
                symbol, datetime.now(_CHICAGO).date(), sample_times
            )
        current_medians = _current_window_medians(entries, sample_times)
        current_matrix = previous_iv_matrix(current_medians, fsv_contract_type, spot)
        previous_matrix = previous_iv_matrix(previous, fsv_contract_type, spot)
        if not previous_matrix.empty and not current_matrix.empty:
            zscore_matrix = current_matrix.subtract(previous_matrix)
        if sample_times:
            times = [stamp.astimezone(_CHICAGO).strftime("%H:%M:%S") for _, stamp in sample_times]
            st.caption(
                f"Latest batch start times: {min(times)}-{max(times)} CT; cells show latest IV."
            )
        missing_expiries = sorted(
            set(dict(sample_times))
            - set(pd.to_datetime(previous["expiration_date"]).dt.date if not previous.empty else [])
        )
        if missing_expiries and not previous.empty:
            st.caption(
                "No prior-day batches in the comparison window for: "
                + ", ".join(str(expiry) for expiry in missing_expiries)
            )
        if previous.empty:
            st.caption("No prior-day batches are available in the comparison window.")
    else:
        with st.spinner(f"Loading historical data for {metric_label}..."):
            if refresh_stats:
                with FixedStrikeBucketStore(metric=metric) as store:
                    store.delete(symbol, fsv_lookback, fsv_interval)
                _load_bucket_stats.clear(symbol, fsv_lookback, fsv_interval, metric, _CALC_VERSION)
            bucket_stats = _load_bucket_stats(
                symbol, fsv_lookback, fsv_interval, metric, _CALC_VERSION
            )
        sample_days = int(bucket_stats.attrs.get("sample_days", 0))
        if not bucket_stats.empty:
            zscore_matrix = compute_zscore_matrix(
                loaded,
                bucket_stats,
                spot=spot,
                contract_type=fsv_contract_type,
                now=datetime.now(_CHICAGO),
                metric=metric,
            )
    _render_fsv_table(
        iv_matrix,
        spot=spot,
        otm_pct=fsv_otm_pct,
        metric=metric,
        strike_spacing=None if strike_spacing == "All" else int(strike_spacing),
        zscore_matrix=zscore_matrix,
        zscore_sample_days=sample_days,
        previous_day=previous_day,
    )


def _render_fsv_table(
    iv_matrix: pd.DataFrame,
    spot: float,
    otm_pct: float,
    zscore_matrix: pd.DataFrame | None = None,
    zscore_sample_days: int = 0,
    strike_spacing: int | None = None,
    metric: str = "zscore",
    previous_day: date | None = None,
) -> None:
    """Render the fixed-strike IV matrix as a scrollable styled dataframe."""
    strikes = np.array(iv_matrix.columns.tolist(), dtype=float)

    lo = spot * (1 - otm_pct / 100)
    hi = spot * (1 + otm_pct / 100)
    mask = (strikes >= lo) & (strikes <= hi)
    if strike_spacing is not None:
        mask &= np.isclose(
            strikes / strike_spacing, np.round(strikes / strike_spacing), rtol=0, atol=1e-9
        )
    iv_filtered = iv_matrix.loc[:, mask]

    if iv_filtered.empty:
        st.warning("No strikes match the selected range and spacing.")
        return

    z_aligned: pd.DataFrame | None = None
    if zscore_matrix is not None and not zscore_matrix.empty:
        shared_rows = iv_filtered.index.intersection(zscore_matrix.index)
        shared_cols = iv_filtered.columns.intersection(zscore_matrix.columns)
        if len(shared_rows) and len(shared_cols):
            z_aligned = zscore_matrix.loc[shared_rows, shared_cols].reindex(
                index=iv_filtered.index, columns=iv_filtered.columns
            )

    filtered_strikes = np.array(iv_filtered.columns.tolist(), dtype=float)
    nearest_strike = filtered_strikes[int(np.argmin(np.abs(filtered_strikes - spot)))]

    formatted = iv_filtered.copy()
    for col in formatted.columns:
        formatted[col] = formatted[col].apply(lambda v: f"{v:.2f}%" if pd.notna(v) else "")

    str_index = [str(d) for d in iv_filtered.index]
    str_cols = [_format_strike(float(c)) for c in iv_filtered.columns]
    formatted.index = str_index
    formatted.index.name = "Expiry \\ Strike"
    formatted.columns = str_cols

    nearest_col_name = _format_strike(float(nearest_strike))

    if z_aligned is not None:
        z_display = z_aligned.copy()
        z_display.index = str_index[: len(z_display)]
        z_display.columns = [_format_strike(float(c)) for c in z_aligned.columns]
    else:
        z_display = None

    if z_display is not None:
        _render_zscore_legend(metric)

    def _zscore_color(z: float) -> tuple[str, str]:
        z_clamped = max(-3.0, min(3.0, z))
        t = abs(z_clamped) / 3.0
        if z_clamped >= 0:
            r = int(30 * (1 - t) + 5 * t)
            g = int(30 * (1 - t) + 83 * t)
            b = int(30 * (1 - t) + 45 * t)
            fg = "#4ade80" if t > 0.4 else "#e0e0e0"
        else:
            r = int(30 * (1 - t) + 127 * t)
            g = int(30 * (1 - t) + 10 * t)
            b = int(30 * (1 - t) + 10 * t)
            fg = "#f87171" if t > 0.4 else "#e0e0e0"
        return f"#{r:02x}{g:02x}{b:02x}", fg

    def _cell_style(col: pd.Series) -> list[str]:
        col_name = str(col.name)
        styles: list[str] = []
        for row_label in col.index:
            z = (
                float(z_display.loc[row_label, col_name])
                if z_display is not None
                and col_name in z_display.columns
                and row_label in z_display.index
                and pd.notna(z_display.loc[row_label, col_name])
                else None
            )
            if z is not None:
                bg, fg = _zscore_color((z - 50) * 3 / 50 if metric == "rank" else z)
                styles.append(f"background-color: {bg}; color: {fg}")
            elif col_name == nearest_col_name:
                styles.append("background-color: #1a3a6a; color: #7dd3fc")
            else:
                styles.append("")
        return styles

    styled = formatted.style.apply(_cell_style, axis=0)
    n_rows = len(iv_filtered)
    table_height = 38 + n_rows * 28
    st.dataframe(styled, use_container_width=True, height=table_height)
    if metric == "change" and previous_day is not None:
        st.caption(
            f"IV change in percentage points: today's trailing 15-minute median minus "
            f"the matching batch-time median on {previous_day}. "
            "Cells show latest IV; "
            "uncolored means unavailable."
        )
    if zscore_sample_days:
        label = "IV ranks" if metric == "rank" else "z-scores"
        st.caption(f"{label} computed from n={zscore_sample_days} sample days")


def _render_zscore_legend(metric: str = "zscore") -> None:
    """Render a compact red->neutral->green gradient legend for z-score coloring."""
    stops = [
        (-3, "#7f0a0a", "#f87171"),
        (-2, "#550a0a", "#f87171"),
        (-1, "#2a1010", "#e0e0e0"),
        (0, "#1e1e1e", "#e0e0e0"),
        (1, "#0a2a10", "#e0e0e0"),
        (2, "#055320", "#4ade80"),
        (3, "#05532d", "#4ade80"),
    ]

    def label(z: int) -> str:
        if metric == "rank":
            return f"{(z + 3) * 100 / 6:.0f}%"
        return f"{z:+d} pp" if metric == "change" else f"z={z}"

    cells = "".join(
        f'<td style="background:{bg};color:{fg};padding:2px 8px;font-size:11px;'
        f'text-align:center;border:1px solid #333">{label(z)}</td>'
        for z, bg, fg in stops
    )
    st.markdown(
        f'<table style="border-collapse:collapse;margin-bottom:6px"><tr>{cells}</tr></table>',
        unsafe_allow_html=True,
    )
