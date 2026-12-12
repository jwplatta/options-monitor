from datetime import UTC, date, datetime
from unittest.mock import MagicMock

import pandas as pd
import pytest

from options_monitor.calc.vol_regime import implied_move_for_expiry
from options_monitor.data import opening_range


def chain(spot=100.0, iv=20.0):
    return pd.DataFrame(
        {
            "strike": [100.0, 100.0],
            "volatility": [iv, iv],
            "contract_type": ["CALL", "PUT"],
            "underlying_price": [spot, spot],
        }
    )


def test_opening_range_uses_opening_spot_and_time():
    stamp = datetime(2026, 12, 11, 14, 40, tzinfo=UTC)
    expiry = date(2026, 12, 11)
    lower, upper, selected = opening_range.opening_range_from_chain(chain(), stamp, expiry)
    move, _ = implied_move_for_expiry(100, 20, stamp, expiry)
    assert lower == pytest.approx(100 - move)
    assert upper == pytest.approx(100 + move)
    assert selected == stamp
    assert opening_range.opening_range_from_chain(chain(iv=0), stamp, expiry) is None


def test_opening_batch_is_first_usable_after_840(monkeypatch):
    entries = [
        {"sampled_at": stamp, "uri": uri}
        for stamp, uri in [
            ("2026-12-11T14:39:59Z", "early"),
            ("2026-12-11T14:45:00Z", "later"),
            ("2026-12-11T14:40:05Z", "first"),
            ("2026-12-11T14:50:00Z", "too_late"),
        ]
    ]
    monkeypatch.setattr(opening_range, "find_series_snapshots", lambda *_: entries)
    loader = MagicMock(return_value=chain())
    monkeypatch.setattr(opening_range, "load_options_snapshot", loader)
    result = opening_range.load_opening_range.__wrapped__(
        "SPXW", date(2026, 12, 11), date(2026, 12, 11)
    )
    assert result is not None
    assert result[2] == datetime(2026, 12, 11, 14, 40, 5, tzinfo=UTC)
    loader.assert_called_once_with("first")
