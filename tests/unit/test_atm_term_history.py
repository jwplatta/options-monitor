"""Tests for ATM IV term structure historical band and SQLite curve cache."""

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from options_monitor.calc.atm_term_history import historical_band_by_expiry
from options_monitor.charts.atm_term import build_atm_term_chart
from options_monitor.data.atm_term_curve_store import AtmTermCurveStore


def test_historical_band_by_expiry_basic_percentiles() -> None:
    exp_a = date(2027, 1, 3)
    exp_b = date(2027, 1, 17)
    # exp_a has IVs 10, 20, 30 → p10=12, p50=20, p90=28
    histories = {exp_a: [10.0, 20.0, 30.0], exp_b: [15.0, 25.0, 35.0]}
    band = historical_band_by_expiry(histories)
    assert exp_a in band
    p10, p50, p90, count = band[exp_a]
    assert p10 == pytest.approx(12.0)
    assert p50 == pytest.approx(20.0)
    assert p90 == pytest.approx(28.0)
    assert count == 3


def test_historical_band_by_expiry_requires_min_curves() -> None:
    exp = date(2027, 1, 17)
    band = historical_band_by_expiry({exp: [10.0, 20.0]})  # only 2, default min=3
    assert exp not in band


def test_historical_band_by_expiry_empty_input() -> None:
    band = historical_band_by_expiry({})
    assert band == {}


def test_atm_term_curve_store_roundtrip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPTIONS_MONITOR_CACHE_DIR", str(tmp_path / "monitor"))
    source = tmp_path / "SPX.parquet"
    source.write_bytes(b"test parquet data")
    sample_date = date(2026, 11, 20)
    points = {"2027-01-17": 18.5, "2027-02-21": 14.8}

    with AtmTermCurveStore() as store:
        assert store.get("SPX", sample_date) is None
        store.put("SPX", sample_date, source, points)

    with AtmTermCurveStore() as store:
        result = store.get("SPX", sample_date)
        assert result == points


def test_atm_term_curve_store_invalidates_on_file_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("OPTIONS_MONITOR_CACHE_DIR", str(tmp_path / "monitor"))
    source = tmp_path / "SPX.parquet"
    source.write_bytes(b"original")
    sample_date = date(2026, 11, 20)

    with AtmTermCurveStore() as store:
        store.put("SPX", sample_date, source, {"2027-01-17": 18.5})

    source.write_bytes(b"updated with more bytes to change size")
    with AtmTermCurveStore() as store:
        assert store.get("SPX", sample_date) is None


def test_build_atm_term_chart_band_and_comparison() -> None:
    today = date(2026, 12, 29)
    exp_a = date(2027, 1, 3)
    exp_b = date(2027, 1, 17)

    current = pd.DataFrame(
        {
            "expiry": [exp_a, exp_b],
            "dte": [5, 19],
            "atm_iv": [18.0, 16.0],
            "strike": [5900, 5900],
            "spot": [5900.0, 5900.0],
        }
    )
    band = {
        exp_a: (15.0, 20.0, 25.0, 30),
        exp_b: (13.0, 17.0, 21.0, 30),
    }
    comparison = {exp_a.isoformat(): 20.0, exp_b.isoformat(): 18.0}

    fig = build_atm_term_chart(
        current_points=current,
        comparison_curves=[("2026-12-27", comparison)],
        band=band,
        today=today,
        symbol="SPX",
    )

    names = [t.name for t in fig.data]
    assert "Historical 10th-90th percentile" in names
    assert "Historical median" in names
    assert "2026-12-27" in names
    assert "ATM IV (current)" in names
    assert names[-1] == "ATM IV (current)"


def test_build_atm_term_chart_x_labels_contain_dates_and_dte() -> None:
    today = date(2026, 12, 29)
    exp = date(2027, 1, 3)  # 5 DTE
    current = pd.DataFrame(
        {"expiry": [exp], "dte": [5], "atm_iv": [18.0], "strike": [5900], "spot": [5900.0]}
    )
    fig = build_atm_term_chart(
        current_points=current,
        comparison_curves=[],
        band=None,
        today=today,
        symbol="SPX",
    )
    x_vals = list(fig.data[-1].x)
    assert len(x_vals) == 1
    assert "Jan 03" in x_vals[0]
    assert "(5)" in x_vals[0]


def test_build_atm_term_chart_no_band() -> None:
    today = date(2026, 12, 29)
    exp = date(2027, 1, 17)
    current = pd.DataFrame(
        {"expiry": [exp], "dte": [19], "atm_iv": [16.0], "strike": [5900], "spot": [5900.0]}
    )
    fig = build_atm_term_chart(
        current_points=current,
        comparison_curves=[],
        band=None,
        today=today,
        symbol="SPX",
    )
    names = [t.name for t in fig.data]
    assert "ATM IV (current)" in names
    assert "Historical 10th-90th percentile" not in names
