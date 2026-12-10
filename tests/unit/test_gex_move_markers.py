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
