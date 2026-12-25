"""Data-driven PRB recommendation and resolution analysis using semantic clustering."""
from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

from services.rag_service import RAGRetriever, clean_text


def _encode_texts(texts: list[str], model: Any | None = None) -> np.ndarray:
    """Encode descriptions into normalized embeddings using the shared SentenceTransformer."""
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    if model is None:
        from services.explorer_ui_service import load_sentence_model

        model = load_sentence_model()
    return np.asarray(
        model.encode(
            texts,
            convert_to_numpy=True,
            normalize_embeddings=True,
            show_progress_bar=False,
            batch_size=64,
        ),
        dtype=np.float32,
    )


def build_recommended_prbs(
    df: pd.DataFrame,
    min_similarity: float = 0.80,
    model: Any | None = None,
) -> pd.DataFrame:
    """Scan all incidents and identify PRB candidates based on two rules:
    1. Semantically similar issues (>= min_similarity) occurring >= 3 times under the same Service Offering + Location.
    2. Single incident still open (Closed is null) for > 30 days.
    """
    columns = [
        "Suggested PRB",
        "Trigger Reason",
        "Service Offering",
        "Region / Location",
        "Incident Count",
        "Max Days Open",
        "Incident Numbers",
        "Issue Summary",
        "Latest Resolution / Status",
    ]
    if df.empty:
        return pd.DataFrame(columns=columns)

    now = pd.Timestamp.now()
    work = df.copy().reset_index(drop=True)
    work["Created_dt"] = pd.to_datetime(work["Created"], errors="coerce")
    work["Closed_dt"] = pd.to_datetime(work["Closed"], errors="coerce")
    work["_Service"] = (
        work["Service Offering"].fillna("(Unspecified)").astype(str).str.strip().replace("", "(Unspecified)")
    )
    work["_Location"] = (
        work["Location"].fillna("(Unspecified)").astype(str).str.strip().replace("", "(Unspecified)")
    )
    work["_ShortDesc"] = work.get("Short Description", pd.Series("", index=work.index)).fillna("").astype(str).str.strip()
    work["_Desc"] = work.get("Description", pd.Series("", index=work.index)).fillna("").astype(str).str.strip()
    work["_Pattern"] = (
        work["_ShortDesc"]
        .where(work["_ShortDesc"].ne(""), work["_Desc"].str.split(".", n=1).str[0])
        .str.strip()
    )
    work["_Doc"] = (
        "Service offering: " + work["_Service"] + ". Incident description: " + work["_Pattern"] + " " + work["_Desc"]
    ).map(clean_text)

    recommendations: list[dict[str, Any]] = []
    prb_counter = 1
    threshold_pct = int(round(min_similarity * 100))

    # Rule 1: Semantic clustering (>= min_similarity) inside each (Service Offering, Location)
    valid_idx = work.index[work["_Pattern"].ne("")].tolist()
    if valid_idx:
        embeddings = _encode_texts(work.loc[valid_idx, "_Doc"].tolist(), model=model)
        pos_map = {orig_i: emb_i for emb_i, orig_i in enumerate(valid_idx)}

        for (service, location), grp in work.loc[valid_idx].groupby(["_Service", "_Location"], dropna=False):
            if len(grp) < 3:
                continue

            indices = grp.index.tolist()
            emb_indices = [pos_map[i] for i in indices]
            sub_emb = embeddings[emb_indices]
            sim_matrix = np.clip(sub_emb @ sub_emb.T, 0.0, 1.0)

            visited: set[int] = set()
            for local_i in range(len(indices)):
                if local_i in visited:
                    continue
                cluster_local = [
                    local_j
                    for local_j in range(len(indices))
                    if local_j not in visited and sim_matrix[local_i, local_j] >= min_similarity
                ]
                for local_j in cluster_local:
                    visited.add(local_j)

                if len(cluster_local) >= 3:
                    cluster_rows = work.loc[[indices[j] for j in cluster_local]]
                    tickets = cluster_rows["Number"].astype(str).tolist()
                    open_grp = cluster_rows.loc[
                        cluster_rows["Closed_dt"].isna() & cluster_rows["Created_dt"].notna()
                    ]
                    max_days = int((now - open_grp["Created_dt"]).dt.days.max()) if not open_grp.empty else 0
                    sample_issue = str(cluster_rows["_Pattern"].iloc[0])
                    res_notes = cluster_rows["Resolution Details"].dropna().astype(str).str.strip()
                    res_notes = res_notes[res_notes.ne("") & ~res_notes.str.casefold().isin({"nan", "none"})]
                    latest_res = res_notes.iloc[-1] if not res_notes.empty else "Still under investigation / open"

                    recommendations.append(
                        {
                            "Suggested PRB": f"PRB-REC-{prb_counter:03d}",
                            "Trigger Reason": (
                                f"Recurring issue ({len(cluster_rows)} similar incidents at ≥{threshold_pct}% match in same service & region)"
                            ),
                            "Service Offering": service,
                            "Region / Location": location,
                            "Incident Count": int(len(cluster_rows)),
                            "Max Days Open": max_days,
                            "Incident Numbers": ", ".join(tickets),
                            "Issue Summary": sample_issue,
                            "Latest Resolution / Status": latest_res,
                        }
                    )
                    prb_counter += 1

    # Rule 2: Single incident still open > 30 days
    open_mask = work["Closed_dt"].isna() & work["Created_dt"].notna()
    aged_30 = work.loc[open_mask].copy()
    if not aged_30.empty:
        aged_30["Days Open"] = (now - aged_30["Created_dt"]).dt.days
        aged_30 = aged_30.loc[aged_30["Days Open"] > 30].sort_values("Days Open", ascending=False)
        already_covered = {
            t.strip()
            for rec in recommendations
            for t in rec["Incident Numbers"].split(",")
        }
        for _, row in aged_30.iterrows():
            ticket_num = str(row["Number"]).strip()
            if ticket_num in already_covered:
                continue
            days_open = int(row["Days Open"])
            recommendations.append(
                {
                    "Suggested PRB": f"PRB-REC-{prb_counter:03d}",
                    "Trigger Reason": f"Long-running open incident (Open {days_open} days > 30-day threshold)",
                    "Service Offering": str(row["_Service"]),
                    "Region / Location": str(row["_Location"]),
                    "Incident Count": 1,
                    "Max Days Open": days_open,
                    "Incident Numbers": ticket_num,
                    "Issue Summary": str(row["_Pattern"] or row["_Desc"] or "No description"),
                    "Latest Resolution / Status": "Open — unresolved past 30 days",
                }
            )
            prb_counter += 1

    if not recommendations:
        return pd.DataFrame(columns=columns)

    return pd.DataFrame(recommendations, columns=columns).sort_values(
        ["Incident Count", "Max Days Open"], ascending=[False, False]
    ).reset_index(drop=True)


