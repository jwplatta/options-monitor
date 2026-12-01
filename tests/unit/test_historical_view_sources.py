"""OI and Fixed Strike request historical data for their chosen lookback."""

from datetime import datetime, timedelta
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

import pandas as pd

from options_monitor.tabs import oi

_CHICAGO = ZoneInfo("America/Chicago")


def test_oi_historical_range(monkeypatch) -> None:
    loader = MagicMock(return_value=pd.DataFrame())
    monkeypatch.setattr(oi, "load_latest_historical_sample_per_date", loader)
    assert oi._load_oi_historical_frames("SPXW", 30) == ([], [])
    today = datetime.now(_CHICAGO).date()
    loader.assert_called_once_with(
        "SPXW",
        today - timedelta(days=30),
        columns=oi._OI_HISTORICAL_COLUMNS,
    )
