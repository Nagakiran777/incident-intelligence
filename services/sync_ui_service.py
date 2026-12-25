"""Streamlit UI service for master data initialization and incremental sync."""
from __future__ import annotations

from datetime import date
from pathlib import Path

import streamlit as st

from services.config import MASTER_FILE
from services.servicenow_service import fetch_incidents
from services.storage_service import (
    default_months_range,
    get_master_status,
    last_complete_month_end,
    merge_and_save_incidents,
)


def run_sync_pipeline(start_date: date, end_date: date, master_path: Path = MASTER_FILE) -> tuple[int, int]:
    progress_bar = st.progress(0, text="Connecting to ServiceNow...")

    def _on_progress(count: int, msg: str) -> None:
        progress_bar.progress(min(90, 15 + (count // 50)), text=msg)

    fetched_df = fetch_incidents(
        start_date=start_date,
        end_date=end_date,
        progress_callback=_on_progress,
    )
    progress_bar.progress(95, text="Saving & deduplicating master workbook...")
    _, total_count = merge_and_save_incidents(fetched_df, master_path=master_path)
    progress_bar.progress(100, text="Done!")
    return len(fetched_df), total_count


def render_startup_sync_gate(master_path: Path = MASTER_FILE) -> Path:
    """Block until master file exists; show sync prompt when existing file is opened."""
    status = get_master_status(master_path)

    # 1. Master dataset does NOT exist -> First-time setup screen
    if not status["exists"]:
        st.markdown(
            '<div class="hero"><div class="eyebrow">FIRST-TIME INITIALIZATION</div>'
            "<h1>Create Master Incident Dataset</h1>"
            "<p>No master file found at <code>data/master/total_incident_data.xlsx</code>. "
            "Select the initial date range to pull from ServiceNow.</p></div>",
            unsafe_allow_html=True,
        )

        preset = st.radio(
            "Initial Retrieval Window",
            options=["Last 3 complete months (Default)", "Last 5 complete months", "Custom range"],
            horizontal=True,
        )

        if preset == "Last 5 complete months":
            default_start, default_end = default_months_range(5)
        else:
            default_start, default_end = default_months_range(3)

        c1, c2 = st.columns(2)
        with c1:
            start_date = st.date_input("From date", value=default_start, max_value=date.today())
        with c2:
            end_date = st.date_input("To date", value=default_end, min_value=start_date, max_value=date.today())

        st.info(
            f"Will retrieve incidents opened between **{start_date.strftime('%d %b %Y')}** "
            f"and **{end_date.strftime('%d %b %Y')}**."
        )

        if st.button("Retrieve & Initialize Master File", type="primary", use_container_width=True):
            try:
                fetched, total = run_sync_pipeline(start_date, end_date, master_path)
                st.cache_data.clear()
                st.success(f"Initialized master dataset with **{total:,}** incidents ({fetched:,} retrieved).")
                st.rerun()
            except Exception as exc:
                st.error(f"ServiceNow retrieval failed: {exc}")

        st.stop()

    # 2. Master dataset EXISTS -> Startup status & sync dialog
    if not st.session_state.get("sync_gate_completed", False):
        latest_period = status["latest_period"]
        latest_label = latest_period.strftime("%B %Y") if latest_period else "Unknown"
        target_label = status["target_period"].strftime("%B %Y")

        with st.container(border=True):
            st.markdown(f"### Master Dataset Sync Check (`{master_path.name}`)")

            if status["is_behind"]:
                st.warning(
                    f"Master file has **{status['record_count']:,}** records, updated up to **{latest_label}**. "
                    f"Missing data up to **{target_label}** can be retrieved now."
                )
            else:
                st.success(
                    f"Master file is up to date through **{latest_label}** (**{status['record_count']:,}** total incidents)."
                )

            options = [
                (
                    f"Sync missing complete months ({status['suggested_start'].strftime('%b %Y')} → {target_label})"
                    if status["is_behind"]
                    else f"Refresh latest complete month ({target_label})"
                ),
                "Retrieve up to now (includes current month)",
                "Custom date range",
                "Proceed with existing master data",
            ]
            choice = st.radio("Select action:", options=options, key="sync_modal_choice")

            today = date.today()
            if choice.startswith("Sync missing") or choice.startswith("Refresh latest"):
                s_start, s_end = status["suggested_start"], status["suggested_end"]
            elif choice.startswith("Retrieve up to now"):
                s_start = status["suggested_start"] if status["is_behind"] else latest_period.start_time.date()
                s_end = today
            elif choice == "Custom date range":
                col1, col2 = st.columns(2)
                with col1:
                    s_start = st.date_input("From date", value=status["suggested_start"], max_value=today, key="sync_from")
                with col2:
                    s_end = st.date_input("To date", value=last_complete_month_end(), min_value=s_start, max_value=today, key="sync_to")
            else:
                s_start, s_end = None, None

            b1, b2 = st.columns([1.4, 1])
            with b1:
                if s_start is not None and s_end is not None:
                    if st.button(
                        f"Retrieve ({s_start.strftime('%d %b %Y')} → {s_end.strftime('%d %b %Y')})",
                        type="primary",
                        use_container_width=True,
                    ):
                        try:
                            fetched, total = run_sync_pipeline(s_start, s_end, master_path)
                            st.session_state["sync_gate_completed"] = True
                            st.cache_data.clear()
                            st.success(f"Retrieved {fetched:,} records. Master total: {total:,}.")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"Sync failed: {exc}")
            with b2:
                if st.button("Continue to Dashboard", use_container_width=True):
                    st.session_state["sync_gate_completed"] = True
                    st.rerun()

    return master_path