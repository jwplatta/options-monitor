"""GEX tab: options positioning and key levels."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import streamlit as st
from tractatus.calc.gex import (
    find_aggregate_wall_strikes,
    find_decision_zones,
    find_raw_wall_strikes,
    net_gex_by_price,
    net_gex_by_strike,
)

from options_monitor.calc.risk_reversal import RiskReversalResult, compute_risk_reversal
from options_monitor.calc.vanna_charm import (
    net_charm_by_expiry,
    net_charm_by_strike,
    net_vanna_by_strike,
)
from options_monitor.calc.vol_regime import (
    atm_straddle_mid,
    compute_atm_iv,
    implied_move_for_expiry,
)
from options_monitor.charts.gex_aggregate import build_gex_aggregate_chart
from options_monitor.charts.gex_single import build_gex_single_expiry_chart
from options_monitor.charts.skew_indicators import build_skew_indicators
from options_monitor.charts.vanna_charm import (
    build_charm_chart,
    build_charm_expiry_chart,
    build_vanna_chart,
)
from options_monitor.charts.vol_skew import build_vol_skew_chart
from options_monitor.data.atm_iv_rank import iv_rank, request_rank_history
from options_monitor.data.intraday_options import (
    find_intraday_updated_at,
    find_latest_snapshots,
    list_expirations,
)
from options_monitor.data.opening_range import load_opening_range, load_premarket_range
from options_monitor.data.options import (
    find_historical_snapshot_times,
    list_expirations_for_window_on_date,
    list_expirations_from_archive,
    list_snapshot_dates,
    list_snapshot_dates_for_expiry,
    load_historical_snapshot,
    load_latest_archived_single_expiry,
    load_latest_archived_window,
    load_options_snapshot,
    parquet_path_for_date,
)
from options_monitor.data.symbol_selector import symbol_selector

_CHICAGO = ZoneInfo("America/Chicago")
_GEX_VIEWS = [
    "GEX",
    "Vanna",
    "Charm",
]


def _to_chicago_time(ts: pd.Timestamp | date | object) -> object:
    if isinstance(ts, pd.Timestamp):
        py_ts = ts.to_pydatetime()
        return py_ts.replace(tzinfo=UTC).astimezone(_CHICAGO).replace(tzinfo=None)
    if hasattr(ts, "replace"):
        return ts.replace(tzinfo=UTC).astimezone(_CHICAGO).replace(tzinfo=None)
    return ts


def _compute_spot_and_strike_range(options_df: pd.DataFrame, range_pct: float) -> tuple[float, int]:
    spot_series = pd.to_numeric(options_df["underlying_price"], errors="coerce").dropna()
    if spot_series.empty:
        raise ValueError("No valid underlying_price in options data.")
    spot = float(spot_series.iloc[0])
    strike_range = round(spot * range_pct / 100)
    return spot, strike_range


def _show_sample_caption(sampled_at: datetime, is_archive: bool = False) -> None:
    """Show a caption with the snapshot sample datetime in Chicago time."""
    if sampled_at.tzinfo is None:
        sampled_at = sampled_at.replace(tzinfo=UTC)
    ts_ct = sampled_at.astimezone(_CHICAGO).strftime("%Y-%m-%d %H:%M:%S CT")
    st.caption(ts_ct)


def _chain_quote_time_caption(options_df: pd.DataFrame) -> str:
    """Describe the provider quote timestamps in the selected chain."""
    if "quote_at" not in options_df:
        return "Chain quote times unavailable."
    timestamps = pd.to_datetime(options_df["quote_at"], errors="coerce", utc=True).dropna()
    if timestamps.empty:
        return "Chain quote times unavailable."
    start = timestamps.min().tz_convert(_CHICAGO).strftime("%Y-%m-%d %H:%M:%S")
    end = timestamps.max().tz_convert(_CHICAGO).strftime("%Y-%m-%d %H:%M:%S")
    missing = len(options_df) - len(timestamps)
    note = f"; {missing:,} missing" if missing else ""
    return f"Chain quote times: {start} - {end} CT{note}."


def _usable_gex_rows(
    options_df: pd.DataFrame, symbol: str, deferred_warnings: list[str] | None = None
) -> pd.DataFrame:
    """Keep usable contracts, optionally collecting warnings for later display."""

    def warn(message: str) -> None:
        if deferred_warnings is None:
            st.warning(message)
        else:
            deferred_warnings.append(message)

    required = {"strike", "gamma", "volatility", "open_interest", "contract_type"}
    if not required.issubset(options_df.columns):
        warn(f"No valid {symbol} GEX contracts: required chain fields are missing.")
        return options_df.iloc[0:0].copy()

    rows = options_df.copy()
    for column in ("strike", "gamma", "volatility", "open_interest"):
        rows[column] = pd.to_numeric(rows[column], errors="coerce")
    rows["contract_type"] = rows["contract_type"].astype("string").str.upper()
    valid = (
        np.isfinite(rows["strike"])
        & (rows["strike"] > 0)
        & np.isfinite(rows["gamma"])
        & (rows["gamma"] >= 0)
        & np.isfinite(rows["volatility"])
        & (rows["volatility"] > 0)
        & np.isfinite(rows["open_interest"])
        & (rows["open_interest"] > 0)
        & rows["contract_type"].isin(["CALL", "PUT"])
    )
    rows = pd.DataFrame(rows.loc[valid].copy())
    if rows.empty:
        warn(
            f"No valid {symbol} GEX contracts in this sample. "
            "Gamma must be nonnegative, implied volatility and open interest must be positive."
        )
    elif len(rows) < len(options_df):
        warn(
            f"GEX uses {len(rows):,} of {len(options_df):,} {symbol} contracts; "
            "contracts with invalid Greeks or required fields were excluded."
        )
    return rows


def _load_window_snapshot_data(
    symbol: str,
    start_date: date,
    days_out: int,
    include_0dte: bool,
    range_pct: float,
) -> tuple[pd.DataFrame, float, int, datetime | None, bool] | None:
    snapshots = find_latest_snapshots(
        symbol,
        start_date=start_date,
        days_out=days_out,
        include_0dte=include_0dte,
    )
    if snapshots:
        all_opts = pd.concat(
            [load_options_snapshot(path) for path in snapshots.values()],
            ignore_index=True,
        )
        spot, strike_range = _compute_spot_and_strike_range(all_opts, range_pct)
        updated_at = find_intraday_updated_at(symbol)
        return all_opts, spot, strike_range, updated_at, False

    # Fallback: load from most recent archived parquet
    archived = load_latest_archived_window(
        symbol, start_date=start_date, days_out=days_out, include_0dte=include_0dte
    )
    if archived is None:
        return None
    sampled_at, frames = archived
    all_opts = pd.concat(frames.values(), ignore_index=True)
    spot, strike_range = _compute_spot_and_strike_range(all_opts, range_pct)
    return all_opts, spot, strike_range, sampled_at, True


def _load_single_expiry_snapshot_data(
    symbol: str,
    selected_exp: date,
    range_pct: float,
) -> tuple[pd.DataFrame, float, int, datetime | None, bool] | None:
    single_snapshots = find_latest_snapshots(
        symbol,
        start_date=selected_exp,
        days_out=0,
        include_0dte=True,
    )
    if single_snapshots:
        single_opts = load_options_snapshot(next(iter(single_snapshots.values())))
        updated_at = find_intraday_updated_at(symbol)
        spot, strike_range = _compute_spot_and_strike_range(single_opts, range_pct)
        return single_opts, spot, strike_range, updated_at, False
    # Fallback: load from most recent archived parquet
    result = load_latest_archived_single_expiry(symbol, selected_exp)
    if result is None:
        return None
    sampled_at, single_opts = result
    if single_opts.empty:
        return None
    spot, strike_range = _compute_spot_and_strike_range(single_opts, range_pct)
    return single_opts, spot, strike_range, sampled_at, True


def _select_single_expiry(symbol: str, today: date, key: str = "gm_expiry") -> str | None:
    available_exps_desc = sorted(
        list_expirations(symbol) or list_expirations_from_archive(symbol),
        reverse=True,
    )
    if not available_exps_desc:
        return None

    exp_options = [expiry.isoformat() for expiry in available_exps_desc]
    today_iso = today.isoformat()
    default_idx = next((i for i, exp in enumerate(exp_options) if exp == today_iso), 0)
    return str(
        st.selectbox(
            "Single expiry",
            options=exp_options,
            index=default_idx,
            key=key,
        )
    )


def _render_gex_view(
    symbol: str,
    today: date,
    include_0dte: bool,
    range_pct: float,
) -> None:
    days_out = int(
        st.radio(
            "Aggregate window",
            options=[5, 10, 20, 30],
            horizontal=True,
            key="gm_gex_days",
        )
    )
    loaded = _load_window_snapshot_data(
        symbol=symbol,
        start_date=today,
        days_out=days_out,
        include_0dte=include_0dte,
        range_pct=range_pct,
    )
    if loaded is None:
        st.warning(f"No {symbol} options snapshots found for next {days_out} days.")
        return

    all_opts, spot, strike_range, sampled_at, is_archive = loaded
    if sampled_at is not None:
        _show_sample_caption(sampled_at, is_archive)
    all_opts = _usable_gex_rows(all_opts, symbol)
    if all_opts.empty:
        return
    anchor_ts = pd.Timestamp(today)

    strike_gex = net_gex_by_strike(all_opts, spot=spot, strike_range=strike_range)

    raw_call_wall, raw_put_wall = find_raw_wall_strikes(
        all_opts, spot=spot, strike_range=strike_range
    )
    dw_call_wall, dw_put_wall = find_aggregate_wall_strikes(
        all_opts,
        spot=spot,
        strike_range=strike_range,
        method="distance_weighted_aggregate",
        anchor_date=anchor_ts,
    )
    cluster_call_wall, cluster_put_wall = find_aggregate_wall_strikes(
        all_opts,
        spot=spot,
        strike_range=strike_range,
        method="per_expiry_clustering",
        anchor_date=anchor_ts,
    )
    resistance_zones, support_zones = find_decision_zones(
        all_opts,
        spot=spot,
        strike_range=strike_range,
        anchor_date=anchor_ts,
        top_n=2,
    )

    with st.spinner("Computing GEX by price grid..."):
        price_gex = net_gex_by_price(all_opts, spot=spot, price_range=strike_range)

    fig_agg = build_gex_aggregate_chart(
        strike_gex,
        price_gex,
        spot,
        raw_call_wall=raw_call_wall,
        raw_put_wall=raw_put_wall,
        dw_call_wall=dw_call_wall,
        dw_put_wall=dw_put_wall,
        cluster_call_wall=cluster_call_wall,
        cluster_put_wall=cluster_put_wall,
        resistance_zones=resistance_zones,
        support_zones=support_zones,
        title=f"{symbol} GEX Aggregate ({days_out}d)",
    )
    st.plotly_chart(fig_agg, use_container_width=True)


def _render_gex_history_view(
    symbol: str,
    include_0dte: bool,
    range_pct: float,
) -> None:
    sample_dates = list_snapshot_dates(symbol)
    if not sample_dates:
        st.warning(f"No historical {symbol} options snapshots found.")
        return

    col_date, col_window = st.columns([2, 2])
    with col_date:
        selected_sample_date = st.date_input(
            "Sample date",
            value=sample_dates[-1],
            min_value=sample_dates[0],
            max_value=sample_dates[-1],
            key="gm_gex_history_sample_date",
        )
    with col_window:
        days_out = int(
            st.radio(
                "Aggregate window",
                options=[5, 10, 20, 30],
                horizontal=True,
                key="gm_gex_history_days",
            )
        )

    if selected_sample_date not in set(sample_dates):
        st.warning(f"No historical {symbol} snapshots found on {selected_sample_date.isoformat()}.")
        return

    expiries = list_expirations_for_window_on_date(
        symbol,
        sample_date=selected_sample_date,
        days_out=days_out,
        include_0dte=include_0dte,
    )
    if not expiries:
        st.warning(
            f"No {symbol} expirations found in the {days_out}d window on "
            f"{selected_sample_date.isoformat()}."
        )
        return

    parquet_path = parquet_path_for_date(symbol, selected_sample_date)
    if parquet_path is None:
        st.error(
            f"No parquet file for {symbol} on {selected_sample_date.isoformat()}. "
            "Compaction may not have run for this date."
        )
        return

    history_key = (
        symbol,
        selected_sample_date.isoformat(),
        days_out,
        include_0dte,
    )
    with st.spinner("Loading historical aggregate snapshots..."):
        if st.session_state.get("_gex_agg_history_key") != history_key:
            # Collect distinct snapshot times across all expiries in the window.
            all_times: set[datetime] = set()
            for expiry in expiries:
                all_times.update(find_historical_snapshot_times(expiry, parquet_path))
            replay_times = sorted(all_times)
            st.session_state["_gex_agg_history_key"] = history_key
            st.session_state["_gex_agg_history_replay_times"] = replay_times
        else:
            replay_times = st.session_state["_gex_agg_history_replay_times"]

    if not replay_times:
        st.warning(
            f"No historical {symbol} snapshots found for the selected aggregate window on "
            f"{selected_sample_date.isoformat()}."
        )
        return

    local_replay_times = [_to_chicago_time(ts) for ts in replay_times]
    slider_key = (
        symbol,
        selected_sample_date.isoformat(),
        days_out,
        include_0dte,
        len(local_replay_times),
    )
    if st.session_state.get("_gex_agg_history_slider_key") != slider_key:
        st.session_state["_gex_agg_history_slider_key"] = slider_key
        st.session_state["gm_gex_history_snapshot_time"] = local_replay_times[-1]

    if st.session_state.get("gm_gex_history_snapshot_time") not in local_replay_times:
        st.session_state["gm_gex_history_snapshot_time"] = local_replay_times[-1]

    st.select_slider(
        "Point in time (CT)",
        options=local_replay_times,
        key="gm_gex_history_snapshot_time",
        format_func=lambda ts: ts.strftime("%Y-%m-%d %H:%M:%S CT"),
    )
    selected_ts_local = st.session_state["gm_gex_history_snapshot_time"]
    replay_idx = local_replay_times.index(selected_ts_local)
    replay_time = replay_times[replay_idx]

    frames = [
        load_historical_snapshot(symbol, expiry, replay_time, parquet_path) for expiry in expiries
    ]
    frames = [f for f in frames if not f.empty]
    if not frames:
        st.warning(
            f"No {symbol} expiry snapshots were available at "
            f"{selected_ts_local.strftime('%Y-%m-%d %H:%M:%S CT')}."
        )
        return

    all_opts = pd.concat(frames, ignore_index=True)
    spot, strike_range = _compute_spot_and_strike_range(all_opts, range_pct)
    all_opts = _usable_gex_rows(all_opts, symbol)
    if all_opts.empty:
        return
    strike_gex = net_gex_by_strike(all_opts, spot=spot, strike_range=strike_range)
    snap_time = pd.Timestamp(replay_time)
    if snap_time.tzinfo is not None:
        snap_time = snap_time.tz_convert("UTC").tz_localize(None)
    with st.spinner("Computing historical GEX by price grid..."):
        price_gex = net_gex_by_price(
            all_opts,
            spot=spot,
            snap_time=snap_time,
            price_range=strike_range,
        )

    st.caption(
        f"Snapshot time: {selected_ts_local.strftime('%Y-%m-%d %H:%M:%S CT')} | "
        f"Expiries: {len(frames)}"
    )
    fig_agg = build_gex_aggregate_chart(
        strike_gex,
        price_gex,
        spot,
        title=(
            f"{symbol} GEX History ({days_out}d) "
            f"({selected_sample_date.isoformat()} {selected_ts_local.strftime('%H:%M:%S')} CT)"
        ),
    )
    st.plotly_chart(fig_agg, use_container_width=True)


@st.fragment(run_every="5s")
def _render_chain_indicators(
    symbol: str,
    expiry: date,
    sampled_at: datetime | None,
    current_iv: float | None,
    rr_result: RiskReversalResult | None,
    spot: float,
    straddle: float | None,
    daily_move: float | None,
    move_is_0dte: bool,
) -> None:
    """Render skew and ATM metrics together while rank history loads."""
    rank = None
    status = " - "
    details = "ATM IV or snapshot time unavailable."
    if sampled_at is not None and current_iv is not None:
        future = request_rank_history(symbol, sampled_at, expiry)
        if future is None:
            details = "Expiry is before the sample date."
        elif not future.done():
            status = "Loading..."
            details = "Loading up to one year of same-DTE history."
        else:
            try:
                observations = future.result()
                result = iv_rank(current_iv, [value for _, value in observations])
                if result is not None:
                    rank = result[0]
                    details = (
                        f"{len(observations)} days  -  {observations[0][0]} to "
                        f"{observations[-1][0]}  -  range {result[1]:.2f}-{result[2]:.2f}% "
                        "(includes current IV)."
                    )
                else:
                    details = "At least two historical days and a nonzero IV range are required."
            except Exception as exc:
                details = f"Could not load IV history: {exc}"
    if rr_result is not None:
        fig = build_skew_indicators(
            rr_result,
            spot=spot,
            atm_iv=current_iv,
            atm_iv_rank=rank,
            daily_move=daily_move,
            atm_straddle=straddle,
            move_is_0dte=move_is_0dte,
            rank_status=status,
        )
        st.plotly_chart(fig, width="stretch")
    else:
        st.caption("Skew metrics are unavailable for this chain.")
        cols = st.columns(4)
        cols[0].metric("ATM IV", f"{current_iv:.2f}%" if current_iv is not None else " - ")
        cols[1].metric(
            "0DTE move to 3pm (1 std dev)"
            if move_is_0dte
            else "Implied move to expiry (1 std dev)",  # noqa: E501
            f"+/-{daily_move:,.2f}" if daily_move is not None else "n/a",
        )
        cols[2].metric("ATM straddle (mid)", f"{straddle:,.2f}" if straddle is not None else " - ")
        cols[3].metric("ATM IV rank", f"{rank:.1f}%" if rank is not None else status)
    sample_local = pd.Timestamp(sampled_at) if sampled_at is not None else None
    if sample_local is not None and sample_local.tzinfo is None:
        sample_local = sample_local.tz_localize("UTC")
    dte = (expiry - sample_local.tz_convert(_CHICAGO).date()).days if sample_local else None
    if dte == 0 and sample_local is not None:
        local = sample_local.tz_convert(_CHICAGO)
        start = local.hour * 60 + (local.minute // 30) * 30
        end = start + 30
        window = (
            f"last snapshot {start // 60:02d}:{start % 60:02d}-"
            f"{(end // 60) % 24:02d}:{end % 60:02d} CT"
        )
    else:
        window = "last snapshot from 08:30-09:30 CT"
    move_details = (
        "Move to expiry: +/-spot x ATM IV x sqrt(actual time remaining / 365 days), "
        "assuming 3:00 p.m. Chicago time expiration; unavailable after expiration."
    )
    st.caption(
        f"{details} Same DTE, {window}; up to 365 calendar days. {move_details} "
        "ATM straddle is the sum of call and put bid/ask midpoints at the ATM strike."
    )


def _render_chains_view(
    symbol: str,
    selected_exp: date,
    range_pct: float,
) -> None:
    loaded = _load_single_expiry_snapshot_data(symbol, selected_exp, range_pct)
    if loaded is None:
        st.warning(f"No {symbol} options snapshots found for {selected_exp.isoformat()}.")
        return

    single_opts, spot, strike_range, sampled_at, is_archive = loaded
    st.caption(_chain_quote_time_caption(single_opts))
    gex_warnings: list[str] = []
    gex_opts = _usable_gex_rows(single_opts, symbol, deferred_warnings=gex_warnings)
    rr_result = compute_risk_reversal(single_opts)
    sample_time = sampled_at
    if "sampled_at" in single_opts:
        chain_time = pd.to_datetime(single_opts["sampled_at"], errors="coerce", utc=True).max()
        if pd.notna(chain_time):
            sample_time = chain_time.to_pydatetime()
    atm_data = single_opts.copy()
    if {"strike", "volatility", "contract_type"}.issubset(atm_data.columns):
        for column in ("strike", "volatility"):
            atm_data[column] = pd.to_numeric(atm_data[column], errors="coerce")
        atm_data = atm_data.loc[
            np.isfinite(atm_data["strike"])
            & (atm_data["strike"] > 0)
            & np.isfinite(atm_data["volatility"])
            & (atm_data["volatility"] > 0)
            & atm_data["contract_type"].astype("string").str.upper().isin(["CALL", "PUT"])
        ].reset_index(drop=True)
    atm_iv = compute_atm_iv(atm_data, spot)

    straddle = atm_straddle_mid(single_opts, spot)
    move_as_of = datetime.now(UTC)
    implied_move, move_is_0dte = implied_move_for_expiry(spot, atm_iv, move_as_of, selected_exp)
    tab_metrics, tab_charts = st.tabs(["Metrics", "Charts"])

    with tab_metrics:
        _render_chain_indicators(
            symbol,
            selected_exp,
            sample_time,
            atm_iv,
            rr_result,
            spot,
            straddle,
            implied_move,
            move_is_0dte,
        )

    with tab_charts:
        controls = st.columns(3)
        with controls[0]:
            show_live = st.toggle("Live implied range", value=True, key="chains_live_range")
        with controls[1]:
            show_open = st.toggle("Opening implied range", value=False, key="chains_opening_range")
        with controls[2]:
            show_premarket = st.toggle(
                "Pre-market implied range", value=True, key="chains_premarket_range"
            )

        local_time = (
            (sample_time if sample_time.tzinfo else sample_time.replace(tzinfo=UTC))
            if sample_time is not None
            else None
        )
        sample_day = local_time.astimezone(_CHICAGO).date() if local_time is not None else None

        opening = None
        if show_open and sample_day is not None:
            pin_key = (symbol, selected_exp, sample_day)
            pinned = st.session_state.setdefault("_chains_opening_ranges", {})
            if pin_key not in pinned:
                result = load_opening_range(symbol, selected_exp, sample_day)
                if result is not None:
                    pinned[pin_key] = result
            opening = pinned.get(pin_key)

        premarket = None
        if show_premarket and sample_day is not None:
            pm_key = (symbol, selected_exp, sample_day, "premarket")
            pinned_pm = st.session_state.setdefault("_chains_premarket_ranges", {})
            if pm_key not in pinned_pm:
                result = load_premarket_range(symbol, selected_exp, sample_day)
                if result is not None:
                    pinned_pm[pm_key] = result
            premarket = pinned_pm.get(pm_key)

        if not gex_opts.empty:
            fig_single = build_gex_single_expiry_chart(
                gex_opts,
                spot=spot,
                strike_range=strike_range,
                title=f"{symbol} GEX {selected_exp}",
                implied_move=implied_move if show_live else None,
                opening_bounds=(opening[0], opening[1]) if opening is not None else None,
                premarket_bounds=(premarket[0], premarket[1]) if premarket is not None else None,
            )
            st.plotly_chart(fig_single, use_container_width=True)
            if show_live and implied_move is not None and implied_move > 0:
                st.caption("Gray dotted lines: live implied range to expiration.")
            if show_open:
                if opening is None:
                    st.caption("Opening range unavailable: no usable 8:40-8:50 a.m. CT batch.")
                else:
                    stamp = opening[2].astimezone(_CHICAGO).strftime("%Y-%m-%d %H:%M:%S")
                    st.caption(
                        f"Gold dashed lines: opening implied range; batch started {stamp} CT."
                    )
            if show_premarket:
                if premarket is None:
                    st.caption(
                        "Pre-market range unavailable: "
                        "no usable 8:00-8:20 a.m. CT batch or prior close."
                    )
                else:
                    stamp = premarket[2].astimezone(_CHICAGO).strftime("%Y-%m-%d %H:%M:%S")
                    st.caption(
                        f"Blue dash-dot lines: pre-market implied range; "
                        f"prior close +/- 1 std dev; IV from {stamp} CT."
                    )

        chain_view = st.segmented_control(
            "Chain chart",
            options=["Vol Skew", "Option Price", "Delta"],
            default="Vol Skew",
            selection_mode="single",
            key="gm_chain_view",
            label_visibility="collapsed",
        )

        if chain_view == "Vol Skew":
            fig_skew = build_vol_skew_chart(
                single_opts,
                spot=spot,
                strike_range=strike_range,
                title=f"{symbol} Vol Skew {selected_exp}",
            )
            st.plotly_chart(fig_skew, use_container_width=True)

        elif chain_view == "Option Price":
            price_series = st.radio(
                "Price series",
                options=["mark", "bid", "ask"],
                horizontal=True,
                key="gm_chain_price_series",
            )
            fig_price = build_vol_skew_chart(
                single_opts,
                spot=spot,
                strike_range=strike_range,
                title=f"{symbol} Option Price {selected_exp}",
                value_col=price_series,
                value_label="Price",
            )
            st.plotly_chart(fig_price, use_container_width=True)

        elif chain_view == "Delta":
            fig_delta = build_vol_skew_chart(
                single_opts,
                spot=spot,
                strike_range=strike_range,
                title=f"{symbol} Delta by Strike {selected_exp}",
                value_col="delta",
                value_label="Delta",
                allow_negative=True,
                abs_puts=True,
            )
            st.plotly_chart(fig_delta, use_container_width=True)

        for message in gex_warnings:
            st.warning(message)


def _render_history_view(
    symbol: str,
    selected_exp: date,
    range_pct: float,
) -> None:
    sample_dates = list_snapshot_dates_for_expiry(symbol, selected_exp)
    if not sample_dates:
        st.warning(f"No {symbol} options snapshots found for {selected_exp.isoformat()}.")
        return

    selected_sample_date = st.date_input(
        "Sample date",
        value=sample_dates[-1],
        min_value=sample_dates[0],
        max_value=sample_dates[-1],
        key="gm_history_sample_date",
    )

    if selected_sample_date not in set(sample_dates):
        st.warning(
            f"No {symbol} snapshots found on {selected_sample_date.isoformat()} for "
            f"{selected_exp.isoformat()}."
        )
        return

    parquet_path = parquet_path_for_date(symbol, selected_sample_date)
    if parquet_path is None:
        st.error(
            f"No parquet file for {symbol} on {selected_sample_date.isoformat()}. "
            "Compaction may not have run for this date."
        )
        return

    history_key = (
        symbol,
        selected_exp.isoformat(),
        selected_sample_date.isoformat(),
        range_pct,
    )
    with st.spinner("Loading historical chain snapshots..."):
        if st.session_state.get("_gex_history_key") != history_key:
            snapshot_times = find_historical_snapshot_times(selected_exp, parquet_path)
            st.session_state["_gex_history_key"] = history_key
            st.session_state["_gex_history_snapshot_times"] = snapshot_times
        else:
            snapshot_times = st.session_state["_gex_history_snapshot_times"]

    if not snapshot_times:
        st.warning(
            f"No {symbol} snapshots found on {selected_sample_date.isoformat()} for "
            f"{selected_exp.isoformat()}."
        )
        return

    local_timestamps = [_to_chicago_time(ts) for ts in snapshot_times]
    if st.session_state.get("_gex_history_slider_key") != history_key:
        st.session_state["_gex_history_slider_key"] = history_key
        st.session_state["gm_history_snapshot_time"] = local_timestamps[-1]

    snapshot_idx = len(snapshot_times) - 1
    if len(snapshot_times) > 1:
        if st.session_state.get("gm_history_snapshot_time") not in local_timestamps:
            st.session_state["gm_history_snapshot_time"] = local_timestamps[-1]
        selected_ts_local = st.select_slider(
            "Point in time (CT)",
            options=local_timestamps,
            key="gm_history_snapshot_time",
            format_func=lambda ts: ts.strftime("%Y-%m-%d %H:%M:%S CT"),
        )
        snapshot_idx = local_timestamps.index(selected_ts_local)

    selected_ts = snapshot_times[snapshot_idx]
    ts_local_obj = local_timestamps[snapshot_idx]
    assert isinstance(ts_local_obj, datetime)
    selected_ts_local = ts_local_obj
    st.caption(f"Snapshot time: {selected_ts_local.strftime('%Y-%m-%d %H:%M:%S CT')}")

    single_opts = load_historical_snapshot(symbol, selected_exp, selected_ts, parquet_path)
    spot, strike_range = _compute_spot_and_strike_range(single_opts, range_pct)
    single_opts = _usable_gex_rows(single_opts, symbol)
    if single_opts.empty:
        return
    fig_single = build_gex_single_expiry_chart(
        single_opts,
        spot=spot,
        strike_range=strike_range,
        title=(
            f"{symbol} Chain GEX History {selected_exp} "
            f"({selected_sample_date.isoformat()} {selected_ts_local.strftime('%H:%M:%S')} CT)"
        ),
    )
    st.plotly_chart(fig_single, use_container_width=True)


def _get_exercise_style(symbol: str) -> str:
    """Return 'european' for index options, 'american' for equities and ETFs."""
    from options_monitor.data.roots import available_root_details

    details = available_root_details()
    row = details[details["Option root"] == symbol]
    if row.empty:
        return "european"
    asset_class = str(row["Asset class"].iloc[0]).lower()
    return "european" if asset_class == "index" else "american"


def _render_vanna_view(
    symbol: str,
    today: date,
    include_0dte: bool,
    range_pct: float,
) -> None:
    days_out = int(
        st.radio(
            "Aggregate window",
            options=[5, 10, 20, 30],
            horizontal=True,
            key="gm_vanna_days",
        )
    )
    loaded = _load_window_snapshot_data(
        symbol=symbol,
        start_date=today,
        days_out=days_out,
        include_0dte=include_0dte,
        range_pct=range_pct,
    )
    if loaded is None:
        st.warning(f"No {symbol} options snapshots found for next {days_out} days.")
        return

    all_opts, spot, strike_range, sampled_at, is_archive = loaded
    if sampled_at is not None:
        _show_sample_caption(sampled_at, is_archive)
    all_opts = _usable_gex_rows(all_opts, symbol)
    if all_opts.empty:
        return

    exercise_style = _get_exercise_style(symbol)
    with st.spinner("Computing vanna exposure..."):
        strike_vanna = net_vanna_by_strike(
            all_opts, spot=spot, strike_range=strike_range, exercise_style=exercise_style
        )

    if strike_vanna.empty:
        st.warning("Vanna exposure could not be computed for the current snapshot.")
        return

    fig = build_vanna_chart(
        strike_vanna,
        spot=spot,
        title=f"{symbol} Vanna Exposure ({days_out}d)",
    )
    st.plotly_chart(fig, use_container_width=True)
    if exercise_style == "american":
        st.caption(
            "American-style options: vanna uses European Black-Scholes approximation. "
            "Early exercise, rates, and dividends are not yet modelled."
        )


def _render_charm_view(
    symbol: str,
    today: date,
    include_0dte: bool,
    range_pct: float,
) -> None:
    days_out = int(
        st.radio(
            "Aggregate window",
            options=[5, 10, 20, 30],
            horizontal=True,
            key="gm_charm_days",
        )
    )
    loaded = _load_window_snapshot_data(
        symbol=symbol,
        start_date=today,
        days_out=days_out,
        include_0dte=include_0dte,
        range_pct=range_pct,
    )
    if loaded is None:
        st.warning(f"No {symbol} options snapshots found for next {days_out} days.")
        return

    all_opts, spot, strike_range, sampled_at, is_archive = loaded
    if sampled_at is not None:
        _show_sample_caption(sampled_at, is_archive)
    all_opts = _usable_gex_rows(all_opts, symbol)
    if all_opts.empty:
        return

    view = st.radio(
        "View",
        options=["By Strike", "By Expiry"],
        horizontal=True,
        key="gm_charm_view",
    )

    exercise_style = _get_exercise_style(symbol)
    if view == "By Expiry":
        with st.spinner("Computing charm exposure..."):
            expiry_charm = net_charm_by_expiry(
                all_opts, spot=spot, strike_range=strike_range, exercise_style=exercise_style
            )
        if expiry_charm.empty:
            st.warning("Charm exposure could not be computed for the current snapshot.")
            return
        fig = build_charm_expiry_chart(
            expiry_charm,
            title=f"{symbol} Charm Exposure by Expiry ({days_out}d)",
        )
    else:
        with st.spinner("Computing charm exposure..."):
            strike_charm = net_charm_by_strike(
                all_opts, spot=spot, strike_range=strike_range, exercise_style=exercise_style
            )
        if strike_charm.empty:
            st.warning("Charm exposure could not be computed for the current snapshot.")
            return
        fig = build_charm_chart(
            strike_charm,
            spot=spot,
            title=f"{symbol} Charm Exposure ({days_out}d)",
        )

    st.plotly_chart(fig, use_container_width=True)
    if exercise_style == "american":
        st.caption(
            "American-style options: charm uses European Black-Scholes approximation. "
            "Early exercise, rates, and dividends are not yet modelled."
        )


def _render_active_gex_view(
    active_view: str,
    symbol: str,
    today: date,
    include_0dte: bool,
    range_pct: float,
    selected_exp_str: str | None,
) -> None:
    if active_view == "GEX":
        _render_gex_view(symbol, today, include_0dte, range_pct)
        return
    if active_view == "Vanna":
        _render_vanna_view(symbol, today, include_0dte, range_pct)
        return
    if active_view == "Charm":
        _render_charm_view(symbol, today, include_0dte, range_pct)
        return
    raise ValueError(f"Unknown GEX view: {active_view}")


def render_gex_tab() -> None:
    st.subheader("Greeks")

    @st.fragment(run_every="5m")
    def _render() -> None:
        col_ctrl, col_chart = st.columns([1, 3])

        with col_ctrl:
            include_0dte = st.toggle("Include 0DTE", value=True, key="gm_0dte")
            symbol = symbol_selector("gex")
            range_pct = float(
                st.slider(
                    "Strike range (% of spot)",
                    min_value=1,
                    max_value=25,
                    value=5,
                    step=1,
                    key="gm_range_pct",
                )
            )

        today = date.today()

        with col_chart:
            if st.session_state.get("gm_view") == "Chains":
                st.session_state["gm_view"] = "GEX"
            active_view = str(
                st.segmented_control(
                    "GEX View",
                    options=_GEX_VIEWS,
                    default="GEX",
                    selection_mode="single",
                    key="gm_view",
                    label_visibility="collapsed",
                )
            )

        with col_chart:
            _render_active_gex_view(
                active_view=active_view,
                symbol=symbol,
                today=today,
                include_0dte=include_0dte,
                range_pct=range_pct,
                selected_exp_str=None,
            )

    _render()


def render_chains_tab() -> None:
    """Render the single-expiry chains view with independent controls."""
    st.subheader("Chains")

    @st.fragment(run_every="5m")
    def _render() -> None:
        col_ctrl, col_chart = st.columns([1, 3])
        with col_ctrl:
            symbol = symbol_selector("chains")
            range_pct = float(
                st.slider(
                    "Strike range (% of spot)",
                    min_value=1,
                    max_value=25,
                    value=5,
                    step=1,
                    key="chains_range_pct",
                )
            )
            selected = _select_single_expiry(symbol, date.today(), key="chains_expiry")
        with col_chart:
            if selected is None:
                st.warning(f"No expirations available for {symbol}.")
            else:
                _render_chains_view(symbol, date.fromisoformat(selected), range_pct)

    _render()
