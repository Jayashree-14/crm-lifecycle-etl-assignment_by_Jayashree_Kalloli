-- CRM Lifecycle Analytics (Part C)
-- Warehouse: output/warehouse.db (SQLite)
-- Reference date ("today"): 2026-11-16
-- Executed via: python -m src.run_analytics

-- ============================================================================
-- Q1. How many leads sit in each lifecycle stage?
-- ============================================================================
SELECT
    lifecycle_stage,
    COUNT(*) AS lead_count,
    ROUND(100.0 * COUNT(*) / (SELECT COUNT(*) FROM lead_routing), 2) AS pct_of_clean_leads
FROM lead_routing
GROUP BY lifecycle_stage
ORDER BY lead_count DESC, lifecycle_stage;

/*
Results (240 clean canonical leads):
| lifecycle_stage           | lead_count | pct_of_clean_leads |
|---------------------------|------------|--------------------|
| Subscriber                | 70         | 29.17              |
| MQL                       | 29         | 12.08              |
| SQL                       | 28         | 11.67              |
| Opportunity               | 23         | 9.58               |
| Lost                      | 18         | 7.50               |
| Customer - Support Issue  | 17         | 7.08               |
| Customer - Onboarding     | 14         | 5.83               |
| Customer - Churned        | 13         | 5.42               |
| Customer - Active         | 10         | 4.17               |
| Dormant                   | 10         | 4.17               |
| Customer - Renewal Window | 8          | 3.33               |
*/

-- ============================================================================
-- Q2. What is the workload (lead count) per team and priority?
-- ============================================================================
SELECT
    assigned_team,
    priority,
    COUNT(*) AS lead_count
FROM lead_routing
GROUP BY assigned_team, priority
ORDER BY
    assigned_team,
    CASE priority
        WHEN 'Critical' THEN 1
        WHEN 'High' THEN 2
        WHEN 'Medium' THEN 3
        WHEN 'Low' THEN 4
        ELSE 5
    END;

/*
Results:
| assigned_team                 | priority | lead_count |
|-------------------------------|----------|------------|
| Account Management            | High     | 4          |
| Account Management            | Medium   | 5          |
| Account Management            | Low      | 1          |
| Customer Success (Onboarding) | High     | 11         |
| Customer Success (Onboarding) | Medium   | 3          |
| Enterprise Sales              | Critical | 4          |
| Enterprise Sales              | High     | 5          |
| Enterprise Sales              | Medium   | 7          |
| Inside Sales                  | Critical | 4          |
| Inside Sales                  | High     | 17         |
| Inside Sales                  | Medium   | 14         |
| Marketing Nurture             | High     | 27         |
| Marketing Nurture             | Medium   | 2          |
| Marketing Nurture             | Low      | 70         |
| Reactivation                  | Medium   | 7          |
| Reactivation                  | Low      | 21         |
| Renewals                      | Critical | 4          |
| Renewals                      | Medium   | 4          |
| Service                       | Critical | 7          |
| Service                       | High     | 8          |
| Service                       | Medium   | 2          |
| Win-back                      | High     | 9          |
| Win-back                      | Medium   | 4          |
*/

-- ============================================================================
-- Q3. How much customer lifetime value is in the renewal window?
-- ============================================================================
-- Note: Evaluates all customers whose latest contract_end_date falls within
-- [2026-11-16, 2026-11-16 + 60 days], distinguishing leads actively routed
-- to Renewals vs. those currently held in Service due to open tickets.
WITH customer_contracts AS (
    SELECT
        r.lead_id,
        r.assigned_team,
        r.lifecycle_stage,
        r.clv,
        MAX(o.contract_end_date) AS latest_contract_end_date,
        CAST(julianday(MAX(o.contract_end_date)) - julianday('2026-11-16') AS INTEGER) AS days_to_end
    FROM lead_routing r
    JOIN fact_orders o ON o.lead_id = r.lead_id
    GROUP BY r.lead_id, r.assigned_team, r.lifecycle_stage, r.clv
)
SELECT
    CASE
        WHEN assigned_team = 'Renewals' THEN 'Routed to Renewals (unblocked)'
        ELSE 'In Renewal Window (blocked by Service ticket)'
    END AS renewal_bucket,
    COUNT(*) AS customer_count,
    ROUND(SUM(clv), 2) AS total_clv
FROM customer_contracts
WHERE days_to_end BETWEEN 0 AND 60
GROUP BY renewal_bucket
UNION ALL
SELECT
    'TOTAL IN 60-DAY RENEWAL WINDOW' AS renewal_bucket,
    COUNT(*) AS customer_count,
    ROUND(SUM(clv), 2) AS total_clv
FROM customer_contracts
WHERE days_to_end BETWEEN 0 AND 60;

/*
Results:
| renewal_bucket                                 | customer_count | total_clv |
|------------------------------------------------|----------------|-----------|
| In Renewal Window (blocked by Service ticket)  | 4              | 137000.00 |
| Routed to Renewals (unblocked)                 | 8              | 286000.00 |
| TOTAL IN 60-DAY RENEWAL WINDOW                 | 12             | 423000.00 |
*/

