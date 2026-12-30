"""Historical percentile bands for ATM IV term structure."""

from __future__ import annotations

from datetime import date

import numpy as np


def historical_band_by_expiry(
    expiry_histories: dict[date, list[float]],
    min_curves: int = 3,
) -> dict[date, tuple[float, float, float, int]]:
    """Compute 10th/50th/90th percentile IV for each expiry across historical samples.

    Args:
        expiry_histories: Maps each expiry date to a list of historical ATM IVs
            (one per past sample date that had data for that expiry).
        min_curves: Minimum number of samples required to emit percentiles.

    Returns:
        Maps each expiry to (p10, median, p90, count). Expiries with fewer than
        min_curves samples are omitted from the result.
    """
    result: dict[date, tuple[float, float, float, int]] = {}
    for expiry, ivs in expiry_histories.items():
        finite = [v for v in ivs if np.isfinite(v)]
        if len(finite) >= min_curves:
            p10, p50, p90 = np.percentile(finite, [10, 50, 90])
            result[expiry] = (float(p10), float(p50), float(p90), len(finite))
    return result
