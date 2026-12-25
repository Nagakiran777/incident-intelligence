"""Master workbook storage, inspection, deduplication, and schema mapping service."""
from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Any

import pandas as pd

from services.config import (
    CANONICAL_COLUMNS,
    DASHBOARD_REQUIRED_COLUMNS,
    MASTER_FILE,
    MASTER_SHEET,
    ensure_directories,
)

AUTO_COLUMN_ALIASES: dict[str, list[str]] = {
    "Number": ["number", "incident number", "incident id", "ticket number", "id"],
    "Short Description": ["short description", "short_description", "summary", "title"],
    "Description": ["description", "incident description", "issue description", "details"],
    "Service Offering": ["service offering", "service_offering", "service", "service name", "application"],
    "Location": ["location", "region", "site", "office location", "country"],
    "Created": ["created", "opened_at", "opened", "created on", "sys_created_on"],
    "Closed": ["closed", "closed_at", "resolved", "resolved_at"],
    "Resolution Code Type": ["resolution code type", "resolution code", "close_code", "close code"],
    "Resolution Details": ["resolution details", "resolution notes", "close_notes", "close notes", "work notes"],
    "Priority": ["priority", "severity"],
    "Assignment Group": ["assignment group", "assignment_group", "assigned group", "group"],
    "Assigned To": ["assigned to", "assigned_to", "assignee", "technician"],
    "Channel": ["channel", "contact_type", "contact type", "source"],
    "Business duration": ["business duration", "business_duration", "duration"],
}


def detect_column_mapping(raw_columns: list[str]) -> tuple[dict[str, str | None], list[str]]:
    lower_lookup = {str(col).strip().casefold(): str(col).strip() for col in raw_columns}
    mapping: dict[str, str | None] = {}
    missing: list[str] = []

    for canonical in DASHBOARD_REQUIRED_COLUMNS:
        if canonical.casefold() in lower_lookup:
            mapping[canonical] = lower_lookup[canonical.casefold()]
            continue
        matched = None
        for alias in AUTO_COLUMN_ALIASES.get(canonical, []):
            if alias in lower_lookup:
                matched = lower_lookup[alias]
                break
        mapping[canonical] = matched
        if matched is None:
            missing.append(canonical)

    return mapping, missing


def apply_column_mapping(df: pd.DataFrame, mapping: dict[str, str | None]) -> pd.DataFrame:
    out = df.copy()
    out.columns = [str(c).strip() for c in out.columns]
    rename_map: dict[str, str] = {}

    for canonical, source_col in mapping.items():
        if source_col and source_col in out.columns and source_col != canonical:
            if canonical in out.columns:
                out = out.drop(columns=[canonical])
            rename_map[source_col] = canonical

    return out.rename(columns=rename_map)


def last_complete_month_end(today: date | None = None) -> date:
    ref = today or date.today()
    first_of_this_month = ref.replace(day=1)
    return pd.Timestamp(first_of_this_month - pd.Timedelta(days=1)).date()


def default_months_range(num_months: int = 3, today: date | None = None) -> tuple[date, date]:
    end_dt = last_complete_month_end(today)
    end_period = pd.Period(end_dt, freq="M")
    start_period = end_period - (num_months - 1)
    return start_period.start_time.date(), end_dt


def get_master_status(master_path: Path = MASTER_FILE) -> dict:
    ensure_directories()
    end_last_month = last_complete_month_end()
    target_period = pd.Period(end_last_month, freq="M")

    if not master_path.exists():
        return {
            "exists": False,
            "record_count": 0,
            "latest_period": None,
            "target_period": target_period,
            "is_behind": True,
            "suggested_start": None,
            "suggested_end": end_last_month,
        }

    df = pd.read_excel(master_path, sheet_name=MASTER_SHEET)
    created = (
        pd.to_datetime(df.get("Created"), errors="coerce").dropna()
        if not df.empty
        else pd.Series(dtype="datetime64[ns]")
    )

    if created.empty:
        s_start, s_end = default_months_range(3)
        return {
            "exists": True,
            "record_count": len(df),
            "latest_period": None,
            "target_period": target_period,
            "is_behind": True,
            "suggested_start": s_start,
            "suggested_end": s_end,
        }

    latest_period = created.max().to_period("M")
    is_behind = latest_period < target_period
    suggested_start = (
        (latest_period + 1).start_time.date()
        if is_behind
        else latest_period.start_time.date()
    )

    return {
        "exists": True,
        "record_count": len(df),
        "latest_period": latest_period,
        "target_period": target_period,
        "is_behind": is_behind,
        "suggested_start": suggested_start,
        "suggested_end": end_last_month,
    }


def merge_and_save_incidents(
    new_df: pd.DataFrame,
    master_path: Path = MASTER_FILE,
) -> tuple[pd.DataFrame, int]:
    ensure_directories()

    if master_path.exists():
        existing_df = pd.read_excel(master_path, sheet_name=MASTER_SHEET)
    else:
        existing_df = pd.DataFrame(columns=new_df.columns)

    if new_df.empty and not existing_df.empty:
        return existing_df, len(existing_df)

    combined = pd.concat([existing_df, new_df], ignore_index=True, sort=False)
    combined["Number"] = combined["Number"].fillna("").astype(str).str.strip()
    combined = combined.loc[combined["Number"].ne("") & combined["Number"].ne("nan")].copy()
    combined = combined.drop_duplicates(subset=["Number"], keep="last").reset_index(drop=True)

    combined["Created"] = pd.to_datetime(combined["Created"], errors="coerce")
    combined["Closed"] = pd.to_datetime(combined["Closed"], errors="coerce")
    combined = combined.sort_values("Created", ascending=True, na_position="last").reset_index(drop=True)

    ordered_cols = CANONICAL_COLUMNS + [c for c in combined.columns if c not in CANONICAL_COLUMNS]
    combined = combined[ordered_cols]

    with pd.ExcelWriter(master_path, engine="openpyxl", datetime_format="yyyy-mm-dd hh:mm:ss") as writer:
        combined.to_excel(writer, sheet_name=MASTER_SHEET, index=False)

    return combined, len(combined)


