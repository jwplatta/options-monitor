"""Historical percentile bands for ATM IV term structure."""

from __future__ import annotations

import numpy as np


def historical_band_term(
    curves: list[list[tuple[int, float]]],
    grid: np.ndarray,
    min_curves: int = 3,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Interpolate each daily ATM term curve onto a DTE grid; compute percentile bands.

    Args:
        curves: Each element is a list of (dte, atm_iv) pairs for one historical day.
        grid: 1-D DTE values to interpolate onto, e.g. np.arange(0, 31).
        min_curves: Minimum number of valid curves needed to emit a percentile.

    Returns:
        (lower, median, upper, counts) — arrays of length len(grid).
        Positions with fewer than min_curves observations are NaN.
    """
    rows: list[np.ndarray] = []
    for points in curves:
        if len(points) < 2:
            continue
        x, y = np.array(sorted(points), dtype=float).T
        if len(np.unique(x)) < 2:
            continue
        interpolated = np.interp(grid.astype(float), x, y)
        interpolated[(grid < x[0]) | (grid > x[-1])] = np.nan
        rows.append(interpolated)

    lower = np.full(len(grid), np.nan)
    median = np.full(len(grid), np.nan)
    upper = np.full(len(grid), np.nan)
    counts = np.zeros(len(grid), dtype=int)

    if not rows:
        return lower, median, upper, counts

    matrix = np.vstack(rows)
    for i in range(len(grid)):
        values = matrix[:, i]
        values = values[np.isfinite(values)]
        counts[i] = len(values)
        if len(values) >= min_curves:
            lower[i], median[i], upper[i] = np.percentile(values, [10, 50, 90])

    return lower, median, upper, counts
