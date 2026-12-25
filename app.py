from __future__ import annotations

import hashlib
import io
import re
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from services.config import CANONICAL_COLUMNS, DASHBOARD_REQUIRED_COLUMNS, MASTER_FILE
from services.explorer_ui_service import preload_model_in_background, render_incident_explorer
from services.fishbone_docx_service import generate_fishbone_docx
from services.resolution_service import build_recommended_prbs
from services.storage_service import (
    apply_column_mapping,
    detect_column_mapping,
    enrich_incident_dataframe,
    load_master_dataframe,
)
from services.sync_ui_service import render_startup_sync_gate

# -----------------------------------------------------------------------------
# App configuration and visual system
# -----------------------------------------------------------------------------
st.set_page_config(
    page_title="IT Incident Intelligence",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Preload SentenceTransformer model in the background at startup
preload_model_in_background()

BLUE = "#2563EB"
TEAL = "#0F766E"
AMBER = "#D97706"
RED = "#B42318"
PURPLE = "#7C3AED"
SLATE = "#64748B"
PRIORITY_ORDER = ["1 - Critical", "2 - High", "3 - Moderate", "4 - Low"]
PRIORITY_COLORS = {
    "1 - Critical": RED,
    "2 - High": "#EA580C",
    "3 - Moderate": "#D97706",
    "4 - Low": TEAL,
}
OUTCOME_COLORS = {"Fixed": TEAL, "Cancelled": AMBER, "Other / Unclassified": SLATE}

st.markdown(
    """
    <style>
      [data-testid="stMetric"] {
        background: var(--secondary-background-color);
        border: 1px solid rgba(128, 128, 128, 0.25);
        padding: .8rem .95rem;
        border-radius: 14px;
      }
      div[data-testid="stVerticalBlockBorderWrapper"] {
        border-color: rgba(128, 128, 128, 0.25);
        border-radius: 14px;
      }
      div[data-testid="stDataFrame"] {
        border: 1px solid rgba(128, 128, 128, 0.25);
        border-radius: 10px;
        overflow: hidden;
      }
      .hero {
        padding: 1.25rem 1.45rem;
        border-radius: 18px;
        background: linear-gradient(115deg, #0f172a 0%, #1d4ed8 58%, #0f766e 100%);
        color: #ffffff;
        margin-bottom: .9rem;
        border: 1px solid rgba(255, 255, 255, 0.14);
      }
      .hero h1 { margin: 0; font-size: 2rem; color: #ffffff !important; }
      .hero p { margin: .35rem 0 0 0; color: #e2e8f0 !important; font-size: .98rem; }
      .eyebrow { text-transform: uppercase; font-size: .72rem; letter-spacing: .11em; font-weight: 800; color: #93c5fd; margin-bottom: .22rem; }
      .section-title { font-weight: 800; font-size: 1.12rem; margin: .55rem 0 .1rem 0; }
      .muted { opacity: 0.78; font-size: .84rem; }
      .pill {
        display: inline-block;
        padding: .22rem .55rem;
        border-radius: 999px;
        background: rgba(37, 99, 235, 0.14);
        color: #2563eb;
        font-size: .74rem;
        font-weight: 700;
        border: 1px solid rgba(37, 99, 235, 0.4);
      }
      footer { visibility: hidden; }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_data(show_spinner="Loading master incident dataset…")
def get_cached_master_data(path_str: str, file_mtime: float) -> pd.DataFrame:
    del file_mtime
    return load_master_dataframe(Path(path_str))


@st.cache_data(show_spinner="Reading uploaded file…")
def read_raw_upload(file_bytes: bytes, file_name: str) -> pd.DataFrame:
    if file_name.casefold().endswith(".csv"):
        return pd.read_csv(io.BytesIO(file_bytes))
    excel = pd.ExcelFile(io.BytesIO(file_bytes))
    sheet = next(
        (s for s in excel.sheet_names if s.strip().casefold() == "incident data"),
        excel.sheet_names[0],
    )
    return pd.read_excel(io.BytesIO(file_bytes), sheet_name=sheet)


def safe_div(numerator: float, denominator: float) -> float:
    return (numerator / denominator) if denominator else 0.0


def style_figure(fig: go.Figure, height: int = 360) -> go.Figure:
    fig.update_layout(
        height=height,
        margin=dict(l=12, r=12, t=48, b=12),
        font=dict(family="Inter, Arial, sans-serif", size=12),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        title=dict(font=dict(size=15), x=0.01, xanchor="left"),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    fig.update_xaxes(showgrid=False, zeroline=False)
    fig.update_yaxes(showgrid=True, gridcolor="rgba(128,128,128,0.22)", zeroline=False)
    return fig


def section(title: str, subtitle: str | None = None) -> None:
    st.markdown(f'<div class="section-title">{title}</div>', unsafe_allow_html=True)
    if subtitle:
        st.markdown(f'<div class="muted">{subtitle}</div>', unsafe_allow_html=True)


def plot(fig: go.Figure, height: int | None = None) -> None:
    if height:
        fig.update_layout(height=height)
    st.plotly_chart(fig, use_container_width=True, config={"displaylogo": False, "responsive": True})


def priority_sort(values: list[str]) -> list[str]:
    values = [str(v) for v in values]
    return [v for v in PRIORITY_ORDER if v in values] + sorted(v for v in values if v not in PRIORITY_ORDER)


def time_bucket(series: pd.Series, grain: str) -> pd.Series:
    if grain == "Day":
        return series.dt.floor("D")
    if grain == "Week":
        return series.dt.to_period("W-SUN").dt.start_time
    return series.dt.to_period("M").dt.start_time


def metric_row(df: pd.DataFrame) -> None:
    priority = df["Priority"].astype(str)
    critical_high = priority.isin(["1 - Critical", "2 - High"])
    fixed_rate = (df["Resolution Outcome"] == "Fixed").mean() * 100 if len(df) else 0.0
    services = df["Service Offering"].nunique(dropna=True)
    cols = st.columns(5)
    cols[0].metric("Incidents in scope", f"{len(df):,}")
    cols[1].metric("Critical incidents", f"{(priority == '1 - Critical').sum():,}")
    cols[2].metric("High + critical", f"{critical_high.sum():,}", f"{critical_high.mean() * 100:.1f}% of scope" if len(df) else "—")
    cols[3].metric("Fixed outcome rate", f"{fixed_rate:.1f}%")
    cols[4].metric("Distinct services", f"{services:,}")


def top_counts(df: pd.DataFrame, col: str, n: int = 12) -> pd.DataFrame:
    if col not in df.columns:
        return pd.DataFrame(columns=[col, "Incidents"])
    return df[col].fillna("(Missing)").astype(str).value_counts().head(n).rename_axis(col).reset_index(name="Incidents")


def make_group_summary(df: pd.DataFrame) -> pd.DataFrame:
    columns = ["Assignment Group", "Incidents", "Fixed Rate (%)", "Critical + High"]
    if df.empty:
        return pd.DataFrame(columns=columns)
    out = df.groupby("Assignment Group", dropna=False).agg(
        Incidents=("Number", "count"),
        **{"Fixed Rate (%)": ("Resolution Outcome", lambda s: (s == "Fixed").mean() * 100)},
    ).reset_index()
    out["Critical + High"] = (
        out["Assignment Group"]
        .map(
            df.assign(_high=df["Priority"].astype(str).isin(["1 - Critical", "2 - High"]))
            .groupby("Assignment Group")["_high"]
            .sum()
        )
        .fillna(0)
        .astype(int)
    )
    return out.sort_values("Incidents", ascending=False)


def make_service_summary(df: pd.DataFrame) -> pd.DataFrame:
    columns = ["Service Offering", "Incidents", "Fixed Rate (%)", "Critical + High"]
    if df.empty:
        return pd.DataFrame(columns=columns)
    g = df.groupby("Service Offering", dropna=False).agg(
        Incidents=("Number", "count"),
        **{"Fixed Rate (%)": ("Resolution Outcome", lambda s: (s == "Fixed").mean() * 100)},
    ).reset_index()
    high = df.assign(_high=df["Priority"].astype(str).isin(["1 - Critical", "2 - High"]))
    high_counts = high.groupby("Service Offering", dropna=False)["_high"].sum().rename("Critical + High").reset_index()
    return g.merge(high_counts, on="Service Offering", how="left").sort_values("Incidents", ascending=False)


def category_crosstab(df: pd.DataFrame, row: str, col: str, normalize: bool = False) -> pd.DataFrame:
    if df.empty or row not in df.columns or col not in df.columns:
        return pd.DataFrame()
    table = pd.crosstab(df[row].fillna("(Missing)"), df[col].fillna("(Missing)"))
    if normalize:
        table = table.div(table.sum(axis=1).replace(0, np.nan), axis=0).fillna(0) * 100
    return table


def profile_table(df: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for col in CANONICAL_COLUMNS:
        s = df[col] if col in df else pd.Series(dtype=object)
        nonblank = s.notna() & s.astype(str).str.strip().ne("")
        examples = s[nonblank].astype(str).drop_duplicates().head(2).tolist()
        rows.append(
            {
                "Column": col,
                "Inferred type": str(s.dtype),
                "Non-empty": int(nonblank.sum()),
                "Missing": int((~nonblank).sum()),
                "Missing (%)": round((~nonblank).mean() * 100, 2) if len(s) else 0,
                "Unique values": int(s[nonblank].nunique()),
                "Example values": " | ".join(examples),
            }
        )
    return pd.DataFrame(rows)


def data_quality_checks(df: pd.DataFrame) -> pd.DataFrame:
    checks: list[dict[str, Any]] = []

    def add(name: str, status: str, affected: int, detail: str, severity: str = "Info") -> None:
        checks.append({"Check": name, "Status": status, "Affected records": int(affected), "Severity": severity, "Details": detail})

    id_duplicates = int(df["Number"].duplicated(keep=False).sum())
    add("Incident ID uniqueness", "Review" if id_duplicates else "Pass", id_duplicates, f"{id_duplicates} rows have a repeated incident ID." if id_duplicates else "Every incident ID is unique.", "Error" if id_duplicates else "Info")

    full_dupes = int(df.duplicated(subset=CANONICAL_COLUMNS, keep=False).sum())
    add("Exact duplicate incident rows", "Review" if full_dupes else "Pass", full_dupes, f"{full_dupes} rows are exact duplicates across canonical fields.", "Warning" if full_dupes else "Info")

    missing_cells = 0
    for col in CANONICAL_COLUMNS:
        present = df[col].notna() & df[col].astype(str).str.strip().ne("")
        missing_cells += int((~present).sum())
    add("Canonical-field completeness", "Review" if missing_cells else "Pass", missing_cells, f"{missing_cells:,} blank cells across the {len(CANONICAL_COLUMNS)} canonical fields.", "Warning" if missing_cells else "Info")

    invalid_created = int(df["Created"].isna().sum())
    invalid_closed = int(df["Closed"].isna().sum())
    add("Timestamp parsing", "Review" if invalid_created + invalid_closed else "Pass", invalid_created + invalid_closed, f"Created invalid/missing: {invalid_created}; Closed invalid/missing: {invalid_closed}.", "Error" if invalid_created + invalid_closed else "Info")

    bad_order = int((df["Created"].notna() & df["Closed"].notna() & (df["Closed"] < df["Created"])).sum())
    add("Created precedes Closed", "Review" if bad_order else "Pass", bad_order, f"{bad_order} incidents close before they were created.", "Error" if bad_order else "Info")

    return pd.DataFrame(checks)


# -----------------------------------------------------------------------------
# Stage 1 Gate: Only block globally if master file does NOT exist yet
# -----------------------------------------------------------------------------
if not MASTER_FILE.exists():
    render_startup_sync_gate(MASTER_FILE)

master_path = MASTER_FILE
df_master = get_cached_master_data(str(master_path), master_path.stat().st_mtime)

if df_master.empty:
    st.error("No incident records found in master dataset.")
    st.stop()

# -----------------------------------------------------------------------------
# Sidebar Source & Schema Detection
# -----------------------------------------------------------------------------
WORKSPACE_PAGES = [
    "Executive overview",
    "Fishbone",
    "Incident trends",
    "Resolution outcomes",
    "Service & ownership",
    "Recommended PRB",
    "Incident explorer",
    "Data Sync & Schema Config",
]

if "workspace_page" not in st.session_state or st.session_state["workspace_page"] not in WORKSPACE_PAGES:
    st.session_state["workspace_page"] = "Executive overview"

with st.sidebar:
    st.markdown("## 📊 Incident Intelligence")
    st.caption("Operational analytics workspace")
    if st.button("🔄 Sync ServiceNow Data", use_container_width=True):
        st.session_state["sync_gate_completed"] = False
        st.session_state["workspace_page"] = "Data Sync & Schema Config"
        st.rerun()

    uploaded_file = st.file_uploader("Optional: Upload custom Excel / CSV", type=["xlsx", "xlsm", "csv"])

raw_upload_df: pd.DataFrame | None = None
active_mapping: dict[str, str | None] = {}
missing_columns: list[str] = []

if uploaded_file is not None:
    file_sig = hashlib.md5(uploaded_file.getvalue()).hexdigest()[:12]
    raw_upload_df = read_raw_upload(uploaded_file.getvalue(), uploaded_file.name)
    auto_map, auto_missing = detect_column_mapping(list(raw_upload_df.columns))

    saved_map_key = f"custom_col_mapping_{file_sig}"
    if saved_map_key in st.session_state:
        active_mapping = st.session_state[saved_map_key]
        missing_columns = [c for c in DASHBOARD_REQUIRED_COLUMNS if not active_mapping.get(c)]
    else:
        active_mapping = auto_map
        missing_columns = auto_missing

    mapped_raw = apply_column_mapping(raw_upload_df, active_mapping)
    df_all = enrich_incident_dataframe(mapped_raw)
    source_name = uploaded_file.name
else:
    df_all = df_master
    source_name = master_path.name

with st.sidebar:
    st.caption(f"Active source: `{source_name}`")
    page = st.radio(
        "WORKSPACE",
        WORKSPACE_PAGES,
        key="workspace_page",
    )

# -----------------------------------------------------------------------------
# Schema Mismatch Alert / Redirect Popup
# -----------------------------------------------------------------------------
if uploaded_file is not None and missing_columns and page != "Data Sync & Schema Config":
    with st.container(border=True):
        alert_col1, alert_col2 = st.columns([3, 1])
        with alert_col1:
            st.warning(
                f"**Required columns missing or unrecognized in `{source_name}`:** "
                f"`{', '.join(missing_columns)}`. Map your file's columns so all charts calculate accurately."
            )
        with alert_col2:
            if st.button("Configure Columns →", type="primary", use_container_width=True):
                st.session_state["workspace_page"] = "Data Sync & Schema Config"
                st.rerun()

# -----------------------------------------------------------------------------
# Global Filters
# -----------------------------------------------------------------------------
valid_created = df_all["Created"].dropna()
created_min = valid_created.min().date() if len(valid_created) else date.today()
created_max = valid_created.max().date() if len(valid_created) else date.today()

filter_defs = [
    ("Priority", "Priority"),
    ("Assignment Group", "Assignment group"),
    ("Service Offering", "Service offering"),
    ("Location", "Location"),
    ("Channel", "Reported channel"),
    ("Resolution Code Type", "Resolution code"),
    ("Assigned To", "Assigned technician"),
]


def filter_options(col: str) -> list[str]:
    return sorted(
        df_all[col].dropna().astype(str).unique().tolist(),
        key=lambda x: (PRIORITY_ORDER.index(x) if col == "Priority" and x in PRIORITY_ORDER else 99, x.casefold()),
    )


filter_version = int(st.session_state.get("filter_reset_version", 0))


def clear_global_filters() -> None:
    st.session_state["filter_reset_version"] = int(st.session_state.get("filter_reset_version", 0)) + 1
    st.session_state["trend_time_grain"] = "Month"


with st.sidebar:
    st.divider()
    fh1, fh2 = st.columns([1.65, 1])
    with fh1:
        st.markdown("### Global filters")
    with fh2:
        st.button("Clear filters", on_click=clear_global_filters, use_container_width=True)

    date_choice = st.date_input(
        "Created date range",
        value=(created_min, created_max),
        min_value=created_min,
        max_value=created_max,
        key=f"date_rng_{created_min}_{created_max}_{len(df_all)}_{filter_version}",
    )
    if isinstance(date_choice, (tuple, list)) and len(date_choice) == 2:
        date_start, date_end = date_choice[0], date_choice[1]
    elif isinstance(date_choice, (tuple, list)) and len(date_choice) == 1:
        date_start = date_end = date_choice[0]
    else:
        date_start = date_end = date_choice

    selected_filters: dict[str, list[str]] = {}
    with st.expander("Categories", expanded=False):
        for col, label in filter_defs:
            selected_filters[col] = st.multiselect(
                label,
                options=filter_options(col),
                default=[],
                key=f"flt_{col}_{filter_version}",
                placeholder="All values",
            )
    search_text = st.text_input(
        "Ticket / keyword search",
        placeholder="e.g. INC1000001, VPN, access…",
        key=f"srch_{filter_version}",
    )
    with st.expander("Analysis settings", expanded=False):
        time_grain = st.selectbox("Trend time grain", ["Day", "Week", "Month"], index=2, key="trend_time_grain")

mask = pd.Series(True, index=df_all.index)
if df_all["Created"].notna().any():
    start_ts = pd.Timestamp(date_start)
    end_ts = pd.Timestamp(date_end) + pd.Timedelta(days=1) - pd.Timedelta(microseconds=1)
    mask &= df_all["Created"].between(start_ts, end_ts, inclusive="both")
for col, values in selected_filters.items():
    if values:
        mask &= df_all[col].astype(str).isin(values)
if search_text.strip():
    query = search_text.strip().casefold()
    searchable = [
        c
        for c in ["Number", "Short Description", "Description", "Resolution Details", "Assigned To", "Service Offering", "Assignment Group", "Location"]
        if c in df_all
    ]
    search_mask = pd.Series(False, index=df_all.index)
    for col in searchable:
        search_mask |= df_all[col].fillna("").astype(str).str.casefold().str.contains(re.escape(query), regex=True)
    mask &= search_mask

df = df_all.loc[mask].copy()

# -----------------------------------------------------------------------------
# Header
# -----------------------------------------------------------------------------
last_closed = df_all["Closed"].max()
closed_label = last_closed.strftime("%d %b %Y") if pd.notna(last_closed) else "not available"

st.markdown(
    f'<div class="hero"><div class="eyebrow">IT OPERATIONS ANALYTICS</div>'
    f"<h1>{page}</h1>"
    f"<p>Source: <b>{source_name}</b> · Scope: <b>{len(df):,}</b> / <b>{len(df_all):,}</b> incidents · Latest closure: <b>{closed_label}</b></p></div>",
    unsafe_allow_html=True,
)

# =============================================================================
# PAGE: DATA SYNC & SCHEMA CONFIG
# =============================================================================
if page == "Data Sync & Schema Config":
    st.subheader("Master Dataset Sync Check")
    render_startup_sync_gate(MASTER_FILE)
    st.divider()

    section(
        "Schema & Column Configuration",
        "Map columns from your uploaded Excel/CSV file to the dashboard's required fields.",
    )
    if raw_upload_df is None:
        st.info(
            "You are currently using the master ServiceNow dataset (`total_incident_data.xlsx`), which is already mapped automatically. "
            "Upload a custom Excel or CSV file in the sidebar to configure custom column mappings."
        )
        st.dataframe(
            pd.DataFrame({"Dashboard Required Column": DASHBOARD_REQUIRED_COLUMNS, "Status": "Mapped from ServiceNow"}),
            use_container_width=True,
            hide_index=True,
        )
    else:
        file_sig = hashlib.md5(uploaded_file.getvalue()).hexdigest()[:12]
        saved_map_key = f"custom_col_mapping_{file_sig}"
        flash_key = f"mapping_flash_{file_sig}"

        if flash_key in st.session_state:
            kind, msg = st.session_state.pop(flash_key)
            if kind == "success":
                st.success(msg)
            else:
                st.error(msg)

        uploaded_cols = list(raw_upload_df.columns)
        dropdown_options = ["-- Select matching column --"] + uploaded_cols

        st.markdown(f"**Uploaded File:** `{uploaded_file.name}` ({len(raw_upload_df):,} rows, {len(uploaded_cols)} columns)")
        with st.form("schema_mapping_form"):
            new_mapping: dict[str, str | None] = {}
            cols_grid = st.columns(2)
            for idx, req_col in enumerate(DASHBOARD_REQUIRED_COLUMNS):
                current_val = active_mapping.get(req_col)
                default_idx = dropdown_options.index(current_val) if current_val in dropdown_options else 0
                with cols_grid[idx % 2]:
                    chosen = st.selectbox(
                        f"Dashboard Field: **{req_col}**",
                        options=dropdown_options,
                        index=default_idx,
                        key=f"map_select_{file_sig}_{req_col}",
                    )
                    new_mapping[req_col] = None if chosen == "-- Select matching column --" else chosen

            if st.form_submit_button("Apply Column Mapping & Refresh Dashboard", type="primary", use_container_width=True):
                try:
                    test_mapped = enrich_incident_dataframe(apply_column_mapping(raw_upload_df, new_mapping))
                    if test_mapped.empty:
                        raise ValueError("Mapping resulted in 0 valid rows. Ensure 'Number' is mapped correctly.")
                    st.session_state[saved_map_key] = new_mapping
                    st.session_state[flash_key] = ("success", "Mapping successful! All dashboard views now recognize your mapped fields.")
                except Exception as exc:
                    st.session_state[flash_key] = ("error", f"Column mapping failed: {exc}")
                st.rerun()

        st.subheader("Preview of Mapped Data (First 10 Rows)")
        st.dataframe(df_all[CANONICAL_COLUMNS].head(10), use_container_width=True, hide_index=True)

# =============================================================================
# PAGE: FISHBONE
# =============================================================================
elif page == "Fishbone":
    fishbone_source = df_all.loc[df_all["Created"].notna()].copy()
    if fishbone_source.empty:
        st.warning("Fishbone cannot run because the dataset has no valid Created timestamps.")
    else:
        fishbone_source["_FishboneMonth"] = fishbone_source["Created"].dt.to_period("M")
        latest_period = fishbone_source["_FishboneMonth"].max()
        fishbone_periods = list(pd.period_range(end=latest_period, periods=3, freq="M"))
        month_labels = [period.strftime("%b %Y") for period in fishbone_periods]

        fishbone_3m = fishbone_source.loc[fishbone_source["_FishboneMonth"].isin(fishbone_periods)].copy()
        fishbone_3m["_MonthLabel"] = fishbone_3m["_FishboneMonth"].map(
            {period: label for period, label in zip(fishbone_periods, month_labels)}
        )
        fishbone_1m = fishbone_3m.loc[fishbone_3m["_FishboneMonth"] == latest_period].copy()

        def fishbone_clean(series: pd.Series) -> pd.Series:
            cleaned = series.fillna("(Missing)").astype(str).str.strip()
            return cleaned.replace("", "(Missing)")

        fishbone_3m["_Region"] = fishbone_clean(fishbone_3m["Location"])
        fishbone_1m["_Region"] = fishbone_clean(fishbone_1m["Location"])
        fishbone_3m["_ResolutionCode"] = fishbone_clean(fishbone_3m["Resolution Code Type"])
        fishbone_1m["_ResolutionCode"] = fishbone_clean(fishbone_1m["Resolution Code Type"])
        fishbone_3m["_ServiceOffering"] = fishbone_clean(fishbone_3m["Service Offering"])
        fishbone_1m["_ServiceOffering"] = fishbone_clean(fishbone_1m["Service Offering"])
        fishbone_1m["_ResDetails"] = fishbone_clean(fishbone_1m["Resolution Details"])

        requested_resolution_categories = [
            "Fixed self resolved",
            "Fixed bug fix",
            "Change in code",
            "Change in configuration",
        ]
        source_code_mapping = {
            "fixed - self-resolved/no action taken/required": "Fixed self resolved",
            "fixed - bug fix/patched": "Fixed bug fix",
            "fixed - configuration changed": "Change in configuration",
        }

        def fishbone_resolution_category(value: str) -> str:
            return source_code_mapping.get(str(value).strip().casefold(), "Other resolution codes")

        fishbone_3m["_FishboneCategory"] = fishbone_3m["_ResolutionCode"].map(fishbone_resolution_category)
        fishbone_1m["_FishboneCategory"] = fishbone_1m["_ResolutionCode"].map(fishbone_resolution_category)
        latest_month_label = latest_period.strftime("%B %Y")

        docx_bytes = generate_fishbone_docx(
            fishbone_3m=fishbone_3m,
            month_labels=month_labels,
            source_name=source_name,
            report_period_label=latest_month_label,
        )
        dl_col1, dl_col2 = st.columns([2.5, 1])
        with dl_col1:
            st.caption(
                f"Analysis window: **{fishbone_periods[0].strftime('%B %Y')}** to **{latest_month_label}**."
            )
        with dl_col2:
            st.download_button(
                "📄 Download Fishbone Report",
                data=docx_bytes,
                file_name=f"Fishbone_Analysis_{date.today().strftime('%Y_%m_%d')}.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                type="primary",
                use_container_width=True,
            )

        # 1. Resolution-code comparison — latest 3 months
        section("1. Resolution-code comparison — latest 3 months")
        trend_rows = []
        for period, month_label in zip(fishbone_periods, month_labels):
            month_part = fishbone_3m.loc[fishbone_3m["_FishboneMonth"] == period]
            for resolution_category in requested_resolution_categories:
                trend_rows.append(
                    {
                        "Month": month_label,
                        "Resolution code": resolution_category,
                        "Incidents": int((month_part["_FishboneCategory"] == resolution_category).sum()),
                    }
                )
        resolution_trend = pd.DataFrame(trend_rows)
        trend_fig = px.bar(
            resolution_trend,
            x="Month",
            y="Incidents",
            color="Resolution code",
            barmode="group",
            text="Incidents",
            category_orders={"Month": month_labels, "Resolution code": requested_resolution_categories},
            color_discrete_sequence=[BLUE, TEAL, AMBER, PURPLE],
        )
        trend_fig.update_traces(textposition="outside", cliponaxis=False)
        plot(style_figure(trend_fig, 390))

        # 2. Region analysis — count shown by default, table hidden behind toggle button
        st.divider()
        section(f"2. Region analysis — {latest_month_label}")

        region_code_counts = (
            fishbone_1m.groupby(["_Region", "_ResolutionCode"], dropna=False).size().unstack(fill_value=0)
        )
        region_code_counts = region_code_counts.loc[:, region_code_counts.sum(axis=0) > 0]
        region_totals = fishbone_1m.groupby("_Region", dropna=False).size().rename("Total incidents")
        region_summary = (
            region_totals.to_frame()
            .join(region_code_counts)
            .reset_index()
            .rename(columns={"_Region": "Region / Location"})
            .sort_values(["Total incidents", "Region / Location"], ascending=[False, True])
        )

        k1, k2, k3 = st.columns(3)
        k1.metric("Latest-month incidents", f"{len(fishbone_1m):,}")
        k2.metric("Regions with incidents", f"{fishbone_1m['_Region'].nunique():,}")
        k3.metric("Service offerings", f"{fishbone_1m['_ServiceOffering'].nunique():,}")

        if "show_fishbone_region_table" not in st.session_state:
            st.session_state["show_fishbone_region_table"] = False

        btn_label = (
            "Hide Region Breakdown Table"
            if st.session_state["show_fishbone_region_table"]
            else "Show Region Breakdown Table"
        )
        if st.button(btn_label, key="toggle_region_table_btn"):
            st.session_state["show_fishbone_region_table"] = not st.session_state["show_fishbone_region_table"]
            st.rerun()

        if st.session_state["show_fishbone_region_table"]:
            st.dataframe(region_summary, use_container_width=True, hide_index=True)

        # Total tickets by location — Last 3 Months Comparison (ONLY locations with > 0 in latest month)
        st.markdown("#### Total Tickets by Location — Last 3 Months Comparison")
        st.caption(f"Includes only locations with at least 1 ticket in the latest month ({month_labels[-1]}).")
        loc_3m_pivot = (
            fishbone_3m.groupby(["_Region", "_MonthLabel"], dropna=False)
            .size()
            .unstack("_MonthLabel", fill_value=0)
            .reindex(columns=month_labels, fill_value=0)
        )
        latest_month_column = month_labels[-1]
        if not loc_3m_pivot.empty:
            loc_3m_pivot = loc_3m_pivot.loc[loc_3m_pivot[latest_month_column] > 0]
        loc_3m_pivot["Total (3 Months)"] = loc_3m_pivot[month_labels].sum(axis=1)
        loc_3m_table = (
            loc_3m_pivot.reset_index()
            .rename(columns={"_Region": "Location"})
            .sort_values(["Total (3 Months)", "Location"], ascending=[False, True])
        )
        st.dataframe(loc_3m_table, use_container_width=True, hide_index=True)

        # Hierarchical table grouped by Location -> Resolution Code (shaded rows) -> Service Offering
        st.markdown(f"#### Hierarchical Breakdown: Location → Resolution Code → Service Offering ({latest_month_label})")
        hier_counts = (
            fishbone_1m.groupby(["_Region", "_ResolutionCode", "_ServiceOffering"], dropna=False)
            .size()
            .rename("Incidents")
            .reset_index()
            .sort_values(["_Region", "_ResolutionCode", "Incidents"], ascending=[True, True, False])
        )

        hier_rows: list[dict[str, object]] = []
        for loc_val, loc_grp in hier_counts.groupby("_Region", sort=False):
            hier_rows.append(
                {
                    "Level": "Location",
                    "Location": loc_val,
                    "Resolution Code Type": "",
                    "Service Offering": "",
                    "Incidents": int(loc_grp["Incidents"].sum()),
                }
            )
            for res_val, res_grp in loc_grp.groupby("_ResolutionCode", sort=False):
                hier_rows.append(
                    {
                        "Level": "Resolution Code",
                        "Location": f"↳ {loc_val}",
                        "Resolution Code Type": res_val,
                        "Service Offering": "",
                        "Incidents": int(res_grp["Incidents"].sum()),
                    }
                )
                for _, svc_row in res_grp.iterrows():
                    hier_rows.append(
                        {
                            "Level": "Service Offering",
                            "Location": "",
                            "Resolution Code Type": "",
                            "Service Offering": svc_row["_ServiceOffering"],
                            "Incidents": int(svc_row["Incidents"]),
                        }
                    )

        hier_df = pd.DataFrame(hier_rows)
        if not hier_df.empty:
            def _shade_hierarchy(row: pd.Series) -> list[str]:
                if row["Level"] == "Location":
                    return ["background-color: rgba(37, 99, 235, 0.22); font-weight: bold;"] * len(row)
                if row["Level"] == "Resolution Code":
                    return ["background-color: rgba(128, 128, 128, 0.16); font-weight: 600;"] * len(row)
                return [""] * len(row)

            display_hier = hier_df.drop(columns=["Level"])
            styled_hier = hier_df.style.apply(_shade_hierarchy, axis=1)
            st.dataframe(
                styled_hier,
                use_container_width=True,
                hide_index=True,
                column_order=list(display_hier.columns),
            )

        # Region detail selector with Resolution Details
        latest_regions = region_summary["Region / Location"].astype(str).tolist()
        if latest_regions:
            selected_latest_region = st.selectbox(
                "Inspect one region in detail",
                latest_regions,
                key="fishbone_latest_region",
            )
            one_region = fishbone_1m.loc[fishbone_1m["_Region"] == selected_latest_region].copy()

            detail_left, detail_right = st.columns([1, 1.55])
            with detail_left:
                section("Resolution-code counts", selected_latest_region)
                raw_code_counts = (
                    one_region.groupby("_ResolutionCode", dropna=False)
                    .size()
                    .sort_values(ascending=False)
                    .rename("Incidents")
                    .reset_index()
                    .rename(columns={"_ResolutionCode": "Resolution Code Type"})
                )
                st.dataframe(raw_code_counts, use_container_width=True, hide_index=True)
            with detail_right:
                section("Service offering × resolution code (with Resolution Details)", selected_latest_region)

                def _join_res_details(series: pd.Series) -> str:
                    vals = [
                        v for v in series.astype(str).str.strip().unique()
                        if v and v not in {"(Missing)", "nan", "None"}
                    ]
                    return " | ".join(vals[:5]) if vals else "(No details recorded)"

                service_resolution_latest = (
                    one_region.groupby(["_ServiceOffering", "_ResolutionCode"], dropna=False)
                    .agg(
                        Incidents=("Number", "count"),
                        **{"Resolution Details": ("_ResDetails", _join_res_details)},
                    )
                    .reset_index()
                    .rename(
                        columns={
                            "_ServiceOffering": "Service Offering",
                            "_ResolutionCode": "Resolution Code Type",
                        }
                    )
                    .sort_values(["Incidents", "Service Offering"], ascending=[False, True])
                )
                st.dataframe(service_resolution_latest, use_container_width=True, hide_index=True)

        # 3. Service-offering comparison by region — latest 3 months
        st.divider()
        section("3. Service-offering comparison by region — latest 3 months")
        comparison_regions = sorted(fishbone_3m["_Region"].dropna().astype(str).unique().tolist(), key=str.casefold)
        if comparison_regions:
            selected_compare_region = st.selectbox(
                "Region for 3-month service comparison",
                comparison_regions,
                key="fishbone_compare_region",
            )
            compare_region_data = fishbone_3m.loc[fishbone_3m["_Region"] == selected_compare_region].copy()
            comparison_pivot = (
                compare_region_data.groupby(["_ServiceOffering", "_ResolutionCode", "_MonthLabel"], dropna=False)
                .size()
                .unstack("_MonthLabel", fill_value=0)
                .reindex(columns=month_labels, fill_value=0)
            )
            if not comparison_pivot.empty:
                comparison_pivot = comparison_pivot.loc[comparison_pivot[latest_month_column] > 0]
            if not comparison_pivot.empty:
                comparison_pivot["Total (3 months)"] = comparison_pivot[month_labels].sum(axis=1)
                comparison_table = (
                    comparison_pivot.reset_index()
                    .rename(columns={"_ServiceOffering": "Service Offering", "_ResolutionCode": "Resolution Code Type"})
                    .sort_values(["Total (3 months)", "Service Offering"], ascending=[False, True])
                )

                chart_combos = comparison_table.head(15).copy()
                chart_combos["Service / resolution pair"] = (
                    chart_combos["Service Offering"].astype(str)
                    + "  |  "
                    + chart_combos["Resolution Code Type"].astype(str)
                )
                comparison_long = chart_combos.melt(
                    id_vars=["Service / resolution pair"],
                    value_vars=month_labels,
                    var_name="Month",
                    value_name="Incidents",
                )
                comparison_fig = px.bar(
                    comparison_long,
                    x="Incidents",
                    y="Service / resolution pair",
                    color="Month",
                    orientation="h",
                    barmode="group",
                    text="Incidents",
                    category_orders={"Month": month_labels},
                    color_discrete_sequence=[BLUE, TEAL, AMBER],
                )
                comparison_fig.update_traces(textposition="outside", cliponaxis=False)
                comparison_fig.update_layout(
                    xaxis_title="Incident count",
                    yaxis_title="Service offering | resolution code",
                    yaxis={"categoryorder": "total ascending"},
                )
                plot(style_figure(comparison_fig, max(390, 34 * len(chart_combos) + 110)))
                st.dataframe(comparison_table, use_container_width=True, hide_index=True)

        # 4. Priority 1 and 2 incidents in latest month
        st.divider()
        section(f"4. Priority 1 & 2 incidents — {latest_month_label}")
        priority_12 = (
            fishbone_1m.loc[fishbone_1m["Priority"].astype(str).isin(["1 - Critical", "2 - High"])]
            .sort_values("Created", ascending=False)
            .copy()
        )
        if not priority_12.empty:
            st.dataframe(priority_12[CANONICAL_COLUMNS], use_container_width=True, hide_index=True)
        else:
            st.success(f"No Priority 1 or Priority 2 incidents were recorded in {latest_month_label}.")

# =============================================================================
# PAGE: EXECUTIVE OVERVIEW
# =============================================================================
elif page == "Executive overview":
    section("Executive overview", "A decision-focused summary of the incidents currently in scope.")
    metric_row(df)
    st.markdown("")

    signals = []
    service_counts = df["Service Offering"].fillna("(Missing)").value_counts()
    if len(service_counts):
        signals.append(("Highest volume service", str(service_counts.index[0]), f"{int(service_counts.iloc[0]):,} incidents"))
    group_counts = df["Assignment Group"].fillna("(Missing)").value_counts()
    if len(group_counts):
        signals.append(("Largest assigned group", str(group_counts.index[0]), f"{int(group_counts.iloc[0]):,} incidents"))
    patterns = df["Issue Pattern"].fillna("Not specified").value_counts()
    if len(patterns):
        signals.append(("Most common issue pattern", str(patterns.index[0]), f"{int(patterns.iloc[0]):,} incidents"))
    for start in range(0, len(signals), 4):
        cards = st.columns(min(4, len(signals[start : start + 4])))
        for card, item in zip(cards, signals[start : start + 4]):
            with card:
                with st.container(border=True):
                    st.markdown(f"<div class='eyebrow'>{item[0]}</div>", unsafe_allow_html=True)
                    st.markdown(f"**{item[1]}**")
                    st.caption(item[2])

    st.markdown("")
    c1, c2 = st.columns([1.45, 1])
    with c1:
        section(f"Incident volume by {time_grain.lower()}")
        d = df.loc[df["Created"].notna()].copy()
        d["Period"] = time_bucket(d["Created"], time_grain)
        vol = d.groupby("Period").size().rename("Incidents").reset_index()
        if not vol.empty:
            fig = px.line(vol, x="Period", y="Incidents", markers=True)
            fig.update_traces(line=dict(color=BLUE, width=3), marker=dict(size=6))
            plot(style_figure(fig, 340))
    with c2:
        section("Priority mix")
        p = df["Priority"].fillna("(Missing)").value_counts().rename_axis("Priority").reset_index(name="Incidents")
        if not p.empty:
            fig = px.pie(p, names="Priority", values="Incidents", hole=0.62, color="Priority", color_discrete_map=PRIORITY_COLORS)
            fig.update_traces(textposition="inside", textinfo="percent+label")
            plot(style_figure(fig, 340))

    c3, c4 = st.columns(2)
    with c3:
        section("Top service offerings")
        s = top_counts(df, "Service Offering", 12).sort_values("Incidents", ascending=True)
        if not s.empty:
            fig = px.bar(s, x="Incidents", y="Service Offering", orientation="h", text="Incidents", color_discrete_sequence=[BLUE])
            fig.update_traces(textposition="outside", cliponaxis=False)
            plot(style_figure(fig, max(350, 25 * len(s) + 80)))
    with c4:
        section("Resolution outcomes")
        r = df["Resolution Outcome"].value_counts().rename_axis("Outcome").reset_index(name="Incidents")
        if not r.empty:
            fig = px.bar(r.sort_values("Incidents"), x="Incidents", y="Outcome", orientation="h", text="Incidents", color="Outcome", color_discrete_map=OUTCOME_COLORS)
            fig.update_traces(textposition="outside", cliponaxis=False, showlegend=False)
            plot(style_figure(fig, 320))

    section("Assignment group scorecard")
    group_summary = make_group_summary(df)
    if not group_summary.empty:
        shown = group_summary.copy()
        shown["Fixed Rate (%)"] = shown["Fixed Rate (%)"].round(1)
        st.dataframe(
            shown,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Fixed Rate (%)": st.column_config.ProgressColumn("Fixed Rate (%)", min_value=0, max_value=100, format="%.1f%%"),
            },
        )

# =============================================================================
# PAGE: INCIDENT TRENDS
# =============================================================================
elif page == "Incident trends":
    section("Incident trends", "Creation and closure cadence with temporal concentration patterns.")
    metric_row(df)
    section(
        "Aged Incidents (Open > 15 Days)",
        "Incidents created more than 15 days ago that are still open (Closed date is empty).",
    )
    now_ts = pd.Timestamp.now()
    open_mask = df["Closed"].isna() & df["Created"].notna()
    open_incidents = df.loc[open_mask].copy()
    open_incidents["Days Open"] = (now_ts - open_incidents["Created"]).dt.days
    aged_15 = open_incidents.loc[open_incidents["Days Open"] > 15].sort_values("Days Open", ascending=False).copy()

    a1, a2, a3 = st.columns(3)
    a1.metric("Total Open Incidents (in scope)", f"{len(open_incidents):,}")
    a2.metric("Aged Incidents (> 15 Days)", f"{len(aged_15):,}")
    a3.metric("Max Days Open", f"{int(aged_15['Days Open'].max()):,} days" if not aged_15.empty else "0 days")

    if not aged_15.empty:
        aged_cols = [
            "Number", "Days Open", "Priority", "Service Offering", "Location",
            "Assignment Group", "Assigned To", "Short Description", "Created",
        ]
        st.dataframe(aged_15[aged_cols], use_container_width=True, hide_index=True)
    else:
        st.success("No open incidents older than 15 days in the current filter scope.")

    section("Open Tickets Grouped by Location", "Count of all currently open tickets and their ticket numbers per location.")
    if not open_incidents.empty:
        open_by_loc = (
            open_incidents.assign(_Loc=open_incidents["Location"].fillna("(Missing)").astype(str).str.strip().replace("", "(Missing)"))
            .groupby("_Loc", dropna=False)
            .agg(
                **{
                    "Open Tickets Count": ("Number", "count"),
                    "Ticket Numbers": ("Number", lambda s: ", ".join(s.astype(str).tolist())),
                }
            )
            .reset_index()
            .rename(columns={"_Loc": "Location"})
            .sort_values("Open Tickets Count", ascending=False)
        )
        st.dataframe(open_by_loc, use_container_width=True, hide_index=True)

    st.divider()
    created = df.loc[df["Created"].notna()].copy()
    closed = df.loc[df["Closed"].notna()].copy()
    created["Period"] = time_bucket(created["Created"], time_grain)
    closed["Period"] = time_bucket(closed["Closed"], time_grain)
    cadence = (
        pd.concat(
            [created.groupby("Period").size().rename("Created"), closed.groupby("Period").size().rename("Closed")],
            axis=1,
        )
        .fillna(0)
        .reset_index()
        .sort_values("Period")
    )

    c1, c2 = st.columns([1.55, 1])
    with c1:
        section(f"Created vs closed by {time_grain.lower()}")
        if not cadence.empty:
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=cadence["Period"], y=cadence["Created"], name="Created", mode="lines+markers", line=dict(color=BLUE, width=3)))
            fig.add_trace(go.Scatter(x=cadence["Period"], y=cadence["Closed"], name="Closed", mode="lines+markers", line=dict(color=TEAL, width=3)))
            plot(style_figure(fig, 360))
    with c2:
        section("Cumulative created incidents")
        if not created.empty:
            cum = created.groupby("Period").size().sort_index().cumsum().rename("Cumulative incidents").reset_index()
            fig = px.area(cum, x="Period", y="Cumulative incidents")
            fig.update_traces(line=dict(color=PURPLE, width=2), fillcolor="rgba(124,58,237,.12)")
            plot(style_figure(fig, 360))

    c3, c4 = st.columns(2)
    with c3:
        section("Created incidents by weekday")
        if not created.empty:
            weekday_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
            created["Weekday"] = created["Created"].dt.day_name()
            weekday = created["Weekday"].value_counts().reindex(weekday_order, fill_value=0).rename_axis("Weekday").reset_index(name="Incidents")
            fig = px.bar(weekday, x="Weekday", y="Incidents", text="Incidents", color_discrete_sequence=[BLUE])
            fig.update_traces(textposition="outside", cliponaxis=False)
            plot(style_figure(fig, 330))
    with c4:
        section("Creation hour profile")
        if not created.empty:
            hourly = created["Created"].dt.hour.value_counts().reindex(range(24), fill_value=0).rename_axis("Hour").reset_index(name="Incidents")
            fig = px.bar(hourly, x="Hour", y="Incidents", color_discrete_sequence=[TEAL])
            fig.update_xaxes(dtick=2, title="Hour of day")
            plot(style_figure(fig, 330))

    section("Weekday × hour heatmap", "Counts of created incidents by hour and weekday.")
    if not created.empty:
        created["Weekday"] = created["Created"].dt.day_name()
        created["Hour"] = created["Created"].dt.hour
        heat = pd.crosstab(created["Weekday"], created["Hour"]).reindex(
            index=["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"],
            columns=range(24),
            fill_value=0,
        )
        fig = go.Figure(
            data=go.Heatmap(
                z=heat.values,
                x=[f"{h:02d}:00" for h in heat.columns],
                y=heat.index,
                colorscale=[[0, "#eff6ff"], [0.5, "#60a5fa"], [1, "#1d4ed8"]],
                hovertemplate="%{y}<br>%{x}<br>Incidents: %{z}<extra></extra>",
            )
        )
        fig.update_layout(xaxis_title="Creation hour", yaxis_title="Weekday")
        plot(style_figure(fig, 390))

    c5, c6 = st.columns(2)
    with c5:
        section("Incident volume by priority over time")
        if not created.empty:
            created["Priority display"] = created["Priority"].fillna("(Missing)")
            byp = created.groupby(["Period", "Priority display"]).size().rename("Incidents").reset_index()
            fig = px.line(byp, x="Period", y="Incidents", color="Priority display", markers=True, color_discrete_map=PRIORITY_COLORS)
            plot(style_figure(fig, 340))
    with c6:
        section("Resolution outcome mix over time")
        if not created.empty:
            created["Outcome"] = created["Resolution Outcome"].fillna("Other / Unclassified")
            outcome_trend = created.groupby(["Period", "Outcome"]).size().rename("Incidents").reset_index()
            fig = px.bar(outcome_trend, x="Period", y="Incidents", color="Outcome", barmode="stack", color_discrete_map=OUTCOME_COLORS)
            plot(style_figure(fig, 340))

# =============================================================================
# PAGE: RESOLUTION OUTCOMES
# =============================================================================
elif page == "Resolution outcomes":
    c1, c2 = st.columns(2)
    with c1:
        section("Outcome distribution")
        outcome_counts = df["Resolution Outcome"].fillna("Other / Unclassified").value_counts().rename_axis("Outcome").reset_index(name="Incidents")
        if not outcome_counts.empty:
            fig = px.pie(outcome_counts, names="Outcome", values="Incidents", hole=0.62, color="Outcome", color_discrete_map=OUTCOME_COLORS)
            fig.update_traces(textposition="inside", textinfo="percent+label", marker=dict(line=dict(color="rgba(128,128,128,0.2)", width=1)))
            plot(style_figure(fig, 370))
    with c2:
        section("Resolution code type")
        code_counts = top_counts(df, "Resolution Code Type", 20).sort_values("Incidents", ascending=True)
        if not code_counts.empty:
            fig = px.bar(code_counts, x="Incidents", y="Resolution Code Type", orientation="h", text="Incidents", color_discrete_sequence=[TEAL])
            fig.update_traces(textposition="outside", cliponaxis=False)
            plot(style_figure(fig, max(370, len(code_counts) * 25 + 70)))

    c3, c4 = st.columns(2)
    with c3:
        section("Outcome by priority")
        outcome_priority = category_crosstab(df, "Priority", "Resolution Outcome", normalize=True)
        if not outcome_priority.empty:
            outcome_priority = outcome_priority.reindex(
                index=priority_sort(outcome_priority.index.tolist()),
                columns=[c for c in ["Fixed", "Cancelled", "Other / Unclassified"] if c in outcome_priority.columns],
                fill_value=0,
            )
            fig = go.Figure(
                data=go.Heatmap(
                    z=outcome_priority.values,
                    x=outcome_priority.columns,
                    y=outcome_priority.index,
                    colorscale=[[0, "#eff6ff"], [0.55, "#2563eb"], [1, "#1e3a8a"]],
                    text=np.round(outcome_priority.values, 1),
                    texttemplate="%{text:.1f}%",
                    hovertemplate="Priority: %{y}<br>Outcome: %{x}<br>Share: %{z:.1f}%<extra></extra>",
                )
            )
            fig.update_layout(xaxis_title="Resolution outcome", yaxis_title="Priority")
            plot(style_figure(fig, 390))
    with c4:
        section("Outcome by assignment group")
        outcome_group = (
            df.groupby("Assignment Group", dropna=False)
            .agg(
                Incidents=("Number", "count"),
                **{"Fixed Rate (%)": ("Resolution Outcome", lambda x: (x == "Fixed").mean() * 100)},
            )
            .reset_index()
            .sort_values("Incidents", ascending=False)
        )
        if not outcome_group.empty:
            outcome_group["Fixed Rate (%)"] = outcome_group["Fixed Rate (%)"].round(1)
            st.dataframe(
                outcome_group,
                use_container_width=True,
                hide_index=True,
                column_config={
                    "Fixed Rate (%)": st.column_config.ProgressColumn("Fixed Rate (%)", min_value=0, max_value=100, format="%.1f%%"),
                },
            )

    section("Outcome detail table")
    outcome_detail = (
        df.groupby(["Resolution Code Type", "Resolution Outcome", "Priority"], dropna=False)
        .size()
        .rename("Incidents")
        .reset_index()
        .sort_values("Incidents", ascending=False)
    )
    st.dataframe(outcome_detail, use_container_width=True, hide_index=True)

# =============================================================================
# PAGE: SERVICE & OWNERSHIP
# =============================================================================
elif page == "Service & ownership":
    c1, c2 = st.columns(2)
    with c1:
        section("Service offering demand")
        service_counts = top_counts(df, "Service Offering", 15).sort_values("Incidents", ascending=True)
        if not service_counts.empty:
            fig = px.bar(service_counts, x="Incidents", y="Service Offering", orientation="h", text="Incidents", color_discrete_sequence=[BLUE])
            fig.update_traces(textposition="outside", cliponaxis=False)
            plot(style_figure(fig, max(370, len(service_counts) * 25 + 70)))
    with c2:
        section("Assignment group demand")
        group_summary = make_group_summary(df).sort_values("Incidents", ascending=True)
        if not group_summary.empty:
            fig = px.bar(
                group_summary,
                x="Incidents",
                y="Assignment Group",
                orientation="h",
                text="Incidents",
                color="Fixed Rate (%)",
                color_continuous_scale=[[0, "#7f1d1d"], [0.5, "#b45309"], [1, "#0f766e"]],
                hover_data=["Critical + High"],
            )
            fig.update_traces(textposition="outside", cliponaxis=False)
            fig.update_layout(coloraxis_colorbar_title="Fixed rate %")
            plot(style_figure(fig, max(370, len(group_summary) * 25 + 70)))

    c3, c4 = st.columns(2)
    with c3:
        section("Priority mix by assignment group")
        ct = category_crosstab(df, "Assignment Group", "Priority")
        if not ct.empty:
            ct = ct.reindex(columns=priority_sort(ct.columns.tolist()), fill_value=0)
            fig = go.Figure(
                data=go.Heatmap(
                    z=ct.values,
                    x=ct.columns,
                    y=ct.index,
                    colorscale=[[0, "#eff6ff"], [0.55, "#2563eb"], [1, "#1e3a8a"]],
                    text=ct.values,
                    texttemplate="%{text}",
                    hovertemplate="Group: %{y}<br>Priority: %{x}<br>Count: %{z}<extra></extra>",
                )
            )
            fig.update_layout(xaxis_title="Priority", yaxis_title="Assignment group")
            plot(style_figure(fig, max(400, len(ct) * 26 + 80)))
    with c4:
        section("Channel mix")
        channel_counts = top_counts(df, "Channel", 12).sort_values("Incidents", ascending=True)
        if not channel_counts.empty:
            fig = px.bar(channel_counts, x="Incidents", y="Channel", orientation="h", text="Incidents", color_discrete_sequence=[TEAL])
            fig.update_traces(textposition="outside", cliponaxis=False)
            plot(style_figure(fig, 390))

    c5, c6 = st.columns(2)
    with c5:
        section("Location demand")
        location_counts = top_counts(df, "Location", 15).sort_values("Incidents", ascending=True)
        if not location_counts.empty:
            fig = px.bar(location_counts, x="Incidents", y="Location", orientation="h", text="Incidents", color_discrete_sequence=[PURPLE])
            fig.update_traces(textposition="outside", cliponaxis=False)
            plot(style_figure(fig, max(370, len(location_counts) * 24 + 70)))
    with c6:
        section("Technician workload")
        tech = (
            df.groupby("Assigned To", dropna=False)
            .agg(
                Incidents=("Number", "count"),
                CriticalHigh=("Priority", lambda x: x.astype(str).isin(["1 - Critical", "2 - High"]).sum()),
                FixedRate=("Resolution Outcome", lambda x: (x == "Fixed").mean() * 100),
            )
            .reset_index()
        )
        if not tech.empty:
            fig = px.scatter(
                tech,
                x="Incidents",
                y="CriticalHigh",
                size="Incidents",
                color="FixedRate",
                hover_name="Assigned To",
                hover_data=["FixedRate"],
                color_continuous_scale=[[0, "#7f1d1d"], [0.5, "#b45309"], [1, "#0f766e"]],
                size_max=28,
            )
            fig.update_layout(xaxis_title="Assigned incidents", yaxis_title="Critical + high incidents", coloraxis_colorbar_title="Fixed rate %")
            plot(style_figure(fig, 390))

    section("Service summary table")
    service_summary = make_service_summary(df)
    if not service_summary.empty:
        display = service_summary.copy()
        display["Fixed Rate (%)"] = display["Fixed Rate (%)"].round(1)
        st.dataframe(
            display,
            use_container_width=True,
            hide_index=True,
            column_config={
                "Fixed Rate (%)": st.column_config.ProgressColumn("Fixed Rate (%)", min_value=0, max_value=100, format="%.1f%%"),
            },
        )
    section("Technician workload table")
    tech_summary = (
        df.groupby("Assigned To", dropna=False)
        .agg(
            Incidents=("Number", "count"),
            **{
                "Critical + High": ("Priority", lambda x: x.astype(str).isin(["1 - Critical", "2 - High"]).sum()),
                "Fixed Rate (%)": ("Resolution Outcome", lambda x: (x == "Fixed").mean() * 100),
            },
        )
        .reset_index()
        .sort_values("Incidents", ascending=False)
    )
    tech_summary["Fixed Rate (%)"] = tech_summary["Fixed Rate (%)"].round(1)
    st.dataframe(
        tech_summary,
        use_container_width=True,
        hide_index=True,
        column_config={
            "Fixed Rate (%)": st.column_config.ProgressColumn("Fixed Rate (%)", min_value=0, max_value=100, format="%.1f%%"),
        },
    )

# =============================================================================
# PAGE: RECOMMENDED PRB
# =============================================================================
elif page == "Recommended PRB":
    section(
        "Recommended Problem Records (PRB)",
        "Proactively identifies applications and regions requiring a PRB: (1) same issue occurring 3+ times in the same Service Offering & Location, or (2) any single incident still open > 30 days.",
    )
    rec_accuracy = st.slider(
        "Matching accuracy threshold (%)",
        min_value=50,
        max_value=100,
        value=80,
        step=1,
        key="recommended_prb_accuracy_slider",
        help="Adjust the similarity threshold used to evaluate recommended PRB clusters.",
    )
    rec_df = build_recommended_prbs(df, min_similarity=rec_accuracy / 100.0)

    r1, r2, r3 = st.columns(3)
    r1.metric("Total Suggested PRBs", f"{len(rec_df):,}")
    recurring_cnt = int(rec_df["Trigger Reason"].str.startswith("Recurring").sum()) if not rec_df.empty else 0
    aged_cnt = int(rec_df["Trigger Reason"].str.startswith("Long-running").sum()) if not rec_df.empty else 0
    r2.metric("Recurring Regional Clusters (3+)", f"{recurring_cnt:,}")
    r3.metric("Open > 30 Days Escalations", f"{aged_cnt:,}")

    if rec_df.empty:
        st.success("No PRB candidates triggered under the current filter scope.")
    else:
        st.dataframe(rec_df, use_container_width=True, hide_index=True)
        st.download_button(
            "Download Recommended PRBs (CSV)",
            data=rec_df.to_csv(index=False).encode("utf-8-sig"),
            file_name="recommended_prbs.csv",
            mime="text/csv",
        )

# =============================================================================
# PAGE: INCIDENT EXPLORER
# =============================================================================
elif page == "Incident explorer":
    render_incident_explorer(df_all=df_all)

st.divider()
