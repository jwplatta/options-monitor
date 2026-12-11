from datetime import UTC, date, datetime
from types import SimpleNamespace
from unittest.mock import MagicMock

import duckdb
import pandas as pd

from options_monitor.data import fixed_strike_previous as previous


def test_previous_day_time_matched_median_and_otm_matching(tmp_path, monkeypatch):
    path = tmp_path / "history.parquet"
    pd.DataFrame(
        [
            ("2026-12-04T15:24:00Z", "2026-12-11", 99.0, "PUT", 15.0),
            ("2026-12-04T15:29:00Z", "2026-12-11", 99.0, "PUT", 17.0),
            ("2026-12-04T15:29:00Z", "2026-12-11", 99.0, "CALL", 70.0),
            ("2026-12-04T15:29:00Z", "2026-12-11", 101.0, "CALL", 20.0),
            ("2026-12-04T15:35:00Z", "2026-12-11", 99.0, "PUT", 99.0),
        ],
        columns=["sampled_at", "expiration_date", "strike", "contract_type", "volatility"],
    ).assign(quote_at=lambda df: df.sampled_at).to_parquet(path)
    reader = MagicMock()
    reader.list_option_sources.return_value = [
        SimpleNamespace(sample_date=date(2026, 12, 4), uri=str(path))
    ]
    reader.query_connection.side_effect = duckdb.connect
    monkeypatch.setattr(previous, "get_reader", lambda: reader)
    frame, day = previous.load_previous_iv.__wrapped__(
        "SPXW",
        date(2026, 12, 7),
        ((date(2026, 12, 11), datetime(2026, 12, 7, 15, 29, tzinfo=UTC)),),
    )
    result = previous.previous_iv_matrix(frame, "OTM", 100.0)
    assert day == date(2026, 12, 4)
    assert result.loc[date(2026, 12, 11), 99.0] == 16
    assert result.loc[date(2026, 12, 11), 101.0] == 20
    assert reader.list_option_sources.call_args.args[2] == date(2026, 12, 6)


def test_no_previous_source(monkeypatch):
    reader = MagicMock()
    reader.list_option_sources.return_value = []
    monkeypatch.setattr(previous, "get_reader", lambda: reader)
    frame, day = previous.load_previous_iv.__wrapped__(
        "SPXW",
        date(2026, 12, 7),
        ((date(2026, 12, 11), datetime(2026, 12, 7, 15, 29, tzinfo=UTC)),),
    )
    assert frame.empty and day is None


def test_current_sample_excludes_after_close():
    from options_monitor.tabs.vol.fixed_strike import _select_regular_hours_snapshots

    entries = [
        {"expiration_date": "2026-12-11", "sampled_at": timestamp, "uri": uri}
        for timestamp, uri in [
            ("2026-12-10T20:59:00Z", "before"),
            ("2026-12-10T21:00:00Z", "close"),
            ("2026-12-10T21:10:00Z", "after"),
        ]
    ]
    assert _select_regular_hours_snapshots(entries, date(2026, 12, 10)) == {
        date(2026, 12, 11): "close"
    }


def test_current_median_uses_trailing_window_and_contract_type(monkeypatch):
    from options_monitor.tabs.vol import fixed_strike

    expiry = date(2026, 12, 11)
    end = datetime(2026, 12, 10, 21, 0, tzinfo=UTC)
    entries = [
        {"expiration_date": str(expiry), "sampled_at": timestamp, "uri": uri}
        for timestamp, uri in [
            ("2026-12-10T20:44:59Z", "too_early"),
            ("2026-12-10T20:55:00Z", "first"),
            ("2026-12-10T20:59:00Z", "second"),
            ("2026-12-10T21:00:01Z", "after"),
        ]
    ]
    values = {"too_early": 100.0, "first": 20.0, "second": 24.0, "after": 100.0}
    quote_times = {
        "too_early": "2026-12-10T20:44:59Z",
        "first": "2026-12-10T20:55:00Z",
        "second": "2026-12-10T20:59:00Z",
        "after": "2026-12-10T21:00:01Z",
    }

    def load(uri):
        return pd.DataFrame(
            {
                "strike": [7000.0, 7000.0],
                "contract_type": ["PUT", "CALL"],
                "volatility": [values[uri], values[uri] + 10],
                "quote_at": [quote_times[uri], quote_times[uri]],
            }
        )

    monkeypatch.setattr(fixed_strike, "load_options_snapshot", load)
    medians = fixed_strike._current_window_medians(entries, ((expiry, end),))
    assert previous.previous_iv_matrix(medians, "PUT", 7050).loc[expiry, 7000] == 22
    assert previous.previous_iv_matrix(medians, "CALL", 7050).loc[expiry, 7000] == 32


def test_prior_batch_window_covers_sampling_drift(tmp_path, monkeypatch):
    path = tmp_path / "history.parquet"
    pd.DataFrame(
        [
            ("2026-12-04T20:49:22Z", "2026-12-11", 7000.0, "PUT", 20.0),
            ("2026-12-04T20:55:23Z", "2026-12-11", 7000.0, "PUT", 90.0),
            ("2026-12-04T20:48:23Z", "2026-12-14", 7000.0, "PUT", 30.0),
        ],
        columns=["sampled_at", "expiration_date", "strike", "contract_type", "volatility"],
    ).assign(quote_at=lambda df: df.sampled_at).to_parquet(path)
    reader = MagicMock()
    reader.list_option_sources.return_value = [
        SimpleNamespace(sample_date=date(2026, 12, 4), uri=str(path))
    ]
    reader.query_connection.side_effect = duckdb.connect
    monkeypatch.setattr(previous, "get_reader", lambda: reader)
    end = datetime(2026, 12, 7, 20, 54, 24, tzinfo=UTC)
    frame, _ = previous.load_previous_iv.__wrapped__(
        "SPXW", date(2026, 12, 7), ((date(2026, 12, 11), end), (date(2026, 12, 14), end))
    )
    assert len(frame) == 2
    assert sorted(frame["volatility"].tolist()) == [20, 30]


def test_sampled_at_not_quote_at_controls_prior_window(tmp_path, monkeypatch):
    path = tmp_path / "quotes.parquet"
    pd.DataFrame(
        [
            ("2026-12-04T20:50:00Z", "2026-12-04T20:58:00Z", 20.0),
            ("2026-12-04T20:59:00Z", "2026-12-04T21:01:00Z", 99.0),
            ("2026-12-04T20:59:30Z", "2026-12-04T20:58:00Z", 22.0),
        ],
        columns=["sampled_at", "quote_at", "volatility"],
    ).assign(expiration_date="2026-12-11", strike=7000.0, contract_type="PUT").to_parquet(path)
    reader = MagicMock()
    reader.list_option_sources.return_value = [
        SimpleNamespace(sample_date=date(2026, 12, 4), uri=str(path))
    ]
    reader.query_connection.side_effect = duckdb.connect
    monkeypatch.setattr(previous, "get_reader", lambda: reader)
    frame, _ = previous.load_previous_iv.__wrapped__(
        "SPXW",
        date(2026, 12, 7),
        ((date(2026, 12, 11), datetime(2026, 12, 7, 21, 0, tzinfo=UTC)),),
    )
    assert len(frame) == 1
    assert frame.iloc[0]["volatility"] == 22.0
    assert pd.Timestamp(frame.iloc[0]["last_sample"]) == pd.Timestamp("2026-12-04T20:59:30Z")
