from datetime import UTC, datetime

import numpy as np
import pandas as pd
import pytest
from scipy.stats import norm

from options_monitor.calc.greeks import american_delta, compute_exposures, european_delta


def test_european_charm_matches_annual_formula() -> None:
    s, k, t, vol = 100.0, 105.0, 30 / 365, 0.2
    d1 = (np.log(s / k) + 0.5 * vol**2 * t) / (vol * np.sqrt(t))
    d2 = d1 - vol * np.sqrt(t)
    charm = -norm.pdf(d1) * (-d2 * vol * np.sqrt(t)) / (2 * t * vol * np.sqrt(t))
    args = (np.array([s]), np.array([k]), np.array([t]), np.array([vol]))
    call = np.array([True])
    dt = 1e-7
    change = european_delta(args[0], args[1], args[2] - dt, args[3], call, 0, 0)
    change -= european_delta(*args, call, 0, 0)
    assert change[0] / dt == pytest.approx(charm, rel=1e-5)


def test_american_put_accounts_for_early_exercise_and_converges() -> None:
    s, k = np.array([80.0]), np.array([100.0])
    t, vol, call = np.array([0.25]), np.array([0.2]), np.array([False])
    eu = european_delta(s, k, t, vol, call, 0.08, 0.0)
    a = american_delta(s, k, t, vol, call, 0.08, 0.0, 400)
    b = american_delta(s, k, t, vol, call, 0.08, 0.0, 800)
    assert a[0] < eu[0] - 0.01
    assert a[0] == pytest.approx(b[0], abs=0.003)


def test_gamma_sign_multiplier_and_one_percent() -> None:
    df = pd.DataFrame(
        {
            "strike": [100, 100],
            "expiration_date": ["2026-12-02"] * 2,
            "contract_type": ["CALL", "PUT"],
            "open_interest": [20, 10],
            "gamma": [0.02, 0.02],
            "multiplier": [100, 100],
        }
    )
    out, excluded = compute_exposures(df, 100, datetime(2026, 12, 1, tzinfo=UTC), "Gamma")
    assert excluded == 0
    assert out["exposure"].sum() == pytest.approx(20.0)
    assert out["exposure"].sum() * 100 == pytest.approx(2000.0)


def test_charm_excludes_contract_with_under_hour_remaining() -> None:
    df = pd.DataFrame(
        {
            "strike": [100],
            "expiration_date": ["2026-12-01"],
            "contract_type": ["CALL"],
            "open_interest": [1],
            "multiplier": [100],
            "volatility": [20],
            "exercise_type": ["E"],
            "settlement_type": ["P"],
        }
    )
    out, excluded = compute_exposures(df, 100, datetime(2026, 12, 1, 20, 30, tzinfo=UTC), "Charm")
    assert out.empty
    assert excluded == 1


def test_european_charm_and_vanna_use_signed_open_interest() -> None:
    df = pd.DataFrame(
        {
            "strike": [100, 100],
            "expiration_date": ["2026-12-10"] * 2,
            "contract_type": ["CALL", "PUT"],
            "open_interest": [2, 1],
            "multiplier": [100, 100],
            "volatility": [20, 20],
            "exercise_type": ["E", "E"],
            "settlement_type": ["P", "P"],
        }
    )
    sample = datetime(2026, 12, 1, 16, tzinfo=UTC)
    for greek in ("Charm", "Vanna"):
        out, excluded = compute_exposures(df, 100, sample, greek)
        assert excluded == 0
        assert np.isfinite(out["exposure"]).all()
        assert out["exposure"].iloc[0] == pytest.approx(-2 * out["exposure"].iloc[1])


@pytest.mark.parametrize("exercise", ["E", "A"])
def test_charm_horizon_calculates_finite_delta_change(exercise: str) -> None:
    df = pd.DataFrame(
        {
            "strike": [105],
            "expiration_date": ["2026-12-10"],
            "contract_type": ["PUT"],
            "open_interest": [1],
            "multiplier": [100],
            "volatility": [20],
            "exercise_type": [exercise],
            "settlement_type": ["P"],
        }
    )
    sample = datetime(2026, 12, 1, 16, tzinfo=UTC)
    hour, _ = compute_exposures(df, 100, sample, "Charm", charm_hours=1)
    day, _ = compute_exposures(df, 100, sample, "Charm", charm_hours=24)
    assert len(hour) == len(day) == 1
    assert abs(day["exposure"].iloc[0]) > abs(hour["exposure"].iloc[0]) * 5


def test_daily_charm_excludes_contracts_with_less_than_one_day() -> None:
    df = pd.DataFrame(
        {
            "strike": [100, 100],
            "expiration_date": ["2026-12-01", "2026-12-03"],
            "contract_type": ["CALL", "CALL"],
            "open_interest": [1, 1],
            "multiplier": [100, 100],
            "volatility": [20, 20],
            "exercise_type": ["E", "E"],
            "settlement_type": ["P", "P"],
        }
    )
    sample = datetime(2026, 12, 1, 16, tzinfo=UTC)
    hourly, hourly_excluded = compute_exposures(df, 100, sample, "Charm", charm_hours=1)
    daily, daily_excluded = compute_exposures(df, 100, sample, "Charm", charm_hours=24)
    assert len(hourly) == 2 and hourly_excluded == 0
    assert len(daily) == 1 and daily_excluded == 1
    assert daily.iloc[0]["expiration_date"] == "2026-12-03"
