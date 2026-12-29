# 📊 IT Incident Intelligence Dashboard

An interactive IT operations analytics platform that connects directly to **ServiceNow**, stores your cumulative incident history locally, generates executive **Fishbone Word reports**, and uses local AI similarity matching to find recurring issues and recommend **Problem Records (PRB)**—all without relying on external cloud LLMs.

---

## 📑 Table of Contents

* [📌 About & Key Features](#-about--key-features)
* [📂 Project Structure & File Roles](#-project-structure--file-roles)
* [🧪 Demo Data Included (Preview Mode)](#-demo-data-included-preview-mode)
* [🔗 ServiceNow Connection & Role Setup](#-servicenow-connection--role-setup)
* [⚙️ Local Setup & Installation](#%EF%B8%8F-local-setup--installation)
* [🛡️ GitHub Security Checklist](#%EF%B8%8F-github-security-checklist)

---

## 📌 About & Key Features

* **Automated ServiceNow Sync:** Pulls incident data straight from your ServiceNow instance into a single master Excel file (`data/master/total_incident_data.xlsx`). On startup, it checks the latest recorded month and only fetches the missing gap—avoiding duplicates.
* **Custom File Upload & Smart Column Mapping:** Upload any Excel (`.xlsx`, `.xlsm`) or CSV file. If column names differ from the standard layout, the **Data Sync & Schema Config** page lets you map your columns to the dashboard using simple dropdowns.
* **Executive Analytics & Trends:** Dark- and light-theme-aware interactive views covering *Executive Overview*, *Incident Trends* (including **Aged Incidents > 15 Days** and open tickets by region), *Resolution Outcomes*, and *Service & Ownership*.
* **Fishbone Analysis & Word Export:** Automatically compares the latest 3 calendar months across active regions, resolution codes, and service offerings—with a one-click **Download Fishbone Report (`.docx`)** button containing Priority 1 & 2 incidents at the top.
* **Similar Incident Finder & Proactive PRB Engine:** Uses a local Sentence-Transformer model (`all-MiniLM-L6-v2`) to match similar incidents, surface past resolutions, adjust matching accuracy with an interactive slider (default **80%**), and flag **Recommended PRBs** (3+ similar issues in the same service/region, or open > 30 days).

---

## 📂 Project Structure & File Roles

The project is organized using a clean, modular service architecture so every part is easy to understand and maintain:

```text
it_incident_dashboard/
├── .env                              # Your private ServiceNow credentials (never push to GitHub!)
├── .gitignore                        # Keeps passwords and venv out of GitHub
├── requirements.txt                  # List of Python libraries needed to run the app
├── app.py                            # Main dashboard interface, navigation, charts, and filters
├── README.md                         # Project documentation and setup guide
├── data/
│   └── master/
│       └── total_incident_data.xlsx  # Bundled demo data (replace or delete to use live data)
└── services/
    ├── __init__.py                   # Marks the services folder as a Python package
    ├── config.py                     # Central settings, file paths, and ServiceNow field mappings
    ├── servicenow_service.py         # Connects to ServiceNow API and downloads incident batches
    ├── storage_service.py            # Reads, merges, deduplicates, and maps uploaded Excel/CSV files
    ├── sync_ui_service.py            # Handles the first-time setup screen and sync check controls
    ├── fishbone_docx_service.py      # Builds the formatted Fishbone Analysis Word (.docx) report
    ├── rag_service.py                # Converts incident text into searchable local AI embeddings
    ├── resolution_service.py         # Clusters similar issues and flags Recommended PRB candidates
    └── explorer_ui_service.py        # UI for Similar Incident Finder, accuracy slider, and PRB drafts
```

### What Each File Does (In Plain English)

| File | Role & Responsibility |
| :--- | :--- |
| **`app.py`** | The main control center. It builds the sidebar, theme styling, global filters, and every dashboard page (*Executive overview*, *Fishbone*, *Incident trends*, *Resolution outcomes*, *Service & ownership*, *Recommended PRB*, *Incident explorer*, and *Data Sync & Schema Config*). |
| **`services/config.py`** | Stores the master file location, loads your `.env` credentials safely, and defines how ServiceNow column names (like `opened_at`, `close_code`) translate into dashboard column names (`Created`, `Resolution Code Type`). |
| **`services/servicenow_service.py`** | The messenger. It logs into ServiceNow securely over HTTPS, downloads incidents in batches of 500 for the requested date range, and formats them neatly into a table. |
| **`services/storage_service.py`** | The librarian. It checks what month your master Excel file is updated to, combines newly downloaded tickets without creating duplicates, auto-detects column names in custom uploads, and adds helper columns like *Resolution Outcome* and *Issue Category*. |
| **`services/sync_ui_service.py`** | The setup assistant. If no master file exists yet, it shows a date-range picker (defaulting to the last 3 complete months). If the file exists, it shows whether new months are available to sync. |
| **`services/fishbone_docx_service.py`** | The report writer. Generates a clean, presentation-ready Word (`.docx`) document with a **Priority 1 & 2** table at the top, a 3-month location summary, and shaded **Resolution Code → Service Offering** breakdowns. |
| **`services/rag_service.py`** | The search brain. Uses a lightweight, offline AI model (`all-MiniLM-L6-v2`) to understand the *meaning* of incident descriptions so it can find similar issues even when phrased differently. |
| **`services/resolution_service.py`** | The PRB analyst. Groups similar incidents by Service Offering and Location, checks how long tickets have been open, and flags issues that need a **Problem Record (PRB)** based on your accuracy slider threshold. |
| **`services/explorer_ui_service.py`** | The search workspace. Preloads the AI model in the background at startup for faster searches, lets users search by *Service Offering*, *Description*, and *Short Description*, and provides an editable PRB draft downloader. |

---

## 🧪 Demo Data Included (Preview Mode)

To help anyone explore the dashboard immediately after cloning the repository—without needing ServiceNow credentials first—this project includes a **sample demo dataset** at:

```text
data/master/total_incident_data.xlsx
```

### How to Switch to Your Own Real Data

You have three easy options:

1. **Fetch Live Data from ServiceNow:**
   * Delete `data/master/total_incident_data.xlsx`.
   * Configure your ServiceNow credentials in `.env` (see [ServiceNow Connection & Role Setup](#-servicenow-connection--role-setup)).
   * Run `streamlit run app.py`. The app will automatically detect that the file is missing, ask you to choose a date range (defaulting to the **last 3 complete months**), download your real incidents, and create a fresh `total_incident_data.xlsx`.
2. **Replace with Your Existing Master File:**
   * Copy your own Excel file into `data/master/` and name it **`total_incident_data.xlsx`** (replacing the demo file).
   * Refresh or restart the dashboard to immediately view your data.
3. **Upload Temporarily in the Sidebar:**
   * Keep the demo file as-is and use the **Optional: Upload custom Excel / CSV** uploader in the sidebar to inspect another file. If your column names are different, use the **Data Sync & Schema Config** page to map them.

---

## 🔗 ServiceNow Connection & Role Setup

Before fetching live data, you need a ServiceNow account that is allowed to **read** the `incident` table via the REST API. You can either use an existing account or ask your ServiceNow administrator to create a dedicated integration user.

### Step 1: Create or Select a ServiceNow User Account

1. Log in to your ServiceNow instance as an administrator.
2. Navigate to **User Administration → Users** and click **New** (or open an existing service account).
3. Fill in a clear **User ID** (e.g., `incident_dashboard_api`) and set a strong **Password**.
4. Ensure **Active** is checked and **Web service access only** is checked *(recommended for API-only accounts)*.
5. Save the record.

### Step 2: Assign the Required ServiceNow Roles

Open the user record, scroll to the **Roles** tab at the bottom, click **Edit...**, and add these roles:

* **`itil`** — Grants read access to ITIL tables including the `incident` table, assignments, priorities, and resolution details.
* **`rest_api_explorer`** *(Optional)* — Helpful if you want to test queries inside ServiceNow's built-in API Explorer before running the app.
* **`snc_read_only`** *(Recommended if using a dedicated read-only account)* — Restricts the user to read-only operations so it can safely fetch incident data without accidentally modifying records.
* **`snc_internal`** — Standard internal user role assigned automatically in most ServiceNow instances.

> **Note for Admins:** If your organization uses stricter Table API ACLs, make sure the account also has `read` access on the `incident` table (`api/now/table/incident`) and any referenced fields (`location`, `service_offering`, `assignment_group`, `assigned_to`).

### Step 3: Build Your ServiceNow API URL

Your API URL follows this format:

```text
https://<your-instance-name>.service-now.com/api/now/table/incident
```

Replace `<your-instance-name>` with your actual ServiceNow subdomain (for example, `https://dev12345.service-now.com/api/now/table/incident`).

---

## ⚙️ Local Setup & Installation

### Prerequisites

* **Python 3.10 or newer**
* **Git** (optional, for cloning from GitHub)
* Active internet connection on the **first run** (to download the `all-MiniLM-L6-v2` model once; subsequent runs use the local cache).

### 1. Clone the Repository

```bash
git clone https://github.com/<your-username>/<your-repo-name>.git
cd <your-repo-name>
```

### 2. Create and Activate a Virtual Environment (`venv`)

```bash
python -m venv venv
```

* **Windows (PowerShell):**

  ```powershell
  .\venv\Scripts\Activate.ps1
  ```
* **Windows (Command Prompt):**

  ```cmd
  venv\Scripts\activate.bat
  ```
* **macOS / Linux:**

  ```bash
  source venv/bin/activate
  ```

### 3. Install Dependencies

```bash
pip install -r requirements.txt
```

### 4. Configure Your `.env` File *(Required only for live ServiceNow sync)*

If you want to pull live data from ServiceNow, create a file named **`.env`** in the root project folder (next to `app.py`) and paste your credentials:

```env
SN_API_URL=https://your-instance.service-now.com/api/now/table/incident
SN_USERNAME=your_servicenow_username
SN_PASSWORD=your_servicenow_password
```

> 🔒 **Security Reminder:** Never commit your `.env` file or real company incident data to a public GitHub repository. Only keep anonymized/demo data tracked in Git.

### 5. Run the Dashboard

```bash
streamlit run app.py
```

* **With Demo Data:** The dashboard opens immediately with sample incidents so you can explore every page and feature right away.
* **With Live ServiceNow Data:** Delete `data/master/total_incident_data.xlsx`, configure `.env`, and run `streamlit run app.py` to launch the first-time setup picker.

---

## 🛡️ GitHub Security Checklist

Before pushing changes to GitHub, make sure your `.gitignore` excludes credentials and virtual environments (while keeping only the demo dataset tracked if desired):

```gitignore
.env
venv/
__pycache__/
*.pyc
*.docx
*.pbip
*.pbix
```