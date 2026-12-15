"""CLI entry point and orchestrator for the CRM Lifecycle ETL pipeline."""

from __future__ import annotations

import argparse
import logging
from datetime import date
from pathlib import Path
from typing import Any

from src.clean import clean_all
from src.config import load_rules
from src.extract import extract_all
from src.load import load_warehouse, write_rejects_csv, write_team_queues
from src.score_and_route import score_and_route

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_RUN_DATE = "2026-11-16"


def _configure_logging(log_path: Path) -> logging.Handler:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
    )
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    file_handler = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    file_handler.setFormatter(formatter)
    root.addHandler(stream_handler)
    root.addHandler(file_handler)
    return file_handler


def _assert_accounting(
    raw_counts: dict[str, int],
    clean_counts: dict[str, int],
    reject_counts: dict[str, int],
) -> None:
    for entity in ("leads", "activities", "opportunities", "orders", "tickets"):
        expected = raw_counts[entity]
        actual = clean_counts[entity] + reject_counts.get(entity, 0)
        if expected != actual:
            raise RuntimeError(
                f"Accounting invariant failed for {entity}: "
                f"raw={expected} != clean={clean_counts[entity]} + rejected={reject_counts.get(entity, 0)}"
            )


def run_pipeline(
    raw_dir: Path,
    output_dir: Path,
    config_path: Path,
    run_date: date,
) -> dict[str, Any]:
    """Execute extract -> clean -> score/route -> load -> export end-to-end."""
    file_handler = _configure_logging(output_dir / "pipeline.log")
    logger = logging.getLogger(__name__)
    try:
        logger.info("Starting CRM Lifecycle ETL | run_date=%s", run_date.isoformat())

        rules = load_rules(config_path)
        raw = extract_all(raw_dir)
        clean = clean_all(raw, run_date)

        reject_counts: dict[str, int] = {}
        for rec in clean.rejects:
            reject_counts[rec.entity_type] = reject_counts.get(rec.entity_type, 0) + 1

        _assert_accounting(
            raw_counts={
                "leads": len(raw.leads),
                "activities": len(raw.activities),
                "opportunities": len(raw.opportunities),
                "orders": len(raw.orders),
                "tickets": len(raw.tickets),
            },
            clean_counts={
                "leads": len(clean.leads),
                "activities": len(clean.activities),
                "opportunities": len(clean.opportunities),
                "orders": len(clean.orders),
                "tickets": len(clean.tickets),
            },
            reject_counts=reject_counts,
        )

        routed = score_and_route(clean, rules, run_date)
        if len(routed) != len(clean.leads):
            raise RuntimeError("Every clean lead must receive exactly one routing record.")

        db_path = output_dir / "warehouse.db"
        load_warehouse(
            db_path=db_path,
            clean=clean,
            routed=routed,
            run_date_iso=run_date.isoformat(),
            rule_version=rules.rule_version,
            raw_leads_count=len(raw.leads),
        )
        write_rejects_csv(output_dir / "rejects.csv", clean.rejects)
        queue_counts = write_team_queues(output_dir / "queues", routed, rules)

        logger.info("Completed CRM Lifecycle ETL successfully.")
        return {
            "run_date": run_date.isoformat(),
            "rule_version": rules.rule_version,
            "clean_leads": len(clean.leads),
            "quarantined_total": len(clean.rejects),
            "queue_counts": queue_counts,
            "db_path": str(db_path),
        }
    finally:
        root = logging.getLogger()
        root.removeHandler(file_handler)
        file_handler.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the CRM Lifecycle ETL pipeline.")
    parser.add_argument(
        "--raw-dir",
        type=Path,
        default=DEFAULT_PROJECT_ROOT / "data" / "raw",
        help="Directory containing raw CRM CSV extracts.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_PROJECT_ROOT / "output",
        help="Directory for SQLite warehouse, rejects.csv, and team queues.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_PROJECT_ROOT / "config" / "rules.json",
        help="Path to JSON rules configuration file.",
    )
    parser.add_argument(
        "--run-date",
        type=date.fromisoformat,
        default=date.fromisoformat(DEFAULT_RUN_DATE),
        help="Reference date ('today') in YYYY-MM-DD format (default: 2026-11-16).",
    )
    args = parser.parse_args()
    run_pipeline(
        raw_dir=args.raw_dir,
        output_dir=args.output_dir,
        config_path=args.config,
        run_date=args.run_date,
    )


if __name__ == "__main__":
    main()
