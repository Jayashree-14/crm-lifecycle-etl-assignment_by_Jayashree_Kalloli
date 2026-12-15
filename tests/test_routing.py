"""Unit tests for lifecycle stage classification, precedence, and team routing."""

from __future__ import annotations

import unittest
from datetime import date
from pathlib import Path

from src.clean import CleanDatasets
from src.config import load_rules
from src.score_and_route import score_and_route

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "rules.json"
RUN_DATE = date(2026, 11, 16)


def _lead(lead_id: str, **overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "lead_id": lead_id,
        "first_name": "Test",
        "last_name": "User",
        "email": f"{lead_id.lower()}@example.com",
        "phone": None,
        "phone_valid": False,
        "company": "Acme",
        "company_size": 100,
        "industry": "Software",
        "country": "United States",
        "source": "Website",
        "lead_status": "New",
        "created_date": "2026-10-01",
        "owner": None,
    }
    base.update(overrides)
    return base


class TestRoutingRules(unittest.TestCase):
    def setUp(self) -> None:
        self.rules = load_rules(CONFIG_PATH)

    def _route_single(
        self,
        lead: dict[str, object],
        activities: list[dict[str, object]] | None = None,
        opportunities: list[dict[str, object]] | None = None,
        orders: list[dict[str, object]] | None = None,
        tickets: list[dict[str, object]] | None = None,
    ) -> dict[str, object]:
        ds = CleanDatasets(
            leads=[lead],
            activities=activities or [],
            opportunities=opportunities or [],
            orders=orders or [],
            tickets=tickets or [],
            dedup_map={},
            rejects=[],
        )
        return score_and_route(ds, self.rules, RUN_DATE)[0]

    def test_support_ticket_preempts_renewal_and_churn(self) -> None:
        res = self._route_single(
            _lead("L1", lead_status="Converted"),
            orders=[
                {
                    "order_id": "O1",
                    "lead_id": "L1",
                    "order_date": "2025-12-01",
                    "amount": 60000.0,
                    "contract_end_date": "2026-12-01",
                }
            ],
            tickets=[
                {
                    "ticket_id": "T1",
                    "lead_id": "L1",
                    "opened_date": "2026-11-10",
                    "status": "Escalated",
                    "severity": "High",
                }
            ],
        )
        self.assertEqual(res["lifecycle_stage"], "Customer - Support Issue")
        self.assertEqual(res["assigned_team"], "Service")
        self.assertEqual(res["priority"], "Critical")
        self.assertIn("contract renews in 15d", res["routing_reason"])

    def test_customer_substages_churned_renewal_onboarding_active(self) -> None:
        churned = self._route_single(
            _lead("L_CHURN"),
            orders=[
                {
                    "order_id": "O1",
                    "lead_id": "L_CHURN",
                    "order_date": "2025-09-01",
                    "amount": 25000.0,
                    "contract_end_date": "2026-09-01",
                }
            ],
        )
        self.assertEqual(churned["lifecycle_stage"], "Customer - Churned")
        self.assertEqual(churned["assigned_team"], "Win-back")

        renewal = self._route_single(
            _lead("L_REN"),
            orders=[
                {
                    "order_id": "O2",
                    "lead_id": "L_REN",
                    "order_date": "2025-11-25",
                    "amount": 12000.0,
                    "contract_end_date": "2026-11-25",
                }
            ],
        )
        self.assertEqual(renewal["lifecycle_stage"], "Customer - Renewal Window")
        self.assertEqual(renewal["assigned_team"], "Renewals")
        self.assertEqual(renewal["priority"], "Critical")

        onboarding = self._route_single(
            _lead("L_ONB"),
            orders=[
                {
                    "order_id": "O3",
                    "lead_id": "L_ONB",
                    "order_date": "2026-11-05",
                    "amount": 50000.0,
                    "contract_end_date": "2027-11-05",
                }
            ],
        )
        self.assertEqual(onboarding["lifecycle_stage"], "Customer - Onboarding")
        self.assertEqual(onboarding["assigned_team"], "Customer Success (Onboarding)")

        active = self._route_single(
            _lead("L_ACT"),
            orders=[
                {
                    "order_id": "O4",
                    "lead_id": "L_ACT",
                    "order_date": "2026-06-01",
                    "amount": 60000.0,
                    "contract_end_date": "2027-06-01",
                }
            ],
        )
        self.assertEqual(active["lifecycle_stage"], "Customer - Active")
        self.assertEqual(active["assigned_team"], "Account Management")

    def test_opportunity_and_sql_segmentation(self) -> None:
        ent_opp = self._route_single(
            _lead("L_ENT", company_size=40),
            opportunities=[
                {
                    "opp_id": "P1",
                    "lead_id": "L_ENT",
                    "stage": "Negotiation",
                    "amount": 65000.0,
                    "close_date": "2026-12-20",
                }
            ],
        )
        self.assertEqual(ent_opp["lifecycle_stage"], "Opportunity")
        self.assertEqual(ent_opp["assigned_team"], "Enterprise Sales")
        self.assertEqual(ent_opp["priority"], "Critical")

        smb_sql = self._route_single(
            _lead("L_SMB", company_size=150),
            activities=[
                {"activity_id": "A1", "lead_id": "L_SMB", "activity_type": "demo_request", "activity_date": "2026-11-10"},
                {"activity_id": "A2", "lead_id": "L_SMB", "activity_type": "meeting", "activity_date": "2026-11-12"},
                {"activity_id": "A3", "lead_id": "L_SMB", "activity_type": "call", "activity_date": "2026-11-13"},
            ],
        )
        self.assertEqual(smb_sql["lead_score"], 70)
        self.assertEqual(smb_sql["lifecycle_stage"], "SQL")
        self.assertEqual(smb_sql["assigned_team"], "Inside Sales")

    def test_mql_subscriber_dormant_and_lost(self) -> None:
        mql = self._route_single(
            _lead("L_MQL", created_date="2026-11-01"),
            activities=[
                {"activity_id": "A1", "lead_id": "L_MQL", "activity_type": "form_submit", "activity_date": "2026-11-10"},
                {"activity_id": "A2", "lead_id": "L_MQL", "activity_type": "form_submit", "activity_date": "2026-11-11"},
            ],
        )
        self.assertEqual(mql["lifecycle_stage"], "MQL")
        self.assertEqual(mql["assigned_team"], "Marketing Nurture")

        subscriber = self._route_single(
            _lead("L_SUB", created_date="2026-11-10"),
            activities=[
                {"activity_id": "A1", "lead_id": "L_SUB", "activity_type": "web_visit", "activity_date": "2026-11-11"},
            ],
        )
        self.assertEqual(subscriber["lifecycle_stage"], "Subscriber")
        self.assertEqual(subscriber["assigned_team"], "Marketing Nurture")

        dormant = self._route_single(
            _lead("L_DORM", created_date="2026-01-01"),
            activities=[
                {"activity_id": "A1", "lead_id": "L_DORM", "activity_type": "email_open", "activity_date": "2026-02-01"},
            ],
        )
        self.assertEqual(dormant["lifecycle_stage"], "Dormant")
        self.assertEqual(dormant["assigned_team"], "Reactivation")

        # Explicit Disqualified beats activity score
        disqualified = self._route_single(
            _lead("L_DISQ", lead_status="Disqualified"),
            activities=[
                {"activity_id": "A1", "lead_id": "L_DISQ", "activity_type": "demo_request", "activity_date": "2026-11-10"},
                {"activity_id": "A2", "lead_id": "L_DISQ", "activity_type": "meeting", "activity_date": "2026-11-11"},
                {"activity_id": "A3", "lead_id": "L_DISQ", "activity_type": "call", "activity_date": "2026-11-12"},
            ],
        )
        self.assertEqual(disqualified["lifecycle_stage"], "Lost")
        self.assertEqual(disqualified["assigned_team"], "Reactivation")


if __name__ == "__main__":
    unittest.main()
