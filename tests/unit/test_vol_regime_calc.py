"""Tests for options_monitor.calc.vol_regime."""

from __future__ import annotations

import pandas as pd
import pytest

from options_monitor.calc.vol_regime import (
    VolRegimePoint,
    build_vol_regime_row,
    compute_atm_iv,
    percentile_rank,
)


class TestPercentileRank:
    def test_at_median(self) -> None:
        result = percentile_rank(10.0, [8.0, 9.0, 10.0, 11.0, 12.0])
        assert result is not None
        assert result == pytest.approx(60.0)  # 3 of 5 values ≤ 10

    def test_at_max(self) -> None:
        result = percentile_rank(12.0, [8.0, 9.0, 10.0, 11.0, 12.0])
        assert result is not None
        assert result == pytest.approx(100.0)

    def test_below_min(self) -> None:
        result = percentile_rank(7.0, [8.0, 9.0, 10.0, 11.0, 12.0])
        assert result is not None
        assert result == pytest.approx(0.0)

    def test_insufficient_data(self) -> None:
        assert percentile_rank(10.0, [9.0, 11.0]) is None

    def test_all_same(self) -> None:
        result = percentile_rank(5.0, [5.0, 5.0, 5.0, 5.0])
        assert result is not None
        assert result == pytest.approx(100.0)  # all ≤ current

    def test_nan_filtered(self) -> None:
        result = percentile_rank(10.0, [8.0, float("nan"), 10.0, 12.0])
        assert result is not None


class TestComputeAtmIv:
    def _make_chain(self, spot: float = 100.0) -> pd.DataFrame:
        return pd.DataFrame(
            {
                "strike": [95.0, 100.0, 105.0, 95.0, 100.0, 105.0],
                "volatility": [22.0, 20.0, 18.0, 24.0, 21.0, 19.0],
                "contract_type": ["CALL", "CALL", "CALL", "PUT", "PUT", "PUT"],
            }
        )

    def test_averages_call_put(self) -> None:
        iv = compute_atm_iv(self._make_chain(), 100.0)
        assert iv is not None
        assert iv == pytest.approx(20.5)  # avg of 20 (call) and 21 (put)

    def test_off_center_spot(self) -> None:
        iv = compute_atm_iv(self._make_chain(), 104.0)
        assert iv is not None
        # nearest strike is 105
        assert iv == pytest.approx(18.5)  # avg of 18 and 19

    def test_empty_df(self) -> None:
        assert compute_atm_iv(pd.DataFrame(), 100.0) is None

    def test_zero_spot(self) -> None:
        assert compute_atm_iv(self._make_chain(), 0.0) is None


class TestBuildVolRegimeRow:
    def test_returns_point(self) -> None:
        hist_ivs = [18.0, 19.0, 20.0, 21.0, 22.0]
        hist_rrs = [-2.0, -1.0, 0.0, 1.0, 2.0]
        result = build_vol_regime_row(20.0, 0.0, hist_ivs, hist_rrs)
        assert result is not None
        assert isinstance(result, VolRegimePoint)
        assert result.iv_rank == pytest.approx(60.0)  # 3 of 5 ≤ 20
        assert result.rr_rank == pytest.approx(60.0)  # 3 of 5 ≤ 0

    def test_insufficient_history(self) -> None:
        assert build_vol_regime_row(20.0, 0.0, [19.0], [1.0]) is None


def test_implied_daily_move_uses_annual_iv_in_percent() -> None:
    from options_monitor.calc.vol_regime import implied_daily_move

    assert implied_daily_move(100, 20) == pytest.approx(100 * 0.2 / 252**0.5)
    assert implied_daily_move(100, None) is None
    assert implied_daily_move(0, 20) is None
    assert implied_daily_move(100, float("nan")) is None