-- ============================================================================
-- Q4. Which lead source produces the best share of SQL-or-better leads?
-- ============================================================================
-- "SQL-or-better" includes SQL, Opportunity, and all Customer sub-stages.
SELECT
    l.source,
    COUNT(*) AS total_leads,
    SUM(
        CASE
            WHEN r.lifecycle_stage IN (
                'SQL',
                'Opportunity',
                'Customer - Onboarding',
                'Customer - Active',
                'Customer - Renewal Window',
                'Customer - Support Issue',
                'Customer - Churned'
            ) THEN 1
            ELSE 0
        END
    ) AS sql_or_better_count,
    ROUND(
        100.0 * SUM(
            CASE
                WHEN r.lifecycle_stage IN (
                    'SQL',
                    'Opportunity',
                    'Customer - Onboarding',
                    'Customer - Active',
                    'Customer - Renewal Window',
                    'Customer - Support Issue',
                    'Customer - Churned'
                ) THEN 1
                ELSE 0
            END
        ) / COUNT(*),
        2
    ) AS sql_or_better_pct
FROM dim_leads l
JOIN lead_routing r ON r.lead_id = l.lead_id
GROUP BY l.source
ORDER BY sql_or_better_pct DESC, sql_or_better_count DESC, l.source;

/*
Results (Paid Search has the highest SQL-or-better share at 58.82%):
| source      | total_leads | sql_or_better_count | sql_or_better_pct |
|-------------|-------------|---------------------|-------------------|
| Paid Search | 34          | 20                  | 58.82             |
| Trade Show  | 30          | 17                  | 56.67             |
| Referral    | 34          | 17                  | 50.00             |
| Website     | 40          | 19                  | 47.50             |
| Webinar     | 34          | 15                  | 44.12             |
| Outbound    | 32          | 12                  | 37.50             |
| Partner     | 36          | 13                  | 36.11             |
*/

-- ============================================================================
-- Q5. Which customers have a high-severity open ticket, ranked by value?
-- ============================================================================
-- Evaluates unresolved High-severity tickets (status IN ('Open', 'Pending', 'Escalated')).
SELECT
    l.lead_id,
    l.first_name || ' ' || l.last_name AS customer_name,
    l.company,
    t.ticket_id,
    t.status AS ticket_status,
    t.severity AS ticket_severity,
    t.opened_date,
    ROUND(r.clv, 2) AS customer_clv,
    CASE
        WHEN r.days_to_contract_end < 0 THEN 'Churned (expired ' || (-r.days_to_contract_end) || 'd ago)'
        WHEN r.days_to_contract_end <= 60 THEN 'Renewal Window (' || r.days_to_contract_end || 'd left)'
        ELSE 'Active (' || r.days_to_contract_end || 'd left)'
    END AS contract_status,
    r.assigned_team,
    r.priority
FROM dim_leads l
JOIN lead_routing r ON r.lead_id = l.lead_id
JOIN fact_tickets t ON t.lead_id = l.lead_id
WHERE t.severity = 'High'
  AND t.status IN ('Open', 'Pending', 'Escalated')
  AND r.clv > 0
ORDER BY r.clv DESC, t.opened_date ASC, l.lead_id;

/*
Results (7 customers with unresolved High-severity tickets, ranked by CLV):
| lead_id | customer_name | company              | ticket_id | ticket_status | ticket_severity | opened_date | customer_clv | contract_status           | assigned_team | priority |
|---------|---------------|----------------------|-----------|---------------|-----------------|-------------|--------------|---------------------------|---------------|----------|
| L0118   | Isha Kapoor   | Pioneer Finance 91   | T00042    | Open          | High            | 2026-11-11  | 120000.00    | Active (359d left)        | Service       | Critical |
| L0175   | Nina Mehta    | Summit Labs 79       | T00065    | Open          | High            | 2026-11-06  | 60000.00     | Renewal Window (12d left) | Service       | Critical |
| L0139   | Emma Singh    | Apex Foods 36        | T00053    | Escalated     | High            | 2026-11-11  | 60000.00     | Renewal Window (29d left) | Service       | Critical |
| L0228   | Hana Khan     | Apex Health 48       | T00079    | Escalated     | High            | 2026-11-11  | 24000.00     | Churned (expired 105d ago)| Service       | Critical |
| L0133   | Rohan Brown   | Cedar Studio 72      | T00049    | Escalated     | High            | 2026-11-09  | 12000.00     | Churned (expired 70d ago) | Service       | Critical |
| L0037   | Kabir Roy     | Pioneer Logistics 58 | T00017    | Open          | High            | 2026-11-09  | 5000.00      | Churned (expired 268d ago)| Service       | Critical |
| L0123   | Dev Patel     | North Finance 65     | T00044    | Open          | High            | 2026-11-14  | 5000.00      | Renewal Window (35d left) | Service       | Critical |
*/

-- ============================================================================
-- Stretch: Stage transitions over time from daily snapshots
-- ============================================================================
-- Compares consecutive run_dates in lead_lifecycle_snapshots to surface
-- stage upgrades/downgrades (returns rows once >= 2 daily snapshots exist).
WITH ordered_snapshots AS (
    SELECT
        lead_id,
        run_date,
        lifecycle_stage,
        assigned_team,
        rule_version,
        LAG(lifecycle_stage) OVER (PARTITION BY lead_id ORDER BY run_date) AS prev_stage,
        LAG(run_date) OVER (PARTITION BY lead_id ORDER BY run_date) AS prev_run_date
    FROM lead_lifecycle_snapshots
)
SELECT
    prev_run_date,
    run_date,
    prev_stage,
    lifecycle_stage AS new_stage,
    COUNT(*) AS moved_leads
FROM ordered_snapshots
WHERE prev_stage IS NOT NULL
  AND prev_stage <> lifecycle_stage
GROUP BY prev_run_date, run_date, prev_stage, lifecycle_stage
ORDER BY run_date DESC, moved_leads DESC;
