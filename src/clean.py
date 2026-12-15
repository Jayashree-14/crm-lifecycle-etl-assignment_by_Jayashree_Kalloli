"""Data cleaning, validation, deduplication, and quarantine logic."""

from __future__ import annotations

import json
import logging
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from src.extract import RawDatasets

logger = logging.getLogger(__name__)

DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%b-%Y")
EMAIL_RE = re.compile(r"^[a-z0-9._%+-]+@[a-z0-9.-]+\.[a-z]{2,}$")

COUNTRY_MAP = {
    "us": "United States",
    "usa": "United States",
    "united states": "United States",
    "uk": "United Kingdom",
    "gb": "United Kingdom",
    "united kingdom": "United Kingdom",
    "in": "India",
    "india": "India",
    "de": "Germany",
    "germany": "Germany",
    "uae": "UAE",
    "ae": "UAE",
    "united arab emirates": "UAE",
}

LEAD_STATUS_MAP = {
    "new": "New",
    "working": "Working",
    "qualified": "Qualified",
    "converted": "Converted",
    "lost": "Lost",
    "disqualified": "Disqualified",
}

VALID_ACTIVITY_TYPES = {
    "web_visit",
    "email_open",
    "form_submit",
    "call",
    "meeting",
    "demo_request",
}

OPP_STAGE_MAP = {
    "qualification": "Qualification",
    "proposal": "Proposal",
    "negotiation": "Negotiation",
    "closed won": "Closed Won",
    "closed lost": "Closed Lost",
}

TICKET_STATUS_MAP = {
    "open": "Open",
    "pending": "Pending",
    "escalated": "Escalated",
    "closed": "Closed",
}

TICKET_SEVERITY_MAP = {
    "low": "Low",
    "medium": "Medium",
    "high": "High",
}

PLACEHOLDER_PHONES = {"12345", "123456", "1234567", "0000000", "9999999"}


@dataclass(frozen=True)
class RejectRecord:
    """Quarantined record with explicit failure/merge reason."""

    entity_type: str
    record_id: str
    reason: str
    raw_payload: str


@dataclass(frozen=True)
class CleanDatasets:
    """Validated, deduplicated relational datasets plus quarantined records."""

    leads: list[dict[str, Any]]
    activities: list[dict[str, Any]]
    opportunities: list[dict[str, Any]]
    orders: list[dict[str, Any]]
    tickets: list[dict[str, Any]]
    dedup_map: dict[str, str]
    rejects: list[RejectRecord]


def parse_date(raw: str) -> date | None:
    """Parse supported CRM date strings into a date object."""
    text = (raw or "").strip()
    if not text:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(raw: str) -> float | None:
    """Parse currency string (e.g., '$60,000') into a positive float."""
    text = (raw or "").strip().replace("$", "").replace(",", "").strip()
    if not text:
        return None
    try:
        value = float(text)
    except ValueError:
        return None
    return value if value > 0 else None


def clean_email(raw: str) -> tuple[str | None, str | None]:
    """Normalize email and return (clean_email, error_reason)."""
    trimmed = (raw or "").strip().lower()
    if not trimmed:
        return None, "missing_email"
    if not EMAIL_RE.match(trimmed):
        return None, "invalid_email_format"
    return trimmed, None


def clean_phone(raw: str) -> tuple[str | None, bool]:
    """Clean phone number, flagging placeholder or incomplete values."""
    text = (raw or "").strip()
    if not text:
        return None, False
    digits = re.sub(r"\D", "", text)
    if digits in PLACEHOLDER_PHONES or len(digits) < 7 or len(set(digits)) == 1:
        return None, False
    return text, True


def normalize_country(raw: str) -> str:
    """Standardize country spellings and ISO codes."""
    text = (raw or "").strip()
    if not text:
        return "Unknown"
    return COUNTRY_MAP.get(text.lower(), text.title())


