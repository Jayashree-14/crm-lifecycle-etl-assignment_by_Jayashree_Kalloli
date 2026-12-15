# CRM Lifecycle ETL Pipeline

An idempotent, configuration-driven ETL pipeline that cleans raw CRM extracts, deduplicates leads while preserving child relationships, scores engagement, classifies every lead into a deterministic lifecycle stage, loads a SQLite warehouse with daily snapshots, and outputs prioritized work-queue CSVs per team.

**Requirements:** Python 3.9+ (uses only the Python standard library and built-in SQLite3 — zero external package installation required).

---

## Project Structure

```text
crm-lifecycle-etl/
  README.md                   Setup and run instructions
  config/
    rules.json                Externalized scoring weights, thresholds, and team queue mapping
  data/raw/                   Raw CRM CSV extracts (leads, activities, opportunities, orders, tickets)
  docs/
    lifecycle_design.md       Part A: lifecycle stages, team ownership, precedence, assumptions
    decisions.md              Part D: data quality findings, trade-offs, production ops & rule changes
  src/
    config.py                 RulesConfig loader
    extract.py                CSV extraction with raw row logging
    clean.py                  Field cleaning, lead deduplication, child remapping, quarantine
    score_and_route.py        Activity lead scoring, lifecycle classification, team routing
    load.py                   Idempotent SQLite loader, rejects.csv & team queue CSV writers
    pipeline.py               CLI entry point and accounting assertions
    run_analytics.py          Runner for sql/analytics.sql
  sql/
    analytics.sql             Part C queries and recorded results
  tests/                      Automated unit and integration tests
  output/                     Generated SQLite warehouse, rejects.csv, pipeline.log, and queues/
```

---

## Quick Start (Clean Checkout)

From the repository root (`crm-lifecycle-etl/`):

1. **Run the ETL pipeline** (treats `2026-11-16` as "today"):
   ```bash
   python -m src.pipeline --run-date 2026-11-16
   ```
   Outputs written to `output/`:
   - `output/warehouse.db` — SQLite warehouse (`dim_leads`, `fact_*`, `lead_routing`, `lead_lifecycle_snapshots`, `quarantined_records`, `etl_runs`)
   - `output/rejects.csv` — 43 quarantined/merged records with explicit reasons
   - `output/queues/*.csv` — 9 prioritized team work queues (`service.csv`, `win_back.csv`, `renewals.csv`, `customer_success_onboarding.csv`, `account_management.csv`, `enterprise_sales.csv`, `inside_sales.csv`, `marketing_nurture.csv`, `reactivation.csv`)
   - `output/pipeline.log` — Stage-by-stage execution and row-count audit log

2. **Run the Part C analytics queries:**
   ```bash
   python -m src.run_analytics
   ```

3. **Run the automated test suite:**
   ```bash
   python -m unittest discover -s tests -v
   ```

*(On Windows with the Python Launcher, use `py -3` in place of `python` if `python` is not on your PATH.)*
