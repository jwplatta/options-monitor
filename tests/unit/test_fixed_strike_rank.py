from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest
from tractatus.reader import OptionSource

from options_monitor.calc.iv_zscore import compute_zscore_matrix
from options_monitor.data.fixed_strike_cache import FixedStrikeBucketStore


@pytest.mark.parametrize(("iv", "expected"), [(5, 0), (10, 0), (20, 50), (30, 100), (40, 100)])
def test_rank_and_dte_buckets(iv, expected):
    today = date(2026, 10, 15)
    tomorrow = date(2026, 10, 16)
    frame = pd.DataFrame({"contract_type": ["CALL"], "strike": [100.0], "volatility": [iv]})
    index = pd.MultiIndex.from_tuples(
        [("CALL", "-1-0d", 0), ("CALL", "0-1d", 0)],
        names=["contract_type", "dte_bucket", "moneyness_bucket"],
    )
    stats = pd.DataFrame(
        {"iv_min": [10.0, 0.0], "iv_max": [30.0, 100.0], "count": [3, 3]}, index=index
    )
    result = compute_zscore_matrix(
        {today: frame, tomorrow: frame},
        stats,
        100,
        "CALL",
        datetime(2026, 10, 15, 10, tzinfo=ZoneInfo("America/Chicago")),
        metric="rank",
    )
    assert result.loc[today, 100] == expected
    assert result.loc[tomorrow, 100] == iv


def test_rank_cache_is_separate(tmp_path):
    source = OptionSource(date(2026, 10, 15), "s3://lake/data", "rev1", 5)
    index = pd.MultiIndex.from_tuples(
        [("CALL", "0-1d", 0)], names=["contract_type", "dte_bucket", "moneyness_bucket"]
    )
    stats = pd.DataFrame({"iv_min": [10.0], "iv_max": [30.0], "count": [3]}, index=index)
    path = tmp_path / "cache.sqlite3"
    with FixedStrikeBucketStore(path, metric="rank") as store:
        store.put("SPXW", 30, 60, [source], ("endpoint", "bucket"), stats, 1)
        pd.testing.assert_frame_equal(
            store.get("SPXW", 30, 60, [source], ("endpoint", "bucket"))[0], stats
        )
        assert store.get("SPXW", 30, 60, [source], ("other", "bucket")) is None
    with FixedStrikeBucketStore(path) as store:
        assert store.get("SPXW", 30, 60, [source], ("endpoint", "bucket")) is None


@pytest.mark.parametrize(("count", "low", "high"), [(2, 10, 30), (3, 20, 20)])
def test_rank_missing_when_history_is_insufficient(count, low, high):
    day = date(2026, 10, 15)
    frame = pd.DataFrame({"contract_type": ["CALL"], "strike": [100.0], "volatility": [20.0]})
    index = pd.MultiIndex.from_tuples(
        [("CALL", "-1-0d", 0)],
        names=["contract_type", "dte_bucket", "moneyness_bucket"],
    )
    stats = pd.DataFrame({"iv_min": [low], "iv_max": [high], "count": [count]}, index=index)
    result = compute_zscore_matrix(
        {day: frame},
        stats,
        100,
        "CALL",
        datetime(2026, 10, 15, 10, tzinfo=ZoneInfo("America/Chicago")),
        metric="rank",
    )
    assert result.empty


def test_moneyness_bins_are_relative_and_separate_wing_strikes():
    from options_monitor.calc.iv_zscore import moneyness_bucket

    spot = 7047.87
    bins = [moneyness_bucket(strike, spot) for strike in (6700, 6675, 6650)]
    assert len(set(bins)) == 3
    assert moneyness_bucket(2000, spot) not in bins
    assert moneyness_bucket(6700, spot) == moneyness_bucket(670, spot / 10)
