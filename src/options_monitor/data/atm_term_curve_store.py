"""Persistent daily ATM term structure curves cached in SQLite."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from options_monitor.data.sqlite_cache import connect_cache

# Bump to 3: invalidate any list-format entries written during initial rollout.
_CALC_VERSION = 3


def _stamp(path: Path | str) -> tuple[int, int] | None:
    if isinstance(path, str) and path.startswith("s3://"):
        return (0, 0)
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return stat.st_size, stat.st_mtime_ns


class AtmTermCurveStore:
    """One row per archived symbol/date storing {expiry_iso: atm_iv} pairs."""

    def __init__(self, path: Path | None = None) -> None:
        self._conn = connect_cache(path)

    def __enter__(self) -> AtmTermCurveStore:
        return self

    def __exit__(self, *_args: object) -> None:
        self._conn.close()

    def get(self, symbol: str, sample_date: date) -> dict[str, float] | None:
        """Return {expiry_iso: atm_iv} or None if missing/stale."""
        row = self._conn.execute(
            """SELECT source_path, source_size, source_mtime_ns, calc_version, points_json
               FROM atm_term_curves WHERE symbol=? AND sample_date=?""",
            (symbol, sample_date.isoformat()),
        ).fetchone()
        if row is None or row[3] != _CALC_VERSION or _stamp(row[0]) != (row[1], row[2]):
            return None
        return {k: float(v) for k, v in json.loads(row[4]).items()}

    def put(
        self,
        symbol: str,
        sample_date: date,
        source_path: Path | str,
        points: dict[str, float],
    ) -> None:
        """Store {expiry_iso: atm_iv} for a sample date."""
        stamp = _stamp(source_path)
        if stamp is None:
            return
        with self._conn:
            self._conn.execute(
                """INSERT INTO atm_term_curves VALUES (?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(symbol, sample_date) DO UPDATE SET
                     source_path=excluded.source_path,
                     source_size=excluded.source_size,
                     source_mtime_ns=excluded.source_mtime_ns,
                     calc_version=excluded.calc_version,
                     points_json=excluded.points_json""",
                (
                    symbol,
                    sample_date.isoformat(),
                    str(source_path),
                    *stamp,
                    _CALC_VERSION,
                    json.dumps(points),
                ),
            )
