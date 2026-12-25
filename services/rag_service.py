"""Sentence-Transformer retrieval for historical incidents (no external DOCX dependency)."""
from __future__ import annotations

import re
from typing import Any

import numpy as np
import pandas as pd

DEFAULT_MODEL = "all-MiniLM-L6-v2"


def clean_text(value: Any) -> str:
    if value is None or pd.isna(value):
        return ""
    text = str(value).casefold()
    text = re.sub(r"[^a-z0-9+#.\s_-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def incident_document(row: pd.Series) -> str:
    short_desc = str(row.get("Short Description", "") or "").strip()
    desc = str(row.get("Description", "") or "").strip()
    combined_desc = f"{short_desc}. {desc}" if short_desc and short_desc != desc else (desc or short_desc)
    return clean_text(
        f"Service offering: {row.get('Service Offering', '')}. "
        f"Incident description: {combined_desc}"
    )


def field_match(query_value: str, historical_value: Any) -> float:
    query = clean_text(query_value)
    historical = clean_text(historical_value)
    if not query or not historical:
        return 0.0
    if query == historical:
        return 1.0
    if query in historical or historical in query:
        return 0.7
    return 0.0


def _contains_value(series: pd.Series, requested: str) -> pd.Series:
    needle = clean_text(requested)
    values = series.fillna("").astype(str).map(clean_text)
    exact = values.eq(needle)
    return exact if exact.any() else values.str.contains(re.escape(needle), na=False)


class RAGRetriever:
    """Local semantic retriever for historical incident analysis and PRB eligibility."""

    def __init__(
        self,
        incidents: pd.DataFrame,
        model_name: str = DEFAULT_MODEL,
        model: Any | None = None,
    ) -> None:
        self.incidents = incidents.fillna("").copy()
        for column in ["Service Offering", "Short Description", "Description", "Location", "Resolution Code Type"]:
            if column not in self.incidents.columns:
                self.incidents[column] = ""
        if model is None:
            from sentence_transformers import SentenceTransformer

            model = SentenceTransformer(model_name)
        self.model = model
        self.incident_docs = self.incidents.apply(incident_document, axis=1).tolist()
        self.incident_embeddings = self._encode(self.incident_docs)

    def _encode(self, documents: list[str]) -> np.ndarray:
        if not documents:
            dimension = self.model.get_sentence_embedding_dimension()
            return np.zeros((0, dimension), dtype=np.float32)
        return np.asarray(
            self.model.encode(
                documents,
                convert_to_numpy=True,
                normalize_embeddings=True,
                show_progress_bar=False,
                batch_size=64,
            ),
            dtype=np.float32,
        )

    def _query_embedding(self, service_offering: str, description: str, short_description: str = "") -> np.ndarray:
        combined_desc = " ".join(p for p in [short_description.strip(), description.strip()] if p).strip()
        query = " ".join(
            [
                f"Service offering: {service_offering}" if service_offering.strip() else "",
                f"Incident description: {combined_desc}" if combined_desc else "",
            ]
        ).strip()
        return np.asarray(
            self.model.encode(
                [clean_text(query)],
                convert_to_numpy=True,
                normalize_embeddings=True,
                show_progress_bar=False,
            ),
            dtype=np.float32,
        )[0]

    @staticmethod
    def _cosine(query_embedding: np.ndarray, embeddings: np.ndarray) -> np.ndarray:
        if embeddings.size == 0:
            return np.zeros(0, dtype=np.float32)
        return np.clip(embeddings @ query_embedding, 0.0, 1.0)

    def _score_incidents(
        self,
        service_offering: str,
        description: str,
        short_description: str = "",
    ) -> pd.DataFrame:
        if self.incidents.empty:
            result = self.incidents.copy()
            for column in ["semantic_score", "structured_score", "hybrid_score"]:
                result[column] = pd.Series(dtype=float)
            return result

        query_embedding = self._query_embedding(service_offering, description, short_description)
        results = self.incidents.copy()
        results["semantic_score"] = self._cosine(query_embedding, self.incident_embeddings)
        results["service_match"] = (
            results["Service Offering"].map(lambda value: field_match(service_offering, value))
            if service_offering.strip()
            else 0.0
        )

        if service_offering.strip():
            results["structured_score"] = results["service_match"]
            results["hybrid_score"] = (
                results["semantic_score"] * 0.80 + results["structured_score"] * 0.20
            )
        else:
            results["structured_score"] = 0.0
            results["hybrid_score"] = results["semantic_score"]

        return results.sort_values(
            ["hybrid_score", "semantic_score"], ascending=False, kind="stable"
        ).reset_index(drop=True)

    def search_incidents(
        self,
        service_offering: str,
        description: str,
        short_description: str = "",
        top_k: int = 10,
    ) -> pd.DataFrame:
        return self._score_incidents(service_offering, description, short_description).head(top_k).copy()

    def search_incidents_by_location(
        self,
        service_offering: str,
        description: str,
        location: str,
        short_description: str = "",
        resolution_code: str = "",
        top_k: int = 10,
    ) -> pd.DataFrame:
        if not location.strip():
            return self._score_incidents(service_offering, description, short_description).head(0).copy()

        results = self._score_incidents(service_offering, description, short_description)
        results = results.loc[_contains_value(results["Location"], location)]
        if resolution_code.strip():
            results = results.loc[
                _contains_value(results["Resolution Code Type"], resolution_code)
            ]
        return results.head(top_k).reset_index(drop=True)