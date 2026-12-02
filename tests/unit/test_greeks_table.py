import numpy as np
import pandas as pd

from options_monitor.tabs import greeks


def test_exposure_table_sorts_and_styles_missing_and_signed_values(monkeypatch) -> None:
    displayed = []
    monkeypatch.setattr(greeks.st, "dataframe", lambda styled, **kwargs: displayed.append(styled))
    matrix = pd.DataFrame(
        {"2026-12-01": [10.0, -20.0], "2026-12-02": [np.nan, 0.0]}, index=[100.0, 105.0]
    )
    greeks._render_exposure_table(matrix)
    styled = displayed[0]
    assert list(styled.data.index) == ["105", "100"]
    assert styled.data.loc["100", "2026-12-02"] == ""
    assert styled.data.loc["105", "2026-12-01"] == "-20"
    html = styled.to_html()
    assert "background-color: rgb(150, 13, 13)" in html
    assert "background-color: rgb(18, 80, 44)" in html
