"""Current ATM implied volatility by expiry."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from options_monitor.calc.atm_term_history import historical_band_by_expiry
from options_monitor.calc.vol_regime import compute_atm_iv
from options_monitor.charts.atm_term import build_atm_term_chart
from options_monitor.data.atm_term_curve_store import AtmTermCurveStore
from options_monitor.data.intraday_options import find_first_snapshots, find_latest_snapshots
from options_monitor.data.options import load_latest_archived_window, load_options_snapshot
from options_monitor.data.symbol_selector import symbol_selector

_CHICAGO = ZoneInfo("America/Chicago")
_LOOKBACK_OPTIONS = [30, 45, 60, 90, 180, 360]


def atm_term_points(
    frames: dict[date, pd.DataFrame], anchor: date, max_dte: int | None = 30
) -> pd.DataFrame:
    """Return the valid nearest-spot ATM IV for each expiry in the 0-30d window."""
    rows: list[dict[str, object]] = []
    for expiry, frame in sorted(frames.items()):
        dte = (expiry - anchor).days
        if dte < 0 or (max_dte is not None and dte > max_dte):
            continue
        required = {"underlying_price", "strike", "volatility", "contract_type"}
        if not required.issubset(frame.columns):
            continue
        clean = frame.copy()
        for column in ("underlying_price", "strike", "volatility"):
            clean[column] = pd.to_numeric(clean[column], errors="coerce")
            clean.loc[~np.isfinite(clean[column]), column] = np.nan
        spots = clean.loc[clean["underlying_price"] > 0, "underlying_price"]
        if spots.empty:
            continue
        spot = float(spots.iloc[0])
        clean = clean.loc[
            (clean["strike"] > 0)
            & (clean["volatility"] > 0)
            & clean["contract_type"].astype("string").str.upper().isin(["CALL", "PUT"])
        ]
        if clean.empty:
            continue
        clean = clean.reset_index(drop=True)
        iv = compute_atm_iv(clean, spot)
        if iv is None:
            continue
        distance = (clean["strike"] - spot).abs()
        strike = float(clean["strike"].iloc[int(np.argmin(distance.to_numpy()))])
        rows.append({"expiry": expiry, "dte": dte, "atm_iv": iv, "strike": strike, "spot": spot})
    return pd.DataFrame(rows, columns=["expiry", "dte", "atm_iv", "strike", "spot"])


def _load_historical_curves(
    symbol: str, today: date, lookback: int
) -> dict[date, dict[str, float]]:
    """Load per-sample-date ATM IV maps from SQLite cache, populating misses from parquet.

    Returns:
        {sample_date: {expiry_iso: atm_iv}} for all available past sample dates.
    """
    from options_monitor.data.atm_term_history import _load_all_expiry_frames
    from options_monitor.data.reader import get_reader

    reader = get_reader()
    sources = reader.list_option_sources(
        symbol, today - timedelta(days=lookback), today - timedelta(days=1)
    )
    by_date: dict[date, dict[str, float]] = {}

    with AtmTermCurveStore() as store:
        for source in sources:
            cached = store.get(symbol, source.sample_date)
            if cached is None:
                try:
                    frames = _load_all_expiry_frames(
                        source.uri, source.revision, source.sample_date
                    )
                except Exception:
                    continue
                pts_df = atm_term_points(frames, source.sample_date, max_dte=None)
                cached = {
                    row["expiry"].isoformat(): float(row["atm_iv"]) for _, row in pts_df.iterrows()
                }
                store.put(symbol, source.sample_date, source.uri, cached)
            if cached:
                by_date[source.sample_date] = cached

    return by_date


def render_atm_term_tab() -> None:
    """Display latest available snapshot per expiry."""
    symbol = symbol_selector("atm_term")

    c1, c2 = st.columns(2)
    with c1:
        exclude_0dte = st.toggle("Exclude 0DTE", value=False, key="atm_term_exclude_0dte")
    with c2:
        lookback = int(
            st.selectbox(
                "Band lookback (days)",
                _LOOKBACK_OPTIONS,
                index=0,
                key="atm_term_lookback",
            )
        )

    today = datetime.now(_CHICAGO).date()
    snapshots = find_latest_snapshots(symbol, today, 30, include_0dte=not exclude_0dte)
    frames = {expiry: load_options_snapshot(path) for expiry, path in snapshots.items()}
    archive_time = None
    if not frames:
        archive = load_latest_archived_window(symbol, today, 30, include_0dte=not exclude_0dte)
        if archive is not None:
            archive_time, frames = archive
    if not frames:
        st.warning(f"No {symbol} option snapshots found for today through 30 calendar days.")
        render_atm_history(symbol, frames)
        return

    points = atm_term_points(frames, today)
    if points.empty:
        st.warning(f"No valid {symbol} ATM implied volatilities found in this window.")
        render_atm_history(symbol, frames)
        return

    # Load historical curves for band + comparison multiselect
    with st.spinner(f"Loading {symbol} historical term structure..."):
        hist_by_date = _load_historical_curves(symbol, today, lookback)

    # Build per-expiry history for the band
    expiry_histories: dict[date, list[float]] = {exp: [] for exp in points["expiry"]}
    for iv_map in hist_by_date.values():
        for exp in expiry_histories:
            iv = iv_map.get(exp.isoformat())
            if iv is not None:
                expiry_histories[exp].append(iv)
    band = historical_band_by_expiry(expiry_histories)

    _render_term_chart(
        points=points,
        frames=frames,
        hist_by_date=hist_by_date,
        band=band,
        today=today,
        symbol=symbol,
        archive_time=archive_time,
        n_snapshots=len(snapshots),
    )
    render_atm_history(symbol, frames)


@st.fragment
def _render_term_chart(
    points: pd.DataFrame,
    frames: dict[date, pd.DataFrame],
    hist_by_date: dict[date, dict[str, float]],
    band: dict[date, tuple[float, float, float, int]],
    today: date,
    symbol: str,
    archive_time: datetime | None,
    n_snapshots: int,
) -> None:
    """Fragment: re-renders only when the comparison multiselect changes."""
    available_dates = sorted(hist_by_date.keys(), reverse=True)
    selected_dates: list[date] = st.multiselect(
        "Compare past dates",
        options=available_dates,
        format_func=lambda d: str(d),
        key=f"atm_term_compare_dates_{n_snapshots}",
    )

    comparison_curves = [(str(d), hist_by_date[d]) for d in selected_dates if d in hist_by_date]

    fig = build_atm_term_chart(
        current_points=points,
        comparison_curves=comparison_curves,
        band=band if band else None,
        today=today,
        symbol=symbol,
    )
    st.plotly_chart(fig, width="stretch")
    st.caption(
        "Nearest strike to each snapshot's spot; average call and put IV when both are available."
    )
    timestamps = []
    for expiry in points["expiry"]:
        frame = frames[expiry]
        if "sampled_at" in frame:
            ts = pd.to_datetime(frame["sampled_at"], errors="coerce", utc=True).max()
            if pd.notna(ts):
                timestamps.append(ts.to_pydatetime())
    if timestamps:
        first = min(timestamps).astimezone(_CHICAGO)
        last = max(timestamps).astimezone(_CHICAGO)
        st.caption(
            f"Expiry snapshots: {first:%Y-%m-%d %H:%M:%S %Z} to {last:%Y-%m-%d %H:%M:%S %Z}."
        )
    elif archive_time is not None:
        if archive_time.tzinfo is None:
            archive_time = archive_time.replace(tzinfo=UTC)
        st.caption(f"Archive snapshot: {archive_time.astimezone(_CHICAGO):%Y-%m-%d %H:%M:%S %Z}.")


def render_atm_history(symbol: str, frames: dict[date, pd.DataFrame]) -> None:
    """Draw the 30-day constant-maturity series and optional fixed-strike IV."""
    from options_monitor.data.atm_term_history import calculate_day, load_history

    st.subheader("Constant-maturity IV history")
    target = int(
        st.radio(
            "Historical DTE",
            [0, 5, 10, 30],
            index=3,
            horizontal=True,
            key="atm_term_target_dte",
            format_func=lambda x: f"{x} DTE",
        )
    )
    strikes: set[float] = set()
    for frame in frames.values():
        if "strike" in frame:
            values = pd.to_numeric(frame["strike"], errors="coerce").dropna()
            strikes.update(
                float(x)
                for x in values
                if np.isfinite(x) and x > 0 and np.isclose(x / 25, round(x / 25), atol=1e-9, rtol=0)
            )
    options: list[float | None] = [None, *sorted(strikes, reverse=True)]
    strike = st.selectbox(
        "Fixed strike (optional)",
        options,
        format_func=lambda x: "None" if x is None else f"{x:g}",
        key="atm_term_fixed_strike",
    )
    today = datetime.now(_CHICAGO).date()
    with st.spinner("Loading 30 days of option-chain history..."):
        history = load_history(symbol, today, strike, target)
    # For 0DTE use the first indexed sample if today has not yet been archived.
    if target == 0 and not (history["date"] == today).any():
        first = find_first_snapshots(symbol, today, 0, include_0dte=True)
        if today in first:
            entry = first[today]
            path = entry.get("path") or entry.get("uri")
            if path:
                current = calculate_day({today: load_options_snapshot(str(path))}, today, strike, 0)
                if current:
                    history = pd.concat([history, pd.DataFrame([current])], ignore_index=True)
    # Replace an archived current-day point only when both live snapshots were sampled today.
    paths = find_latest_snapshots(symbol, today, 90, include_0dte=True)
    expiries = sorted(paths)
    below = [d for d in expiries if (0 if target == 0 else 1) <= (d - today).days <= target]
    above = [d for d in expiries if (d - today).days >= target]
    if target != 0 and below and above:
        pair = {d: load_options_snapshot(paths[d]) for d in {below[-1], above[0]}}
        times = [
            pd.to_datetime(f["sampled_at"], errors="coerce", utc=True).max()
            if "sampled_at" in f
            else pd.NaT
            for f in pair.values()
        ]
        if all(
            pd.notna(t)
            and t.tz_convert(_CHICAGO).date() == today
            and (target != 0 or t.tz_convert(_CHICAGO).hour < 15)
            for t in times
        ):
            current = calculate_day(pair, today, strike, target)
            if current:
                history = history.loc[history["date"] != today]
                history = pd.concat([history, pd.DataFrame([current])], ignore_index=True)
    if history.empty:
        st.info(f"No {target}-DTE observations are available for this period.")
        return
    history = history.sort_values("date")
    fig = go.Figure()
    custom = history[["lower_dte", "upper_dte"]].to_numpy()
    hover = (
        "Date: %{x}<br>Value: %{y:.2f}%<br>"
        "Expiry DTEs: %{customdata[0]}, %{customdata[1]}<extra>%{fullData.name}</extra>"
    )
    fig.add_trace(
        go.Scatter(
            x=history["date"],
            y=history["atm_iv"],
            mode="lines+markers",
            name=f"{target}-DTE ATM IV",
            line={"color": "#636efa"},
            customdata=custom,
            hovertemplate=hover,
            connectgaps=False,
        )
    )
    if strike is not None:
        fig.add_trace(
            go.Scatter(
                x=history["date"],
                y=history["fixed_iv"] - history["atm_iv"],
                mode="lines+markers",
                name=f"IV at {strike:g} - ATM IV",
                yaxis="y2",
                line={"color": "#00cc96"},
                customdata=custom,
                hovertemplate=hover,
                connectgaps=False,
            )
        )
    fig.add_trace(
        go.Scatter(
            x=history["date"],
            y=history["put_spread"],
            mode="lines+markers",
            name="25D put IV - ATM IV",
            line={"color": "#ef553b"},
            yaxis="y2",
            customdata=custom,
            hovertemplate=hover,
            connectgaps=False,
        )
    )
    fig.update_layout(
        template="plotly_dark",
        xaxis_title="Date",
        yaxis_title="IV (%)",
        yaxis2={
            "title": "IV minus ATM IV (vol points)",
            "overlaying": "y",
            "side": "right",
            "showgrid": False,
        },
        legend={"orientation": "h", "y": 1.12},
        margin={"l": 40, "r": 60, "t": 55, "b": 40},
    )
    st.plotly_chart(fig, width="stretch")
    st.caption(
        (
            f"{target} calendar-day total-variance interpolation using bracketing expiries. "
            if target
            else "0DTE uses the same-day expiry and first chain sample on the date; "
            "it is not interpolated. "
        )
        + "25D put IV is interpolated in delta before maturity interpolation; fixed-strike IV "
        "uses the exact strike and is shown minus ATM IV. Missing brackets or strikes "
        "produce gaps. Archived expiry "
        "snapshots are the latest available for each expiry and may have different timestamps."
    )