def test_zero_dte_move_scales_with_actual_time() -> None:
    from datetime import UTC, date, datetime

    from options_monitor.calc.vol_regime import implied_move_for_expiry

    expiry = date(2026, 12, 9)
    at_open, is_0dte = implied_move_for_expiry(
        100, 20, datetime(2026, 12, 9, 14, 30, tzinfo=UTC), expiry
    )
    midday, _ = implied_move_for_expiry(100, 20, datetime(2026, 12, 9, 18, 15, tzinfo=UTC), expiry)
    before_open, _ = implied_move_for_expiry(
        100, 20, datetime(2026, 12, 9, 13, 30, tzinfo=UTC), expiry
    )
    at_close, _ = implied_move_for_expiry(100, 20, datetime(2026, 12, 9, 21, 0, tzinfo=UTC), expiry)
    next_day, is_later = implied_move_for_expiry(
        100, 20, datetime(2026, 12, 9, 18, 15, tzinfo=UTC), date(2026, 12, 10)
    )
    assert is_0dte and not is_later
    assert at_open == pytest.approx(20 * (6.5 / (365 * 24)) ** 0.5)
    assert before_open == pytest.approx(20 * (7.5 / (365 * 24)) ** 0.5)
    assert midday == pytest.approx(20 * (2.75 / (365 * 24)) ** 0.5)
    assert at_close is None
    assert next_day == pytest.approx(20 * (26.75 / (365 * 24)) ** 0.5)
    assert implied_move_for_expiry(100, 20, None, expiry) == (None, False)


def test_atm_straddle_uses_bid_ask_midpoints_at_atm_iv_strike() -> None:
    from options_monitor.calc.vol_regime import atm_straddle_mid

    chain = pd.DataFrame(
        {
            "strike": [100, 100, 105, 105],
            "volatility": [20, 22, 24, 23],
            "contract_type": ["CALL", "PUT", "CALL", "PUT"],
            "bid": [3.0, 4.0, 1.0, 6.0],
            "ask": [3.2, 4.2, 1.2, 6.2],
        }
    )
    assert atm_straddle_mid(chain, 101) == pytest.approx(7.2)
    chain.loc[1, "bid"] = 0.0
    assert atm_straddle_mid(chain, 101) is None
    chain.loc[1, "bid"] = 5.0
    assert atm_straddle_mid(chain, 101) is None


def test_later_expiries_use_actual_time_until_expiry() -> None:
    from datetime import UTC, date, datetime

    from options_monitor.calc.vol_regime import implied_move_for_expiry

    as_of = datetime(2026, 12, 10, 3, 0, tzinfo=UTC)  # Dec 9, 9 p.m. Chicago
    for day, hours in [(10, 18), (11, 42), (31, 522)]:
        move, is_0dte = implied_move_for_expiry(7258.07, 26.205, as_of, date(2026, 12, day))
        assert not is_0dte
        assert move == pytest.approx(7258.07 * 0.26205 * (hours / (365 * 24)) ** 0.5)
    assert implied_move_for_expiry(100, 20, as_of, date(2026, 12, 8)) == (None, False)


def test_expiry_time_accounts_for_daylight_saving_transition() -> None:
    from datetime import UTC, date, datetime

    from options_monitor.calc.vol_regime import implied_move_for_expiry

    # 15:00 CST Saturday to 15:00 CDT Sunday is 23 elapsed hours.
    move, _ = implied_move_for_expiry(
        100, 20, datetime(2026, 3, 7, 21, tzinfo=UTC), date(2026, 3, 8)
    )
    assert move == pytest.approx(20 * (23 / (365 * 24)) ** 0.5)


def test_calendar_days_to_expiry_across_year_boundary() -> None:
    from datetime import date

    from options_monitor.utils import calendar_days_to_expiry

    assert calendar_days_to_expiry(date(2027, 1, 2), date(2026, 12, 31)) == 2
    assert calendar_days_to_expiry(date(2026, 12, 30), date(2026, 12, 31)) == -1
