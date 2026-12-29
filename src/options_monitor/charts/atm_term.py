"""ATM IV term structure chart with historical percentile band and comparison lines."""

from __future__ import annotations

import numpy as np
import pandas as pd
import plotly.graph_objects as go

# Muted palette for comparison lines (distinct from the current-day bright line)
_COMPARISON_COLORS = [
    "#b08ae8",
    "#e8a87c",
    "#7cb8e8",
    "#e87c9a",
    "#7ce8b8",
    "#e8d87c",
]


def build_atm_term_chart(
    current_points: pd.DataFrame,
    comparison_curves: list[tuple[str, pd.DataFrame]],
    lower: np.ndarray | None,
    median: np.ndarray | None,
    upper: np.ndarray | None,
    counts: np.ndarray | None,
    grid: np.ndarray,
    symbol: str,
) -> go.Figure:
    """Plot ATM IV term structure with optional historical band and comparison lines.

    Args:
        current_points: DataFrame with columns dte, atm_iv, expiry, strike, spot.
        comparison_curves: List of (date_label, points_df) for past dates.
        lower/median/upper: Percentile arrays over ``grid``; None to omit band.
        counts: Number of valid observations per DTE grid point.
        grid: DTE values used for the band arrays.
        symbol: Ticker symbol for chart title.
    """
    fig = go.Figure()

    # --- historical band (10th-90th + median) ---
    if lower is not None and upper is not None and median is not None and np.isfinite(lower).any():
        grid_f = grid.astype(float)
        hover_counts = counts if counts is not None else np.zeros(len(grid), dtype=int)
        fig.add_trace(
            go.Scatter(
                x=grid_f,
                y=lower,
                mode="lines",
                line={"color": "rgba(31,178,163,0.15)", "width": 1},
                showlegend=False,
                hoverinfo="skip",
            )
        )
        fig.add_trace(
            go.Scatter(
                x=grid_f,
                y=upper,
                mode="lines",
                fill="tonexty",
                fillcolor="rgba(31,178,163,0.22)",
                line={"color": "rgba(31,178,163,0.15)", "width": 1},
                name="Historical 10th-90th percentile",
                customdata=hover_counts,
                hovertemplate=(
                    "DTE %{x}<br>90th IV %{y:.2f}%<br>Sessions %{customdata}<extra></extra>"
                ),
            )
        )
        fig.add_trace(
            go.Scatter(
                x=grid_f,
                y=median,
                mode="lines",
                line={"color": "#80b6af", "width": 1.5, "dash": "dash"},
                name="Historical median",
                hovertemplate="DTE %{x}<br>Median IV %{y:.2f}%<extra></extra>",
            )
        )

    # --- comparison lines ---
    for i, (label, pts) in enumerate(comparison_curves):
        if pts.empty:
            continue
        color = _COMPARISON_COLORS[i % len(_COMPARISON_COLORS)]
        fig.add_trace(
            go.Scatter(
                x=pts["dte"],
                y=pts["atm_iv"],
                mode="lines+markers",
                name=label,
                line={"color": color, "width": 1.5},
                marker={"size": 4},
                hovertemplate=(f"{label}<br>DTE: %{{x}}<br>ATM IV: %{{y:.2f}}%<extra></extra>"),
            )
        )

    # --- current line ---
    if not current_points.empty:
        fig.add_trace(
            go.Scatter(
                x=current_points["dte"],
                y=current_points["atm_iv"],
                mode="lines+markers",
                name="ATM IV (current)",
                line={"color": "#00d2c1", "width": 3},
                customdata=np.column_stack(
                    (
                        current_points["expiry"].astype(str),
                        current_points["strike"],
                        current_points["spot"],
                    )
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
        legend={"orientation": "h", "y": 1.12},
    )
    return fig
