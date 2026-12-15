"""Extract raw CSV datasets from the landing directory."""

from __future__ import annotations

import csv
import logging
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

RAW_FILES = {
    "leads": "leads.csv",
    "activities": "activities.csv",
    "opportunities": "opportunities.csv",
    "orders": "orders.csv",
    "tickets": "tickets.csv",
}


@dataclass(frozen=True)
class RawDatasets:
    """Container holding raw row dictionaries for all five CRM extracts."""

    leads: list[dict[str, str]]
    activities: list[dict[str, str]]
    opportunities: list[dict[str, str]]
    orders: list[dict[str, str]]
    tickets: list[dict[str, str]]


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.exists():
        raise FileNotFoundError(f"Required raw extract missing: {path}")
    with path.open("r", newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def extract_all(raw_dir: Path) -> RawDatasets:
    """Extract all five CRM CSV files and log raw record counts."""
    datasets = RawDatasets(
        leads=_read_csv(raw_dir / RAW_FILES["leads"]),
        activities=_read_csv(raw_dir / RAW_FILES["activities"]),
        opportunities=_read_csv(raw_dir / RAW_FILES["opportunities"]),
        orders=_read_csv(raw_dir / RAW_FILES["orders"]),
        tickets=_read_csv(raw_dir / RAW_FILES["tickets"]),
    )
    logger.info(
        "EXTRACT counts | leads=%d activities=%d opportunities=%d orders=%d tickets=%d",
        len(datasets.leads),
        len(datasets.activities),
        len(datasets.opportunities),
        len(datasets.orders),
        len(datasets.tickets),
    )
    return datasets
