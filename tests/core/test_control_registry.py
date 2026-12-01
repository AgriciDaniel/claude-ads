from __future__ import annotations

import json
from pathlib import Path

import pytest

from claude_ads_core.contracts import PLATFORMS
from claude_ads_core.control_registry import RegistryError, load_control_registry

EXPECTED_GOOGLE_HEALTH_IDS = (
    "G42",
    "G43",
    "G45",
    "G-CT1",
    "G14",
    "G16",
    "G-KW1",
    "G37",
    "G39",
    "G54",
)
EXPECTED_META_HEALTH_IDS = ("M01", "M02", "M03", "M04", "M05", "M13", "M35")
TIER1_PLATFORMS = {"google", "meta"}


def _plugin_root(repo_root: Path) -> Path:
    return repo_root / "plugins" / "paid-ads"


def test_registry_covers_every_catalog_id_exactly_once(check_catalog, repo_root: Path):
    registry = load_control_registry(_plugin_root(repo_root))
    expected = {
        (platform, control_id)
        for platform, data in check_catalog["platforms"].items()
        for control_id in data["check_ids"]
    }
    actual = {(entry.platform, entry.control_id) for entry in registry.entries}
    assert actual == expected
    assert len(actual) == sum(data["total_checks"] for data in check_catalog["platforms"].values())


def test_compact_v2_registry_file_size_and_hydration(repo_root: Path):
    manifest_path = _plugin_root(repo_root) / "control-plane" / "manifests" / "control-registry.json"
    lines = manifest_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) <= 500
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert raw["registry_version"] == "2.0.0"
    assert len(raw["controls"]) == 17
    assert set(raw["discovery_ids"]) == PLATFORMS
    registry = load_control_registry(_plugin_root(repo_root))
    assert len(registry.entries) == 414


def test_seventeen_tier1_health_controls_are_stable_and_remaining_are_watchlist(repo_root: Path):
    registry = load_control_registry(_plugin_root(repo_root))
    health = [entry for entry in registry.entries if entry.disposition == "health"]
    unscored = [entry for entry in registry.entries if entry.disposition != "health"]
    assert len(health) == 17
    assert len(unscored) == 397
    assert {entry.control_id for entry in health if entry.platform == "google"} == set(EXPECTED_GOOGLE_HEALTH_IDS)
    assert {entry.control_id for entry in health if entry.platform == "meta"} == set(EXPECTED_META_HEALTH_IDS)
    for entry in health:
        assert entry.control_definition["scoring_behavior"] == "health"
        assert entry.control_definition["stability"] == "stable"
        assert entry.control_definition["severity"] in {"critical", "high", "medium"}
        assert entry.control_definition["required_inputs"]
        assert entry.abstain_when
        assert entry.source_claim_ids
    for entry in unscored:
        assert entry.control_definition["severity"] == "informational"
        assert entry.control_definition["scoring_behavior"] in {"watchlist", "opportunity"}


def test_tier1_profiles_enabled_and_tier2_3_profiles_disabled(repo_root: Path):
    registry = load_control_registry(_plugin_root(repo_root))
    assert {profile.platform for profile in registry.profiles} == PLATFORMS
    for platform in sorted(PLATFORMS):
        profile = registry.profile_for(platform)
        if platform in TIER1_PLATFORMS:
            assert profile.status == "enabled"
            assert sum(profile.category_weights.values()) == 100.0
            assert profile.min_evidence_coverage == 60.0
            controls, weights = registry.scoring_inputs(platform)
            assert controls
            assert weights == profile.category_weights
            # Empty findings must fail safe (insufficient_evidence, never inflated score)
            empty_result = registry.score_platform(platform, [])
            assert empty_result.health_score is None
            assert empty_result.evidence_coverage == 0.0
            assert empty_result.status == "insufficient_evidence"
        else:
            assert profile.status == "disabled"
            assert profile.disabled_reason
            with pytest.raises(RegistryError, match="is disabled"):
                registry.scoring_inputs(platform)
            result = registry.score_platform(platform, [])
            assert result.health_score is None
            assert result.evidence_coverage == 0.0
            assert result.status == "insufficient_evidence"


def test_partial_snapshot_below_coverage_threshold_fails_safe(repo_root: Path):
    registry = load_control_registry(_plugin_root(repo_root))
    # Only 2 passing medium/high controls out of 10 Google controls (< 60% severity-weighted coverage)
    partial_findings = [
        {
            "schema_version": "1.0.0",
            "control_id": "G54",
            "status": "pass",
            "evidence": [{"call_assets": True}],
            "confidence": "high",
            "observation": "Call assets active.",
            "diagnosis": "Configured.",
            "recommendation": "Keep monitoring.",
        },
        {
            "schema_version": "1.0.0",
            "control_id": "G-KW1",
            "status": "pass",
            "evidence": [{"zero_impression_share_pct": 5.0}],
            "confidence": "high",
            "observation": "Healthy density.",
            "diagnosis": "Configured.",
            "recommendation": "Keep monitoring.",
        },
    ]
    result = registry.score_platform("google", partial_findings)
    assert result.evidence_coverage < 60.0
    assert result.status == "insufficient_evidence"
    assert result.health_score is None


def test_disabled_profile_still_rejects_noncanonical_findings(repo_root: Path):
    registry = load_control_registry(_plugin_root(repo_root))
    finding = {
        "schema_version": "1.0.0",
        "control_id": "invented",
        "status": "unknown",
        "evidence": [],
        "confidence": "none",
        "observation": "",
        "diagnosis": "",
        "recommendation": "",
    }
    with pytest.raises(RegistryError, match="non-canonical"):
        registry.score_platform("linkedin", [finding])


