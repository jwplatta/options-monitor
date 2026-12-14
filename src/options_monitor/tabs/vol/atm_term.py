"""Current ATM implied volatility by expiry."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from options_monitor.calc.vol_regime import compute_atm_iv
from options_monitor.data.intraday_options import find_first_snapshots, find_latest_snapshots
from options_monitor.data.options import load_latest_archived_window, load_options_snapshot
from options_monitor.data.symbol_selector import symbol_selector

_CHICAGO = ZoneInfo("America/Chicago")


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


def render_atm_term_tab() -> None:
    """Display latest available snapshot per expiry."""
    symbol = symbol_selector("atm_term")
    exclude_0dte = st.toggle("Exclude 0DTE", value=False, key="atm_term_exclude_0dte")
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

    fig = go.Figure(
        go.Scatter(
            x=points["dte"],
            y=points["atm_iv"],
            mode="lines+markers",
            name="ATM IV",
            customdata=np.column_stack(
                (points["expiry"].astype(str), points["strike"], points["spot"])
            ),
            hovertemplate=(
                "Expiry: %{customdata[0]}<br>DTE: %{x}<br>ATM IV: %{y:.2f}%"
                "<br>ATM strike: %{customdata[1]}<br>Spot: %{customdata[2]}<extra></extra>"
            ),
        )
    )
    fig.update_layout(
        title=f"{symbol} ATM IV by Expiry",
        xaxis_title="Days to expiry (calendar days)",
        yaxis_title="ATM implied volatility (%)",
        template="plotly_dark",
        xaxis={"range": [-0.5, 30.5], "dtick": 5},
        margin={"l": 40, "r": 20, "t": 50, "b": 40},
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
    render_atm_history(symbol, frames)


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
