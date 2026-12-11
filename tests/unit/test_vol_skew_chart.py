import pandas as pd

from options_monitor.charts.vol_skew import build_vol_skew_chart


def test_open_interest_includes_itm_strikes_and_missing_metric():
    rows = []
    for strike in range(80, 122):
        for kind in ("CALL", "PUT"):
            rows.append(
                {
                    "strike": strike,
                    "contract_type": kind,
                    "open_interest": strike,
                    "volatility": None if strike == 85 else 20,
                }
            )
    fig = build_vol_skew_chart(pd.DataFrame(rows), spot=100, strike_range=20)
    calls_oi, puts_oi, calls_iv, puts_iv = fig.data
    assert list(calls_oi.x) == list(range(80, 121))
    assert list(puts_oi.x) == list(range(80, 121))
    assert list(calls_oi.y) == list(range(80, 121))
    assert 85 not in calls_iv.x
    assert 80 not in calls_iv.x
    assert 120 not in puts_iv.x


def test_open_interest_is_shown_without_valid_metric():
    frame = pd.DataFrame(
        {
            "strike": [90, 110],
            "contract_type": ["CALL", "PUT"],
            "open_interest": [23, 45],
            "volatility": [None, None],
        }
    )
    fig = build_vol_skew_chart(frame, spot=100, strike_range=20)
    assert list(fig.data[0].y) == [23]
    assert list(fig.data[1].y) == [45]
