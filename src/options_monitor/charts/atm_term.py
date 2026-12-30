"""ATM IV term structure chart with historical percentile band and comparison lines."""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import plotly.graph_objects as go

# Muted palette for comparison lines
_COMPARISON_COLORS = [
    "#b08ae8",
    "#e8a87c",
    "#7cb8e8",
    "#e87c9a",
    "#7ce8b8",
    "#e8d87c",
]


def _x_labels(expiries: list[date], today: date) -> list[str]:
    """Format expiry dates as 'Mon DD (N DTE)' for axis labels."""
    return [f"{exp.strftime('%b %d')} ({(exp - today).days})" for exp in expiries]


def build_atm_term_chart(
    current_points: pd.DataFrame,
    comparison_curves: list[tuple[str, dict[str, float]]],
    band: dict[date, tuple[float, float, float, int]] | None,
    today: date,
    symbol: str,
) -> go.Figure:
    """Plot ATM IV term structure with optional historical band and comparison lines.

    Args:
        current_points: DataFrame with columns expiry, dte, atm_iv, strike, spot.
        comparison_curves: List of (date_label, {expiry: atm_iv}) for past dates.
        band: Maps expiry → (p10, median, p90, count). None to omit.
        today: Anchor date for DTE labels.
        symbol: Ticker symbol for chart title.
    """
    if current_points.empty:
        return go.Figure()

    expiries: list[date] = list(current_points["expiry"])
    x_labels = _x_labels(expiries, today)
    fig = go.Figure()

    # --- historical band (10th-90th + median) ---
    if band:
        lower = [band[e][0] if e in band else None for e in expiries]
        median = [band[e][1] if e in band else None for e in expiries]
        upper = [band[e][2] if e in band else None for e in expiries]
        counts = [band[e][3] if e in band else 0 for e in expiries]

        if any(v is not None for v in lower):
            fig.add_trace(
                go.Scatter(
                    x=x_labels,
                    y=lower,
                    mode="lines",
                    line={"color": "rgba(31,178,163,0.15)", "width": 1},
                    showlegend=False,
                    hoverinfo="skip",
                )
            )
            fig.add_trace(
                go.Scatter(
                    x=x_labels,
                    y=upper,
                    mode="lines",
                    fill="tonexty",
                    fillcolor="rgba(31,178,163,0.22)",
                    line={"color": "rgba(31,178,163,0.15)", "width": 1},
                    name="Historical 10th-90th percentile",
                    customdata=counts,
                    hovertemplate=(
                        "%{x}<br>90th IV %{y:.2f}%<br>Sessions %{customdata}<extra></extra>"
                    ),
                )
            )
            fig.add_trace(
                go.Scatter(
                    x=x_labels,
                    y=median,
                    mode="lines",
                    line={"color": "#80b6af", "width": 1.5, "dash": "dash"},
                    name="Historical median",
                    hovertemplate="%{x}<br>Median IV %{y:.2f}%<extra></extra>",
                )
            )

    # --- comparison lines ---
    for i, (label, iv_by_expiry) in enumerate(comparison_curves):
        y_vals = [iv_by_expiry.get(e.isoformat()) for e in expiries]
        if not any(v is not None for v in y_vals):
            continue
        color = _COMPARISON_COLORS[i % len(_COMPARISON_COLORS)]
        fig.add_trace(
            go.Scatter(
                x=x_labels,
                y=y_vals,
                mode="lines+markers",
                name=label,
                line={"color": color, "width": 1.5},
                marker={"size": 4},
                hovertemplate=f"{label}<br>%{{x}}<br>ATM IV: %{{y:.2f}}%<extra></extra>",
                connectgaps=False,
            )
        )

    # --- current line ---
    fig.add_trace(
        go.Scatter(
            x=x_labels,
            y=list(current_points["atm_iv"]),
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
                "%{x}<br>ATM IV: %{y:.2f}%"
                "<br>Strike: %{customdata[1]}<br>Spot: %{customdata[2]}<extra></extra>"
            ),
        )
    )

    fig.update_layout(
        title=f"{symbol} ATM IV by Expiry",
        xaxis_title="Expiry (DTE from today)",
        yaxis_title="ATM implied volatility (%)",
        template="plotly_dark",
        margin={"l": 40, "r": 20, "t": 50, "b": 100},
        legend={"orientation": "h", "y": -0.25, "yanchor": "top", "x": 0.5, "xanchor": "center"},
        xaxis={"tickangle": -35},
    )
    return fig
