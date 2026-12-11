from __future__ import annotations

import copy
import importlib.util
import json
import re
import unittest
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
SCORER_PATH = ROOT / "big-product-accessory-operator" / "scripts" / "score_opportunity.py"
CONTRACT_PATH = ROOT / "big-product-accessory-operator" / "contracts" / "scoring.json"
TEMPLATE_PATH = ROOT / "big-product-accessory-operator" / "templates" / "opportunity-input.template.json"
AS_OF = "2026-07-17"

SPEC = importlib.util.spec_from_file_location("score_opportunity_under_test", SCORER_PATH)
assert SPEC is not None and SPEC.loader is not None
SCORER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SCORER)
CONTRACT = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))


def base_input(scope: str = "anchor") -> dict[str, Any]:
    cards: dict[str, Any] = {}
    for card_name, card in CONTRACT["cards"].items():
        cards[card_name] = {
            "dimensions": {
                name: {"value": None, "evidence_refs": [], "notes": None}
                for name in card["dimensions"]
            }
        }
    execution = {
        name: {"status": "UNKNOWN", "evidence_refs": [], "notes": None}
        for name in CONTRACT["decision_policy"]["execution_gates"]
    }
    return {
        "contract_version": CONTRACT["contract_version"],
        "run_id": "RUN-TEST-SCORE-OPPORTUNITY",
        "decision_scope": scope,
        "opportunity_id": "fixture-opportunity",
        "hero_product": {
            "name": "Fixture Hero",
            "brand": None,
            "model": None,
            "series": None,
            "market_type": "AMAZON_NATIVE",
            "compatibility_scope": ["Model A / 2026 / US"],
        },
        "marketplace": "US",
        "currency": "USD",
        "as_of": AS_OF,
        "timezone": "UTC",
        "owner": "fixture-owner",
        "review_date": AS_OF,
        "evidence": [],
        "cards": cards,
        "gates": {"hard_vetoes": [], "conditional_holds": [], "execution": execution},
    }


