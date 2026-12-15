"""Compact indicator row for vol skew scalar metrics."""

from __future__ import annotations

import plotly.graph_objects as go
from plotly.subplots import make_subplots

from options_monitor.calc.risk_reversal import RiskReversalResult

_GREEN = "#00c46a"
_RED = "#ef5350"
_NEUTRAL = "#b0bec5"


def build_skew_indicators(
    rr: RiskReversalResult,
    spot: float | None = None,
    title: str = "",
    atm_iv: float | None = None,
    atm_iv_rank: float | None = None,
    daily_move: float | None = None,
    atm_straddle: float | None = None,
    move_is_0dte: bool = False,
    rank_status: str = " - ",
) -> go.Figure:
    """Two-row indicator panel with skew, ATM volatility and daily move.

    Tiles (left to right):
      1. Risk Reversal value (sign-colored, number+delta mode)
      2. 25D Put IV   (red, with strike subtitle)
      3. 25D Call IV  (green, with strike subtitle)
    """
    rr_color = _GREEN if rr.rr > 0.5 else (_RED if rr.rr < -0.5 else _NEUTRAL)

    fig = make_subplots(
        rows=2,
        cols=12,
        specs=[
            [{"type": "indicator", "colspan": 4}, None, None, None] * 3,
            [{"type": "indicator", "colspan": 3}, None, None] * 4,
        ],
        horizontal_spacing=0.005,
        vertical_spacing=0.24,
    )

    # Tile 1: Risk Reversal (number + delta arrow relative to zero)
    _rr_subtitle = "<span style='font-size:0.75em'>25\u0394 Call \u2212 Put IV</span>"
    fig.add_trace(
        go.Indicator(
            mode="number+delta",
            value=rr.rr,
            title={"text": f"Risk Reversal<br>{_rr_subtitle}"},
            number={"suffix": "%", "font": {"color": rr_color}, "valueformat": ".2f"},
            delta={
                "reference": 0.0,
                "valueformat": ".2f",
                "increasing": {"color": _GREEN},
                "decreasing": {"color": _RED},
            },
        ),
        row=1,
        col=1,
    )

    # Tile 2: 25D Put IV
    fig.add_trace(
        go.Indicator(
            mode="number",
            value=rr.iv_25d_put,
            title={
                "text": (
                    f"25D Put IV<br><span style='font-size:0.75em'>K {rr.strike_25d_put:.0f}</span>"
                )
            },
            number={"suffix": "%", "font": {"color": _RED}, "valueformat": ".2f"},
        ),
        row=1,
        col=5,
    )

    # Tile 3: 25D Call IV
    fig.add_trace(
        go.Indicator(
            mode="number",
            value=rr.iv_25d_call,
            title={
                "text": (
                    f"25D Call IV<br>"
                    f"<span style='font-size:0.75em'>K {rr.strike_25d_call:.0f}</span>"
                )
            },
            number={"suffix": "%", "font": {"color": _GREEN}, "valueformat": ".2f"},
        ),
        row=1,
        col=9,
    )

    for col, label, value, prefix, suffix in (
        (1, "ATM IV", atm_iv, "", "%"),
        (
            4,
            (
                "0DTE Move to 3pm<br>"
                "<span style='font-size:0.75em'>1 std dev  -  actual time</span>"
                if move_is_0dte
                else "Implied Move to Expiry<br>"
                "<span style='font-size:0.75em'>1 std dev  -  actual time</span>"
            ),
            daily_move,
            "+/-",
            "",
        ),
        (
            7,
            "ATM Straddle<br><span style='font-size:0.75em'>bid/ask mids</span>",
            atm_straddle,
            "",
            "",
        ),
        (10, "ATM IV Rank", atm_iv_rank, "", "%"),
    ):
        fig.add_trace(
            go.Indicator(
                mode="number",
                value=value,
                title={"text": label},
                number={
                    "prefix": prefix,
                    "suffix": suffix,
                    "font": {"color": _NEUTRAL},
                    "valueformat": ".2f",
                },
            ),
            row=2,
            col=col,
        )
        if value is None:
            domain = fig.data[-1].domain
            fig.add_annotation(
                x=(domain.x[0] + domain.x[1]) / 2,
                y=(domain.y[0] + domain.y[1]) / 2,
                xref="paper",
                yref="paper",
                text=rank_status if col == 10 else " - ",
                showarrow=False,
                font={"color": _NEUTRAL, "size": 18},
            )

    fig.update_traces(title_font_size=14, number_font_size=40, selector={"type": "indicator"})
    fig.update_layout(
        template="plotly_dark",
        height=330,
        margin={"l": 20, "r": 20, "t": 60, "b": 15},
        title_text=title,
        title_font_size=11,
    )
    return fig
