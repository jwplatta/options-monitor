"""OI-weighted Greek scenarios for European and American contracts."""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from scipy.special import ndtr

_CT = ZoneInfo("America/Chicago")
_YEAR_SECONDS = 365.0 * 24 * 3600


def european_delta(
    s: np.ndarray,
    k: np.ndarray,
    t: np.ndarray,
    vol: np.ndarray,
    call: np.ndarray,
    r: float,
    q: float,
) -> np.ndarray:
    d1 = (np.log(s / k) + (r - q + vol**2 / 2) * t) / (vol * np.sqrt(t))
    return np.asarray(np.exp(-q * t) * (ndtr(d1) - (~call).astype(float)))


def american_delta(
    s: np.ndarray,
    k: np.ndarray,
    t: np.ndarray,
    vol: np.ndarray,
    call: np.ndarray,
    r: float,
    q: float,
    steps: int = 200,
) -> np.ndarray:
    """CRR early-exercise tree; delta comes from the first two tree nodes."""
    dt = t / steps
    u = np.exp(vol * np.sqrt(dt))
    d = 1 / u
    p = (np.exp((r - q) * dt) - d) / (u - d)
    valid = (p >= 0) & (p <= 1)
    p = np.clip(p, 0, 1)
    disc = np.exp(-r * dt)
    signs = np.where(call, 1.0, -1.0)
    levels = np.arange(steps + 1)[:, None]
    stock = s * u ** (steps - levels) * d**levels
    values = np.maximum(signs * (stock - k), 0)
    for n in range(steps - 1, 0, -1):
        stock = s * u ** (n - levels[: n + 1]) * d ** levels[: n + 1]
        values = np.maximum(signs * (stock - k), disc * (p * values[:-1] + (1 - p) * values[1:]))
    return np.where(valid, (values[0] - values[1]) / (s * (u - d)), np.nan)


def expiry_time(day: object, settlement: object) -> datetime | None:
    """Assume US regular-session cutoff; A means AM settlement and P means PM."""
    try:
        parsed = pd.Timestamp(day)  # type: ignore[arg-type]
        if pd.isna(parsed):
            return None
        code = str(settlement).upper()
        if code not in {"A", "P"}:
            return None
        return datetime.combine(parsed.date(), time(8, 30) if code == "A" else time(15), _CT)
    except (ValueError, TypeError):
        return None


def compute_exposures(
    frame: pd.DataFrame,
    spot: float,
    sampled_at: datetime,
    greek: str,
    r: float = 0.0,
    q: float = 0.0,
    steps: int = 200,
    charm_hours: int = 1,
) -> tuple[pd.DataFrame, int]:
    """Return valid contract scenarios and the count excluded; IV is percentage points."""
    if charm_hours not in (1, 24):
        raise ValueError("Charm horizon must be 1 or 24 hours")
    data = frame.copy()
    for name in ("strike", "open_interest", "gamma", "volatility", "multiplier"):
        data[name] = pd.to_numeric(data.get(name, np.nan), errors="coerce")
    for name in ("contract_type", "exercise_type", "settlement_type", "expiration_date"):
        if name not in data:
            data[name] = None
    data["contract_type"] = data["contract_type"].astype(str).str.upper()
    data["exercise_type"] = data["exercise_type"].astype(str).str.upper()
    valid = (
        np.isfinite(data["strike"])
        & (data["strike"] > 0)
        & np.isfinite(data["open_interest"])
        & (data["open_interest"] >= 0)
        & np.isfinite(data["multiplier"])
        & (data["multiplier"] > 0)
        & data["contract_type"].isin(["CALL", "PUT"])
        & pd.to_datetime(data["expiration_date"], errors="coerce").notna()
    )
    if greek == "Gamma":
        valid &= np.isfinite(data["gamma"]) & (data["gamma"] >= 0)
    else:
        valid &= (
            np.isfinite(data["volatility"])
            & (data["volatility"] > 0)
            & data["exercise_type"].isin(["A", "E"])
        )
        times = [
            expiry_time(d, s)
            for d, s in zip(data["expiration_date"], data["settlement_type"], strict=True)
        ]
        sample = pd.Timestamp(sampled_at)
        if sample.tzinfo is None:
            sample = sample.tz_localize("UTC")
        remaining = np.array(
            [
                (pd.Timestamp(t) - sample).total_seconds() / _YEAR_SECONDS if t else np.nan
                for t in times
            ]
        )
        valid &= np.isfinite(remaining) & (
            remaining > (charm_hours * 3600 / _YEAR_SECONDS if greek == "Charm" else 0)
        )
        data["_t"] = remaining
    data = data.loc[valid].copy()
    if data.empty:
        data["exposure"] = pd.Series(dtype=float)
        return data, len(frame)
    sign = np.where(data["contract_type"] == "CALL", 1.0, -1.0)
    weight = (
        sign
        * data["open_interest"].to_numpy(dtype=float)
        * data["multiplier"].to_numpy(dtype=float)
    )
    if greek == "Gamma":
        delta_change = data["gamma"].to_numpy(dtype=float) * 0.01 * spot
    else:
        s = np.full(len(data), spot)
        k = data["strike"].to_numpy(dtype=float)
        t = data["_t"].to_numpy(dtype=float)
        vol = data["volatility"].to_numpy(dtype=float) / 100
        call = (data["contract_type"] == "CALL").to_numpy(dtype=bool)
        american = (data["exercise_type"] == "A").to_numpy(dtype=bool)
        delta_change = np.full(len(data), np.nan)
        for mask, model in ((~american, european_delta), (american, american_delta)):
            indexes = np.flatnonzero(mask)
            for start in range(0, len(indexes), 512):
                ix = indexes[start : start + 512]

                def delta(tt: np.ndarray, vv: np.ndarray) -> np.ndarray:  # noqa: B023
                    if model is american_delta:  # noqa: B023
                        return american_delta(s[ix], k[ix], tt, vv, call[ix], r, q, steps)  # noqa: B023
                    return european_delta(s[ix], k[ix], tt, vv, call[ix], r, q)  # noqa: B023

                if greek == "Charm":
                    delta_change[ix] = delta(
                        t[ix] - charm_hours * 3600 / _YEAR_SECONDS, vol[ix]
                    ) - delta(t[ix], vol[ix])
                else:
                    bump = np.minimum(0.005, vol[ix] / 2)
                    delta_change[ix] = (
                        delta(t[ix], vol[ix] + bump) - delta(t[ix], vol[ix] - bump)
                    ) * (0.01 / (2 * bump))
    data["exposure"] = weight * delta_change
    data = data.loc[np.isfinite(data["exposure"])].copy()
    return data, len(frame) - len(data)