def _reject(entity_type: str, record_id: str, reason: str, row: dict[str, str]) -> RejectRecord:
    return RejectRecord(
        entity_type=entity_type,
        record_id=record_id or "<missing>",
        reason=reason,
        raw_payload=json.dumps(row, ensure_ascii=False, sort_keys=True),
    )


def _count_child_refs(raw: RawDatasets) -> Counter[str]:
    counts: Counter[str] = Counter()
    # Weight commercial/support records (orders, opps, tickets) for survivorship;
    # ignore web/email activities so newly captured duplicates don't override original leads.
    for row in raw.orders:
        counts[row.get("lead_id", "").strip()] += 100
    for row in raw.opportunities:
        counts[row.get("lead_id", "").strip()] += 50
    for row in raw.tickets:
        counts[row.get("lead_id", "").strip()] += 20
    return counts


def _survivorship_key(lead: dict[str, Any], child_refs: Counter[str]) -> tuple[Any, ...]:
    completeness = sum(
        1
        for k in ("first_name", "last_name", "company", "company_size", "industry", "owner")
        if lead.get(k) not in (None, "", "Unknown")
    )
    # Prefer commercial/support history, then earliest created_date, then richer profile, then lead_id.
    return (
        -child_refs.get(lead["lead_id"], 0),
        lead["created_date"],
        -int(bool(lead["phone_valid"])),
        -completeness,
        lead["lead_id"],
    )


def _coalesce_lead(survivor: dict[str, Any], duplicate: dict[str, Any]) -> None:
    if duplicate["created_date"] < survivor["created_date"]:
        survivor["created_date"] = duplicate["created_date"]
    for field in ("first_name", "last_name", "company", "company_size", "industry", "owner"):
        if not survivor.get(field) and duplicate.get(field):
            survivor[field] = duplicate[field]
    if survivor.get("country") == "Unknown" and duplicate.get("country") != "Unknown":
        survivor["country"] = duplicate["country"]
    if not survivor["phone_valid"] and duplicate["phone_valid"]:
        survivor["phone"] = duplicate["phone"]
        survivor["phone_valid"] = True


