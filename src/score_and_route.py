"""Lead scoring, lifecycle stage classification, and team routing."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import date
from typing import Any

from src.clean import CleanDatasets
from src.config import RulesConfig, Thresholds

logger = logging.getLogger(__name__)

OPEN_OPP_STAGES = {"Qualification", "Proposal", "Negotiation"}
UNRESOLVED_TICKET_STATUSES = {"Open", "Pending", "Escalated"}
SEVERITY_RANK = {"Low": 1, "Medium": 2, "High": 3}
PRIORITY_ORDER = {"Critical": 0, "High": 1, "Medium": 2, "Low": 3}


def _parse_iso(iso_str: str) -> date:
    return date.fromisoformat(iso_str)


def _sales_team(company_size: int | None, open_opp_amount: float, thresholds: Thresholds) -> str:
    if (
        company_size is not None and company_size >= thresholds.enterprise_company_size
    ) or open_opp_amount >= thresholds.enterprise_opp_amount:
        return "Enterprise Sales"
    return "Inside Sales"


def _compute_lead_score(activities: list[dict[str, Any]], weights: dict[str, int]) -> int:
    return sum(weights.get(act["activity_type"], 0) for act in activities)


def _route_customer(
    lead: dict[str, Any],
    orders: list[dict[str, Any]],
    tickets: list[dict[str, Any]],
    open_opps: list[dict[str, Any]],
    thresholds: Thresholds,
    run_date: date,
) -> tuple[str, str, str, str, float, int | None, int, str | None]:
    clv = sum(o["amount"] for o in orders)
    latest_order_dt = max(_parse_iso(o["order_date"]) for o in orders)
    max_end_dt = max(_parse_iso(o["contract_end_date"]) for o in orders)
    days_since_order = (run_date - latest_order_dt).days
    days_to_end = (max_end_dt - run_date).days

    unresolved = [t for t in tickets if t["status"] in UNRESOLVED_TICKET_STATUSES]
    open_ticket_count = len(unresolved)
    highest_sev: str | None = None
    has_escalated = any(t["status"] == "Escalated" for t in unresolved)
    if unresolved:
        highest_sev = max((t["severity"] for t in unresolved), key=lambda s: SEVERITY_RANK[s])

    secondary_notes: list[str] = []
    if days_to_end < 0:
        secondary_notes.append(f"contract expired {-days_to_end}d ago")
    elif days_to_end <= thresholds.renewal_window_days:
        secondary_notes.append(f"contract renews in {days_to_end}d")
    elif days_since_order <= thresholds.onboarding_window_days:
        secondary_notes.append(f"in onboarding ({days_since_order}d post-order)")
    if open_opps:
        secondary_notes.append(f"{len(open_opps)} open expansion opp(s)")

    if unresolved:
        priority = "Critical" if (has_escalated or highest_sev == "High") else (
            "High" if highest_sev == "Medium" else "Medium"
        )
        statuses = ", ".join(sorted({t["status"] for t in unresolved}))
        reason = (
            f"Customer has {open_ticket_count} unresolved ticket(s) "
            f"(status={statuses}, max_severity={highest_sev}); paused other outreach"
        )
        if secondary_notes:
            reason += f" [{'; '.join(secondary_notes)}]"
        return (
            "Customer - Support Issue",
            "Service",
            priority,
            reason,
            clv,
            days_to_end,
            open_ticket_count,
            highest_sev,
        )

    if days_to_end < 0:
        priority = (
            "High"
            if (clv >= 24000 or abs(days_to_end) <= thresholds.dormant_inactivity_days)
            else "Medium"
        )
        reason = f"Subscription lapsed {-days_to_end}d ago (ended {max_end_dt.isoformat()}); CLV ${clv:,.0f}"
        return (
            "Customer - Churned",
            "Win-back",
            priority,
            reason,
            clv,
            days_to_end,
            0,
            None,
        )

    if days_to_end <= thresholds.renewal_window_days:
        priority = "Critical" if days_to_end <= 14 else ("High" if days_to_end <= 30 else "Medium")
        reason = (
            f"Active contract ends in {days_to_end}d ({max_end_dt.isoformat()}); "
            f"CLV ${clv:,.0f} in {thresholds.renewal_window_days}d renewal window"
        )
        return (
            "Customer - Renewal Window",
            "Renewals",
            priority,
            reason,
            clv,
            days_to_end,
            0,
            None,
        )

    if days_since_order <= thresholds.onboarding_window_days:
        priority = "High" if (days_since_order <= 14 or clv >= thresholds.enterprise_opp_amount) else "Medium"
        reason = (
            f"New purchase {days_since_order}d ago ({latest_order_dt.isoformat()}); "
            f"within {thresholds.onboarding_window_days}d onboarding window (CLV ${clv:,.0f})"
        )
        return (
            "Customer - Onboarding",
            "Customer Success (Onboarding)",
            priority,
            reason,
            clv,
            days_to_end,
            0,
            None,
        )

    priority = (
        "High"
        if (clv >= thresholds.enterprise_opp_amount or bool(open_opps))
        else ("Medium" if clv >= 12000 else "Low")
    )
    reason = f"Active customer ({days_to_end}d to renewal, CLV ${clv:,.0f})"
    if open_opps:
        reason += f" with {len(open_opps)} open expansion opp(s)"
    return (
        "Customer - Active",
        "Account Management",
        priority,
        reason,
        clv,
        days_to_end,
        0,
        None,
    )


def _route_non_customer(
    lead: dict[str, Any],
    lead_score: int,
    days_since_last_touch: int,
    opps: list[dict[str, Any]],
    open_opps: list[dict[str, Any]],
    thresholds: Thresholds,
) -> tuple[str, str, str, str, float]:
    company_size = lead["company_size"]
    size_label = str(company_size) if company_size is not None else "unknown"

    if open_opps:
        opp_amount = sum(o["amount"] for o in open_opps)
        stages = {o["stage"] for o in open_opps}
        team = _sales_team(company_size, opp_amount, thresholds)
        if "Negotiation" in stages:
            priority = "Critical"
        elif "Proposal" in stages:
            priority = "High"
        else:
            priority = "Medium"
        stage_list = ", ".join(sorted(stages))
        reason = (
            f"Open opportunity ({stage_list}, ${opp_amount:,.0f}); "
            f"company_size={size_label} routed to {team}"
        )
        return "Opportunity", team, priority, reason, opp_amount

    has_closed_lost = any(o["stage"] == "Closed Lost" for o in opps)
    if lead["lead_status"] in ("Lost", "Disqualified") or has_closed_lost:
        closed_lost_amt = sum(o["amount"] for o in opps if o["stage"] == "Closed Lost")
        priority = (
            "Medium"
            if (has_closed_lost and closed_lost_amt >= 30000 and lead["lead_status"] != "Disqualified")
            else "Low"
        )
        reason = (
            f"Marked {lead['lead_status']}"
            + (f" with Closed Lost opp (${closed_lost_amt:,.0f})" if has_closed_lost else "")
            + "; queued for reactivation/hygiene review"
        )
        return "Lost", "Reactivation", priority, reason, 0.0

    if lead_score >= thresholds.sql_score or lead["lead_status"] == "Qualified":
        team = _sales_team(company_size, 0.0, thresholds)
        priority = "High" if lead_score >= 90 else "Medium"
        reason = (
            f"Sales-qualified (score={lead_score} vs threshold={thresholds.sql_score}, "
            f"status={lead['lead_status']}, company_size={size_label})"
        )
        return "SQL", team, priority, reason, 0.0

    if days_since_last_touch > thresholds.dormant_inactivity_days:
        priority = (
            "Medium"
            if (
                lead_score >= thresholds.mql_score
                or (company_size is not None and company_size >= thresholds.enterprise_company_size)
            )
            else "Low"
        )
        reason = (
            f"No engagement for {days_since_last_touch}d "
            f"(>{thresholds.dormant_inactivity_days}d threshold); score={lead_score}"
        )
        return "Dormant", "Reactivation", priority, reason, 0.0

    if lead_score >= thresholds.mql_score:
        priority = "High" if lead_score >= 40 else "Medium"
        reason = (
            f"Marketing-qualified (score={lead_score} in [{thresholds.mql_score}, "
            f"{thresholds.sql_score - 1}], touched {days_since_last_touch}d ago)"
        )
        return "MQL", "Marketing Nurture", priority, reason, 0.0

    reason = (
        f"Early-stage subscriber (score={lead_score} < {thresholds.mql_score}, "
        f"touched {days_since_last_touch}d ago)"
    )
    return "Subscriber", "Marketing Nurture", "Low", reason, 0.0


def score_and_route(
    clean: CleanDatasets,
    rules: RulesConfig,
    run_date: date,
) -> list[dict[str, Any]]:
    """Compute lead scores and route every clean lead to one stage and one team."""
    acts_by_lead: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for act in clean.activities:
        acts_by_lead[act["lead_id"]].append(act)

    opps_by_lead: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for opp in clean.opportunities:
        opps_by_lead[opp["lead_id"]].append(opp)

    orders_by_lead: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for order in clean.orders:
        orders_by_lead[order["lead_id"]].append(order)

    tickets_by_lead: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ticket in clean.tickets:
        tickets_by_lead[ticket["lead_id"]].append(ticket)

    routed: list[dict[str, Any]] = []
    stage_counts: Counter[str] = Counter()
    team_counts: Counter[str] = Counter()

    for lead in clean.leads:
        lid = lead["lead_id"]
        lead_acts = acts_by_lead[lid]
        lead_opps = opps_by_lead[lid]
        lead_orders = orders_by_lead[lid]
        lead_tickets = tickets_by_lead[lid]
        open_opps = [o for o in lead_opps if o["stage"] in OPEN_OPP_STAGES]

        lead_score = _compute_lead_score(lead_acts, rules.activity_weights)
        created_dt = _parse_iso(lead["created_date"])
        last_touch_dt = max(
            [_parse_iso(a["activity_date"]) for a in lead_acts] + [created_dt]
        )
        days_since_last_touch = (run_date - last_touch_dt).days

        if lead_orders:
            (
                stage,
                team,
                priority,
                reason,
                clv,
                days_to_end,
                open_ticket_count,
                highest_sev,
            ) = _route_customer(
                lead, lead_orders, lead_tickets, open_opps, rules.thresholds, run_date
            )
            open_opp_amount = sum(o["amount"] for o in open_opps)
        else:
            stage, team, priority, reason, open_opp_amount = _route_non_customer(
                lead,
                lead_score,
                days_since_last_touch,
                lead_opps,
                open_opps,
                rules.thresholds,
            )
            clv = 0.0
            days_to_end = None
            open_ticket_count = sum(
                1 for t in lead_tickets if t["status"] in UNRESOLVED_TICKET_STATUSES
            )
            highest_sev = None

        stage_counts[stage] += 1
        team_counts[team] += 1

        routed.append(
            {
                "lead_id": lid,
                "first_name": lead["first_name"],
                "last_name": lead["last_name"],
                "email": lead["email"],
                "phone": lead["phone"],
                "company": lead["company"],
                "company_size": lead["company_size"],
                "country": lead["country"],
                "source": lead["source"],
                "current_owner": lead["owner"],
                "lifecycle_stage": stage,
                "assigned_team": team,
                "priority": priority,
                "routing_reason": reason,
                "lead_score": lead_score,
                "clv": clv,
                "days_to_contract_end": days_to_end,
                "days_since_last_touch": days_since_last_touch,
                "open_ticket_count": open_ticket_count,
                "highest_open_severity": highest_sev,
                "open_opp_amount": open_opp_amount,
                "rule_version": rules.rule_version,
            }
        )

    logger.info("ROUTE stages | %s", dict(sorted(stage_counts.items())))
    logger.info("ROUTE teams  | %s", dict(sorted(team_counts.items())))
    return routed
