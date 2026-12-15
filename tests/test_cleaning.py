"""Unit tests for data cleaning, validation, deduplication, and quarantine logic."""

from __future__ import annotations

import unittest
from datetime import date

from src.clean import (
    clean_all,
    clean_email,
    clean_phone,
    normalize_country,
    parse_amount,
    parse_date,
)
from src.extract import RawDatasets


class TestFieldCleaners(unittest.TestCase):
    def test_parse_date_supported_formats(self) -> None:
        self.assertEqual(parse_date("2026-11-16"), date(2026, 11, 16))
        self.assertEqual(parse_date("01/09/2026"), date(2026, 9, 1))
        self.assertEqual(parse_date("25-Dec-2026"), date(2026, 12, 25))
        self.assertIsNone(parse_date(""))
        self.assertIsNone(parse_date("not-a-date"))

    def test_parse_amount_currency_strings(self) -> None:
        self.assertEqual(parse_amount("$60,000"), 60000.0)
        self.assertEqual(parse_amount("24000"), 24000.0)
        self.assertIsNone(parse_amount("0"))
        self.assertIsNone(parse_amount("-500"))
        self.assertIsNone(parse_amount("abc"))

    def test_clean_email_normalization_and_validation(self) -> None:
        self.assertEqual(clean_email("  USER@Example.COM "), ("user@example.com", None))
        self.assertEqual(clean_email(""), (None, "missing_email"))
        self.assertEqual(clean_email("john.doe@@mail.com"), (None, "invalid_email_format"))
        self.assertEqual(clean_email("a@b"), (None, "invalid_email_format"))
        self.assertEqual(clean_email("x y@z.com"), (None, "invalid_email_format"))

    def test_clean_phone_rejects_placeholders(self) -> None:
        self.assertEqual(clean_phone("12345"), (None, False))
        self.assertEqual(clean_phone(""), (None, False))
        self.assertEqual(clean_phone("+91 9877834855"), ("+91 9877834855", True))
        self.assertEqual(clean_phone("(679) 555-2233"), ("(679) 555-2233", True))

    def test_normalize_country(self) -> None:
        self.assertEqual(normalize_country("USA"), "United States")
        self.assertEqual(normalize_country("us"), "United States")
        self.assertEqual(normalize_country("UK"), "United Kingdom")
        self.assertEqual(normalize_country("in"), "India")
        self.assertEqual(normalize_country(""), "Unknown")


class TestDeduplicationAndQuarantine(unittest.TestCase):
    def test_dedup_coalesces_fields_and_repoints_children(self) -> None:
        raw = RawDatasets(
            leads=[
                {
                    "lead_id": "L0027",
                    "first_name": "Lucas",
                    "last_name": "Nguyen",
                    "email": "lucas.nguyen@example.com",
                    "phone": "(679) 555-2233",
                    "company": "Nova Works",
                    "company_size": "250",
                    "industry": "Healthcare",
                    "country": "UK",
                    "source": "Outbound",
                    "lead_status": "new",
                    "created_date": "01/09/2026",
                    "owner": "",
                },
                {
                    "lead_id": "L9004",
                    "first_name": "Lucas",
                    "last_name": "Nguyen",
                    "email": "  LUCAS.NGUYEN@EXAMPLE.COM ",
                    "phone": "",
                    "company": "Nova Works",
                    "company_size": "250",
                    "industry": "Healthcare",
                    "country": "United Kingdom",
                    "source": "Outbound",
                    "lead_status": "New",
                    "created_date": "2026-11-12",
                    "owner": "m.chen",
                },
                {
                    "lead_id": "L8000",
                    "first_name": "Anon",
                    "last_name": "Visitor",
                    "email": "",
                    "phone": "",
                    "company": "",
                    "company_size": "",
                    "industry": "",
                    "country": "",
                    "source": "Website",
                    "lead_status": "New",
                    "created_date": "2026-11-09",
                    "owner": "",
                },
            ],
            activities=[
                {
                    "activity_id": "A1",
                    "lead_id": "L9004",
                    "activity_type": "web_visit",
                    "activity_date": "2026-11-13",
                },
                {
                    "activity_id": "A1",
                    "lead_id": "L9004",
                    "activity_type": "web_visit",
                    "activity_date": "2026-11-13",
                },
                {
                    "activity_id": "A2",
                    "lead_id": "L0027",
                    "activity_type": "demo_request",
                    "activity_date": "2026-12-01",
                },
                {
                    "activity_id": "A3",
                    "lead_id": "L8000",
                    "activity_type": "web_visit",
                    "activity_date": "2026-11-14",
                },
                {
                    "activity_id": "A4",
                    "lead_id": "L7771",
                    "activity_type": "web_visit",
                    "activity_date": "2026-11-10",
                },
            ],
            opportunities=[],
            orders=[],
            tickets=[],
        )

        cleaned = clean_all(raw, date(2026, 11, 16))
        self.assertEqual(len(cleaned.leads), 1)
        survivor = cleaned.leads[0]
        self.assertEqual(survivor["lead_id"], "L0027")
        self.assertEqual(survivor["owner"], "m.chen")
        self.assertEqual(survivor["phone"], "(679) 555-2233")
        self.assertEqual(cleaned.dedup_map, {"L9004": "L0027"})

        # Only A1 survives, re-pointed to L0027
        self.assertEqual(len(cleaned.activities), 1)
        self.assertEqual(cleaned.activities[0]["lead_id"], "L0027")

        reasons = {(r.entity_type, r.record_id): r.reason for r in cleaned.rejects}
        self.assertEqual(reasons[("leads", "L8000")], "missing_email")
        self.assertEqual(reasons[("leads", "L9004")], "duplicate_email_merged_into:L0027")
        self.assertEqual(reasons[("activities", "A2")], "future_activity_date:2026-12-01")
        self.assertEqual(reasons[("activities", "A3")], "parent_lead_quarantined:L8000")
        self.assertEqual(reasons[("activities", "A4")], "orphan_lead_id:L7771")


if __name__ == "__main__":
    unittest.main()
