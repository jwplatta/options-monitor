import pandas as pd

from options_monitor.charts.gex_single import build_gex_single_expiry_chart


def test_implied_move_draws_two_gray_bounds_around_spot() -> None:
    rows = pd.DataFrame(
        {
            "strike": [100, 100],
            "gamma": [0.02, 0.02],
            "open_interest": [10, 20],
            "contract_type": ["CALL", "PUT"],
        }
    )
    fig = build_gex_single_expiry_chart(rows, spot=100, implied_move=5)
    gray = [shape for shape in fig.layout.shapes if shape.line.color == "#a0a0a0"]
    assert [shape.x0 for shape in gray] == [95, 105]
    assert all(shape.line.dash == "dot" for shape in gray)
    no_move = build_gex_single_expiry_chart(rows, spot=100, implied_move=None)
    assert not [shape for shape in no_move.layout.shapes if shape.line.color == "#a0a0a0"]


def test_opening_and_live_bounds_can_be_shown_independently() -> None:
    rows = pd.DataFrame(
        {"strike": [100], "gamma": [0.02], "open_interest": [10], "contract_type": ["CALL"]}
    )
    both = build_gex_single_expiry_chart(rows, 100, implied_move=5, opening_bounds=(92, 108))
    assert [s.x0 for s in both.layout.shapes if s.line.color == "#a0a0a0"] == [95, 105]
    assert [s.x0 for s in both.layout.shapes if s.line.color == "#fbbf24"] == [92, 108]
    opening = build_gex_single_expiry_chart(rows, 100, opening_bounds=(92, 108))
    assert not [s for s in opening.layout.shapes if s.line.color == "#a0a0a0"]
    live = build_gex_single_expiry_chart(rows, 100, implied_move=5)
    assert not [s for s in live.layout.shapes if s.line.color == "#fbbf24"]


def test_chain_quote_time_caption_handles_mixed_times_and_missing():
    from options_monitor.tabs.gex import _chain_quote_time_caption

    frame = pd.DataFrame({"quote_at": ["2026-12-11T21:10:33Z", "2026-12-11T18:31:48Z", None]})
    assert _chain_quote_time_caption(frame) == (
        "Chain quote times: 2026-12-11 12:31:48 – 2026-12-11 15:10:33 CT; 1 missing."
    )
    assert _chain_quote_time_caption(pd.DataFrame()) == "Chain quote times unavailable."
