from datetime import date

import duckdb
import pandas as pd
from tractatus.tickrake.options.queries import OptionsQueryClient

from options_monitor.calc.iv_zscore import build_bucket_stats
from options_monitor.data.fixed_strike_query import aggregate_bucket_stats


def test_aggregation_matches_existing_calculation(tmp_path):
    rows = []
    for timestamp in [
        "2026-10-15T16:10:00Z",
        "2026-10-15T16:30:00Z",
        "2026-10-15T18:30:00Z",
        "2026-10-16T15:30:00Z",
    ]:
        for expiry in ["2026-10-15", "2026-10-16", "2026-10-23", "2027-06-01"]:
            for strike in [90.0, 99.0, 100.0, 101.0, 110.0]:
                for kind in ["call", "put"]:
                    rows.append(
                        (
                            pd.Timestamp(timestamp),
                            date.fromisoformat(expiry),
                            strike,
                            kind,
                            20 + strike / 100 + len(rows) / 1000,
                            100.0,
                        )
                    )
    frame = pd.DataFrame(
        rows,
        columns=[
            "sampled_at",
            "expiration_date",
            "strike",
            "contract_type",
            "volatility",
            "underlying_price",
        ],
    )
    path = tmp_path / "data.parquet"
    frame.to_parquet(path)
    with duckdb.connect() as conn:
        original = OptionsQueryClient(conn).load_sample_window([str(path)], date(2026, 10, 15), 60)
        groups = list(original.groupby("sampled_at", sort=True))
        expected = build_bucket_stats(
            [g.reset_index(drop=True) for _, g in groups],
            [pd.Timestamp(t).to_pydatetime() for t, _ in groups],
        )
        actual, days = aggregate_bucket_stats(conn, [str(path)], date(2026, 10, 15), 60)
        ranks, _ = aggregate_bucket_stats(conn, [str(path)], date(2026, 10, 15), 60, "rank")
    expected.index = pd.MultiIndex.from_tuples(list(expected.index), names=expected.index.names)
    pd.testing.assert_frame_equal(
        actual.sort_index(),
        expected.sort_index(),
        check_index_type=False,
        check_categorical=False,
        rtol=1e-10,
        atol=1e-10,
    )
    assert days == 2
    assert ("CALL", "-1-0d", 0) in ranks.index
    assert ("CALL", "0-1d", 0) in ranks.index
    assert (ranks.iv_min <= ranks.iv_max).all()
    pd.testing.assert_series_equal(ranks["count"].sort_index(), actual["count"].sort_index())


def test_rank_keeps_nearby_moneyness_separate_from_far_wing(tmp_path):
    from options_monitor.calc.iv_zscore import moneyness_bucket

    spot = 7047.87
    rows = []
    for strike, iv in [(6650, 31.0), (6675, 30.0), (6700, 29.0), (2000, 383.0)]:
        for minute in [0, 1, 2]:
            rows.append(
                (
                    pd.Timestamp(f"2026-12-01T15:0{minute}:00Z"),
                    date(2026, 12, 4),
                    float(strike),
                    "PUT",
                    iv + minute,
                    spot,
                )
            )
    path = tmp_path / "wing.parquet"
    pd.DataFrame(
        rows,
        columns=[
            "sampled_at",
            "expiration_date",
            "strike",
            "contract_type",
            "volatility",
            "underlying_price",
        ],
    ).to_parquet(path)
    with duckdb.connect() as conn:
        stats, _ = aggregate_bucket_stats(conn, [str(path)], date(2026, 12, 1), 1, "rank")
    for strike, iv in [(6650, 31.0), (6675, 30.0), (6700, 29.0)]:
        bucket = moneyness_bucket(strike, spot)
        row = stats.loc[("PUT", "2-3d", bucket)]
        assert row.iv_min == iv
        assert row.iv_max == iv + 2
        assert row["count"] == 3
