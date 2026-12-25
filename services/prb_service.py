"""Load Problem Record (PRB) documents from Word files in data/PRB."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pandas as pd
from docx import Document

HEADER_PATTERNS = [
    ("prb_number", re.compile(r"^(?:prb\s*(?:id|number|no\.?))\s*:?\s*(.*)$", re.I)),
    ("prb_number", re.compile(r"^(?:problem\s*(?:record\s*)?(?:id|number|no\.?))\s*:?\s*(.*)$", re.I)),
    ("title", re.compile(r"^title\s*:?\s*(.*)$", re.I)),
    ("issue", re.compile(r"^(?:issue|symptoms?|problem|description)\s*:?\s*(.*)$", re.I)),
    ("steps", re.compile(r"^(?:steps to resolve|resolution steps|steps|resolution|workaround)\s*:?\s*(.*)$", re.I)),
    ("expected_result", re.compile(r"^expected result\s*:?\s*(.*)$", re.I)),
    ("escalation", re.compile(r"^escalation\s*:?\s*(.*)$", re.I)),
]

PRB_COLUMNS = [
    "prb_number",
    "title",
    "issue",
    "steps",
    "steps_text",
    "expected_result",
    "escalation",
    "source_file",
    "full_text",
]


def _match_header(line: str) -> tuple[str | None, str | None]:
    for key, pattern in HEADER_PATTERNS:
        match = pattern.match(line.strip())
        if match:
            return key, match.group(1).strip()
    return None, None


def _extract_lines(document: Document) -> list[str]:
    lines: list[str] = []
    for paragraph in document.paragraphs:
        for raw_line in paragraph.text.splitlines():
            raw_line = raw_line.strip()
            if raw_line:
                lines.append(raw_line)
    for table in document.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                lines.extend(cells)
    return lines


def parse_prb_docx(file_path: str | Path) -> dict[str, Any]:
    path = Path(file_path)
    document = Document(str(path))
    lines = _extract_lines(document)
    sections: dict[str, list[str]] = {
        "prb_number": [],
        "title": [],
        "issue": [],
        "steps": [],
        "expected_result": [],
        "escalation": [],
    }
    current_section: str | None = None

    for line in lines:
        key, inline_value = _match_header(line)
        if key:
            current_section = key
            if inline_value:
                sections[key].append(inline_value)
        elif current_section:
            sections[current_section].append(line)

    prb_number = " ".join(sections["prb_number"]).strip() or path.stem
    steps = [part.strip() for part in sections["steps"] if part.strip()]
    return {
        "prb_number": prb_number,
        "title": " ".join(sections["title"]).strip(),
        "issue": " ".join(sections["issue"]).strip(),
        "steps": steps,
        "steps_text": " ".join(steps),
        "expected_result": " ".join(sections["expected_result"]).strip(),
        "escalation": " ".join(sections["escalation"]).strip(),
        "source_file": path.name,
        "full_text": "\n".join(lines),
    }


def load_prbs_from_docx(data_dir: str | Path) -> tuple[pd.DataFrame, list[str]]:
    root = Path(data_dir)
    files = sorted(root.rglob("*.docx")) if root.exists() else []
    records: list[dict[str, Any]] = []
    errors: list[str] = []

    for file_path in files:
        if file_path.name.startswith("~$"):
            continue
        try:
            records.append(parse_prb_docx(file_path))
        except Exception as exc:
            errors.append(f"{file_path.name}: {exc}")

    return pd.DataFrame(records, columns=PRB_COLUMNS), errors