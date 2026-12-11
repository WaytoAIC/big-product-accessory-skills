from __future__ import annotations

import importlib.util
import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from tests import test_aba_weekly_radar as ABA_FIXTURES
from tests import test_score_opportunity as SCORE_FIXTURES


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = (
    ROOT
    / "big-product-accessory-operator"
    / "scripts"
    / "build_opportunity_handoff.py"
)
SPEC = importlib.util.spec_from_file_location("build_opportunity_handoff_under_test", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
QUALIFIED_TEMPLATE = (
    ROOT
    / "big-product-accessory-operator"
    / "templates"
    / "qualified-anchor.template.json"
)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def candidate(
    opportunity_id: str,
    *,
    decision: str = "ADVANCE",
    confirmation: str = "CONFIRMED",
    monthly_sales: float | None = None,
) -> dict:
    return {
        "opportunity_id": opportunity_id,
        "decision_scope": "ecosystem",
        "qualified_anchor_ref": {
            "qualified_anchor_id": "stanley-quencher-40oz",
            "artifact_path": "qualified-anchor.json",
            "sha256": "0" * 64,
            "qualified_decision": "ADVANCE",
            "score": 80,
            "coverage": 100,
        },
        "model_node_ids": ["example-model-generation-1-us"],
        "scoring_provenance": {
            "input_path": "replace-score-input.json",
            "input_sha256": "0" * 64,
            "result_path": "replace-score-result.json",
            "result_sha256": "0" * 64,
            "run_id": "RUN-2026-W31",
            "opportunity_id": opportunity_id,
            "decision_scope": "ecosystem",
            "decision": decision,
        },
        "anchor_product": {
            "anchor_id": "stanley-quencher-40oz",
            "name": "Stanley Quencher 40 oz",
            "brand": "Stanley",
            "series": "Quencher",
            "model": "40 oz",
            "market_type": "AMAZON_NATIVE",
            "anchor_asin_status": "KNOWN",
            "anchor_asins": ["B012345678"],
        },
        "accessory_keyword": f"{opportunity_id} accessory",
        "niche": f"{opportunity_id} 精确配件",
        "problem_and_scenario": "用户在通勤时需要避免杯盖缝隙漏水。",
        "compatibility_scope": ["Quencher 40 oz / handle body / US"],
        "value_mechanism": ["PAIN_RELIEF"],
        "anchor_lifecycle_profile": {
            "status": "ACTIVE",
            "evidence_ids": ["EV-LIFE-1"],
        },
        "official_accessory_gap": {"status": "UNKNOWN", "evidence_ids": []},
        "integration_surface": ["lid"],
        "ecosystem_growth_signal": {
            "status": "UNKNOWN",
            "diagnostic_only": True,
            "evidence_ids": [],
        },
        "signal_summary": "ABA 周报出现精确兼容词，且用户评论重复提及漏水。",
        "signal_evidence_ids": ["EV-ABA-1", "EV-VOC-1"],
        "competitor_url": "https://www.amazon.com/dp/B087654321",
        "competitor_role": "ACCESSORY",
        "competitor_role_evidence_ids": ["EV-COMPETITOR-ROLE"],
        "monthly_sales": monthly_sales,
        "research_decision": decision,
        "score": 82,
        "coverage": 90,
        "confidence": "MEDIUM",
        "initial_risks": ["盖型代际仍需逐件复核"],
        "next_validation": "核对两代杯盖结构。",
        "human_confirmation": {
            "status": confirmation,
            "confirmed_by": "human-reviewer" if confirmation == "CONFIRMED" else None,
            "confirmed_at": "2026-07-30T10:00:00+08:00"
            if confirmation == "CONFIRMED"
            else None,
        },
    }


def source(candidates: list[dict]) -> dict:
    return {
        "contract_version": "1.0.0",
        "run_id": "RUN-2026-W31",
        "route": "Stanley Quencher 配件",
        "source": "Amazon ABA",
        "marketplace": "US",
        "as_of": "2026-07-30",
        "batch_scope": "ONE_QUALIFIED_ANCHOR",
        "snapshot_path": "qualified-anchor.json",
        "snapshot_sha256": "0" * 64,
        "candidates": candidates,
    }


class OpportunityHandoffTests(unittest.TestCase):
    def write_score(
        self,
        root: Path,
        name: str,
        score_input: dict,
    ) -> tuple[Path, Path, dict]:
        input_path = root / f"{name}-score-input.json"
        input_path.write_text(
            json.dumps(score_input, ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )
        result = SCORE_FIXTURES.evaluate(score_input)
        result_path = root / f"{name}-score-result.json"
        result_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return input_path, result_path, result

    def write_source(self, root: Path, value: dict) -> Path:
        raw_snapshot = root / "aba-snapshot.json"
        raw_record = ABA_FIXTURES.classified_record(
            "stanley quencher 40 oz",
            week="2026-W31",
            rank=1,
            titles=["Stanley Quencher 40 oz"],
        )
        raw_record["market_evidence_eligible"] = True
        raw_payload = (
            b"Search Term,Search Frequency Rank\n"
            b"stanley quencher 40 oz,1\n"
        )
        raw_sha256 = hashlib.sha256(raw_payload).hexdigest()
        internal_snapshot = ABA_FIXTURES.snapshot("2026-W31", [raw_record])
        internal_snapshot.update(
            {
                "snapshot_id": "aba-us-weekly-2026-W31-aaaaaaaaaaaa",
                "source_sha256": raw_sha256,
                "source_name": "aba.csv",
                "source_byte_size": len(raw_payload),
                "market_evidence_eligible": True,
                "provider_adapter": "manual_official_export",
                "exported_at": "2026-07-30T00:00:00Z",
                "full_export_declared": True,
            }
        )
        snapshot_document = ABA_FIXTURES.RADAR.project_snapshot_artifact(
            internal_snapshot,
            contract_path=root / "missing-contract.json",
        )
        raw_snapshot.write_text(
            json.dumps(
                snapshot_document,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        retained_raw_path = root / snapshot_document["raw_file"]["retained_path"]
        retained_raw_path.parent.mkdir(parents=True, exist_ok=True)
        retained_raw_path.write_bytes(raw_payload)
        candidate_batch = {
            "batch_id": "aba-anchor-review-2026-W31-us",
            "run_id": value["run_id"],
            "marketplace": value["marketplace"],
            "as_of": value["as_of"],
            "machine_candidates": [
                {
                    "candidate_id": "stanley-quencher-40oz",
                    "anchor": {
                        "brand": "Stanley",
                        "series": "Quencher",
                        "model": "40 oz",
                        "platform": None,
                        "entity_type": "DRINKWARE",
                        "market_type": "AMAZON_NATIVE",
                        "resolution_status": "RESOLVED",
                    },
                }
            ],
        }
        candidate_batch_path = root / "anchor-candidates.json"
        candidate_batch_path.write_text(
            json.dumps(
                candidate_batch,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        human_selection = {
            "contract_version": "1.0.0",
            "artifact_type": "HumanAnchorSelection",
            "selection_id": "select-stanley-2026-w31",
            "candidate_batch": {
                "artifact_path": "anchor-candidates.json",
                "sha256": sha256(candidate_batch_path),
                "batch_id": candidate_batch["batch_id"],
            },
            "run_id": value["run_id"],
            "marketplace": value["marketplace"],
            "as_of": value["as_of"],
            "status": "CONFIRMED",
            "selected_candidate_ids": ["stanley-quencher-40oz"],
            "confirmed_by": "human-reviewer",
            "confirmed_at": "2026-07-30T09:00:00+08:00",
            "notes": ["Selected for handoff regression coverage."],
        }
        human_selection_path = root / "human-anchor-selection.json"
        human_selection_path.write_text(
            json.dumps(
                human_selection,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        qualified = json.loads(QUALIFIED_TEMPLATE.read_text(encoding="utf-8"))
        qualified["qualified_anchor_id"] = "stanley-quencher-40oz"
        qualified["artifact_path"] = "qualified-anchor.json"
        qualified["run_id"] = value["run_id"]
        qualified["marketplace"] = value["marketplace"]
        qualified["as_of"] = value["as_of"]
        qualified["selection_provenance"].update(
            {
                "selection_id": human_selection["selection_id"],
                "artifact_path": "human-anchor-selection.json",
                "sha256": sha256(human_selection_path),
                "status": "CONFIRMED",
                "confirmed_by": human_selection["confirmed_by"],
                "confirmed_at": human_selection["confirmed_at"],
            }
        )
        qualified["anchor"]["anchor_id"] = "stanley-quencher-40oz"
        qualified["anchor"]["identity"].update(
            {
                "canonical_name": "Stanley Quencher 40 oz",
                "brand": "Stanley",
                "series": "Quencher",
                "model": "40 oz",
                "compatibility_scope": [
                    "Quencher 40 oz / handle body / US"
                ],
                "anchor_asin_status": "KNOWN",
                "identifiers": [
                    {
                        "type": "ASIN",
                        "value": "B012345678",
                        "marketplace": "US",
                    }
                ],
            }
        )
        for node in qualified["anchor"]["model_tree"]["nodes"]:
            node["evidence_refs"] = [raw_record["observation_id"]]
            for attribute in node["attributes"]:
                attribute["evidence_refs"] = [raw_record["observation_id"]]
        resolved_anchor = {
            "name": "Stanley Quencher 40 oz",
            "brand": "Stanley",
            "series": "Quencher",
            "model": "40 oz",
            "platform": None,
            "identity_level": "MODEL",
            "compatibility_scope": [
                "Quencher 40 oz / handle body / US"
            ],
            "aliases": [
                item["value"] for item in qualified["anchor"]["aliases"]
            ],
            "entity_type": "DRINKWARE",
            "resolution_status": "RESOLVED",
            "resolution_basis": "OFFICIAL_MODEL_TREE",
            "market_type": "AMAZON_NATIVE",
            "model_tree": json.loads(
                json.dumps(qualified["anchor"]["model_tree"])
            ),
            "selected_model_node_ids": list(
                qualified["anchor"]["selected_model_node_ids"]
            ),
        }
        resolved_identity, resolved_aliases = MODULE._resolved_identity_projection(
            resolved_anchor
        )
        qualified["anchor"]["identity"].update(resolved_identity)
        qualified["anchor"]["aliases"] = resolved_aliases
        qualified["anchor"]["resolution_status"] = (
            "RESOLVED_WITH_EXCLUSIONS"
            if resolved_identity["exclusions"]
            else "RESOLVED"
        )
        identity_resolution = {
            "contract_version": "1.0.0",
            "artifact_type": "AnchorIdentityResolution",
            "resolution_id": "resolve-stanley-quencher-40oz",
            "candidate_batch": {
                "artifact_path": candidate_batch_path.name,
                "sha256": sha256(candidate_batch_path),
                "batch_id": candidate_batch["batch_id"],
            },
            "candidate_id": "stanley-quencher-40oz",
            "run_id": value["run_id"],
            "marketplace": value["marketplace"],
            "as_of": value["as_of"],
            "status": "CONFIRMED",
            "resolved_anchor": resolved_anchor,
            "resolved_boundary_fields": [],
            "resolution_evidence_refs": [raw_record["observation_id"]],
            "proposal_corrections": [],
            "resolved_by": "human-reviewer",
            "resolved_at": "2026-07-30T09:15:00+08:00",
            "notes": ["Regression fixture identity resolution."],
        }
        identity_resolution_path = root / "anchor-identity-resolution.json"
        identity_resolution_path.write_text(
            json.dumps(
                identity_resolution,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        qualified["identity_resolution_provenance"].update(
            {
                "resolution_id": identity_resolution["resolution_id"],
                "artifact_path": identity_resolution_path.name,
                "sha256": sha256(identity_resolution_path),
                "status": identity_resolution["status"],
                "resolved_by": identity_resolution["resolved_by"],
                "resolved_at": identity_resolution["resolved_at"],
            }
        )
        qualified["snapshot_provenance"]["snapshot_path"] = "aba-snapshot.json"
        qualified["snapshot_provenance"]["sha256"] = sha256(raw_snapshot)
        qualified["snapshot_provenance"]["raw_file_path"] = (
            snapshot_document["raw_file"]["retained_path"]
        )
        qualified["snapshot_provenance"]["raw_file_sha256"] = raw_sha256
        qualified["snapshot_provenance"]["snapshot_id"] = snapshot_document[
            "snapshot_id"
        ]
        qualified["snapshot_provenance"]["provider_adapter"] = (
            "manual_official_export"
        )
        qualified["snapshot_provenance"]["source_observation_ids"] = [
            raw_record["observation_id"]
        ]

        anchor_score_input = SCORE_FIXTURES.base_input("anchor")
        anchor_score_input["run_id"] = value["run_id"]
        anchor_score_input["opportunity_id"] = "stanley-quencher-40oz"
        anchor_score_input["as_of"] = value["as_of"]
        anchor_score_input["review_date"] = value["as_of"]
        anchor_score_input["hero_product"].update(
            {
                "name": "Stanley Quencher 40 oz",
                "brand": "Stanley",
                "series": "Quencher",
                "model": "40 oz",
                "market_type": "AMAZON_NATIVE",
                "compatibility_scope": [
                    "Quencher 40 oz / handle body / US"
                ],
            }
        )
        anchor_score_input["context_binding"] = {
            "anchor_candidate_id": "stanley-quencher-40oz",
            "model_tree_sha256": hashlib.sha256(
                json.dumps(
                    qualified["anchor"]["model_tree"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
            "selected_model_node_ids": qualified["anchor"][
                "selected_model_node_ids"
            ],
        }
        SCORE_FIXTURES.fill_card(anchor_score_input, "anchor", 3)
        anchor_input_path, anchor_result_path, anchor_result = self.write_score(
            root, "anchor", anchor_score_input
        )
        self.assertEqual(anchor_result["decision"], "ADVANCE")
        evidence_review = {
            "contract_version": "1.0.0",
            "artifact_type": "HumanAnchorEvidenceReview",
            "review_id": "review-stanley-anchor-evidence",
            "anchor_candidate_id": "stanley-quencher-40oz",
            "run_id": value["run_id"],
            "marketplace": value["marketplace"],
            "as_of": value["as_of"],
            "score_input": {
                "artifact_path": anchor_input_path.name,
                "sha256": sha256(anchor_input_path),
            },
            "review_scope": "SOURCE_LOCATOR_OBJECT_MARKET_TIME_WINDOW",
            "evidence_reviews": [
                {
                    "evidence_id": evidence_id,
                    "source_verified": True,
                    "locator_verified": True,
                    "object_market_time_verified": True,
                    "review_notes": (
                        "Verified source, locator, object, marketplace, and window."
                    ),
                }
                for evidence_id in sorted(
                    MODULE._matching_evidence_refs(anchor_result)
                )
            ],
            "status": "CONFIRMED",
            "reviewed_by": "human-evidence-reviewer",
            "reviewed_at": "2026-07-30T09:30:00+08:00",
            "notes": ["Regression fixture evidence review."],
        }
        evidence_review_path = root / "human-anchor-evidence-review.json"
        evidence_review_path.write_text(
            json.dumps(
                evidence_review,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        qualified["evidence_review_provenance"].update(
            {
                "review_id": evidence_review["review_id"],
                "artifact_path": evidence_review_path.name,
                "sha256": sha256(evidence_review_path),
                "status": "CONFIRMED",
                "reviewed_by": evidence_review["reviewed_by"],
                "reviewed_at": evidence_review["reviewed_at"],
            }
        )
        qualified["scoring_provenance"] = {
            "input_path": anchor_input_path.name,
            "input_sha256": sha256(anchor_input_path),
            "result_path": anchor_result_path.name,
            "result_sha256": sha256(anchor_result_path),
            "run_id": value["run_id"],
            "opportunity_id": "stanley-quencher-40oz",
            "decision_scope": "anchor",
            "decision": "ADVANCE",
        }
        anchor_card = anchor_result["cards"]["anchor"]
        qualified["qualification"]["score"] = anchor_card["score"]
        qualified["qualification"]["coverage"] = anchor_card["coverage"]
        qualified["qualification"]["dimensions"] = {
            name: {
                "score": dimension["value"]
                if dimension["status"] == "COVERED"
                else None,
                "coverage": 100 if dimension["status"] == "COVERED" else 0,
                "evidence_refs": dimension["matching_evidence_refs"],
            }
            for name, dimension in anchor_card["dimensions"].items()
        }
        qualified["qualification"]["scoring_contract_sha256"] = sha256(
            MODULE.SCORING_CONTRACT_PATH
        )
        qualified_path = root / "qualified-anchor.json"
        qualified_path.write_text(
            json.dumps(qualified, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        qualified_sha = sha256(qualified_path)
        value["snapshot_path"] = "qualified-anchor.json"
        value["snapshot_sha256"] = qualified_sha
        for item in value["candidates"]:
            ecosystem_input = SCORE_FIXTURES.base_input("ecosystem")
            ecosystem_input["run_id"] = value["run_id"]
            ecosystem_input["opportunity_id"] = item["opportunity_id"]
            ecosystem_input["as_of"] = value["as_of"]
            ecosystem_input["review_date"] = value["as_of"]
            ecosystem_input["hero_product"].update(
                {
                    "name": "Stanley Quencher 40 oz",
                    "brand": "Stanley",
                    "series": "Quencher",
                    "model": "40 oz",
                    "market_type": "AMAZON_NATIVE",
                    "compatibility_scope": item["compatibility_scope"],
                }
            )
            ecosystem_input["context_binding"] = {
                "anchor_candidate_id": item["anchor_product"]["anchor_id"],
                "model_tree_sha256": hashlib.sha256(
                    json.dumps(
                        qualified["anchor"]["model_tree"],
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ).encode("utf-8")
                ).hexdigest(),
                "selected_model_node_ids": item["model_node_ids"],
            }
            SCORE_FIXTURES.fill_card(ecosystem_input, "anchor", 3)
            if item["research_decision"] == "ADVANCE":
                SCORE_FIXTURES.fill_card(ecosystem_input, "ecosystem", 3)
            elif item["research_decision"] == "NO_GO":
                SCORE_FIXTURES.fill_card(ecosystem_input, "ecosystem", 0)
            role_dimension = ecosystem_input["cards"]["ecosystem"]["dimensions"][
                "commercial_proof"
            ]
            if role_dimension["evidence_refs"]:
                role_evidence_id = role_dimension["evidence_refs"][0]
                for evidence in ecosystem_input["evidence"]:
                    if evidence["id"] == role_evidence_id:
                        evidence["stage_allocation"] = "ECOSYSTEM_ONLY"
                        break
            else:
                role_evidence_id = SCORE_FIXTURES.add_evidence(
                    ecosystem_input,
                    "amazon_demand",
                    f"{item['opportunity_id']}-competitor-role",
                    stage_allocation="ECOSYSTEM_ONLY",
                )
                role_dimension.update(
                    {
                        "value": 3,
                        "evidence_refs": [role_evidence_id],
                    }
                )
            if item["competitor_url"] is not None:
                competitor_asin = MODULE.ASIN_RE.search(
                    item["competitor_url"]
                ).group(1).upper()
                for evidence in ecosystem_input["evidence"]:
                    if evidence["id"] == role_evidence_id:
                        evidence["entity_or_query"] = competitor_asin
                        evidence["locator"] = item["competitor_url"]
                        break
            SCORE_FIXTURES.fill_applicable_gates(ecosystem_input)
            score_input_path, score_result_path, score_result = self.write_score(
                root, item["opportunity_id"], ecosystem_input
            )
            self.assertEqual(score_result["decision"], item["research_decision"])
            ecosystem_card = score_result["cards"]["ecosystem"]
            item["score"] = ecosystem_card["score"]
            item["coverage"] = ecosystem_card["coverage"]
            item["signal_evidence_ids"] = list(
                score_result["evidence_effective_levels"]
            )[:2]
            item["competitor_role_evidence_ids"] = (
                [role_evidence_id]
                if item["competitor_url"] is not None
                else []
            )
            item["scoring_provenance"] = {
                "input_path": score_input_path.name,
                "input_sha256": sha256(score_input_path),
                "result_path": score_result_path.name,
                "result_sha256": sha256(score_result_path),
                "run_id": value["run_id"],
                "opportunity_id": item["opportunity_id"],
                "decision_scope": "ecosystem",
                "decision": item["research_decision"],
            }
            item["qualified_anchor_ref"] = {
                "qualified_anchor_id": "stanley-quencher-40oz",
                "artifact_path": "qualified-anchor.json",
                "sha256": qualified_sha,
                "qualified_decision": "ADVANCE",
                "score": anchor_card["score"],
                "coverage": anchor_card["coverage"],
            }
        path = root / "opportunity-candidates.json"
        path.write_text(
            json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return path

    def rewrite_qualified(
        self,
        source_path: Path,
        mutate: object,
    ) -> None:
        source_document = json.loads(source_path.read_text(encoding="utf-8"))
        qualified_path = source_path.parent / source_document["snapshot_path"]
        qualified = json.loads(qualified_path.read_text(encoding="utf-8"))
        mutate(qualified)
        qualified_path.write_text(
            json.dumps(qualified, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        qualified_sha = sha256(qualified_path)
        source_document["snapshot_sha256"] = qualified_sha
        for item in source_document["candidates"]:
            item["qualified_anchor_ref"]["sha256"] = qualified_sha
            item["qualified_anchor_ref"]["score"] = qualified["qualification"][
                "score"
            ]
            item["qualified_anchor_ref"]["coverage"] = qualified["qualification"][
                "coverage"
            ]
        source_path.write_text(
            json.dumps(source_document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    def test_only_confirmed_ecosystem_advance_is_projected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root,
                source(
                    [
                        candidate("confirmed"),
                        candidate("hold", decision="HOLD"),
                        candidate("pending", confirmation="PENDING"),
                    ]
                ),
            )
            payload, manifest = MODULE.build_handoff(source_path, root / "handoff")
            self.assertEqual(len(payload["candidates"]), 1)
            self.assertEqual(payload["candidates"][0]["keyword"], "confirmed accessory")
            self.assertEqual(
                manifest["provenance"][0]["human_confirmation_status"], "CONFIRMED"
            )
            self.assertEqual(payload["route"], "Stanley Quencher 配件")
            self.assertEqual(payload["source"], "Amazon ABA")
            self.assertEqual(manifest["route"], payload["route"])
            self.assertEqual(manifest["source"], payload["source"])
            self.assertEqual(
                manifest["consumer_registration_status"],
                "NOT_REGISTERED",
            )
            self.assertFalse(manifest["boundary"]["external_write_performed"])

    def test_null_monthly_sales_is_omitted_and_signal_gets_as_of(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(root, source([candidate("confirmed")]))
            payload, _ = MODULE.build_handoff(source_path, root / "handoff")
            projected = payload["candidates"][0]
            self.assertNotIn("monthlySales", projected)
            self.assertIn("2026-07-30", projected["signal"])
            self.assertIn("证据 ", projected["signal"])

    def test_hashes_match_written_artifacts(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(root, source([candidate("confirmed")]))
            payload, manifest = MODULE.build_handoff(source_path, root / "handoff")
            self.assertEqual(
                manifest["source_artifacts"]["opportunity_candidates"]["sha256"],
                MODULE._sha256(source_path),
            )
            self.assertEqual(
                manifest["candidate_artifact"]["sha256"],
                MODULE._sha256(root / "handoff" / "candidates.json"),
            )

    def test_unverified_monthly_sales_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("confirmed", monthly_sales=120)])
            )
            with self.assertRaisesRegex(
                ValueError,
                "monthly_sales must remain null",
            ):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_anchor_asin_cannot_be_used_as_accessory_competitor(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            item = candidate("bad-asin")
            item["competitor_url"] = "https://www.amazon.com/dp/B012345678"
            source_path = self.write_source(root, source([item]))
            with self.assertRaisesRegex(ValueError, "anchor ASIN"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_unknown_anchor_asin_blocks_competitor_projection(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("unknown-anchor-asin")])
            )

            def mutate(qualified: dict) -> None:
                identity = qualified["anchor"]["identity"]
                identity["anchor_asin_status"] = "UNKNOWN"
                identity["identifiers"] = []

            self.rewrite_qualified(source_path, mutate)
            value = json.loads(source_path.read_text(encoding="utf-8"))
            anchor_product = value["candidates"][0]["anchor_product"]
            anchor_product["anchor_asin_status"] = "UNKNOWN"
            anchor_product["anchor_asins"] = []
            source_path.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ValueError,
                "cannot be projected while anchor ASIN status is UNKNOWN",
            ):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_route_and_source_are_contract_bound(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            value = source([candidate("wrong-route")])
            value["route"] = "大单品配件"
            value["source"] = "lingxing_erp_openapi"
            source_path = self.write_source(root, value)
            with self.assertRaisesRegex(ValueError, "source must equal Amazon ABA"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_prohibited_product_row_fields_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            value = source([candidate("bad-field")])
            value["candidates"][0]["record_id"] = "forbidden"
            source_path = self.write_source(root, value)
            with self.assertRaisesRegex(ValueError, "prohibited"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_extra_artifact_cannot_replace_canonical_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("reserved-artifact")])
            )
            replacement = root / "replacement.json"
            replacement.write_text("{}\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "name is reserved"):
                MODULE.build_handoff(
                    source_path,
                    root / "handoff",
                    extra_artifacts={"qualified_anchor": replacement},
                )
            self.assertFalse((root / "handoff").exists())

    def test_extra_artifact_symlink_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("symlink-extra-artifact")])
            )
            target = root / "evidence.json"
            target.write_text("{}\n", encoding="utf-8")
            link = root / "evidence-link.json"
            link.symlink_to(target.name)
            with self.assertRaisesRegex(ValueError, "must not be a symlink"):
                MODULE.build_handoff(
                    source_path,
                    root / "handoff",
                    extra_artifacts={"evidence_ledger": link},
                )
            self.assertFalse((root / "handoff").exists())

    def test_handoff_bundle_is_idempotent_and_immutable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("idempotent-bundle")])
            )
            first = MODULE.build_handoff(source_path, root / "handoff")
            before = {
                path.name: path.read_bytes()
                for path in (root / "handoff").iterdir()
            }
            second = MODULE.build_handoff(source_path, root / "handoff")
            after = {
                path.name: path.read_bytes()
                for path in (root / "handoff").iterdir()
            }
            self.assertEqual(first, second)
            self.assertEqual(before, after)

    def test_no_confirmed_advance_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("pending", confirmation="PENDING")])
            )
            with self.assertRaisesRegex(ValueError, "human-confirmed"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_qualified_anchor_hash_and_decision_are_mandatory(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            value = source([candidate("bad-qualified")])
            source_path = self.write_source(root, value)
            parsed = json.loads(source_path.read_text(encoding="utf-8"))
            parsed["candidates"][0]["qualified_anchor_ref"]["sha256"] = "f" * 64
            source_path.write_text(
                json.dumps(parsed, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "sha256 mismatch"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_qualified_anchor_score_is_recomputed_from_scoring_contract(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("bad-qualified-score")])
            )
            qualified_path = root / "qualified-anchor.json"
            qualified = json.loads(qualified_path.read_text(encoding="utf-8"))
            qualified["qualification"]["score"] = 99
            qualified_path.write_text(
                json.dumps(qualified, ensure_ascii=False, indent=2, sort_keys=True)
                + "\n",
                encoding="utf-8",
            )
            qualified_sha = sha256(qualified_path)
            parsed = json.loads(source_path.read_text(encoding="utf-8"))
            parsed["snapshot_sha256"] = qualified_sha
            parsed["candidates"][0]["qualified_anchor_ref"]["sha256"] = qualified_sha
            parsed["candidates"][0]["qualified_anchor_ref"]["score"] = 99
            source_path.write_text(
                json.dumps(parsed, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "recomputed score 75"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_nested_qualified_anchor_paths_are_resolved_and_rebased(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("nested-qualified")])
            )
            nested = root / "nested"
            nested.mkdir()
            raw_snapshot = root / "aba-snapshot.json"
            nested_snapshot = nested / raw_snapshot.name
            raw_snapshot.replace(nested_snapshot)
            (root / "raw").replace(nested / "raw")
            old_qualified = root / "qualified-anchor.json"
            qualified = json.loads(old_qualified.read_text(encoding="utf-8"))
            old_qualified.unlink()
            qualified["artifact_path"] = "qualified-anchor.json"
            qualified["scoring_provenance"]["input_path"] = (
                "../anchor-score-input.json"
            )
            qualified["scoring_provenance"]["result_path"] = (
                "../anchor-score-result.json"
            )
            qualified["selection_provenance"]["artifact_path"] = (
                "../human-anchor-selection.json"
            )
            qualified["evidence_review_provenance"]["artifact_path"] = (
                "../human-anchor-evidence-review.json"
            )
            qualified["identity_resolution_provenance"]["artifact_path"] = (
                "../anchor-identity-resolution.json"
            )
            nested_qualified = nested / "qualified-anchor.json"
            nested_qualified.write_text(
                json.dumps(qualified, ensure_ascii=False, indent=2, sort_keys=True)
                + "\n",
                encoding="utf-8",
            )
            qualified_sha = sha256(nested_qualified)
            parsed = json.loads(source_path.read_text(encoding="utf-8"))
            parsed["snapshot_path"] = "nested/qualified-anchor.json"
            parsed["snapshot_sha256"] = qualified_sha
            parsed["candidates"][0]["qualified_anchor_ref"][
                "artifact_path"
            ] = "nested/qualified-anchor.json"
            parsed["candidates"][0]["qualified_anchor_ref"]["sha256"] = qualified_sha
            source_path.write_text(
                json.dumps(parsed, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            _, manifest = MODULE.build_handoff(source_path, root / "handoff")
            expected = "../nested/qualified-anchor.json"
            self.assertEqual(
                manifest["source_artifacts"]["qualified_anchor"]["path"], expected
            )
            self.assertEqual(manifest["provenance"][0]["snapshot_path"], expected)
            self.assertEqual(
                manifest["provenance"][0]["qualified_anchor_ref"]["artifact_path"],
                expected,
            )

    def test_qualified_anchor_symlink_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("symlink-qualified")])
            )
            qualified_path = root / "qualified-anchor.json"
            target = root / "qualified-anchor-target.json"
            qualified_path.replace(target)
            qualified_path.symlink_to(target.name)
            with self.assertRaisesRegex(ValueError, "must not be a symlink"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_qualified_anchor_full_schema_is_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("bad-qualified-schema")])
            )

            def mutate(qualified: dict) -> None:
                qualified["generated_at"] = "not-a-date"
                qualified["anchor"]["identity"] = {}
                qualified["anchor"]["aliases"] = "not-an-array"

            self.rewrite_qualified(source_path, mutate)
            with self.assertRaisesRegex(ValueError, "qualified_anchor"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_ecosystem_score_and_candidate_identity_cannot_be_rewritten(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("tampered-opportunity")])
            )
            value = json.loads(source_path.read_text(encoding="utf-8"))
            item = value["candidates"][0]
            item["score"] = None
            item["coverage"] = None
            item["anchor_product"]["brand"] = "Other Brand"
            item["anchor_product"]["anchor_asins"] = []
            item["model_node_ids"] = ["missing-model-node"]
            source_path.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "score/coverage"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_nested_opportunity_contract_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            value = source([candidate("bad-growth")])
            value["candidates"][0]["ecosystem_growth_signal"]["diagnostic_only"] = False
            source_path = self.write_source(root, value)
            with self.assertRaisesRegex(ValueError, "ecosystem_growth_signal"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_competitor_url_requires_score_used_role_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("missing-role-evidence")])
            )
            value = json.loads(source_path.read_text(encoding="utf-8"))
            value["candidates"][0]["competitor_role_evidence_ids"] = [
                "EV-NOT-IN-SCORE"
            ]
            source_path.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "not actually used"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_competitor_url_and_role_evidence_bind_the_same_amazon_asin(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("wrong-competitor-asin")])
            )
            value = json.loads(source_path.read_text(encoding="utf-8"))
            value["candidates"][0]["competitor_url"] = (
                "https://www.amazon.com/dp/B099999999"
            )
            source_path.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "exactly to ASIN B099999999"):
                MODULE.build_handoff(source_path, root / "handoff")

        for url, expected in (
            (
                "https://example.com/dp/B087654321",
                "Amazon US detail domain",
            ),
            (
                "https://www.amazon.com/s?k=stanley+accessory",
                "concrete Amazon detail-page ASIN",
            ),
        ):
            with self.subTest(url=url), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                source_path = self.write_source(
                    root, source([candidate("invalid-competitor-url")])
                )
                value = json.loads(source_path.read_text(encoding="utf-8"))
                value["candidates"][0]["competitor_url"] = url
                source_path.write_text(
                    json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ValueError, expected):
                    MODULE.build_handoff(source_path, root / "handoff")

    def test_competitor_role_evidence_must_be_ecosystem_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("wrong-role-stage")])
            )
            value = json.loads(source_path.read_text(encoding="utf-8"))
            item = value["candidates"][0]
            score_input_path = root / item["scoring_provenance"]["input_path"]
            score_input = json.loads(score_input_path.read_text(encoding="utf-8"))
            role_id = item["competitor_role_evidence_ids"][0]
            for evidence in score_input["evidence"]:
                if evidence["id"] == role_id:
                    evidence["stage_allocation"] = "NOT_APPLICABLE"
                    break
            score_input_path.write_text(
                json.dumps(
                    score_input,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            score_result = SCORE_FIXTURES.evaluate(score_input)
            score_result_path = root / item["scoring_provenance"]["result_path"]
            score_result_path.write_text(
                json.dumps(
                    score_result,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            item["scoring_provenance"]["input_sha256"] = sha256(score_input_path)
            item["scoring_provenance"]["result_sha256"] = sha256(score_result_path)
            source_path.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ValueError,
                "allocated only to the accessory ecosystem",
            ):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_competitor_role_evidence_enforces_fact_e2_and_eligibility(self) -> None:
        item = candidate("invalid-role-evidence")
        item["competitor_role_evidence_ids"] = ["EV-ROLE"]
        score_input = {
            "evidence": [
                {
                    "id": "EV-ROLE",
                    "claim_type": "INFERENCE",
                    "evidence_type": "voc",
                    "stage_allocation": "ECOSYSTEM_ONLY",
                    "market_evidence_eligible": False,
                }
            ]
        }
        score_result = {
            "cards": {
                "ecosystem": {
                    "dimensions": {
                        "commercial_proof": {
                            "matching_evidence_refs": ["EV-ROLE"]
                        }
                    }
                }
            },
            "evidence_effective_levels": {
                "EV-ROLE": {"effective_level": "E1"}
            },
        }
        errors = MODULE._validate_competitor_role_evidence(
            candidate=item,
            score_input=score_input,
            score_result=score_result,
            path="candidate",
        )
        joined = "\n".join(errors)
        self.assertIn("effective E2+", joined)
        self.assertIn("must be a FACT", joined)
        self.assertIn("market-evidence eligible", joined)
        self.assertIn("accessory or compatibility role", joined)

    def test_scoring_provenance_run_id_is_bound_to_batch(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("wrong-score-run")])
            )
            value = json.loads(source_path.read_text(encoding="utf-8"))
            value["candidates"][0]["scoring_provenance"]["run_id"] = (
                "RUN-DIFFERENT"
            )
            source_path.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "run_id"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_ecosystem_score_binds_market_date_hero_and_model_tree(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("unrelated-score-context")])
            )
            value = json.loads(source_path.read_text(encoding="utf-8"))
            item = value["candidates"][0]
            input_path = root / item["scoring_provenance"]["input_path"]
            result_path = root / item["scoring_provenance"]["result_path"]
            score_input = json.loads(input_path.read_text(encoding="utf-8"))
            score_input["marketplace"] = "GB"
            score_input["currency"] = "GBP"
            score_input["hero_product"].update(
                {
                    "name": "Unrelated Product",
                    "brand": "Other",
                    "series": "Other Series",
                    "model": "Other Model",
                    "compatibility_scope": ["Unrelated / GB"],
                }
            )
            score_input["context_binding"].update(
                {
                    "anchor_candidate_id": "unrelated-anchor",
                    "model_tree_sha256": "f" * 64,
                    "selected_model_node_ids": ["unrelated-model"],
                }
            )
            for evidence in score_input["evidence"]:
                evidence["marketplace"] = "GB"
            input_path.write_text(
                json.dumps(
                    score_input,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            result_path.write_text(
                json.dumps(
                    SCORE_FIXTURES.evaluate(score_input),
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            item["scoring_provenance"]["input_sha256"] = sha256(input_path)
            item["scoring_provenance"]["result_sha256"] = sha256(result_path)
            source_path.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ValueError, "score input marketplace does not match"
            ):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_null_competitor_url_forbids_role_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("null-competitor")])
            )
            value = json.loads(source_path.read_text(encoding="utf-8"))
            item = value["candidates"][0]
            item["competitor_url"] = None
            item["competitor_role"] = "NONE"
            source_path.write_text(
                json.dumps(value, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "must be empty"):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_identity_resolution_hash_is_revalidated(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("tampered-resolution")])
            )
            resolution_path = root / "anchor-identity-resolution.json"
            resolution = json.loads(
                resolution_path.read_text(encoding="utf-8")
            )
            resolution["resolved_anchor"]["model"] = "Tampered"
            resolution_path.write_text(
                json.dumps(
                    resolution,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ValueError,
                "identity resolution.sha256 mismatch",
            ):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_identity_resolution_model_tree_must_match_qualified_anchor(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source_path = self.write_source(
                root, source([candidate("mismatched-resolution")])
            )
            resolution_path = root / "anchor-identity-resolution.json"
            resolution = json.loads(
                resolution_path.read_text(encoding="utf-8")
            )
            resolution["resolved_anchor"]["model_tree"]["resolution_notes"] = [
                "A different, independently valid resolution tree."
            ]
            resolution_path.write_text(
                json.dumps(
                    resolution,
                    ensure_ascii=False,
                    indent=2,
                    sort_keys=True,
                )
                + "\n",
                encoding="utf-8",
            )
            self.rewrite_qualified(
                source_path,
                lambda qualified: qualified[
                    "identity_resolution_provenance"
                ].update({"sha256": sha256(resolution_path)}),
            )
            with self.assertRaisesRegex(
                ValueError,
                "model_tree does not match the formal identity resolution",
            ):
                MODULE.build_handoff(source_path, root / "handoff")

    def test_distinct_accessories_under_one_anchor_are_not_deduplicated(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            boot = candidate("protective-boot")
            lid = candidate("replacement-lid")
            lid["accessory_keyword"] = boot["accessory_keyword"]
            lid["niche"] = boot["niche"]
            source_path = self.write_source(root, source([boot, lid]))
            payload, manifest = MODULE.build_handoff(source_path, root / "handoff")
            self.assertEqual(
                [item["keyword"] for item in payload["candidates"]],
                ["protective-boot accessory", "protective-boot accessory"],
            )
            self.assertEqual(manifest["candidate_artifact"]["candidate_count"], 2)
            self.assertEqual(
                len({item["candidate_key"] for item in manifest["provenance"]}),
                2,
            )


if __name__ == "__main__":
    unittest.main()