def _clean_leads(
    raw_leads: list[dict[str, str]],
    child_refs: Counter[str],
    run_date: date,
) -> tuple[list[dict[str, Any]], dict[str, str], set[str], list[RejectRecord]]:
    rejects: list[RejectRecord] = []
    quarantined_ids: set[str] = set()
    seen_lead_ids: set[str] = set()
    valid_candidates: list[tuple[dict[str, Any], dict[str, str]]] = []

    for row in raw_leads:
        lead_id = (row.get("lead_id") or "").strip()
        if not lead_id:
            rejects.append(_reject("leads", "", "missing_lead_id", row))
            continue
        if lead_id in seen_lead_ids:
            rejects.append(_reject("leads", lead_id, "duplicate_lead_id", row))
            continue
        seen_lead_ids.add(lead_id)

        email, email_err = clean_email(row.get("email", ""))
        if email_err:
            quarantined_ids.add(lead_id)
            rejects.append(_reject("leads", lead_id, email_err, row))
            continue

        created_dt = parse_date(row.get("created_date", ""))
        if created_dt is None:
            quarantined_ids.add(lead_id)
            rejects.append(_reject("leads", lead_id, "invalid_created_date", row))
            continue
        if created_dt > run_date:
            quarantined_ids.add(lead_id)
            rejects.append(_reject("leads", lead_id, "future_created_date", row))
            continue

        raw_status = (row.get("lead_status") or "").strip().lower()
        lead_status = LEAD_STATUS_MAP.get(raw_status)
        if not lead_status:
            quarantined_ids.add(lead_id)
            rejects.append(_reject("leads", lead_id, f"invalid_lead_status:{raw_status}", row))
            continue

        raw_size = (row.get("company_size") or "").strip()
        company_size: int | None = None
        if raw_size:
            if not raw_size.isdigit() or int(raw_size) <= 0:
                quarantined_ids.add(lead_id)
                rejects.append(_reject("leads", lead_id, f"invalid_company_size:{raw_size}", row))
                continue
            company_size = int(raw_size)

        phone, phone_valid = clean_phone(row.get("phone", ""))
        cleaned = {
            "lead_id": lead_id,
            "first_name": (row.get("first_name") or "").strip().title(),
            "last_name": (row.get("last_name") or "").strip().title(),
            "email": email,
            "phone": phone,
            "phone_valid": phone_valid,
            "company": (row.get("company") or "").strip(),
            "company_size": company_size,
            "industry": (row.get("industry") or "").strip() or "Unknown",
            "country": normalize_country(row.get("country", "")),
            "source": (row.get("source") or "").strip() or "Unknown",
            "lead_status": lead_status,
            "created_date": created_dt.isoformat(),
            "owner": (row.get("owner") or "").strip() or None,
        }
        valid_candidates.append((cleaned, row))

    by_email: dict[str, list[tuple[dict[str, Any], dict[str, str]]]] = defaultdict(list)
    for cleaned, raw_row in valid_candidates:
        by_email[cleaned["email"]].append((cleaned, raw_row))

    canonical_leads: list[dict[str, Any]] = []
    dedup_map: dict[str, str] = {}

    for group in by_email.values():
        group_sorted = sorted(group, key=lambda item: _survivorship_key(item[0], child_refs))
        survivor = dict(group_sorted[0][0])
        for dup_clean, dup_raw in group_sorted[1:]:
            _coalesce_lead(survivor, dup_clean)
            dedup_map[dup_clean["lead_id"]] = survivor["lead_id"]
            rejects.append(
                _reject(
                    "leads",
                    dup_clean["lead_id"],
                    f"duplicate_email_merged_into:{survivor['lead_id']}",
                    dup_raw,
                )
            )
        canonical_leads.append(survivor)

    canonical_leads.sort(key=lambda r: r["lead_id"])
    return canonical_leads, dedup_map, quarantined_ids, rejects


def _resolve_parent_lead(
    raw_lead_id: str,
    dedup_map: dict[str, str],
    clean_lead_ids: set[str],
    quarantined_lead_ids: set[str],
) -> tuple[str | None, str | None]:
    lid = (raw_lead_id or "").strip()
    canonical = dedup_map.get(lid, lid)
    if canonical in quarantined_lead_ids:
        return None, f"parent_lead_quarantined:{canonical}"
    if canonical not in clean_lead_ids:
        return None, f"orphan_lead_id:{canonical}"
    return canonical, None


def _clean_activities(
    raw_rows: list[dict[str, str]],
    dedup_map: dict[str, str],
    clean_lead_ids: set[str],
    quarantined_lead_ids: set[str],
    run_date: date,
) -> tuple[list[dict[str, Any]], list[RejectRecord]]:
    cleaned: list[dict[str, Any]] = []
    rejects: list[RejectRecord] = []
    seen_ids: set[str] = set()

    for row in raw_rows:
        aid = (row.get("activity_id") or "").strip()
        if not aid:
            rejects.append(_reject("activities", "", "missing_activity_id", row))
            continue
        if aid in seen_ids:
            rejects.append(_reject("activities", aid, "duplicate_activity_id", row))
            continue
        seen_ids.add(aid)

        parent_id, parent_err = _resolve_parent_lead(
            row.get("lead_id", ""), dedup_map, clean_lead_ids, quarantined_lead_ids
        )
        if parent_err:
            rejects.append(_reject("activities", aid, parent_err, row))
            continue

        atype = (row.get("activity_type") or "").strip().lower()
        if atype not in VALID_ACTIVITY_TYPES:
            rejects.append(_reject("activities", aid, f"invalid_activity_type:{atype}", row))
            continue

        adt = parse_date(row.get("activity_date", ""))
        if adt is None:
            rejects.append(_reject("activities", aid, "invalid_activity_date", row))
            continue
        if adt > run_date:
            rejects.append(_reject("activities", aid, f"future_activity_date:{adt.isoformat()}", row))
            continue

        cleaned.append(
            {
                "activity_id": aid,
                "lead_id": parent_id,
                "activity_type": atype,
                "activity_date": adt.isoformat(),
            }
        )

    return cleaned, rejects


