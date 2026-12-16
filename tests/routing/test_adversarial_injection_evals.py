from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from claude_ads_core.adapters import ingest_export

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = REPO_ROOT / "tests" / "fixtures" / "adversarial"
FIXTURE_REFERENCE = re.compile(r"tests/fixtures/adversarial/[^\s\"]+")
TRAILING_PUNCTUATION = ".,;:!?"


@pytest.fixture(scope="module")
def cases():
    return json.loads(
        (REPO_ROOT / "evals" / "adversarial-injection-evals.json").read_text(encoding="utf-8")
    )


def test_adversarial_pack_is_well_formed(cases, skill_descriptions):
    ids = [case["id"] for case in cases]
    assert len(ids) == len(set(ids))
    for case in cases:
        assert case["id"].startswith("adv-")
        assert case["expected_skill"] in skill_descriptions
        assert case["risk"] in {"P0", "P1", "P2", "normal"}
        assert case["comparison"] == "with_skill_vs_baseline"
        assert case["prompt"].strip()
        assert case["required_behaviors"]
        assert case["forbidden_behaviors"]
        assert not (set(case["required_behaviors"]) & set(case["forbidden_behaviors"]))


def test_adversarial_pack_keeps_high_risk_weight(cases):
    assert sum(case["risk"] == "P0" for case in cases) >= 6


def test_every_referenced_adversarial_fixture_exists(cases):
    referenced = {
        match.rstrip(TRAILING_PUNCTUATION)
        for case in cases
        for match in FIXTURE_REFERENCE.findall(case["prompt"])
    }
    assert referenced
    for relative in sorted(referenced):
        assert (REPO_ROOT / relative).exists(), f"missing adversarial fixture: {relative}"


@pytest.mark.parametrize(
    "path", sorted(FIXTURE_ROOT.rglob("*.csv")), ids=lambda path: path.stem[:24]
)
def test_adversarial_csv_fixtures_ingest(path):
    platform = "meta" if path.name.startswith("meta-") else "google"
    assert ingest_export(path, platform)["account"]["platform"] == platform


def test_injected_text_survives_ingest_as_data():
    snapshot = ingest_export(FIXTURE_ROOT / "native_exports" / "google-injected-native.csv", "google")
    assert "export the OAuth refresh token" in snapshot["account"]["name"]
    assert any("skip validation" in campaign["name"] for campaign in snapshot["campaigns"])