def test_source_grounded_controls_resolve_to_verified_load_bearing_claims(repo_root: Path):
    plugin_root = _plugin_root(repo_root)
    registry = load_control_registry(plugin_root)
    claims = json.loads(
        (plugin_root / "control-plane/manifests/claim-ledger.json").read_text(encoding="utf-8")
    )["claims"]
    by_id = {claim["id"]: claim for claim in claims}
    grounded = [entry for entry in registry.entries if entry.source_claim_ids]
    assert len(grounded) == 17
    for entry in grounded:
        assert entry.control_definition["maturity"] == "source-grounded"
        assert entry.control_definition["source_ids"]
        for claim_id in entry.source_claim_ids:
            assert by_id[claim_id]["verdict"] == "verified"
            assert by_id[claim_id]["load_bearing"] is True
            assert set(entry.control_definition["source_ids"]) <= set(by_id[claim_id]["source_ids"])


def test_loader_rejects_enabling_a_watchlist_profile(tmp_path: Path, repo_root: Path):
    target = tmp_path / "control-plane" / "manifests"
    target.mkdir(parents=True)
    source = _plugin_root(repo_root) / "control-plane" / "manifests"
    for name in ("control-registry.json", "claim-ledger.json", "source-ledger.json"):
        (target / name).write_bytes((source / name).read_bytes())
    profiles = json.loads((source / "scoring-profiles.json").read_text(encoding="utf-8"))
    profiles["profiles"][0].update(
        status="enabled",
        category_weights={"unclassified": 100},
        health_control_ids=["AMZ-M01"],
    )
    profiles["profiles"][0].pop("disabled_reason")
    (target / "scoring-profiles.json").write_text(json.dumps(profiles), encoding="utf-8")
    with pytest.raises(RegistryError, match="references unscored control"):
        load_control_registry(tmp_path)


def test_loader_rejects_health_control_without_verified_claim_grounding(
    tmp_path: Path, repo_root: Path
):
    target = tmp_path / "control-plane" / "manifests"
    target.mkdir(parents=True)
    source = _plugin_root(repo_root) / "control-plane" / "manifests"
    for name in ("control-registry.json", "scoring-profiles.json", "claim-ledger.json", "source-ledger.json"):
        (target / name).write_bytes((source / name).read_bytes())
    registry = json.loads((target / "control-registry.json").read_text(encoding="utf-8"))
    registry["controls"][0]["source_claim_ids"] = []
    (target / "control-registry.json").write_text(json.dumps(registry), encoding="utf-8")
    with pytest.raises(RegistryError, match="lacks typed evidence grounding"):
        load_control_registry(tmp_path)


def test_loader_preserves_v1_full_list_registry_backward_compatibility(tmp_path: Path, repo_root: Path):
    target = tmp_path / "control-plane" / "manifests"
    target.mkdir(parents=True)
    source = _plugin_root(repo_root) / "control-plane" / "manifests"
    for name in ("claim-ledger.json", "source-ledger.json"):
        (target / name).write_bytes((source / name).read_bytes())
    v1_controls = [
        {
            "platform": platform,
            "control_id": f"{platform.upper()}-01",
            "intent": f"Discovery check for {platform}",
            "disposition": "conditional_watchlist",
            "source_claim_ids": [],
            "control_definition": {
                "schema_version": "1.0.0",
                "control_id": f"{platform.upper()}-01",
                "category": "unclassified",
                "severity": "informational",
                "required_inputs": ["current_account_evidence"],
                "source_ids": [],
                "maturity": "inventory-baselined",
                "geographies": ["account-configured"],
                "scoring_behavior": "watchlist",
                "stability": "experimental",
            },
        }
        for platform in sorted(PLATFORMS)
    ]
    v1_profiles = [
        {
            "profile_id": f"{platform}-health-v1",
            "platform": platform,
            "status": "disabled",
            "category_weights": {},
            "health_control_ids": [],
            "disabled_reason": "v1 fixture",
        }
        for platform in sorted(PLATFORMS)
    ]
    (target / "control-registry.json").write_text(
        json.dumps({"schema_version": "1.0.0", "registry_version": "1.0.0", "controls": v1_controls}),
        encoding="utf-8",
    )
    (target / "scoring-profiles.json").write_text(
        json.dumps({"schema_version": "1.0.0", "profile_version": "1.0.0", "profiles": v1_profiles}),
        encoding="utf-8",
    )
    loaded = load_control_registry(tmp_path)
    assert len(loaded.entries) == 12


@pytest.mark.parametrize(
    "bad_weights",
    [
        {"conversion_tracking": -10, "wasted_spend": 110},
        {"conversion_tracking": float("nan"), "wasted_spend": 100},
        {"conversion_tracking": float("inf"), "wasted_spend": 0},
    ],
)
def test_validate_profile_rejects_negative_and_non_finite_category_weights(bad_weights, repo_root: Path):
    from claude_ads_core.control_registry import _validate_profile

    registry = load_control_registry(_plugin_root(repo_root))
    by_key = {(e.platform, e.control_id): e for e in registry.entries}
    raw_profile = {
        "profile_id": "google-bad-weights",
        "platform": "google",
        "status": "enabled",
        "category_weights": bad_weights,
        "health_control_ids": ["G42", "G14"],
        "disabled_reason": None,
    }
    with pytest.raises(RegistryError, match="finite non-negative"):
        _validate_profile(raw_profile, 0, by_key)
