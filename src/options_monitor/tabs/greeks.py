"""OI-based Greek scenarios by strike and expiration."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from options_monitor.calc.greeks import compute_exposures
from options_monitor.data.intraday_options import find_latest_snapshots
from options_monitor.data.options import load_latest_archived_window, load_options_snapshot
from options_monitor.data.symbol_selector import symbol_selector

_CT = ZoneInfo("America/Chicago")


@st.cache_data(ttl=300, max_entries=24, show_spinner=False)
def _calculate(
    frame: pd.DataFrame, spot: float, sampled: datetime, greek: str, rate: float, dividend: float
) -> tuple[pd.DataFrame, int]:
    return compute_exposures(frame, spot, sampled, greek, rate, dividend)


def render_greeks_tab() -> None:
    st.subheader("Greeks")

    @st.fragment(run_every="5m")
    def render() -> None:
        controls, content = st.columns([1, 3])
        with controls:
            symbol = symbol_selector("greeks")
            window = st.selectbox(
                "Expiries",
                ["Today", "5 days", "10 days", "20 days", "30 days", "60 days"],
                key="greeks_window",
            )
            days = 0 if window == "Today" else int(window.split()[0])
            include_today = (
                True if days == 0 else st.toggle("Include 0DTE", value=True, key="greeks_0dte")
            )
            strike_pct = st.slider("Strike range (% of spot)", 1, 25, 5, key="greeks_range")
            with st.expander("Model assumptions"):
                rate = (
                    st.number_input(
                        "Annual interest rate (%)", value=0.0, step=0.25, key="greeks_rate"
                    )
                    / 100
                )
                dividend = (
                    st.number_input(
                        "Continuous dividend yield (%)", value=0.0, step=0.25, key="greeks_dividend"
                    )
                    / 100
                )
                st.caption(
                    "American exercise uses a 200-step binomial tree; values near the exercise "
                    "boundary are approximate. Dividend yield is continuous, "
                    "not a discrete dividend schedule."
                )
        with content:
            greek = (
                st.segmented_control(
                    "Greek", ["Gamma", "Charm", "Vanna"], default="Gamma", key="greeks_metric"
                )
                or "Gamma"
            )
            v1, v2 = st.columns(2)
            with v1:
                view = st.radio("View", ["Heatmap", "Chart"], horizontal=True, key="greeks_view")
            with v2:
                units = st.radio(
                    "Units", ["Exposure", "Notional dollars"], horizontal=True, key="greeks_units"
                )
            today = datetime.now(_CT).date()
            snapshots = find_latest_snapshots(symbol, today, days, include_today)
            frames = {exp: load_options_snapshot(path) for exp, path in snapshots.items()}
            archived_time = None
            if not frames:
                archived = load_latest_archived_window(symbol, today, days, include_today)
                if archived:
                    archived_time, frames = archived
            if not frames:
                st.warning("No option snapshots are available for this expiry window.")
                return
            combined = pd.concat(frames.values(), ignore_index=True)
            if "underlying_price" not in combined:
                st.warning("No underlying price is available.")
                return
            spots = pd.to_numeric(combined["underlying_price"], errors="coerce").dropna()
            if spots.empty or not np.isfinite(spots.iloc[0]) or spots.iloc[0] <= 0:
                st.warning("No valid underlying price is available.")
                return
            spot = float(spots.iloc[0])
            results = []
            excluded = 0
            timestamps = []
            for expiry, frame in sorted(frames.items()):
                if "sampled_at" not in frame or frame["sampled_at"].isna().all():
                    if archived_time is None:
                        st.warning(f"{expiry}: sample time unavailable; expiry omitted.")
                        continue
                    sampled = pd.Timestamp(archived_time)
                else:
                    sampled = pd.to_datetime(frame["sampled_at"], utc=True, errors="coerce").max()
                if pd.isna(sampled):
                    continue
                sampled_dt = sampled.to_pydatetime()
                if sampled_dt.tzinfo is None:
                    sampled_dt = sampled_dt.replace(tzinfo=UTC)
                timestamps.append(sampled_dt)
                strikes = pd.to_numeric(frame["strike"], errors="coerce")
                frame = frame.loc[
                    (strikes >= spot * (1 - strike_pct / 100))
                    & (strikes <= spot * (1 + strike_pct / 100))
                ].copy()
                frame["expiration_date"] = pd.Timestamp(expiry)
                result, omitted = _calculate(frame, spot, sampled_dt, str(greek), rate, dividend)
                excluded += omitted
                results.append(result)
            if not results or all(x.empty for x in results):
                st.warning("No valid contracts for this selection.")
                return
            data = pd.concat(results, ignore_index=True)
            data["expiration_date"] = pd.to_datetime(data["expiration_date"]).dt.strftime(
                "%Y-%m-%d"
            )
            if units == "Notional dollars":
                data["exposure"] *= spot
            grouped = data.groupby(["strike", "expiration_date"], as_index=False)["exposure"].sum()
            matrix = grouped.pivot(
                index="strike", columns="expiration_date", values="exposure"
            ).sort_index(ascending=False)
            if view == "Heatmap":
                values = matrix.to_numpy(dtype=float)
                bound = float(np.nanmax(np.abs(values))) or 1.0
                fig = go.Figure(
                    go.Heatmap(
                        x=list(matrix.columns),
                        y=[str(x) for x in matrix.index],
                        z=values,
                        text=np.where(
                            np.isfinite(values), np.vectorize(lambda x: f"{x:,.0f}")(values), ""
                        ),
                        texttemplate="%{text}",
                        colorscale="RdYlGn",
                        zmin=-bound,
                        zmax=bound,
                        colorbar={"title": units},
                        hovertemplate=(
                            "Expiry %{x}<br>Strike %{y}<br>Exposure %{z:,.2f}<extra></extra>"
                        ),
                    )
                )
                fig.update_layout(
                    xaxis_title="Expiry", yaxis_title="Strike", yaxis_autorange="reversed"
                )
            else:
                totals = (
                    grouped.groupby("strike", as_index=False)["exposure"]
                    .sum()
                    .sort_values("strike")
                )
                fig = go.Figure(
                    go.Bar(
                        x=totals["strike"],
                        y=totals["exposure"],
                        marker_color=np.where(totals["exposure"] >= 0, "#26ba80", "#e05a5a"),
                    )
                )
                fig.add_vline(
                    x=spot,
                    line_dash="dash",
                    line_color="white",
                    annotation_text=f"Spot {spot:,.2f}",
                )
                fig.update_layout(xaxis_title="Strike", yaxis_title=units)
            fig.update_layout(
                template="plotly_dark", height=650, margin={"l": 40, "r": 20, "t": 30, "b": 40}
            )
            st.plotly_chart(fig, use_container_width=True)
            scenario = {
                "Gamma": "1% spot increase",
                "Charm": "one hour passing",
                "Vanna": "1 volatility-point increase",
            }[str(greek)]
            st.caption(
                f"{scenario}; option-position delta change"
                f"{' × spot' if units == 'Notional dollars' else ''}. "
                "Calls assumed long and puts short; this is an OI proxy. "
                f"Spot {spot:,.2f}. Excluded {excluded:,} contracts."
            )
            if timestamps:
                earliest, latest = min(timestamps).astimezone(_CT), max(timestamps).astimezone(_CT)
                st.caption(
                    f"Expiry snapshots: {earliest:%Y-%m-%d %H:%M:%S %Z} to "
                    f"{latest:%Y-%m-%d %H:%M:%S %Z}. "
                    "Expiry assumed 8:30 CT for AM and 15:00 CT for PM settlement. "
                    "Charm excludes contracts with at most one hour remaining."
                )

    render()