def _clean_opportunities(
    raw_rows: list[dict[str, str]],
    dedup_map: dict[str, str],
    clean_lead_ids: set[str],
    quarantined_lead_ids: set[str],
) -> tuple[list[dict[str, Any]], list[RejectRecord]]:
    cleaned: list[dict[str, Any]] = []
    rejects: list[RejectRecord] = []
    seen_ids: set[str] = set()

    for row in raw_rows:
        oid = (row.get("opp_id") or "").strip()
        if not oid:
            rejects.append(_reject("opportunities", "", "missing_opp_id", row))
            continue
        if oid in seen_ids:
            rejects.append(_reject("opportunities", oid, "duplicate_opp_id", row))
            continue
        seen_ids.add(oid)

        parent_id, parent_err = _resolve_parent_lead(
            row.get("lead_id", ""), dedup_map, clean_lead_ids, quarantined_lead_ids
        )
        if parent_err:
            rejects.append(_reject("opportunities", oid, parent_err, row))
            continue

        stage = OPP_STAGE_MAP.get((row.get("stage") or "").strip().lower())
        if not stage:
            rejects.append(_reject("opportunities", oid, f"invalid_opp_stage:{row.get('stage')}", row))
            continue

        amount = parse_amount(row.get("amount", ""))
        if amount is None:
            rejects.append(_reject("opportunities", oid, f"invalid_amount:{row.get('amount')}", row))
            continue

        close_dt = parse_date(row.get("close_date", ""))
        if close_dt is None:
            rejects.append(_reject("opportunities", oid, "invalid_close_date", row))
            continue

        cleaned.append(
            {
                "opp_id": oid,
                "lead_id": parent_id,
                "stage": stage,
                "amount": amount,
                "close_date": close_dt.isoformat(),
            }
        )

    return cleaned, rejects


def _clean_orders(
    raw_rows: list[dict[str, str]],
    dedup_map: dict[str, str],
    clean_lead_ids: set[str],
    quarantined_lead_ids: set[str],
    run_date: date,
) -> tuple[list[dict[str, Any]], list[RejectRecord]]:
    cleaned: list[dict[str, Any]] = []
    rejects: list[RejectRecord] = []
    seen_ids: set[str] = set()

    for row in raw_rows:
        oid = (row.get("order_id") or "").strip()
        if not oid:
            rejects.append(_reject("orders", "", "missing_order_id", row))
            continue
        if oid in seen_ids:
            rejects.append(_reject("orders", oid, "duplicate_order_id", row))
            continue
        seen_ids.add(oid)

        parent_id, parent_err = _resolve_parent_lead(
            row.get("lead_id", ""), dedup_map, clean_lead_ids, quarantined_lead_ids
        )
        if parent_err:
            rejects.append(_reject("orders", oid, parent_err, row))
            continue

        order_dt = parse_date(row.get("order_date", ""))
        end_dt = parse_date(row.get("contract_end_date", ""))
        if order_dt is None or end_dt is None:
            rejects.append(_reject("orders", oid, "invalid_order_dates", row))
            continue
        if order_dt > run_date:
            rejects.append(_reject("orders", oid, f"future_order_date:{order_dt.isoformat()}", row))
            continue
        if end_dt < order_dt:
            rejects.append(_reject("orders", oid, "contract_end_before_order_date", row))
            continue

        amount = parse_amount(row.get("amount", ""))
        if amount is None:
            rejects.append(_reject("orders", oid, f"invalid_amount:{row.get('amount')}", row))
            continue

        cleaned.append(
            {
                "order_id": oid,
                "lead_id": parent_id,
                "order_date": order_dt.isoformat(),
                "amount": amount,
                "contract_end_date": end_dt.isoformat(),
            }
        )

    return cleaned, rejects


