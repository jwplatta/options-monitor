"""Tests for ATM IV term structure historical band and SQLite curve cache."""

from datetime import date
from pathlib import Path

import numpy as np
import pytest

from options_monitor.calc.atm_term_history import historical_band_term
from options_monitor.charts.atm_term import build_atm_term_chart
from options_monitor.data.atm_term_curve_store import AtmTermCurveStore


def test_historical_band_term_does_not_extrapolate_edges() -> None:
    grid = np.arange(0, 11)
    # Each curve covers DTE 2–8; grid positions 0, 1, 9, 10 should be NaN.
    curves = [[(2, base), (5, base), (8, base)] for base in [15.0, 20.0, 25.0]]
    lower, median, upper, counts = historical_band_term(curves, grid)
    assert np.isnan(lower[0]) and np.isnan(upper[0])
    assert np.isnan(lower[1]) and np.isnan(upper[1])
    assert np.isnan(lower[9]) and np.isnan(upper[9])
    assert np.isnan(lower[10]) and np.isnan(upper[10])


def test_historical_band_term_percentiles() -> None:
    grid = np.arange(0, 6)
    # Constant-IV curves at 10, 20, 30 — percentiles are analytic.
    curves = [[(0, base), (5, base)] for base in [10.0, 20.0, 30.0]]
    lower, median, upper, counts = historical_band_term(curves, grid)
    assert lower[3] == pytest.approx(12.0)
    assert median[3] == pytest.approx(20.0)
    assert upper[3] == pytest.approx(28.0)
    assert counts[3] == 3


def test_historical_band_term_requires_min_curves() -> None:
    grid = np.arange(0, 6)
    # Only 2 curves — below default min_curves=3; all percentile outputs should be NaN.
    curves = [[(0, base), (5, base)] for base in [10.0, 20.0]]
    lower, median, upper, _ = historical_band_term(curves, grid)
    assert np.all(np.isnan(lower))
    assert np.all(np.isnan(median))
    assert np.all(np.isnan(upper))


def test_historical_band_term_empty_input() -> None:
    grid = np.arange(0, 6)
    lower, median, upper, counts = historical_band_term([], grid)
    assert np.all(np.isnan(lower))
    assert counts.sum() == 0


def test_atm_term_curve_store_roundtrip(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("OPTIONS_MONITOR_CACHE_DIR", str(tmp_path / "monitor"))
    source = tmp_path / "SPX.parquet"
    source.write_bytes(b"test parquet data")
    sample_date = date(2026, 11, 20)
    points = [(0, 18.5), (5, 17.0), (10, 16.2), (30, 14.8)]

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
    points = [(0, 18.5), (30, 14.8)]

    with AtmTermCurveStore() as store:
        store.put("SPX", sample_date, source, points)

    source.write_bytes(b"updated with more bytes to change size")
    with AtmTermCurveStore() as store:
        assert store.get("SPX", sample_date) is None


def test_build_atm_term_chart_band_and_comparison() -> None:
    import pandas as pd

    grid = np.arange(0, 31)
    lower = np.full(31, 15.0)
    median = np.full(31, 20.0)
    upper = np.full(31, 25.0)
    counts = np.full(31, 30, dtype=int)

    current = pd.DataFrame(
        {
            "dte": [0, 5, 10, 30],
            "atm_iv": [18.0, 17.0, 16.0, 14.0],
            "expiry": ["2026-12-28", "2027-01-02", "2027-01-07", "2027-01-27"],
            "strike": [5900, 5900, 5900, 5900],
            "spot": [5900.0] * 4,
        }
    )
    comparison = pd.DataFrame({"dte": [0, 5, 10, 30], "atm_iv": [20.0, 19.0, 18.0, 16.0]})

    fig = build_atm_term_chart(
        current_points=current,
        comparison_curves=[("2026-12-27", comparison)],
        lower=lower,
        median=median,
        upper=upper,
        counts=counts,
        grid=grid,
        symbol="SPX",
    )

    names = [t.name for t in fig.data]
    assert "Historical 10th-90th percentile" in names
    assert "Historical median" in names
    assert "2026-12-27" in names
    assert "ATM IV (current)" in names
    # current line should be last (on top)
    assert names[-1] == "ATM IV (current)"


def test_build_atm_term_chart_no_band() -> None:
    import pandas as pd

    grid = np.arange(0, 31)
    current = pd.DataFrame(
        {
            "dte": [5, 30],
            "atm_iv": [17.0, 14.0],
            "expiry": ["2027-01-02", "2027-01-27"],
            "strike": [5900, 5900],
            "spot": [5900.0, 5900.0],
        }
    )
    fig = build_atm_term_chart(
        current_points=current,
        comparison_curves=[],
        lower=None,
        median=None,
        upper=None,
        counts=None,
        grid=grid,
        symbol="SPX",
    )
    names = [t.name for t in fig.data]
    assert "ATM IV (current)" in names
    assert "Historical 10th-90th percentile" not in names
