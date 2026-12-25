"""ServiceNow REST API client service."""
from __future__ import annotations

import time
from datetime import date
from typing import Callable

import pandas as pd
import requests

from services.config import (
    CANONICAL_COLUMNS,
    PAGE_SIZE,
    SN_TO_STREAMLIT_FIELDS,
    get_servicenow_credentials,
)


def _extract_display_value(cell: object) -> str:
    if isinstance(cell, dict):
        return str(cell.get("display_value") or cell.get("value") or "").strip()
    if cell is None:
        return ""
    return str(cell).strip()


def fetch_incidents(
    start_date: date,
    end_date: date,
    progress_callback: Callable[[int, str], None] | None = None,
) -> pd.DataFrame:
    """Retrieve incidents opened between start_date and end_date (inclusive)."""
    api_url, username, password = get_servicenow_credentials()

    start_str = f"{start_date.strftime('%Y-%m-%d')} 00:00:00"
    end_str = f"{end_date.strftime('%Y-%m-%d')} 23:59:59"
    query = f"opened_at>={start_str}^opened_at<={end_str}^ORDERBYopened_at"

    params = {
        "sysparm_limit": PAGE_SIZE,
        "sysparm_offset": 0,
        "sysparm_fields": ",".join(SN_TO_STREAMLIT_FIELDS.keys()),
        "sysparm_display_value": "true",
        "sysparm_exclude_reference_link": "true",
        "sysparm_query": query,
    }

    records: list[dict] = []
    with requests.Session() as session:
        session.auth = (username, password)
        session.headers.update({"Accept": "application/json"})

        while True:
            response = session.get(api_url, params=params, timeout=60)
            if response.status_code in (401, 403):
                raise RuntimeError(
                    f"ServiceNow authentication/permission failed (HTTP {response.status_code})."
                )
            response.raise_for_status()

            batch = response.json().get("result")
            if not isinstance(batch, list):
                raise RuntimeError("Unexpected ServiceNow response: 'result' is not a list.")
            if not batch:
                break

            records.extend(batch)
            if progress_callback:
                progress_callback(len(records), f"Downloaded {len(records):,} incidents from ServiceNow...")

            if len(batch) < PAGE_SIZE:
                break

            params["sysparm_offset"] += PAGE_SIZE
            time.sleep(0.15)

    if not records:
        return pd.DataFrame(columns=list(SN_TO_STREAMLIT_FIELDS.values()))

    rows = [
        {
            st_col: _extract_display_value(item.get(sn_col))
            for sn_col, st_col in SN_TO_STREAMLIT_FIELDS.items()
        }
        for item in records
    ]

    df = pd.DataFrame(rows)
    df["Created"] = pd.to_datetime(df["Created"], errors="coerce")
    df["Closed"] = pd.to_datetime(df["Closed"], errors="coerce")

    ordered_cols = CANONICAL_COLUMNS + [c for c in df.columns if c not in CANONICAL_COLUMNS]
    return df[ordered_cols]