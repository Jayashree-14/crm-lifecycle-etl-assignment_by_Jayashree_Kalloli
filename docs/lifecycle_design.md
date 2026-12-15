# CRM Lifecycle Design (Part A)

**Reference Date ("today"):** `2026-11-16` (parameterized at runtime)  
**Rule Version:** `1.0.0` (configured in `config/rules.json`)

---

## 1. Lifecycle Stages & Entry Conditions

Every clean, deduplicated lead is classified into **exactly one** of 11 mutually exclusive lifecycle stages using only fields available in the five CRM extracts (`leads`, `activities`, `opportunities`, `orders`, `tickets`).

### Customer Stages (Lead has `>= 1` valid order in `orders.csv`)

| Priority Order | Lifecycle Stage | Entry Condition |
|---|---|---|
| 1 | **Customer - Support Issue** | Has `>= 1` order AND `>= 1` unresolved ticket (`status IN ('Open', 'Pending', 'Escalated')`). |
| 2 | **Customer - Churned** | Has `>= 1` order, no unresolved tickets, AND `MAX(contract_end_date) < run_date`. |
| 3 | **Customer - Renewal Window** | Has `>= 1` order, no unresolved tickets, AND `0 <= (MAX(contract_end_date) - run_date) <= 60` days. |
| 4 | **Customer - Onboarding** | Has `>= 1` order, no unresolved tickets, `MAX(contract_end_date) > run_date + 60` days, AND `0 <= (run_date - MAX(order_date)) <= 30` days. |
| 5 | **Customer - Active** | Has `>= 1` order, no unresolved tickets, `MAX(contract_end_date) > run_date + 60` days, AND `(run_date - MAX(order_date)) > 30` days. |

### Pre-Customer / Pipeline Stages (Lead has `0` orders in `orders.csv`)

| Priority Order | Lifecycle Stage | Entry Condition |
|---|---|---|
| 6 | **Opportunity** | `0` orders AND `>= 1` open opportunity (`stage IN ('Qualification', 'Proposal', 'Negotiation')`). |
| 7 | **Lost** | `0` orders, `0` open opportunities, AND (`lead_status IN ('Lost', 'Disqualified')` OR has a `Closed Lost` opportunity). |
| 8 | **SQL** | `0` orders, `0` opportunities, not `Lost`, AND (`lead_score >= 60` OR `lead_status == 'Qualified'`). |
| 9 | **Dormant** | `0` orders, `0` opportunities, not `Lost`/`SQL`, AND `(run_date - last_touch_date) > 90` days (where `last_touch_date = MAX(latest_valid_activity_date, created_date)`). |
| 10 | **MQL** | `0` orders, `0` opportunities, not `Lost`/`Dormant`, AND `20 <= lead_score < 60` with `last_touch_date` within 90 days. |
| 11 | **Subscriber** | `0` orders, `0` opportunities, not `Lost`/`Dormant`, AND `lead_score < 20` with `last_touch_date` within 90 days. |

### Lead Score Formula (Activity-Based)

Weights reflect buying intent and sales effort:
- `email_open`: **+2** (passive engagement)
- `web_visit`: **+4** (active browsing, low friction)
- `form_submit`: **+10** (explicit inbound conversion)
- `call`: **+15** (two-way sales conversation)
- `meeting`: **+25** (scheduled discovery/alignment)
- `demo_request`: **+30** (highest buying-intent signal)

*(Future-dated activities `activity_date > run_date` and duplicate `activity_id` rows are quarantined before scoring so they cannot inflate scores.)*

---

## 2. Team Ownership, Segmentation & Precedence

| Stage | Owning Team | Rationale |
|---|---|---|
| `Customer - Support Issue` | **Service** | Stops sales/renewal outreach while a customer has an unresolved support problem; restores trust first. |
| `Customer - Churned` | **Win-back** | Specialized retention/win-back playbooks for customers whose subscription already lapsed. |
| `Customer - Renewal Window` | **Renewals** | Dedicated renewal specialists manage contracts expiring in `<= 60` days before they lapse. |
| `Customer - Onboarding` | **Customer Success (Onboarding)** | Guides new purchases (`<= 30` days post-order) through implementation and time-to-value. |
| `Customer - Active` | **Account Management** | Owns steady-state relationship health, QBRs, and expansion opportunities. |
| `Opportunity` & `SQL` (`company_size >= 500` or `open_opp_amount >= 50,000`) | **Enterprise Sales** | High-ACV / complex multi-stakeholder deals require senior Enterprise AEs. |
| `Opportunity` & `SQL` (`company_size < 500` or unknown & opp `< 50,000`) | **Inside Sales** | High-velocity SMB/mid-market pipeline managed by Inside Sales reps. |
| `MQL` & `Subscriber` | **Marketing Nurture** | Automated nurture, webinars, and SDR warm-up until leads hit SQL intent (`>= 60`), keeping sales queues focused on hot leads. |
| `Dormant` & `Lost` | **Reactivation** | Low-touch re-engagement campaigns and hygiene checks for cold (`> 90d`) or previously lost non-customer leads. |