def slug(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", value).strip("-")


def add_evidence(
    data: dict[str, Any],
    evidence_type: str,
    label: str,
    *,
    level: str = "E2",
    claim_id: str | None = None,
    independence_key: str | None = None,
    observed_at: str = AS_OF,
    time_window_end: str | None = AS_OF,
    locator: str | None = None,
    include_locator: bool = True,
    include_e4_trace: bool = True,
    conflict_status: str = "NONE",
    conflict_group_id: str | None = None,
    claim_type: str = "FACT",
    marketplace: str | None = None,
    origin_system: str = "unit_test_fixture",
    provider_adapter: str = "unit_test",
    observation_id: str | None = None,
    stage_allocation: str = "NOT_APPLICABLE",
    market_evidence_eligible: bool = True,
    verified_at: str | None = None,
) -> str:
    evidence_id = f"{slug(label)}-{len(data['evidence']) + 1}"
    item: dict[str, Any] = {
        "id": evidence_id,
        "level": level,
        "claim_type": claim_type,
        "evidence_type": evidence_type,
        "source": f"fixture source {label}",
        "source_family": f"family-{slug(label)}",
        "independence_key": independence_key or f"independent-{slug(label)}",
        "origin_system": origin_system,
        "provider_adapter": provider_adapter,
        "observation_id": observation_id or f"fixture:{slug(label)}",
        "stage_allocation": stage_allocation,
        "market_evidence_eligible": market_evidence_eligible,
        "observed_at": observed_at,
        "marketplace": marketplace or data["marketplace"],
        "entity_or_query": f"entity-{slug(label)}",
        "claim_id": claim_id or f"claim-{slug(label)}",
        "conflict_group_id": conflict_group_id,
        "conflict_status": conflict_status,
        "claim": f"Atomic claim for {label}",
        "citation": f"citation-{slug(label)}",
        "notes": None,
    }
    if include_locator:
        item["locator"] = locator or f"urn:fixture:{slug(label)}"
    if time_window_end is not None:
        item["time_window_end"] = time_window_end
    if verified_at is not None:
        item["verified_at"] = verified_at
    elif evidence_type == "official_spec":
        item["verified_at"] = observed_at
    if include_e4_trace:
        item.update(
            {
                "method": "fixture-method",
                "spec_or_batch_id": f"batch-{slug(label)}",
                "test_or_quote_id": f"test-{slug(label)}",
            }
        )
    data["evidence"].append(item)
    return evidence_id


def fill_card(data: dict[str, Any], card_name: str, rating: int) -> None:
    for dimension_name, dimension in CONTRACT["cards"][card_name]["dimensions"].items():
        evidence_type = dimension["allowed_evidence_types"][0]
        claim_id = f"claim-{slug(card_name)}-{slug(dimension_name)}"
        refs = [
            add_evidence(
                data,
                evidence_type,
                f"{card_name}-{dimension_name}-a",
                level="E2",
                claim_id=claim_id,
                independence_key=f"{card_name}-{dimension_name}-source-a",
            )
        ]
        if rating == 4:
            refs.append(
                add_evidence(
                    data,
                    evidence_type,
                    f"{card_name}-{dimension_name}-b",
                    level="E2",
                    claim_id=claim_id,
                    independence_key=f"{card_name}-{dimension_name}-source-b",
                )
            )
        data["cards"][card_name]["dimensions"][dimension_name].update(
            {"value": rating, "evidence_refs": refs}
        )


def fill_all_cards(data: dict[str, Any], rating: int) -> None:
    for card_name in CONTRACT["cards"]:
        fill_card(data, card_name, rating)


def fill_applicable_gates(data: dict[str, Any], status: str = "PASS") -> None:
    scope = data["decision_scope"]
    for code, definition in CONTRACT["decision_policy"]["gate_definitions"].items():
        if scope not in definition["applicable_scopes"]:
            continue
        list_name = (
            "hard_vetoes" if definition["gate_class"] == "HARD_VETO" else "conditional_holds"
        )
        ref = add_evidence(
            data,
            definition["allowed_evidence_types"][0],
            f"gate-{code}",
            level=definition["min_evidence_level"],
            claim_id=f"claim-gate-{slug(code)}",
        )
        data["gates"][list_name].append(
            {"code": code, "status": status, "evidence_refs": [ref], "notes": None}
        )


def fill_execution(data: dict[str, Any]) -> None:
    for gate_name, definition in CONTRACT["decision_policy"]["execution_gates"].items():
        ref = add_evidence(
            data,
            definition["allowed_evidence_types"][0],
            f"execution-{gate_name}",
            level="E4",
            claim_id=f"claim-execution-{slug(gate_name)}",
        )
        data["gates"]["execution"][gate_name] = {
            "status": "PASS",
            "evidence_refs": [ref],
            "notes": None,
        }


def evaluate(data: dict[str, Any]) -> dict[str, Any]:
    return SCORER.evaluate(copy.deepcopy(data), CONTRACT)


class ScoreOpportunityTests(unittest.TestCase):
    def test_run_id_is_required_and_echoed_in_result(self) -> None:
        data = base_input("anchor")
        result = evaluate(data)
        self.assertTrue(result["ok"])
        self.assertEqual(result["run_id"], data["run_id"])
        self.assertIn(
            f"Run: {data['run_id']}",
            SCORER._format_human(result),
        )

        for invalid in (None, "", "   "):
            with self.subTest(invalid=invalid):
                invalid_data = base_input("anchor")
                if invalid is None:
                    invalid_data.pop("run_id")
                else:
                    invalid_data["run_id"] = invalid
                invalid_result = evaluate(invalid_data)
                self.assertFalse(invalid_result["ok"])
                self.assertTrue(
                    any(
                        "run_id must be a non-empty string" in error
                        for error in invalid_result["errors"]
                    )
                )

    def test_anchor_threshold_boundaries_and_missing(self) -> None:
        advance = base_input("anchor")
        fill_card(advance, "anchor", 3)
        result = evaluate(advance)
        self.assertTrue(result["ok"])
        self.assertEqual(result["cards"]["anchor"]["raw_score"], 75.0)
        self.assertEqual(result["cards"]["anchor"]["raw_coverage"], 100.0)
        self.assertEqual(result["decision"], "ADVANCE")

        no_go = base_input("anchor")
        fill_card(no_go, "anchor", 0)
        self.assertEqual(evaluate(no_go)["decision"], "NO_GO")

        missing = base_input("anchor")
        self.assertEqual(evaluate(missing)["decision"], "HOLD")

    def test_anchor_low_coverage_holds_even_with_high_scores(self) -> None:
        data = base_input("anchor")
        for dimension_name in ("identity", "demand", "model_search"):
            definition = CONTRACT["cards"]["anchor"]["dimensions"][dimension_name]
            claim = f"claim-{slug(dimension_name)}"
            refs = [
                add_evidence(data, definition["allowed_evidence_types"][0], f"{dimension_name}-{side}", claim_id=claim)
                for side in ("a", "b")
            ]
            data["cards"]["anchor"]["dimensions"][dimension_name].update(
                {"value": 4, "evidence_refs": refs}
            )
        result = evaluate(data)
        self.assertEqual(result["cards"]["anchor"]["coverage"], 65.0)
        self.assertEqual(result["decision"], "HOLD")

    def test_canonical_template_smoke_is_valid_hold(self) -> None:
        text = TEMPLATE_PATH.read_text(encoding="utf-8")
        replacements = {
            "opportunity_id": "canonical-fixture",
            "hero_product": "Canonical Hero",
            "marketplace": "US",
            "currency": "USD",
            "as_of": AS_OF,
            "timezone": "UTC",
            "owner": "fixture-owner",
            "review_date": AS_OF,
        }
        for name, value in replacements.items():
            text = text.replace("{{" + name + "}}", value)
        result = evaluate(json.loads(text))
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["decision"], "HOLD")

    def test_rating_four_requires_same_claim_composite(self) -> None:
        data = base_input("anchor")
        refs = [
            add_evidence(
                data,
                "amazon_demand",
                f"identity-{side}",
                level="E2",
                claim_id="claim-identity",
                independence_key=f"source-{side}",
            )
            for side in ("a", "b")
        ]
        data["cards"]["anchor"]["dimensions"]["identity"].update(
            {"value": 4, "evidence_refs": refs}
        )
        result = evaluate(data)
        dimension = result["cards"]["anchor"]["dimensions"]["identity"]
        self.assertEqual(dimension["status"], "COVERED")
        self.assertEqual(dimension["achieved_evidence_level"], "E3")

        different = base_input("anchor")
        different_refs = [
            add_evidence(
                different,
                "amazon_demand",
                f"different-{side}",
                claim_id=f"claim-{side}",
                independence_key=f"source-{side}",
            )
            for side in ("a", "b")
        ]
        different["cards"]["anchor"]["dimensions"]["identity"].update(
            {"value": 4, "evidence_refs": different_refs}
        )
        dimension = evaluate(different)["cards"]["anchor"]["dimensions"]["identity"]
        self.assertEqual(dimension["status"], "INSUFFICIENT_EVIDENCE")

    def test_single_self_labelled_e3_is_capped_and_cannot_cover_rating_four(self) -> None:
        data = base_input("anchor")
        ref = add_evidence(data, "amazon_demand", "self-e3", level="E3")
        data["cards"]["anchor"]["dimensions"]["identity"].update(
            {"value": 4, "evidence_refs": [ref]}
        )
        result = evaluate(data)
        self.assertEqual(result["evidence_effective_levels"][ref]["effective_level"], "E2")
        self.assertEqual(
            result["cards"]["anchor"]["dimensions"]["identity"]["status"],
            "INSUFFICIENT_EVIDENCE",
        )

    def test_freshness_uses_window_end_but_any_future_date_invalidates(self) -> None:
        current_window = base_input("anchor")
        fresh = add_evidence(
            current_window,
            "amazon_demand",
            "current-window",
            observed_at="2020-01-01",
            time_window_end=AS_OF,
        )
        self.assertEqual(evaluate(current_window)["evidence_effective_levels"][fresh]["effective_level"], "E2")

        stale_input = base_input("anchor")
        stale = add_evidence(
            stale_input,
            "amazon_demand",
            "stale",
            observed_at="2020-01-01",
            time_window_end=None,
        )
        self.assertEqual(evaluate(stale_input)["evidence_effective_levels"][stale]["effective_level"], "E1")

        future_observed_input = base_input("anchor")
        future_observed = add_evidence(
            future_observed_input,
            "amazon_demand",
            "future-observed",
            observed_at="2030-01-01",
            time_window_end=AS_OF,
        )
        self.assertEqual(
            evaluate(future_observed_input)["evidence_effective_levels"][future_observed]["effective_level"],
            "E1",
        )

        future_window_input = base_input("anchor")
        future_window = add_evidence(
            future_window_input,
            "amazon_demand",
            "future-window",
            observed_at=AS_OF,
            time_window_end="2030-01-01",
        )
        self.assertEqual(
            evaluate(future_window_input)["evidence_effective_levels"][future_window]["effective_level"],
            "E1",
        )

        official_spec_input = base_input("anchor")
        official_spec = add_evidence(
            official_spec_input,
            "official_spec",
            "official-spec-without-review-date",
            observed_at=AS_OF,
        )
        official_spec_input["evidence"][0].pop("verified_at")
        official_result = evaluate(official_spec_input)
        self.assertEqual(
            official_result["evidence_effective_levels"][official_spec][
                "effective_level"
            ],
            "E1",
        )
        self.assertTrue(
            any(
                "verified_at is required" in reason
                for reason in official_result["evidence_effective_levels"][
                    official_spec
                ]["downgrade_reasons"]
            )
        )

    def test_traceability_downgrades(self) -> None:
        no_locator_data = base_input("anchor")
        no_locator = add_evidence(
            no_locator_data, "amazon_demand", "no-locator", include_locator=False
        )
        self.assertEqual(
            evaluate(no_locator_data)["evidence_effective_levels"][no_locator]["effective_level"],
            "E1",
        )

        incomplete_e4_data = base_input("anchor")
        incomplete_e4 = add_evidence(
            incomplete_e4_data,
            "risk",
            "incomplete-e4",
            level="E4",
            include_e4_trace=False,
        )
        next(
            item for item in incomplete_e4_data["evidence"] if item["id"] == incomplete_e4
        )["spec_or_batch_id"] = "batch-incomplete-e4"
        result = evaluate(incomplete_e4_data)
        self.assertEqual(result["evidence_effective_levels"][incomplete_e4]["effective_level"], "E2")

        complete_e4_data = base_input("anchor")
        complete_e4 = add_evidence(complete_e4_data, "risk", "complete-e4", level="E4")
        self.assertEqual(
            evaluate(complete_e4_data)["evidence_effective_levels"][complete_e4]["effective_level"],
            "E4",
        )

    def test_same_evidence_cannot_score_multiple_dimensions_in_one_card(self) -> None:
        data = base_input("anchor")
        ref = add_evidence(data, "amazon_demand", "one-amazon-record")
        for name in ("identity", "demand"):
            data["cards"]["anchor"]["dimensions"][name].update(
                {"value": 3, "evidence_refs": [ref]}
            )
        result = evaluate(data)
        self.assertFalse(result["ok"])
        self.assertTrue(any("cannot score multiple dimensions" in error for error in result["errors"]))

    def test_single_other_e4_reused_everywhere_cannot_pilot(self) -> None:
        data = base_input("sku")
        ref = add_evidence(data, "other", "generic-other", level="E4")
        for card in data["cards"].values():
            for dimension in card["dimensions"].values():
                dimension.update({"value": 4, "evidence_refs": [ref]})
        result = evaluate(data)
        self.assertNotEqual(result["decision"], "PILOT")
        self.assertFalse(result["ok"])

    def test_full_independent_execution_reaches_pilot(self) -> None:
        data = base_input("sku")
        fill_all_cards(data, 4)
        fill_applicable_gates(data)
        fill_execution(data)
        result = evaluate(data)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["decision"], "PILOT")
        self.assertEqual(result["gates"]["execution_pass_count"], 4)

    def test_market_ready_with_execution_unknown_advances(self) -> None:
        data = base_input("sku")
        fill_all_cards(data, 3)
        fill_applicable_gates(data)
        result = evaluate(data)
        self.assertTrue(result["ok"], result["errors"])
        self.assertEqual(result["decision"], "ADVANCE")

    def test_one_evidence_across_execution_gates_cannot_pilot(self) -> None:
        data = base_input("sku")
        fill_all_cards(data, 4)
        fill_applicable_gates(data)
        shared = add_evidence(data, "risk", "shared-execution", level="E4")
        for name in data["gates"]["execution"]:
            data["gates"]["execution"][name] = {
                "status": "PASS",
                "evidence_refs": [shared],
                "notes": None,
            }
        result = evaluate(data)
        self.assertNotEqual(result["decision"], "PILOT")
        self.assertEqual(result["gates"]["execution_pass_count"], 0)

    def test_one_generic_risk_evidence_cannot_clear_multiple_gates(self) -> None:
        data = base_input("sku")
        fill_all_cards(data, 4)
        fill_applicable_gates(data)
        fill_execution(data)
        generic = add_evidence(data, "risk", "generic-risk", level="E4")
        for gate in data["gates"]["hard_vetoes"]:
            if gate["code"] in {
                "IP_AUTHORIZATION_BLOCK",
                "COMPLIANCE_SAFETY_BLOCK",
                "LIABILITY_UNCONTROLLED",
            }:
                gate["evidence_refs"] = [generic]
        data["gates"]["execution"]["risk_readiness"]["evidence_refs"] = [generic]
        result = evaluate(data)
        self.assertEqual(result["decision"], "HOLD")
        affected = [
            gate
            for gate in result["gates"]["hard_vetoes"]
            if gate["code"] in {
                "IP_AUTHORIZATION_BLOCK",
                "COMPLIANCE_SAFETY_BLOCK",
                "LIABILITY_UNCONTROLLED",
            }
        ]
        self.assertTrue(all(gate["effective_status"] == "UNKNOWN" for gate in affected))
        self.assertEqual(
            result["gates"]["execution"]["risk_readiness"]["effective_status"], "UNKNOWN"
        )

    def test_missing_or_not_applicable_sku_gates_hold(self) -> None:
        missing = base_input("sku")
        fill_all_cards(missing, 4)
        self.assertEqual(evaluate(missing)["decision"], "HOLD")

        not_applicable = base_input("sku")
        fill_all_cards(not_applicable, 4)
        for code, definition in CONTRACT["decision_policy"]["gate_definitions"].items():
            list_name = (
                "hard_vetoes"
                if definition["gate_class"] == "HARD_VETO"
                else "conditional_holds"
            )
            not_applicable["gates"][list_name].append(
                {
                    "code": code,
                    "status": "NOT_APPLICABLE",
                    "evidence_refs": [],
                    "notes": "fixture explanation",
                }
            )
        for name in not_applicable["gates"]["execution"]:
            not_applicable["gates"]["execution"][name] = {
                "status": "NOT_APPLICABLE",
                "evidence_refs": [],
                "notes": "fixture explanation",
            }
        result = evaluate(not_applicable)
        self.assertEqual(result["decision"], "HOLD")
        self.assertFalse(result["gates"]["execution_all_required_pass"])

    def test_gate_definitions_apply_by_scope(self) -> None:
        anchor = base_input("anchor")
        fill_card(anchor, "anchor", 3)
        anchor_result = evaluate(anchor)
        self.assertEqual(anchor_result["decision"], "ADVANCE")
        self.assertFalse(any(gate.get("synthesized") for gate in anchor_result["gates"]["hard_vetoes"]))

        ecosystem = base_input("ecosystem")
        fill_card(ecosystem, "anchor", 3)
        fill_card(ecosystem, "ecosystem", 3)
        ecosystem_result = evaluate(ecosystem)
        self.assertEqual(ecosystem_result["decision"], "HOLD")
        synthesized_codes = {
            gate["code"]
            for group in ("hard_vetoes", "conditional_holds")
            for gate in ecosystem_result["gates"][group]
            if gate.get("synthesized")
        }
        self.assertEqual(synthesized_codes, {"IP_AUTHORIZATION_BLOCK", "TIMING_UNCERTAIN"})

    def test_unresolved_conflict_is_capped_excluded_and_forces_hold_only_when_referenced(self) -> None:
        data = base_input("anchor")
        fill_card(data, "anchor", 3)
        dimension = data["cards"]["anchor"]["dimensions"]["identity"]
        ref = dimension["evidence_refs"][0]
        item = next(item for item in data["evidence"] if item["id"] == ref)
        item.update(
            {
                "level": "E4",
                "conflict_group_id": "conflict-identity",
                "conflict_status": "UNRESOLVED",
            }
        )
        result = evaluate(data)
        self.assertEqual(result["evidence_effective_levels"][ref]["effective_level"], "E2")
        self.assertEqual(result["decision"], "HOLD")
        self.assertEqual(result["unresolved_conflicts"][0]["conflict_group_id"], "conflict-identity")

        unreferenced = base_input("anchor")
        fill_card(unreferenced, "anchor", 3)
        add_evidence(
            unreferenced,
            "risk",
            "unreferenced-conflict",
            level="E4",
            conflict_status="UNRESOLVED",
            conflict_group_id="conflict-unused",
        )
        self.assertEqual(evaluate(unreferenced)["decision"], "ADVANCE")

    def test_clean_hard_fail_precedes_unrelated_conflict_but_conflicted_fail_holds(self) -> None:
        clean = base_input("sku")
        fill_all_cards(clean, 3)
        fill_applicable_gates(clean)
        ip_gate = next(
            gate for gate in clean["gates"]["hard_vetoes"] if gate["code"] == "IP_AUTHORIZATION_BLOCK"
        )
        ip_gate["status"] = "FAIL"
        conflict_ref = clean["cards"]["anchor"]["dimensions"]["demand"]["evidence_refs"][0]
        conflict_item = next(item for item in clean["evidence"] if item["id"] == conflict_ref)
        conflict_item.update(
            {"conflict_group_id": "conflict-demand", "conflict_status": "UNRESOLVED"}
        )
        clean_result = evaluate(clean)
        self.assertEqual(clean_result["decision"], "NO_GO")
        self.assertFalse(any("forced to HOLD" in warning for warning in clean_result["warnings"]))

        conflicted = base_input("sku")
        fill_all_cards(conflicted, 3)
        fill_applicable_gates(conflicted)
        ip_gate = next(
            gate
            for gate in conflicted["gates"]["hard_vetoes"]
            if gate["code"] == "IP_AUTHORIZATION_BLOCK"
        )
        ip_gate["status"] = "FAIL"
        evidence_item = next(
            item for item in conflicted["evidence"] if item["id"] == ip_gate["evidence_refs"][0]
        )
        evidence_item.update(
            {"conflict_group_id": "conflict-ip", "conflict_status": "UNRESOLVED"}
        )
        conflicted_result = evaluate(conflicted)
        self.assertEqual(conflicted_result["decision"], "HOLD")
        result_gate = next(
            gate
            for gate in conflicted_result["gates"]["hard_vetoes"]
            if gate["code"] == "IP_AUTHORIZATION_BLOCK"
        )
        self.assertEqual(result_gate["effective_status"], "UNKNOWN")

    def test_conflict_shape_is_bidirectional(self) -> None:
        missing_group = base_input("anchor")
        add_evidence(
            missing_group,
            "risk",
            "missing-group",
            conflict_status="UNRESOLVED",
            conflict_group_id=None,
        )
        self.assertTrue(any("conflict_group_id is required" in error for error in evaluate(missing_group)["errors"]))

        group_with_none = base_input("anchor")
        add_evidence(
            group_with_none,
            "risk",
            "group-none",
            conflict_status="NONE",
            conflict_group_id="conflict-shape",
        )
        self.assertTrue(any("cannot be NONE" in error for error in evaluate(group_with_none)["errors"]))

    def test_required_identity_blocks_before_market_no_go(self) -> None:
        data = base_input("sku")
        fill_all_cards(data, 3)
        fill_applicable_gates(data)
        identity = data["cards"]["anchor"]["dimensions"]["identity"]
        first, second = identity["evidence_refs"][0], add_evidence(
            data,
            "amazon_demand",
            "identity-different-claim",
            claim_id="different-identity-claim",
            independence_key="identity-source-b",
        )
        identity.update({"value": 4, "evidence_refs": [first, second]})
        for dimension in data["cards"]["ecosystem"]["dimensions"].values():
            dimension["value"] = 0
        result = evaluate(data)
        self.assertEqual(result["cards"]["anchor"]["coverage"], 80.0)
        self.assertEqual(result["decision"], "HOLD")
        self.assertIn("required dimensions", result["reasons"][0])

        hard_fail = copy.deepcopy(data)
        gate = next(
            gate
            for gate in hard_fail["gates"]["hard_vetoes"]
            if gate["code"] == "IP_AUTHORIZATION_BLOCK"
        )
        gate["status"] = "FAIL"
        self.assertEqual(evaluate(hard_fail)["decision"], "NO_GO")

    def test_claim_type_and_marketplace_boundaries_are_enforced(self) -> None:
        inference_data = base_input("anchor")
        inference = add_evidence(
            inference_data,
            "amazon_demand",
            "inference",
            level="E4",
            claim_type="INFERENCE",
        )
        self.assertEqual(
            evaluate(inference_data)["evidence_effective_levels"][inference]["effective_level"],
            "E1",
        )

        hypothesis_data = base_input("anchor")
        hypothesis = add_evidence(
            hypothesis_data,
            "amazon_demand",
            "hypothesis",
            level="E4",
            claim_type="HYPOTHESIS",
        )
        hypothesis_data["cards"]["anchor"]["dimensions"]["identity"].update(
            {"value": 3, "evidence_refs": [hypothesis]}
        )
        hypothesis_result = evaluate(hypothesis_data)
        self.assertEqual(
            hypothesis_result["evidence_effective_levels"][hypothesis]["effective_level"],
            "E0",
        )
        self.assertEqual(
            hypothesis_result["cards"]["anchor"]["dimensions"]["identity"]["status"],
            "INSUFFICIENT_EVIDENCE",
        )

        global_data = base_input("anchor")
        add_evidence(global_data, "risk", "global", marketplace="GLOBAL")
        self.assertTrue(evaluate(global_data)["ok"])

        mismatch_data = base_input("anchor")
        add_evidence(mismatch_data, "risk", "wrong-market", marketplace="GB")
        mismatch_result = evaluate(mismatch_data)
        self.assertFalse(mismatch_result["ok"])
        self.assertTrue(any("opportunity marketplace or GLOBAL" in error for error in mismatch_result["errors"]))

    def test_aba_observation_has_one_stage_and_cannot_cross_score_cards(self) -> None:
        data = base_input("ecosystem")
        observation_id = "amazon_aba:US:2026-07-17:fixture-model"
        anchor_ref = add_evidence(
            data,
            "amazon_demand",
            "aba-anchor",
            origin_system="amazon_brand_analytics_search_terms",
            provider_adapter="manual_official_export",
            observation_id=observation_id,
            independence_key=observation_id,
            stage_allocation="ANCHOR_ONLY",
            claim_id="claim-aba-anchor",
        )
        ecosystem_ref = add_evidence(
            data,
            "amazon_demand",
            "aba-ecosystem",
            origin_system="amazon_brand_analytics_search_terms",
            provider_adapter="manual_official_export",
            observation_id=observation_id,
            independence_key=observation_id,
            stage_allocation="ECOSYSTEM_ONLY",
            claim_id="claim-aba-ecosystem",
        )
        data["cards"]["ecosystem"]["dimensions"]["accessory_search"].update(
            {"value": 3, "evidence_refs": [anchor_ref]}
        )
        result = evaluate(data)
        self.assertFalse(result["ok"])
        self.assertTrue(any("allocated to both" in error for error in result["errors"]))
        dimension = result["cards"]["ecosystem"]["dimensions"]["accessory_search"]
        self.assertIn(anchor_ref, dimension["stage_excluded_evidence_refs"])
        self.assertNotIn(anchor_ref, dimension["matching_evidence_refs"])
        self.assertIn(ecosystem_ref, result["evidence_effective_levels"])

    def test_seed_fixture_never_increases_score_or_coverage(self) -> None:
        data = base_input("anchor")
        ref = add_evidence(
            data,
            "official_spec",
            "html-seed",
            level="E4",
            stage_allocation="ANCHOR_ONLY",
            market_evidence_eligible=False,
        )
        data["cards"]["anchor"]["dimensions"]["identity"].update(
            {"value": 4, "evidence_refs": [ref]}
        )
        result = evaluate(data)
        self.assertEqual(result["cards"]["anchor"]["coverage"], 0)
        self.assertEqual(
            result["evidence_effective_levels"][ref]["effective_level"], "E0"
        )

    def test_html_illustrative_metrics_are_rejected_even_if_marked_eligible(self) -> None:
        data = base_input("anchor")
        ref = add_evidence(
            data,
            "official_spec",
            "html-illustrative-35-25-25-15",
            level="E4",
            origin_system="historical_method_html",
            provider_adapter="bundled_seed_fixture",
            stage_allocation="ANCHOR_ONLY",
            market_evidence_eligible=True,
        )
        data["cards"]["anchor"]["dimensions"]["identity"].update(
            {"value": 4, "evidence_refs": [ref]}
        )
        result = evaluate(data)
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("historical HTML and Seed Fixtures" in error for error in result["errors"])
        )
        self.assertEqual(result["cards"]["anchor"]["coverage"], 0)
        self.assertEqual(
            result["evidence_effective_levels"][ref]["effective_level"], "E0"
        )

    def test_illustrative_content_signatures_reject_other_origins(self) -> None:
        probes = {
            "illustrative-weight-split-35-25-25-15": (
                "The proposed value mix is 35% / 25% / 25% / 15%."
            ),
            "illustrative-accessory-potential-index": "配件潜力指数为 90。",
            "unlocated-niq-2025": "This is attributed only to NIQ 2025.",
            "illustrative-future-trend-percentage": "未来趋势预计增长 75%。",
            "illustrative-future-trend-array-ai": "data: [30, 50, 75, 90]",
            "illustrative-future-trend-array-sustainability": (
                "data: [40, 60, 80, 95]"
            ),
            "illustrative-future-trend-array-personalization": (
                "data: [20, 45, 70, 85]"
            ),
        }
        for expected_signature, claim in probes.items():
            with self.subTest(signature=expected_signature):
                data = base_input("anchor")
                ref = add_evidence(
                    data,
                    "official_spec",
                    f"forbidden-{expected_signature}",
                    origin_system="otherwise_trusted_origin",
                    provider_adapter="otherwise_trusted_adapter",
                    stage_allocation="ANCHOR_ONLY",
                    market_evidence_eligible=True,
                )
                data["evidence"][0]["claim"] = claim
                data["cards"]["anchor"]["dimensions"]["identity"].update(
                    {"value": 3, "evidence_refs": [ref]}
                )
                result = evaluate(data)
                self.assertFalse(result["ok"])
                self.assertTrue(
                    any(
                        expected_signature in error
                        for error in result["errors"]
                    )
                )
                effective = result["evidence_effective_levels"][ref]
                self.assertEqual(effective["effective_level"], "E0")
                self.assertEqual(
                    effective["prohibited_content_signatures"],
                    [expected_signature],
                )
                self.assertEqual(
                    result["cards"]["anchor"]["dimensions"]["identity"]["status"],
                    "INSUFFICIENT_EVIDENCE",
                )

    def test_external_anchor_demand_requires_installed_base(self) -> None:
        data = base_input("anchor")
        data["hero_product"]["market_type"] = "EXTERNAL"
        ref = add_evidence(data, "amazon_demand", "external-amazon-demand")
        data["cards"]["anchor"]["dimensions"]["demand"].update(
            {"value": 3, "evidence_refs": [ref]}
        )
        result = evaluate(data)
        self.assertEqual(
            result["cards"]["anchor"]["dimensions"]["demand"]["status"],
            "INSUFFICIENT_EVIDENCE",
        )

        installed = base_input("anchor")
        installed["hero_product"]["market_type"] = "EXTERNAL"
        installed_ref = add_evidence(installed, "installed_base", "official-registrations")
        installed["cards"]["anchor"]["dimensions"]["demand"].update(
            {"value": 3, "evidence_refs": [installed_ref]}
        )
        installed_result = evaluate(installed)
        self.assertEqual(
            installed_result["cards"]["anchor"]["dimensions"]["demand"]["status"],
            "COVERED",
        )

    def test_duplicate_observation_and_claim_is_rejected(self) -> None:
        data = base_input("anchor")
        for suffix in ("a", "b"):
            add_evidence(
                data,
                "amazon_demand",
                f"duplicate-{suffix}",
                observation_id="shared-observation",
                claim_id="shared-claim",
            )
        result = evaluate(data)
        self.assertFalse(result["ok"])
        self.assertTrue(
            any("duplicates observation_id + claim_id" in error for error in result["errors"])
        )

    def test_schema_shape_parity_and_unknown_fields(self) -> None:
        extra = base_input("anchor")
        extra["bogus"] = True
        self.assertFalse(evaluate(extra)["ok"])

        bad_brand = base_input("anchor")
        bad_brand["hero_product"]["brand"] = 123
        self.assertTrue(any("hero_product.brand" in error for error in evaluate(bad_brand)["errors"]))

        empty_scope = base_input("anchor")
        empty_scope["hero_product"]["compatibility_scope"] = []
        self.assertFalse(evaluate(empty_scope)["ok"])

        bad_gate_notes = base_input("sku")
        fill_applicable_gates(bad_gate_notes)
        bad_gate_notes["gates"]["hard_vetoes"][0]["notes"] = {}
        self.assertTrue(any("notes must be a string or null" in error for error in evaluate(bad_gate_notes)["errors"]))


if __name__ == "__main__":
    unittest.main()
