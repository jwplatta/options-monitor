from contextlib import contextmanager
from datetime import date

import duckdb
import pandas as pd
import pytest

from options_monitor.data import atm_iv_rank


def test_iv_rank_min_max_and_current_extremes() -> None:
    assert atm_iv_rank.iv_rank(20, [10, 30]) == (50, 10, 30)
    assert atm_iv_rank.iv_rank(40, [10, 30]) == (100, 10, 40)
    assert atm_iv_rank.iv_rank(20, [20, 20]) is None
    assert atm_iv_rank.iv_rank(20, [10]) is None


def test_daily_atm_uses_exact_dte_and_nearest_clock_time(tmp_path, monkeypatch) -> None:
    path = tmp_path / "snapshot.parquet"
    day = date(2026, 12, 1)
    frame = pd.DataFrame(
        {
            "sampled_at": pd.to_datetime(
                [
                    "2026-12-01T15:02:00Z",
                    "2026-12-01T15:02:00Z",
                    "2026-12-01T18:00:00Z",
                    "2026-12-01T15:02:00Z",
                ],
                utc=True,
            ),
            "expiration_date": ["2026-12-01", "2026-12-01", "2026-12-01", "2026-12-02"],
            "strike": [100.0] * 4,
            "volatility": [20.0, 22.0, 80.0, 90.0],
            "contract_type": ["CALL", "PUT", "CALL", "CALL"],
            "underlying_price": [100.0] * 4,
        }
    )
    frame.to_parquet(path)

    class Reader:
        @contextmanager
        def query_connection(self):
            with duckdb.connect() as conn:
                yield conn

    monkeypatch.setattr(atm_iv_rank, "CacheReader", Reader)
    atm_iv_rank._daily_atm_iv.cache_clear()
    assert atm_iv_rank._daily_atm_iv(str(path), "r1", day, 0, 9 * 60) == pytest.approx(21)
    assert atm_iv_rank._daily_atm_iv(str(path), "r1", day, 1, 9 * 60) == pytest.approx(90)
    assert atm_iv_rank._daily_atm_iv(str(path), "r1", day, 0, 8 * 60) is None


def test_skew_panel_includes_atm_and_rank_while_loading() -> None:
    from options_monitor.calc.risk_reversal import RiskReversalResult
    from options_monitor.charts.skew_indicators import build_skew_indicators

    rr = RiskReversalResult(1.0, 21.0, 20.0, 100.0, 95.0)
    pending = build_skew_indicators(rr, atm_iv=20.0, rank_status="Loading…")
    assert len(pending.data) == 5
    assert pending.data[3].value == 20.0
    assert pending.data[4].value is None
    assert any(annotation.text == "Loading…" for annotation in pending.layout.annotations)
    ready = build_skew_indicators(rr, atm_iv=20.0, atm_iv_rank=70.8)
    assert ready.data[4].value == pytest.approx(70.8)
