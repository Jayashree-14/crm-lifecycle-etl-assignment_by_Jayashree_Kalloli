# Design Decisions, Trade-offs & Operations (Part D)

## 1. Data Quality Findings & Cleaning Decisions

Inspection of `data/raw/` (`259` leads, `963` activities, `99` opportunities, `68` orders, `82` tickets) uncovered the following anomalies, all handled explicitly without silent drops:

| Issue Found | Scope | Handling & Quarantine Rule |
|---|---|---|
| Blank / missing `email` | 5 leads (`L8000`–`L8004`) | Quarantined to `rejects.csv` with `missing_email`. Their 5 activities (`A00943`–`A00947`) are also quarantined as `parent_lead_quarantined`. |
| Malformed `email` | 4 leads (`L8500`–`L8503`: `@@`, no `@`, missing TLD, space) | Quarantined to `rejects.csv` with `invalid_email_format`. |
| Duplicate leads by email (casing/whitespace variants) | 10 pairs (`L9000`–`L9009` duplicating earlier `L00xx` leads) | Normalized `strip().lower()`. Survivor chosen by child-record richness, non-null fields (e.g., valid phone), earliest `created_date`, then lowest `lead_id`. Missing attributes coalesced onto survivor; child records re-pointed to canonical `lead_id`; superseded rows logged to `rejects.csv` (`duplicate_email_merged_into:<id>`). |
| Placeholder/invalid `phone` | 66 `'12345'`, 82 blank | Kept lead (email is primary ID), set invalid/placeholder phones (`< 7` digits or `'12345'`) to `NULL` with `phone_valid = 0`. |
| Mixed `country` spellings & blanks | `USA`/`US`/`United States`, `UK`/`United Kingdom`, `IN`/`india`/`India`, 5 blanks | Standardized to `United States`, `United Kingdom`, `India`, `Germany`, `UAE`, and `Unknown` for blanks. |
| Mixed `lead_status` casing | `New`/`new`/`NEW`, `Qualified`/`qualified`, etc. | Normalized to Title Case canonical values. |
| Mixed date formats | `YYYY-MM-DD`, `DD/MM/YYYY`, `DD-Mon-YYYY` across all 5 files | Parsed via explicit format list into ISO-8601 `YYYY-MM-DD`. |
| Currency strings in `amount` | `"$60,000"`, `"$24,000"`, etc. | Stripped `$` and `,`, cast to `REAL`/`NUMERIC`, validated `> 0`. |
| Duplicate `activity_id` | 6 exact duplicate rows (`A00317`, `A00586`, `A00646`, `A00725`, `A00791`, `A00816`) | Kept first occurrence, quarantined duplicates (`duplicate_activity_id`). |
| Future-dated activities | 4 rows (`A00954`–`A00957` after `2026-11-16`) | Quarantined (`future_activity_date`) so future/corrupt dates cannot inflate lead scores. *(Note: future `close_date` on open opportunities and future `contract_end_date` on active orders are valid and retained.)* |
| Orphan child records | 6 activities, 2 orders (`O00067`, `O00068`), 1 ticket (`T00082`) for missing `L7771`–`L7776` | Quarantined (`orphan_lead_id`) after duplicate remapping. |

---

## 2. Architecture & Trade-offs

- **Zero-dependency Python 3 + SQLite:** Keeps setup instant from a clean checkout (`python -m src.pipeline`) with full ACID transactional loads, relational foreign keys, and reproducible SQL analytics. Moving to DuckDB or Postgres later only requires swapping the connection adapter in `src/load.py`.
- **Externalized rule configuration (`config/rules.json`):** Thresholds, activity weights, and team queue mappings live outside the Python logic so business rule adjustments do not require code edits.
- **Daily Lifecycle Snapshots (`lead_lifecycle_snapshots`):** In addition to current-state tables (`dim_leads`, `lead_routing`), each run records an idempotent snapshot keyed by `(run_date, lead_id, rule_version)` so stage transitions can be tracked over time.

---

## 3. Production Operations & Rule Changes (Part D.2)

### Nightly Orchestration
- Schedule via Airflow / Prefect / Dagster (or cron + systemd) at e.g. `02:00 UTC`, passing `--run-date {{ ds }}` explicitly for deterministic backfills.
- Run stages in an atomic sequence: `extract -> clean & dedup -> score & route -> load warehouse (transaction) -> export team CSVs -> run post-load data quality checks`.
- Write run telemetry (`etl_runs` table) with `run_id`, `run_date`, `rule_version`, `status`, and per-stage row counts.

### Detecting a Bad Run
1. **Row-count & quarantine-rate circuit breakers:** Alert if raw input rows drop >20% day-over-day, if quarantine rate exceeds e.g. 15% of leads, or if any expected raw file is empty/missing.
2. **Accounting invariant check:** Assert `raw_rows == clean_rows + quarantined_rows` for every entity; fail the run before overwriting current-state work queues if any row is unaccounted for.
3. **Distribution drift alerts:** Compare `lead_lifecycle_snapshots` for `run_date` vs `run_date - 1`: flag sudden >25% swings in any team queue (e.g., `Service` spiking to 0 or 100%).
4. **Atomic staging & swap:** Load into SQLite transactionally (or stage work-queue CSVs to temp files and rename atomically) so downstream teams never read half-written queues on failure.

### Handling a Rule Change Without Rewriting History
Example: *"SQL score threshold moves from 60 to 70."*
1. **Version the rule config:** Update `thresholds.sql_score` from `60` to `70` and bump `rule_version` from `1.0.0` to `1.1.0` in `config/rules.json` (stored in Git and persisted in `etl_runs` and `lead_lifecycle_snapshots`).
2. **Append-only historical snapshots:** Never `UPDATE` past rows in `lead_lifecycle_snapshots` for earlier `run_date`s. Historical dates retain `rule_version = '1.0.0'` and reflect what teams actually saw and acted on that day.
3. **Effective-dated forward rollout:** From the effective `run_date` onward, new snapshots write with `rule_version = '1.1.0'`. Analysts comparing before/after SQL conversion rates filter or group by `rule_version` (or run an explicit "what-if" shadow table if an apples-to-apples historical backtest is requested, separate from the operational audit log).

---

## 4. What I Would Do With More Time
- **Incremental / CDC extraction:** Track `updated_at` watermarks or content hashes to process only changed leads and their child records, recomputing time-decay rules (e.g., entering the 60-day renewal window) efficiently.
- **Fuzzy / domain-aware deduplication:** Match beyond exact email (e.g., normalized phone + name + company) with a human-review queue for near-matches.
- **Score time-decay:** Decay older activities (e.g., 50% weight after 60 days) so stale historical clicks do not keep a lead artificially hot.
- **CI/CD pipeline & schema contracts:** Run `pytest` and SQL contract checks on every PR modifying `config/rules.json` or `src/`.