def _excel_datetime(series: pd.Series) -> pd.Series:
    if pd.api.types.is_datetime64_any_dtype(series):
        return pd.to_datetime(series, errors="coerce")
    numeric = pd.to_numeric(series, errors="coerce")
    nonblank = series.notna() & series.astype(str).str.strip().ne("")
    numeric_fraction = numeric[nonblank].notna().mean() if nonblank.any() else 0
    if numeric_fraction > 0.9 and numeric[nonblank].median() > 20000:
        return pd.to_datetime(numeric, unit="D", origin="1899-12-30", errors="coerce")
    return pd.to_datetime(series, errors="coerce")


def enrich_incident_dataframe(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    out.columns = [str(c).strip() for c in out.columns]

    for col in CANONICAL_COLUMNS:
        if col not in out.columns:
            out[col] = pd.Series(pd.NA, index=out.index, dtype="object")

    out["Short Description"] = out["Short Description"].astype("object")
    out["Description"] = out["Description"].astype("object")

    short_blank = out["Short Description"].isna() | (
        out["Short Description"].astype(str).str.strip().isin(["", "nan", "None", "<NA>"])
    )
    desc_blank = out["Description"].isna() | (
        out["Description"].astype(str).str.strip().isin(["", "nan", "None", "<NA>"])
    )
    out.loc[short_blank & ~desc_blank, "Short Description"] = (
        out.loc[short_blank & ~desc_blank, "Description"]
        .astype(str)
        .str.split(".", n=1)
        .str[0]
        .str.strip()
    )
    out.loc[desc_blank & ~short_blank, "Description"] = out.loc[
        desc_blank & ~short_blank, "Short Description"
    ]

    extras = [c for c in out.columns if c not in CANONICAL_COLUMNS]
    out = out[CANONICAL_COLUMNS + extras]

    out = out.loc[~out["Number"].isna()].copy()
    out["Number"] = out["Number"].astype(str).str.strip()
    out = out.loc[out["Number"].ne("") & out["Number"].ne("nan")].copy()

    out["Created"] = _excel_datetime(out["Created"])
    out["Closed"] = _excel_datetime(out["Closed"])

    out["Resolution Outcome"] = (
        out["Resolution Code Type"]
        .astype(str)
        .str.strip()
        .str.extract(r"^\s*([^-]+)", expand=False)
        .fillna("Other / Unclassified")
        .str.strip()
    )
    out.loc[
        ~out["Resolution Outcome"].isin(["Fixed", "Cancelled"]),
        "Resolution Outcome",
    ] = "Other / Unclassified"

    description = (
        out["Short Description"]
        .fillna(out["Description"])
        .fillna("")
        .astype(str)
    )
    out["Issue Pattern"] = (
        description.str.split(".", n=1).str[0].str.strip().replace("", "Not specified")
    )

    def extract(pattern: str, text: str) -> str | None:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        return match.group(1).strip() if match else None

    full_desc = out["Description"].fillna("").astype(str)
    for out_col, pattern in [
        ("Extracted Service", r"Service:\s*([^.]+)"),
        ("Extracted Location", r"Location:\s*([^.]+)"),
        ("Extracted Channel", r"Reported through\s+([^.]+)"),
        ("Impact", r"Impact:\s*([^.]+)"),
        ("Description Resolution Outcome", r"Resolution outcome:\s*([^.]+)"),
    ]:
        out[out_col] = full_desc.map(lambda t, p=pattern: extract(p, t))

    def issue_category(text: Any) -> str:
        t = str(text or "").casefold()
        rules = [
            ("Access & authentication", ["access", "login", "authentication", "single sign-on", "permissions"]),
            ("Integration & synchronization", ["integration", "synchronization"]),
            ("Data quality & duplicates", ["data is missing", "incorrect information", "duplicate records", "data is missing or inconsistent"]),
            ("Reporting & scheduled processing", ["report", "scheduled process", "batch job"]),
            ("Transactions & workflows", ["transaction", "workflow"]),
            ("File transfer & notifications", ["file upload", "notifications"]),
            ("Performance & availability", ["performance degradation", "response time", "service interruption", "unavailable", "session expires"]),
            ("Change & configuration", ["software update", "application update", "deployment", "configuration"]),
            ("Connectivity", ["connectivity"]),
            ("Monitoring & alerts", ["alert"]),
            ("Application functionality", ["functionality", "feature", "application service"]),
        ]
        for label, keywords in rules:
            if any(word in t for word in keywords):
                return label
        return "Other / unclassified"

    out["Issue Category"] = description.map(issue_category)
    return out


def load_master_dataframe(master_path: Path = MASTER_FILE) -> pd.DataFrame:
    df = pd.read_excel(master_path, sheet_name=MASTER_SHEET)
    return enrich_incident_dataframe(df)