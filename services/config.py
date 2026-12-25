"""Central configuration, paths, and schema definitions."""
from __future__ import annotations

import os
from pathlib import Path
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
MASTER_DIR = DATA_DIR / "master"

MASTER_FILE = MASTER_DIR / "total_incident_data.xlsx"
MASTER_SHEET = "Incident Data"
PAGE_SIZE = 500

# ServiceNow API field -> Canonical Streamlit column name
SN_TO_STREAMLIT_FIELDS: dict[str, str] = {
    "number": "Number",
    "assigned_to": "Assigned To",
    "assignment_group": "Assignment Group",
    "business_duration": "Business duration",
    "short_description": "Short Description",
    "description": "Description",
    "location": "Location",
    "service_offering": "Service Offering",
    "close_code": "Resolution Code Type",
    "close_notes": "Resolution Details",
    "opened_at": "Created",
    "closed_at": "Closed",
    "contact_type": "Channel",
    "priority": "Priority",
    "sys_id": "sys_id",
    "state": "State",
    "category": "Category",
    "subcategory": "Subcategory",
    "sys_updated_on": "Updated",
}

CANONICAL_COLUMNS: list[str] = [
    "Number",
    "Assigned To",
    "Assignment Group",
    "Business duration",
    "Short Description",
    "Description",
    "Location",
    "Service Offering",
    "Resolution Code Type",
    "Resolution Details",
    "Created",
    "Closed",
    "Channel",
    "Priority",
]

# Required columns for full dashboard functionality (used in Schema & Data Config)
DASHBOARD_REQUIRED_COLUMNS: list[str] = [
    "Number",
    "Short Description",
    "Description",
    "Service Offering",
    "Location",
    "Created",
    "Closed",
    "Resolution Code Type",
    "Resolution Details",
    "Priority",
    "Assignment Group",
    "Assigned To",
    "Channel",
    "Business duration",
]


def ensure_directories() -> None:
    MASTER_DIR.mkdir(parents=True, exist_ok=True)


def get_servicenow_credentials() -> tuple[str, str, str]:
    load_dotenv(ROOT_DIR / ".env", override=True)
    api_url = os.getenv("SN_API_URL", "").strip()
    username = os.getenv("SN_USERNAME", "").strip()
    password = os.getenv("SN_PASSWORD", "")

    if not api_url or not username or not password:
        raise ValueError(
            "Missing ServiceNow credentials. Check SN_API_URL, SN_USERNAME, and SN_PASSWORD in .env."
        )
    if not api_url.startswith("https://"):
        raise ValueError("SN_API_URL must use HTTPS.")
    return api_url, username, password