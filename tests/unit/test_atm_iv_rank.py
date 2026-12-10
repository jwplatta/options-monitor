from contextlib import contextmanager
from datetime import UTC, date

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
    assert atm_iv_rank._daily_atm_iv(str(path), "r1", day, 0, 9 * 60) == pytest.approx(21)
    assert atm_iv_rank._daily_atm_iv(str(path), "r1", day, 1, 8 * 60 + 30) == pytest.approx(90)
    assert atm_iv_rank._daily_atm_iv(str(path), "r1", day, 0, 8 * 60) is None


def test_skew_panel_includes_atm_and_rank_while_loading() -> None:
    from options_monitor.calc.risk_reversal import RiskReversalResult
    from options_monitor.charts.skew_indicators import build_skew_indicators

    rr = RiskReversalResult(1.0, 21.0, 20.0, 100.0, 95.0)
    pending = build_skew_indicators(rr, atm_iv=20.0, daily_move=1.26, rank_status="Loading…")
    assert len(pending.data) == 7
    assert pending.data[3].value == 20.0
    assert pending.data[4].value == pytest.approx(1.26)
    assert pending.data[6].value is None
    assert any(annotation.text == "Loading…" for annotation in pending.layout.annotations)
    ready = build_skew_indicators(rr, atm_iv=20.0, atm_iv_rank=70.8)
    assert ready.data[6].value == pytest.approx(70.8)
    assert pending.data[3].domain.y == pending.data[4].domain.y
    assert pending.data[3].domain.x[1] <= pending.data[4].domain.x[0]


def test_window_uses_last_sample_and_excludes_next_interval(tmp_path, monkeypatch) -> None:
    path = tmp_path / "windows.parquet"
    day = date(2026, 12, 1)
    times = pd.to_datetime(
        ["2026-12-01T14:35:00Z", "2026-12-01T15:29:00Z", "2026-12-01T15:30:00Z"], utc=True
    )
    frame = pd.DataFrame(
        {
            "sampled_at": list(times) * 2,
            "expiration_date": [day] * 3 + [date(2026, 12, 2)] * 3,
            "strike": [100.0] * 6,
            "volatility": [10.0, 20.0, 30.0] * 2,
            "contract_type": ["CALL"] * 6,
            "underlying_price": [100.0] * 6,
        }
    )
    frame.to_parquet(path)

    class Reader:
        @contextmanager
        def query_connection(self):
            with duckdb.connect() as conn:
                yield conn

    monkeypatch.setattr(atm_iv_rank, "CacheReader", Reader)
    assert atm_iv_rank._daily_atm_iv(str(path), "r1", day, 0, 9 * 60) == 20
    assert atm_iv_rank._daily_atm_iv(str(path), "r1", day, 0, 9 * 60 + 30) == 30
    assert atm_iv_rank._daily_atm_iv(str(path), "r1", day, 1, 8 * 60 + 30) == 20


def test_observation_cache_persists_and_invalidates_revision(tmp_path) -> None:
    path = tmp_path / "rank.sqlite"
    day = date(2026, 12, 1)
    cache = atm_iv_rank._ObservationCache(path)
    cache.put("ns", "SPXW", day, 0, 570, "s3://bucket/day", "v1", 23.5)
    cache.put("ns", "SPXW", day, 1, 510, "s3://bucket/day", "v1", None)
    cache.close()
    reopened = atm_iv_rank._ObservationCache(path)
    try:
        assert reopened.get("ns", "SPXW", day, 0, 570, "s3://bucket/day", "v1") == (True, 23.5)
        assert reopened.get("ns", "SPXW", day, 1, 510, "s3://bucket/day", "v1") == (True, None)
        assert reopened.get("ns", "SPXW", day, 0, 570, "s3://bucket/day", "v2") == (False, None)
        assert reopened.get("other", "SPXW", day, 0, 570, "s3://bucket/day", "v1") == (False, None)
    finally:
        reopened.close()


def test_requested_window_depends_on_dte(monkeypatch) -> None:
    from datetime import datetime

    requests = []

    class Jobs:
        def request(self, symbol, anchor, dte, minute):
            requests.append((symbol, anchor, dte, minute))
            return None

    monkeypatch.setattr(atm_iv_rank, "_jobs", lambda: Jobs())
    sample = datetime(2026, 12, 1, 16, 44, tzinfo=UTC)  # 10:44 CT
    atm_iv_rank.request_rank_history("SPXW", sample, date(2026, 12, 1))
    atm_iv_rank.request_rank_history("SPXW", sample, date(2026, 12, 2))
    assert requests == [("SPXW", date(2026, 12, 1), 0, 630), ("SPXW", date(2026, 12, 1), 1, 510)]


def test_skew_panel_labels_zero_dte_move_as_remaining_session() -> None:
    from options_monitor.calc.risk_reversal import RiskReversalResult
    from options_monitor.charts.skew_indicators import build_skew_indicators

    rr = RiskReversalResult(1.0, 21.0, 20.0, 100.0, 95.0)
    fig = build_skew_indicators(rr, atm_iv=20, daily_move=0.8, move_is_0dte=True)
    assert "Move to 3pm" in fig.data[4].title.text
    assert "remaining session" in fig.data[4].title.text
    assert fig.data[4].value == pytest.approx(0.8)


def test_skew_panel_labels_daily_move_as_one_day_not_to_expiry() -> None:
    from options_monitor.calc.risk_reversal import RiskReversalResult
    from options_monitor.charts.skew_indicators import build_skew_indicators

    rr = RiskReversalResult(1.0, 21.0, 20.0, 100.0, 95.0)
    fig = build_skew_indicators(rr, atm_iv=20, daily_move=1.26)
    assert "1-Day Implied Move" in fig.data[4].title.text
    assert "not to expiry" in fig.data[4].title.text
