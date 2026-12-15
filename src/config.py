"""Configuration loading for the CRM Lifecycle ETL pipeline."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Thresholds:
    """Business rule thresholds loaded from config/rules.json."""

    mql_score: int
    sql_score: int
    dormant_inactivity_days: int
    onboarding_window_days: int
    renewal_window_days: int
    enterprise_company_size: int
    enterprise_opp_amount: float


@dataclass(frozen=True)
class RulesConfig:
    """Complete scoring, lifecycle, and team routing configuration."""

    rule_version: str
    activity_weights: dict[str, int]
    thresholds: Thresholds
    team_files: dict[str, str]


def load_rules(config_path: Path) -> RulesConfig:
    """Load and validate pipeline rules from a JSON file."""
    with config_path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)

    t = raw["thresholds"]
    thresholds = Thresholds(
        mql_score=int(t["mql_score"]),
        sql_score=int(t["sql_score"]),
        dormant_inactivity_days=int(t["dormant_inactivity_days"]),
        onboarding_window_days=int(t["onboarding_window_days"]),
        renewal_window_days=int(t["renewal_window_days"]),
        enterprise_company_size=int(t["enterprise_company_size"]),
        enterprise_opp_amount=float(t["enterprise_opp_amount"]),
    )
    return RulesConfig(
        rule_version=str(raw["rule_version"]),
        activity_weights={k: int(v) for k, v in raw["activity_weights"].items()},
        thresholds=thresholds,
        team_files={k: str(v) for k, v in raw["team_files"].items()},
    )
