"""Streamlit application for Options Monitor."""

from __future__ import annotations

import streamlit as st

from options_monitor.tabs.flow import render_flow_tab
from options_monitor.tabs.gex import render_chains_tab, render_gex_tab
from options_monitor.tabs.history import render_history_tab
from options_monitor.tabs.oi import render_oi_tab
from options_monitor.tabs.settings import render_settings_page
from options_monitor.tabs.vol import render_vol_tab

_TOP_LEVEL_TABS = ["Vol", "Greeks", "Chains", "Flow", "OI", "History", "Settings"]
_TAB_SPINNER_MSG: dict[str, str] = {
    "Vol": "Loading Vol...",
    "Greeks": "Loading Greeks...",
    "Chains": "Loading Chains...",
    "History": "Loading History...",
    "Flow": "Loading Flow...",
    "OI": "Loading Open Interest...",
}


def _render_active_dashboard_tab(active_tab: str) -> None:
    """Render only the selected top-level dashboard panel."""
    if active_tab == "Vol":
        render_vol_tab()
        return
    if active_tab == "Greeks":
        render_gex_tab()
        return
    if active_tab == "Chains":
        render_chains_tab()
        return
    if active_tab == "History":
        render_history_tab()
        return
    if active_tab == "Flow":
        render_flow_tab()
        return
    if active_tab == "OI":
        render_oi_tab()
        return
    if active_tab == "Settings":
        render_settings_page()
        return
    raise ValueError(f"Unknown dashboard tab: {active_tab}")


def render_dashboard() -> None:
    """Render the main Options Monitor dashboard."""
    st.set_page_config(
        page_title="Options Monitor",
        page_icon=":chart_with_upwards_trend:",
        layout="wide",
    )

    with st.sidebar:
        st.title("Options Monitor")
        if st.session_state.get("dashboard_tab") == "GEX":
            st.session_state["dashboard_tab"] = "Greeks"
        active_tab = str(
            st.radio(
                "Navigation",
                options=_TOP_LEVEL_TABS,
                index=0,
                key="dashboard_tab",
                label_visibility="collapsed",
            )
        )
    with st.spinner(_TAB_SPINNER_MSG.get(active_tab, "Loading...")):
        _render_active_dashboard_tab(active_tab)


if __name__ == "__main__":
    render_dashboard()
