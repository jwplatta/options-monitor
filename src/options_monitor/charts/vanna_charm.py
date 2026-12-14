"""Vanna and charm exposure bar charts."""

from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go


def _exposure_bar_chart(
    strikes: pd.Series,
    values: pd.Series,
    value_name: str,
    spot: float,
    title: str,
    yaxis_title: str,
) -> go.Figure:
    colors = ["green" if v >= 0 else "red" for v in values]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=strikes,
            y=values,
            name=value_name,
            marker_color=colors,
            opacity=0.7,
        )
    )
    fig.add_hline(y=0, line_dash="solid", line_color="white", line_width=0.5)
    fig.add_vline(
        x=spot,
        line_dash="dash",
        line_color="white",
    )
    fig.add_annotation(
        x=spot,
        y=0.92,
        xref="x",
        yref="paper",
        text=f"Spot {spot:.0f}",
        textangle=-90,
        showarrow=False,
        font={"color": "white"},
        xanchor="left",
        yanchor="middle",
        bgcolor="rgba(0, 0, 0, 0.45)",
    )
    fig.update_layout(
        title=title,
        xaxis_title="Strike",
        xaxis={"dtick": 25},
        yaxis_title=yaxis_title,
        template="plotly_dark",
        legend={"orientation": "h", "y": 1.02},
        margin={"l": 40, "r": 20, "t": 40, "b": 40},
        bargap=0.1,
    )
    return fig


def build_vanna_chart(
    strike_vanna: pd.DataFrame,
    spot: float,
    title: str = "Vanna Exposure",
) -> go.Figure:
    """Bar chart of aggregate vanna exposure by strike.

    Args:
        strike_vanna: DataFrame with columns [strike, net_vanna].
        spot: Current underlying price.
        title: Chart title.
    """
    return _exposure_bar_chart(
        strikes=strike_vanna["strike"],
        values=strike_vanna["net_vanna"],
        value_name="Net Vanna",
        spot=spot,
        title=title,
        yaxis_title="Net Vanna Exposure",
    )


def build_charm_expiry_chart(
    expiry_charm: pd.DataFrame,
    title: str = "Charm Exposure by Expiry",
) -> go.Figure:
    """Bar chart of aggregate charm exposure by expiration date.

    Args:
        expiry_charm: DataFrame with columns [expiration_date, net_charm].
        title: Chart title.
    """
    values = expiry_charm["net_charm"]
    colors = ["green" if v >= 0 else "red" for v in values]
    labels = expiry_charm["expiration_date"].astype(str)

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=labels,
            y=values,
            name="Net Charm",
            marker_color=colors,
            opacity=0.7,
        )
    )
    fig.add_hline(y=0, line_dash="solid", line_color="white", line_width=0.5)
    fig.update_layout(
        title=title,
        xaxis_title="Expiration Date",
        yaxis_title="Net Charm Exposure",
        template="plotly_dark",
        legend={"orientation": "h", "y": 1.02},
        margin={"l": 40, "r": 20, "t": 40, "b": 40},
        bargap=0.2,
    )
    return fig


def build_charm_chart(
    strike_charm: pd.DataFrame,
    spot: float,
    title: str = "Charm Exposure",
) -> go.Figure:
    """Bar chart of aggregate charm exposure by strike.

    Args:
        strike_charm: DataFrame with columns [strike, net_charm].
        spot: Current underlying price.
        title: Chart title.
    """
    return _exposure_bar_chart(
        strikes=strike_charm["strike"],
        values=strike_charm["net_charm"],
        value_name="Net Charm",
        spot=spot,
        title=title,
        yaxis_title="Net Charm Exposure",
    )
