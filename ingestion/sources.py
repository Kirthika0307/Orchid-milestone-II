"""Load config/sources.yaml (task P1.1)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class SourceConfig(BaseModel):
    source_id: str
    description: str = ""
    listing_url: str | None = None
    link_selector: str | None = None
    link_pattern: str | None = None
    known_documents: list[str] = Field(default_factory=list)
    format: Literal["pdf", "html"] = "pdf"
    refresh: Literal["weekly", "monthly"] = "monthly"
    phase: str
    enabled: bool = False
    # Validation rules: rows missing these go to the review queue (task P1.15).
    expects_permission_number: bool = False
    expects_approval_date: bool = True
    # Origin when the table has no origin column (task P1.14).
    default_origin: Literal["imported", "domestic", "unknown"] = "unknown"
    # Merge the text rows between a table's record rules into one row before stitching
    # (ingestion/extract/pdfplumber_extractor.py). Only for sources checked to need it.
    record_bands: bool = False


def load_sources(config_dir: Path) -> list[SourceConfig]:
    data = yaml.safe_load((config_dir / "sources.yaml").read_text(encoding="utf-8"))
    return [SourceConfig.model_validate(item) for item in data["sources"]]


def get_source(sources: list[SourceConfig], source_id: str) -> SourceConfig:
    for source in sources:
        if source.source_id == source_id:
            return source
    known = ", ".join(s.source_id for s in sources)
    raise KeyError(f"Unknown source_id {source_id!r}. Known sources: {known}")
