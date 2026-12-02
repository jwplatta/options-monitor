from datetime import date

import numpy as np
import pandas as pd
import pytest

from options_monitor.tabs.vol.atm_term import atm_term_points


def test_atm_term_includes_today_and_30_days_and_averages_call_put() -> None:
    anchor = date(2026, 12, 1)
    frame = pd.DataFrame(
        {
            "underlying_price": [100.0] * 4,
            "strike": [99, 100, 100, 101],
            "volatility": [12, 20, 24, 30],
            "contract_type": ["CALL", "call", "PUT", "PUT"],
        }
    )
    frames = {
        date(2026, 12, 1): frame,
        date(2026, 12, 31): frame,
        date(2027, 1, 1): frame,
        date(2026, 11, 30): frame,
    }
    points = atm_term_points(frames, anchor)
    assert points["dte"].tolist() == [0, 30]
    assert points["atm_iv"].tolist() == [22.0, 22.0]
    assert points["strike"].tolist() == [100.0, 100.0]


def test_atm_term_skips_invalid_rows_and_allows_one_side() -> None:
    frame = pd.DataFrame(
        {
            "underlying_price": [100, 100, 100],
            "strike": [100, 101, 102],
            "volatility": [np.inf, "19", 18],
            "contract_type": ["CALL", "PUT", "UNKNOWN"],
        }
    )
    points = atm_term_points({date(2026, 12, 1): frame}, date(2026, 12, 1))
    assert points.iloc[0]["atm_iv"] == pytest.approx(19)
    assert points.iloc[0]["strike"] == 101
    assert atm_term_points({date(2026, 12, 1): pd.DataFrame()}, date(2026, 12, 1)).empty


def test_constant_maturity_interpolates_variance_not_volatility() -> None:
    from options_monitor.data.atm_term_history import constant_maturity

    points = pd.DataFrame({"dte": [20, 40], "atm_iv": [20.0, 40.0]})
    result = constant_maturity(points)
    assert result is not None
    assert result[0] == pytest.approx(((0.5 * 20**2 * 20 + 0.5 * 40**2 * 40) / 30) ** 0.5)
    assert result[1:] == (20, 40)
    assert constant_maturity(points.iloc[:1]) is None


def test_skew_and_fixed_strike_use_both_bracketing_expiries() -> None:
    from options_monitor.data.atm_term_history import calculate_day

    day = date(2026, 12, 1)
    frame = pd.DataFrame(
        {
            "underlying_price": [100.0] * 4,
            "strike": [95, 100, 100, 105],
            "volatility": [30.0, 20.0, 22.0, 24.0],
            "delta": [-0.3, 0.5, -0.2, 0.2],
            "contract_type": ["PUT", "CALL", "PUT", "CALL"],
        }
    )
    result = calculate_day({date(2026, 12, 21): frame, date(2027, 1, 10): frame}, day, 100.0)
    assert result is not None
    assert result["atm_iv"] == pytest.approx(21.0)
    assert result["fixed_iv"] == pytest.approx(21.0)
    assert result["put_spread"] == pytest.approx(5.0)
    no_strike = calculate_day({date(2026, 12, 21): frame, date(2027, 1, 10): frame}, day, 101.0)
    assert no_strike is not None and no_strike["fixed_iv"] is None


def test_zero_dte_uses_only_same_day_chain() -> None:
    from options_monitor.data.atm_term_history import calculate_day

    day = date(2026, 12, 1)
    frame = pd.DataFrame(
        {
            "underlying_price": [100.0, 100.0],
            "strike": [100, 100],
            "volatility": [20.0, 22.0],
            "delta": [0.5, -0.25],
            "contract_type": ["CALL", "PUT"],
        }
    )
    result = calculate_day({day: frame}, day, 100, target=0)
    assert result is not None
    assert result["atm_iv"] == pytest.approx(21.0)
    assert result["fixed_iv"] == pytest.approx(21.0)
    assert result["put_spread"] == pytest.approx(1.0)
    assert calculate_day({date(2026, 12, 2): frame}, day, None, target=0) is None


def test_first_zero_dte_sample_selection(tmp_path, monkeypatch) -> None:
    from contextlib import contextmanager

    import duckdb

    from options_monitor.data import atm_term_history

    day = date(2026, 12, 1)
    path = tmp_path / "chains.parquet"
    frame = pd.DataFrame(
        {
            "sampled_at": pd.to_datetime(
                ["2026-12-01T15:00:00Z", "2026-12-01T21:00:00Z"], utc=True
            ),
            "expiration_date": [day, day],
            "strike": [100.0, 100.0],
            "volatility": [20.0, 30.0],
            "delta": [0.5, 0.5],
            "contract_type": ["CALL", "CALL"],
            "underlying_price": [100.0, 100.0],
        }
    )
    frame.to_parquet(path)

    class Reader:
        @contextmanager
        def query_connection(self):
            with duckdb.connect() as conn:
                yield conn

    monkeypatch.setattr(atm_term_history, "CacheReader", Reader)
    result = atm_term_history._load_day(str(path), "test", day, 0)
    assert result[day]["volatility"].tolist() == [20.0]