### Conflict Resolution & Precedence Rules

Real CRM records frequently qualify for multiple signals simultaneously (for example, a customer in the 60-day renewal window who also has an `Escalated` `High`-severity ticket, or a `New` lead with 3 form submissions). We enforce strict deterministic precedence:

1. **Orders override pre-sales state:** A lead with `>= 1` valid order is always a Customer, even if `lead_status` was stale.
2. **Support blockers override commercial outreach:** Within Customer stages, `Service` (`Open`/`Pending`/`Escalated` ticket) preempts `Win-back`, `Renewals`, `Onboarding`, and `Account Management`. Secondary context (e.g., *"also in 29d renewal window"*) is preserved in the human-readable `routing_reason` so Service and Renewals can coordinate.
3. **Contract state beats onboarding age:** `Churned` (`contract_end_date < today`) and `Renewal Window` (`<= 60d`) take precedence over `Onboarding` (`<= 30d`), preventing short-term contracts from missing renewal alerts.
4. **Open Pipeline beats historical status:** An active open opportunity (`Qualification`/`Proposal`/`Negotiation`) places a non-customer in `Opportunity`, overriding raw `lead_status`.
5. **Explicit `Lost`/`Disqualified` beats activity score:** If a lead was explicitly marked `Lost` or `Disqualified` (or had a `Closed Lost` opp with no open opp), it is not pushed back into `Inside Sales` or `Enterprise Sales` merely because of older activity points.
6. **Behavioral SQL/MQL beats `New` status:** A lead whose CRM status is still `New` or `Working` is promoted to `MQL` or `SQL` as soon as its engagement score crosses `20` or `60`, preventing hot leads from sitting untouched.

---

## 3. Assumed Business Rules & Questions for Stakeholders

1. **Support Block Scope (`Open`/`Pending`/`Escalated` of any severity vs. `High`/`Escalated` only):**  
   *Assumption:* Any unresolved ticket (`status != 'Closed'`) routes the customer to `Service` so no customer with an active issue receives automated upsell or renewal pitches.  
   *Question for business:* Should `Low`-severity `Pending` tickets still pause `Renewals` outreach, or should `Service` preempt `Renewals`/`Onboarding` **only** when severity is `High` or status is `Escalated`?
2. **Enterprise Segment Threshold (`company_size >= 500` or `open_opp_amount >= $50,000`):**  
   *Assumption:* Companies with `>= 500` employees or deals `>= $50,000` route to `Enterprise Sales`; smaller or unknown-size leads route to `Inside Sales`.  
   *Question for business:* Where is our exact mid-market/enterprise boundary (250 vs. 500 employees), and how should leads with blank `company_size` (`18` leads in raw extract) be routed before enrichment?
3. **Inactivity / Dormancy Horizon (`> 90` days) & Renewal Window (`<= 60` days):**  
   *Assumption:* Non-customers with no activity or creation touch in `> 90` days move to `Dormant` (`Reactivation`), and active contracts ending within `60` days enter `Renewals`.  
   *Question for business:* Given our typical annual contract and sales cycle length, should `Renewals` engage at `90` days before expiry instead of `60`, and is `90` days without engagement the right threshold to stop Marketing Nurture?
4. **Lost/Disqualified Handling:**  
   *Assumption:* `Disqualified` leads are still routed (`Lost` stage -> `Reactivation` at `Low` priority) because the assignment requires every clean lead to land in a team queue.  
   *Question for business:* Should `Disqualified` leads (e.g., non-ICP / bad fit) be excluded from `Reactivation` work queues into a suppression/archive table instead of receiving reactivation outreach?
