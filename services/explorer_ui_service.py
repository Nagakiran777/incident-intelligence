"""Similar Incident Finder & Data-Driven PRB Eligibility UI."""
from __future__ import annotations

import hashlib
import threading
from datetime import datetime
from io import BytesIO

import pandas as pd
import streamlit as st
from docx import Document

from services.rag_service import RAGRetriever
from services.resolution_service import ResolutionEngine


@st.cache_resource(show_spinner=False)
def load_sentence_model():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer("all-MiniLM-L6-v2")


def preload_model_in_background() -> None:
    """Trigger SentenceTransformer loading in a background thread on startup."""
    if st.session_state.get("_model_preload_started"):
        return
    st.session_state["_model_preload_started"] = True

    def _worker() -> None:
        try:
            load_sentence_model()
        except Exception:
            pass

    threading.Thread(target=_worker, daemon=True).start()


def _incident_table(matches: pd.DataFrame) -> pd.DataFrame:
    columns = [
        "Match score (%)",
        "Number",
        "Service Offering",
        "Short Description",
        "Description",
        "Resolution Code Type",
        "Resolution Details",
        "Priority",
        "Location",
        "Assignment Group",
        "Created",
        "Closed",
    ]
    out = matches.copy()
    if "hybrid_score" in out.columns:
        out["Match score (%)"] = (out["hybrid_score"].clip(0, 1) * 100).round(1)
    for column in columns:
        if column not in out.columns:
            out[column] = ""
    return out[columns]