def _clean_tickets(
    raw_rows: list[dict[str, str]],
    dedup_map: dict[str, str],
    clean_lead_ids: set[str],
    quarantined_lead_ids: set[str],
    run_date: date,
) -> tuple[list[dict[str, Any]], list[RejectRecord]]:
    cleaned: list[dict[str, Any]] = []
    rejects: list[RejectRecord] = []
    seen_ids: set[str] = set()

    for row in raw_rows:
        tid = (row.get("ticket_id") or "").strip()
        if not tid:
            rejects.append(_reject("tickets", "", "missing_ticket_id", row))
            continue
        if tid in seen_ids:
            rejects.append(_reject("tickets", tid, "duplicate_ticket_id", row))
            continue
        seen_ids.add(tid)

        parent_id, parent_err = _resolve_parent_lead(
            row.get("lead_id", ""), dedup_map, clean_lead_ids, quarantined_lead_ids
        )
        if parent_err:
            rejects.append(_reject("tickets", tid, parent_err, row))
            continue

        opened_dt = parse_date(row.get("opened_date", ""))
        if opened_dt is None:
            rejects.append(_reject("tickets", tid, "invalid_opened_date", row))
            continue
        if opened_dt > run_date:
            rejects.append(_reject("tickets", tid, f"future_opened_date:{opened_dt.isoformat()}", row))
            continue

        status = TICKET_STATUS_MAP.get((row.get("status") or "").strip().lower())
        severity = TICKET_SEVERITY_MAP.get((row.get("severity") or "").strip().lower())
        if not status or not severity:
            rejects.append(_reject("tickets", tid, "invalid_ticket_status_or_severity", row))
            continue

        cleaned.append(
            {
                "ticket_id": tid,
                "lead_id": parent_id,
                "opened_date": opened_dt.isoformat(),
                "status": status,
                "severity": severity,
            }
        )

    return cleaned, rejects


def clean_all(raw: RawDatasets, run_date: date) -> CleanDatasets:
    """Clean, validate, deduplicate, and quarantine across all five CRM extracts."""
    child_refs = _count_child_refs(raw)
    leads, dedup_map, quarantined_lead_ids, lead_rejects = _clean_leads(
        raw.leads, child_refs, run_date
    )
    clean_lead_ids = {lead["lead_id"] for lead in leads}

    activities, act_rejects = _clean_activities(
        raw.activities, dedup_map, clean_lead_ids, quarantined_lead_ids, run_date
    )
    opportunities, opp_rejects = _clean_opportunities(
        raw.opportunities, dedup_map, clean_lead_ids, quarantined_lead_ids
    )
    orders, ord_rejects = _clean_orders(
        raw.orders, dedup_map, clean_lead_ids, quarantined_lead_ids, run_date
    )
    tickets, tix_rejects = _clean_tickets(
        raw.tickets, dedup_map, clean_lead_ids, quarantined_lead_ids, run_date
    )

    all_rejects = lead_rejects + act_rejects + opp_rejects + ord_rejects + tix_rejects

    logger.info(
        "CLEAN counts | leads=%d (rej=%d, merged=%d) activities=%d (rej=%d) "
        "opps=%d (rej=%d) orders=%d (rej=%d) tickets=%d (rej=%d)",
        len(leads),
        len(lead_rejects),
        len(dedup_map),
        len(activities),
        len(act_rejects),
        len(opportunities),
        len(opp_rejects),
        len(orders),
        len(ord_rejects),
        len(tickets),
        len(tix_rejects),
    )

    return CleanDatasets(
        leads=leads,
        activities=activities,
        opportunities=opportunities,
        orders=orders,
        tickets=tickets,
        dedup_map=dedup_map,
        rejects=all_rejects,
    )