class ResolutionEngine:
    """Retrieve similar incidents, resolution steps, and data-driven PRB eligibility."""

    def __init__(self, retriever: RAGRetriever, full_df: pd.DataFrame) -> None:
        self.retriever = retriever
        self.full_df = full_df

    def analyze(
        self,
        service_offering: str,
        description: str,
        short_description: str = "",
        location: str = "",
        resolution_code: str = "",
        min_similarity: float = 0.80,
    ) -> dict[str, Any]:
        all_scored = self.retriever._score_incidents(
            service_offering=service_offering,
            description=description,
            short_description=short_description,
        )
        matched_incidents = all_scored.loc[all_scored["hybrid_score"] >= min_similarity].copy()

        if location.strip():
            loc_all = self.retriever.search_incidents_by_location(
                service_offering=service_offering,
                description=description,
                location=location,
                short_description=short_description,
                resolution_code=resolution_code,
                top_k=len(all_scored),
            )
            location_matches = loc_all.loc[loc_all["hybrid_score"] >= min_similarity].copy()
        else:
            location_matches = matched_incidents.head(0).copy()

        resolution_steps: list[dict[str, Any]] = []
        seen: set[str] = set()
        for _, row in matched_incidents.iterrows():
            details = str(row.get("Resolution Details", "")).strip()
            if not details or details.casefold() in {"nan", "none", "<na>"}:
                continue
            normalized = re.sub(r"\s+", " ", details).casefold()
            if normalized in seen:
                continue
            seen.add(normalized)
            resolution_steps.append(
                {
                    "reference": str(row.get("Number", "")),
                    "service_offering": str(row.get("Service Offering", "")),
                    "resolution_code": str(row.get("Resolution Code Type", "")),
                    "relevance": float(row.get("hybrid_score", 0.0)),
                    "steps": details,
                }
            )
        resolution_steps.sort(key=lambda item: float(item["relevance"]), reverse=True)
        resolution_steps = resolution_steps[:10]

        now = pd.Timestamp.now()
        target_cluster = location_matches if location.strip() else matched_incidents
        match_count = len(target_cluster)

        max_open_days = 0
        oldest_open_ticket = ""
        if not matched_incidents.empty and "Created" in matched_incidents.columns:
            created_dt = pd.to_datetime(matched_incidents["Created"], errors="coerce")
            closed_dt = pd.to_datetime(matched_incidents["Closed"], errors="coerce")
            open_rows = matched_incidents.loc[closed_dt.isna() & created_dt.notna()].copy()
            if not open_rows.empty:
                open_rows["_days"] = (now - pd.to_datetime(open_rows["Created"])).dt.days
                idx_max = open_rows["_days"].idxmax()
                max_open_days = int(open_rows.loc[idx_max, "_days"])
                oldest_open_ticket = str(open_rows.loc[idx_max, "Number"])

        existing_prb_refs: list[str] = []
        if not matched_incidents.empty:
            for _, mrow in matched_incidents.iterrows():
                combined_text = f"{mrow.get('Resolution Code Type', '')} {mrow.get('Resolution Details', '')}"
                found_prbs = re.findall(r"\bPRB\d+\b", combined_text, flags=re.IGNORECASE)
                existing_prb_refs.extend(p.upper() for p in found_prbs)

        recommended_table = build_recommended_prbs(
            self.full_df,
            min_similarity=min_similarity,
            model=self.retriever.model,
        )
        prior_recommended = pd.DataFrame()
        if not recommended_table.empty and not matched_incidents.empty:
            matched_nums = set(matched_incidents["Number"].astype(str).str.strip())
            prior_recommended = recommended_table.loc[
                recommended_table["Incident Numbers"].apply(
                    lambda nums: bool(matched_nums.intersection({n.strip() for n in str(nums).split(",")}))
                )
            ]

        reasons: list[str] = []
        if match_count >= 3:
            loc_note = f" in region '{location}'" if location.strip() else ""
            reasons.append(
                f"{match_count} similar incident(s) matched at ≥{int(min_similarity * 100)}% accuracy{loc_note} (threshold: 3+ occurrences)."
            )
        if max_open_days > 30:
            reasons.append(
                f"Related incident {oldest_open_ticket} has remained open for {max_open_days} days (exceeds 30-day limit)."
            )

        eligible = bool(reasons)
        already_created = bool(existing_prb_refs or not prior_recommended.empty)

        return {
            "historical_incidents": matched_incidents,
            "location_incidents": location_matches,
            "resolution_steps": resolution_steps,
            "prb_assessment": {
                "eligible": eligible,
                "match_count": match_count,
                "reasons": reasons,
                "already_created": already_created,
                "existing_prb_refs": sorted(set(existing_prb_refs)),
                "prior_recommended": prior_recommended,
                "matching_cluster": target_cluster,
            },
        }