def _make_prb_docx(editable_values: pd.DataFrame) -> bytes:
    document = Document()
    document.add_heading("Problem Record (PRB) Draft", level=1)
    document.add_paragraph("Generated from historical incident pattern analysis.")
    table = document.add_table(rows=1, cols=2)
    table.style = "Table Grid"
    table.rows[0].cells[0].text = "Field"
    table.rows[0].cells[1].text = "Value"
    for _, row in editable_values.iterrows():
        cells = table.add_row().cells
        cells[0].text = str(row.get("Field", ""))
        cells[1].text = str(row.get("Value", "") or "")
    buffer = BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def render_incident_explorer(df_all: pd.DataFrame) -> None:
    st.header("Similar Incident Finder & PRB Evaluation")
    st.caption(
        "Find matching historical incidents, view past resolutions, and check whether a Problem Record (PRB) is recommended or was already created."
    )

    if df_all.empty:
        st.warning("No incident records are available.")
        return

    st.subheader("Search Incident Details")
    with st.form("similar_incident_finder_form", clear_on_submit=False):
        col1, col2 = st.columns(2)
        with col1:
            service_offering = st.text_input(
                "Service Offering *",
                placeholder="e.g. GitLab, Databricks, SAP, VPN",
            )
            short_description = st.text_input(
                "Short Description (Optional)",
                placeholder="Brief one-line summary of the issue",
            )
            location = st.text_input(
                "Location / Region (Optional)",
                placeholder="Filter regional recurrence (e.g. Bengaluru, EMEA)",
            )
        with col2:
            description = st.text_area(
                "Description *",
                placeholder="Describe the incident symptoms, error messages, and impact…",
                height=165,
            )
        accuracy_pct = st.slider(
            "Matching accuracy threshold (%)",
            min_value=50,
            max_value=100,
            value=80,
            step=1,
            help="Only incidents scoring at or above this percentage are counted toward PRB eligibility.",
        )
        submitted = st.form_submit_button("Find Similar Incidents & Check PRB", type="primary", use_container_width=True)

    if submitted:
        if not service_offering.strip() and not description.strip() and not short_description.strip():
            st.warning("Enter a Service Offering or Description before searching.")
            return
        with st.spinner("Analyzing historical incidents and evaluating PRB rules…"):
            model = load_sentence_model()
            retriever = RAGRetriever(incidents=df_all, model=model)
            engine = ResolutionEngine(retriever=retriever, full_df=df_all)
            result = engine.analyze(
                service_offering=service_offering.strip(),
                description=description.strip(),
                short_description=short_description.strip(),
                location=location.strip(),
                min_similarity=accuracy_pct / 100.0,
            )
        query_payload = {
            "service_offering": service_offering.strip(),
            "short_description": short_description.strip(),
            "description": description.strip(),
            "location": location.strip(),
            "accuracy_pct": accuracy_pct,
        }
        search_id = hashlib.sha1(repr(query_payload).encode("utf-8")).hexdigest()[:12]
        st.session_state["explorer_result"] = result
        st.session_state["explorer_query"] = query_payload
        st.session_state["explorer_search_id"] = search_id

    result = st.session_state.get("explorer_result")
    query_payload = st.session_state.get("explorer_query", {})
    search_id = st.session_state.get("explorer_search_id", "init")

    if result is None:
        st.info("Enter the incident details above and click **Find Similar Incidents & Check PRB**.")
        return

    historical = result["historical_incidents"]
    location_historical = result["location_incidents"]
    resolution_steps = result["resolution_steps"]
    prb_info = result["prb_assessment"]
    used_pct = query_payload.get("accuracy_pct", 72)

    st.divider()
    st.subheader("1. Problem Record (PRB) Assessment")
    if prb_info["already_created"]:
        existing_ids = ", ".join(prb_info["existing_prb_refs"]) if prb_info["existing_prb_refs"] else "Flagged in Recommended PRBs"
        st.warning(
            f"**Prior PRB Detected:** A Problem Record or PRB recommendation already exists for this recurring issue ({existing_ids})."
        )
        if not prb_info["prior_recommended"].empty:
            st.dataframe(prb_info["prior_recommended"], use_container_width=True, hide_index=True)

    if prb_info["eligible"]:
        reasons_bullets = "\n".join(f"- {r}" for r in prb_info["reasons"])
        st.error(f"**Recommended for PRB Creation ({prb_info['match_count']} matching incident(s)):**\n{reasons_bullets}")
    else:
        st.success(
            f"**Not Currently Eligible for PRB:** Found **{prb_info['match_count']}** incident(s) at ≥{used_pct}% match (threshold: 3+ occurrences) and no matching ticket open > 30 days."
        )

    if prb_info["eligible"] or st.checkbox("Create PRB draft manually anyway", key=f"manual_prb_{search_id}"):
        with st.expander("Draft & Export Problem Record (PRB)", expanded=prb_info["eligible"]):
            cluster = prb_info["matching_cluster"]
            related_tickets = ", ".join(cluster["Number"].astype(str).tolist()) if not cluster.empty else ""
            default_group = (
                str(cluster["Assignment Group"].dropna().mode().iloc[0])
                if not cluster.empty and not cluster["Assignment Group"].dropna().empty
                else ""
            )
            draft_rows = [
                ("Service Offering", query_payload.get("service_offering", "")),
                ("Region / Location", query_payload.get("location", "")),
                ("Matched Incident Count", str(prb_info["match_count"])),
                ("Trigger Reason", " | ".join(prb_info["reasons"]) or "Manual escalation"),
                ("Assignment Group", default_group),
                ("Short Description", query_payload.get("short_description") or query_payload.get("description", "")[:120]),
                ("Detailed Description", query_payload.get("description", "")),
                ("Related Incident Numbers", related_tickets),
                ("Known Workaround / Resolution", resolution_steps[0]["steps"] if resolution_steps else ""),
            ]
            edited_prb = st.data_editor(
                pd.DataFrame(draft_rows, columns=["Field", "Value"]),
                use_container_width=True,
                hide_index=True,
                key=f"prb_draft_editor_{search_id}",
            )
            st.download_button(
                "Download PRB Draft (.docx)",
                data=_make_prb_docx(edited_prb),
                file_name=f"PRB_Draft_{datetime.now().strftime('%Y%m%d_%H%M%S')}.docx",
                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                key=f"prb_dl_{search_id}",
            )

    st.subheader(f"2. Similar Historical Incidents — {len(historical)} matched (≥{used_pct}%)")
    if historical.empty:
        st.info(f"No incidents matched at ≥{used_pct}%. Try lowering the matching accuracy slider.")
    else:
        st.dataframe(_incident_table(historical), use_container_width=True, hide_index=True, height=380)

    if query_payload.get("location"):
        st.subheader(f"3. Regional Matches ({query_payload['location']}) — {len(location_historical)} matched")
        if location_historical.empty:
            st.info(f"No matching incidents found in location '{query_payload['location']}' at ≥{used_pct}%.")
        else:
            st.dataframe(_incident_table(location_historical), use_container_width=True, hide_index=True, height=280)

    st.subheader("4. Historical Resolution Details")
    if resolution_steps:
        for idx, step in enumerate(resolution_steps, start=1):
            with st.expander(f"{idx}. {step['reference']} ({step['relevance'] * 100:.1f}% match) — {step['resolution_code'] or 'Resolution'}"):
                st.write(step["steps"])
    else:
        st.info("No resolution details recorded on the matched incidents.")
