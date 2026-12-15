"""Idempotent SQLite warehouse loader and CSV work-queue / rejects exporter."""

from __future__ import annotations

import csv
import logging
import sqlite3
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.clean import CleanDatasets, RejectRecord
from src.config import RulesConfig
from src.score_and_route import PRIORITY_ORDER

logger = logging.getLogger(__name__)

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS dim_leads (
    lead_id TEXT PRIMARY KEY,
    first_name TEXT NOT NULL,
    last_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    phone TEXT,
    phone_valid INTEGER NOT NULL,
    company TEXT NOT NULL,
    company_size INTEGER,
    industry TEXT NOT NULL,
    country TEXT NOT NULL,
    source TEXT NOT NULL,
    lead_status TEXT NOT NULL,
    created_date TEXT NOT NULL,
    owner TEXT
);

CREATE TABLE IF NOT EXISTS fact_activities (
    activity_id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL REFERENCES dim_leads(lead_id),
    activity_type TEXT NOT NULL,
    activity_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_opportunities (
    opp_id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL REFERENCES dim_leads(lead_id),
    stage TEXT NOT NULL,
    amount REAL NOT NULL,
    close_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_orders (
    order_id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL REFERENCES dim_leads(lead_id),
    order_date TEXT NOT NULL,
    amount REAL NOT NULL,
    contract_end_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_tickets (
    ticket_id TEXT PRIMARY KEY,
    lead_id TEXT NOT NULL REFERENCES dim_leads(lead_id),
    opened_date TEXT NOT NULL,
    status TEXT NOT NULL,
    severity TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lead_routing (
    lead_id TEXT PRIMARY KEY REFERENCES dim_leads(lead_id),
    lifecycle_stage TEXT NOT NULL,
    assigned_team TEXT NOT NULL,
    priority TEXT NOT NULL,
    routing_reason TEXT NOT NULL,
    lead_score INTEGER NOT NULL,
    clv REAL NOT NULL,
    days_to_contract_end INTEGER,
    days_since_last_touch INTEGER NOT NULL,
    open_ticket_count INTEGER NOT NULL,
    highest_open_severity TEXT,
    open_opp_amount REAL NOT NULL,
    rule_version TEXT NOT NULL,
    run_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lead_lifecycle_snapshots (
    run_date TEXT NOT NULL,
    lead_id TEXT NOT NULL,
    lifecycle_stage TEXT NOT NULL,
    assigned_team TEXT NOT NULL,
    priority TEXT NOT NULL,
    lead_score INTEGER NOT NULL,
    clv REAL NOT NULL,
    rule_version TEXT NOT NULL,
    PRIMARY KEY (run_date, lead_id)
);

CREATE TABLE IF NOT EXISTS quarantined_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    record_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    raw_payload TEXT NOT NULL,
    run_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS etl_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_date TEXT NOT NULL,
    rule_version TEXT NOT NULL,
    executed_at TEXT NOT NULL,
    raw_leads INTEGER NOT NULL,
    clean_leads INTEGER NOT NULL,
    quarantined_total INTEGER NOT NULL,
    status TEXT NOT NULL
);
"""

QUEUE_COLUMNS = [
    "lead_id",
    "first_name",
    "last_name",
    "email",
    "phone",
    "company",
    "company_size",
    "country",
    "source",
    "current_owner",
    "lifecycle_stage",
    "assigned_team",
    "priority",
    "lead_score",
    "clv",
    "days_to_contract_end",
    "days_since_last_touch",
    "open_ticket_count",
    "highest_open_severity",
    "open_opp_amount",
    "routing_reason",
]


def load_warehouse(
    db_path: Path,
    clean: CleanDatasets,
    routed: list[dict[str, Any]],
    run_date_iso: str,
    rule_version: str,
    raw_leads_count: int,
) -> None:
    """Idempotently load cleaned facts, dimensions, routing, and daily snapshots."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    try:
        conn.executescript(SCHEMA_SQL)
        with conn:
            # Clear snapshots for this run_date first (FK child of dim_leads), then current tables.
            conn.execute(
                "DELETE FROM lead_lifecycle_snapshots WHERE run_date = ?", (run_date_iso,)
            )
            conn.execute("DELETE FROM lead_routing")
            conn.execute("DELETE FROM fact_tickets")
            conn.execute("DELETE FROM fact_orders")
            conn.execute("DELETE FROM fact_opportunities")
            conn.execute("DELETE FROM fact_activities")
            conn.execute("DELETE FROM dim_leads")
            conn.execute("DELETE FROM quarantined_records")

            conn.executemany(
                """
                INSERT INTO dim_leads (
                    lead_id, first_name, last_name, email, phone, phone_valid,
                    company, company_size, industry, country, source,
                    lead_status, created_date, owner
                ) VALUES (
                    :lead_id, :first_name, :last_name, :email, :phone, :phone_valid,
                    :company, :company_size, :industry, :country, :source,
                    :lead_status, :created_date, :owner
                )
                """,
                [
                    {**lead, "phone_valid": int(bool(lead["phone_valid"]))}
                    for lead in clean.leads
                ],
            )

            conn.executemany(
                """
                INSERT INTO fact_activities (activity_id, lead_id, activity_type, activity_date)
                VALUES (:activity_id, :lead_id, :activity_type, :activity_date)
                """,
                clean.activities,
            )

            conn.executemany(
                """
                INSERT INTO fact_opportunities (opp_id, lead_id, stage, amount, close_date)
                VALUES (:opp_id, :lead_id, :stage, :amount, :close_date)
                """,
                clean.opportunities,
            )

            conn.executemany(
                """
                INSERT INTO fact_orders (order_id, lead_id, order_date, amount, contract_end_date)
                VALUES (:order_id, :lead_id, :order_date, :amount, :contract_end_date)
                """,
                clean.orders,
            )

            conn.executemany(
                """
                INSERT INTO fact_tickets (ticket_id, lead_id, opened_date, status, severity)
                VALUES (:ticket_id, :lead_id, :opened_date, :status, :severity)
                """,
                clean.tickets,
            )

            conn.executemany(
                """
                INSERT INTO lead_routing (
                    lead_id, lifecycle_stage, assigned_team, priority, routing_reason,
                    lead_score, clv, days_to_contract_end, days_since_last_touch,
                    open_ticket_count, highest_open_severity, open_opp_amount,
                    rule_version, run_date
                ) VALUES (
                    :lead_id, :lifecycle_stage, :assigned_team, :priority, :routing_reason,
                    :lead_score, :clv, :days_to_contract_end, :days_since_last_touch,
                    :open_ticket_count, :highest_open_severity, :open_opp_amount,
                    :rule_version, :run_date
                )
                """,
                [{**r, "run_date": run_date_iso} for r in routed],
            )

            conn.executemany(
                """
                INSERT INTO lead_lifecycle_snapshots (
                    run_date, lead_id, lifecycle_stage, assigned_team, priority,
                    lead_score, clv, rule_version
                ) VALUES (
                    :run_date, :lead_id, :lifecycle_stage, :assigned_team, :priority,
                    :lead_score, :clv, :rule_version
                )
                """,
                [
                    {
                        "run_date": run_date_iso,
                        "lead_id": r["lead_id"],
                        "lifecycle_stage": r["lifecycle_stage"],
                        "assigned_team": r["assigned_team"],
                        "priority": r["priority"],
                        "lead_score": r["lead_score"],
                        "clv": r["clv"],
                        "rule_version": r["rule_version"],
                    }
                    for r in routed
                ],
            )

            conn.executemany(
                """
                INSERT INTO quarantined_records (
                    entity_type, record_id, reason, raw_payload, run_date
                ) VALUES (?, ?, ?, ?, ?)
                """,
                [
                    (r.entity_type, r.record_id, r.reason, r.raw_payload, run_date_iso)
                    for r in clean.rejects
                ],
            )

            conn.execute(
                """
                INSERT INTO etl_runs (
                    run_date, rule_version, executed_at, raw_leads,
                    clean_leads, quarantined_total, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_date_iso,
                    rule_version,
                    datetime.now(timezone.utc).isoformat(),
                    raw_leads_count,
                    len(clean.leads),
                    len(clean.rejects),
                    "SUCCESS",
                ),
            )
    finally:
        conn.close()

    logger.info(
        "LOAD warehouse | db=%s dim_leads=%d lead_routing=%d snapshots(%s)=%d",
        db_path,
        len(clean.leads),
        len(routed),
        run_date_iso,
        len(routed),
    )


def write_rejects_csv(rejects_path: Path, rejects: list[RejectRecord]) -> None:
    """Write all quarantined records with reasons to rejects.csv."""
    rejects_path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(rejects, key=lambda r: (r.entity_type, r.record_id, r.reason))
    with rejects_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(
            fh, fieldnames=["entity_type", "record_id", "reason", "raw_payload"]
        )
        writer.writeheader()
        for rec in ordered:
            writer.writerow(
                {
                    "entity_type": rec.entity_type,
                    "record_id": rec.record_id,
                    "reason": rec.reason,
                    "raw_payload": rec.raw_payload,
                }
            )
    logger.info("LOAD rejects | path=%s count=%d", rejects_path, len(ordered))


def write_team_queues(
    queues_dir: Path,
    routed: list[dict[str, Any]],
    rules: RulesConfig,
) -> dict[str, int]:
    """Write one prioritized work-queue CSV per team."""
    queues_dir.mkdir(parents=True, exist_ok=True)
    by_team: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in routed:
        by_team[row["assigned_team"]].append(row)

    counts: dict[str, int] = {}
    for team, filename in rules.team_files.items():
        rows = sorted(
            by_team.get(team, []),
            key=lambda r: (
                PRIORITY_ORDER.get(r["priority"], 99),
                -r["clv"],
                -r["open_opp_amount"],
                -r["lead_score"],
                r["lead_id"],
            ),
        )
        out_path = queues_dir / filename
        with out_path.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=QUEUE_COLUMNS)
            writer.writeheader()
            for r in rows:
                writer.writerow({col: r[col] for col in QUEUE_COLUMNS})
        counts[team] = len(rows)

    logger.info("LOAD queues | dir=%s counts=%s", queues_dir, counts)
    return counts
