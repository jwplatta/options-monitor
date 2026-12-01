"""Persistent source validation for Fixed Strike bucket statistics."""

from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import pandas as pd
import pytest
from tractatus.reader import OptionSource

from options_monitor.data.fixed_strike_cache import FixedStrikeBucketStore
from options_monitor.data.sqlite_cache import cache_path
from options_monitor.tabs.vol import fixed_strike


def _stats() -> pd.DataFrame:
    index = pd.MultiIndex.from_tuples(
        [("CALL", "7-8d", "-0.01/0.01")],
        names=["contract_type", "dte_bucket", "moneyness_bucket"],
    )
    return pd.DataFrame({"iv_mean": [20.0], "iv_std": [2.5], "count": [8]}, index=index)


def test_store_persists_and_invalidates_source(tmp_path: Path) -> None:
    source = OptionSource(date(2026, 10, 15), "s3://lake/SPY.parquet", "rev1", 5)
    namespace = ("http://minio", "lake")
    db_path = tmp_path / "fixed.sqlite3"
    stats = _stats()

    with FixedStrikeBucketStore(db_path) as store:
        assert store.get("SPY", 30, 60, [source], namespace) is None
        store.put("SPY", 30, 60, [source], namespace, stats, 5)
        cached = store.get("SPY", 30, 60, [source], namespace)
        assert cached is not None
        pd.testing.assert_frame_equal(cached[0], stats)
        assert cached[1] == 5
        assert store.get("SPY", 30, 30, [source], namespace) is None
        assert store.get("QQQ", 30, 60, [source], namespace) is None

    with FixedStrikeBucketStore(db_path) as store:
        cached = store.get("SPY", 30, 60, [source], namespace)
        assert cached is not None
        pd.testing.assert_frame_equal(cached[0], stats)
        assert store.get("SPY", 30, 60, [source], ("http://other", "lake")) is None
        source = OptionSource(source.sample_date, source.uri, "rev2", source.size_bytes)
        assert store.get("SPY", 30, 60, [source], namespace) is None


def test_explicit_invalidation_removes_only_selected_parameters(tmp_path: Path) -> None:
    source = OptionSource(date(2026, 10, 15), "s3://lake/SPY.parquet", "rev1", 5)
    namespace = ("http://minio", "lake")
    with FixedStrikeBucketStore(tmp_path / "fixed.sqlite3") as store:
        store.put("SPY", 30, 60, [source], namespace, _stats(), 5)
        store.put("SPY", 30, 30, [source], namespace, _stats(), 5)
        store.delete("SPY", 30, 60)
        assert store.get("SPY", 30, 60, [source], namespace) is None
        assert store.get("SPY", 30, 30, [source], namespace) is not None


def test_cache_path_uses_monitor_cache_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPTIONS_MONITOR_CACHE_DIR", str(tmp_path / "monitor"))
    assert cache_path() == tmp_path / "monitor" / "options_monitor_cache.sqlite3"


def test_bucket_stats_hit_skips_historical_load(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = OptionSource(date(2026, 10, 15), "s3://lake/SPY.parquet", "rev1", 5)
    namespace = ("http://minio", "lake")
    reader = MagicMock()
    reader.list_option_sources.return_value = [source]
    reader.source_namespace = namespace
    monkeypatch.setattr(fixed_strike, "get_reader", lambda: reader)
    monkeypatch.setenv("OPTIONS_MONITOR_CACHE_DIR", str(tmp_path / "monitor"))
    compute = MagicMock(side_effect=AssertionError("cache hit should skip calculation"))
    monkeypatch.setattr(fixed_strike, "aggregate_bucket_stats", compute)

    with FixedStrikeBucketStore() as store:
        store.put("SPY", 30, 60, [source], namespace, _stats(), 5)
    result = fixed_strike._load_bucket_stats.__wrapped__("SPY", 30, 60)

    pd.testing.assert_frame_equal(result, _stats())
    assert result.attrs["sample_days"] == 5
    compute.assert_not_called()


def test_bucket_stats_miss_calculates_and_persists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    source = OptionSource(date(2026, 10, 15), "s3://lake/SPY.parquet", "rev1", 5)
    namespace = ("http://minio", "lake")
    reader = MagicMock()
    reader.list_option_sources.return_value = [source]
    reader.source_namespace = namespace
    monkeypatch.setattr(fixed_strike, "get_reader", lambda: reader)
    monkeypatch.setenv("OPTIONS_MONITOR_CACHE_DIR", str(tmp_path / "monitor"))
    calculated = _stats()
    compute = MagicMock(return_value=(calculated, 1))
    monkeypatch.setattr(fixed_strike, "aggregate_bucket_stats", compute)

    result = fixed_strike._load_bucket_stats.__wrapped__("SPY", 30, 60)
    pd.testing.assert_frame_equal(result, calculated)
    assert compute.call_count == 1
    assert compute.call_args.args[1] == [source.uri]

    with FixedStrikeBucketStore() as store:
        cached = store.get("SPY", 30, 60, [source], namespace)
        assert cached is not None
        pd.testing.assert_frame_equal(cached[0], calculated)


def test_fractional_strikes_keep_distinct_table_labels(monkeypatch: pytest.MonkeyPatch) -> None:
    from options_monitor.tabs.vol import fixed_strike

    iv = pd.DataFrame([[30.0, 31.0]], index=[date(2026, 10, 23)], columns=[47.5, 48.0])
    zscores = pd.DataFrame([[1.0, -1.0]], index=iv.index, columns=iv.columns)
    monkeypatch.setattr(fixed_strike.st, "dataframe", lambda styled, **_: styled.to_html())
    monkeypatch.setattr(fixed_strike.st, "markdown", lambda *_args, **_kwargs: None)

    fixed_strike._render_fsv_table(iv, spot=48.0, otm_pct=5, zscore_matrix=zscores)

    assert fixed_strike._format_strike(47.5) == "47.5"
    assert fixed_strike._format_strike(48.0) == "48"


@pytest.mark.parametrize(
    "spacing,expected",
    [
        (None, ["700", "701", "705", "710", "725", "750"]),
        (5, ["700", "705", "710", "725", "750"]),
        (10, ["700", "710", "750"]),
        (25, ["700", "725", "750"]),
    ],
)
def test_strike_spacing_filters_display(monkeypatch, spacing, expected):
    iv = pd.DataFrame(
        [[1.0] * 6], index=[date(2026, 10, 23)], columns=[700, 701, 705, 710, 725, 750]
    )
    displayed = []
    monkeypatch.setattr(
        fixed_strike.st, "dataframe", lambda styled, **_: displayed.append(styled.data)
    )
    monkeypatch.setattr(fixed_strike.st, "markdown", lambda *_args, **_kwargs: None)
    fixed_strike._render_fsv_table(iv, spot=725, otm_pct=10, strike_spacing=spacing)
    assert displayed[0].columns.tolist() == expected
