from __future__ import annotations

import copy
import hashlib
import importlib.util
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
    / "build_qualified_anchor.py"
)
SPEC = importlib.util.spec_from_file_location(
    "build_qualified_anchor_under_test",
    SCRIPT,
)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def write_json(path: Path, value: object) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


class BuildQualifiedAnchorTests(unittest.TestCase):
    def write_fixture(
        self,
        root: Path,
        *,
        resolution_status: str = "RESOLVED",
        missing_fields: list[str] | None = None,
        heuristic_proposal: bool = False,
    ) -> dict[str, Path | str]:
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
                "exported_at": "2026-08-02T23:59:59Z",
                "full_export_declared": True,
            }
        )
        snapshot = ABA_FIXTURES.RADAR.project_snapshot_artifact(
            internal_snapshot,
            contract_path=root / "missing-contract.json",
        )
        snapshot_path = root / "aba-snapshot.json"
        write_json(snapshot_path, snapshot)
        retained_raw_path = root / snapshot["raw_file"]["retained_path"]
        retained_raw_path.parent.mkdir(parents=True, exist_ok=True)
        retained_raw_path.write_bytes(raw_payload)

        candidate_id = "anchor-stanley-quencher-40oz"
        observation_id = raw_record["observation_id"]
        model_tree = {
            "tree_version": "1.0.0",
            "root_node_ids": ["stanley-quencher"],
            "nodes": [
                {
                    "node_id": "stanley-quencher",
                    "parent_node_id": None,
                    "node_type": "SERIES",
                    "canonical_name": "Stanley Quencher",
                    "aliases": ["Quencher"],
                    "attributes": [],
                    "compatibility_status": "BOUNDARY_ONLY",
                    "evidence_refs": [observation_id],
                },
                {
                    "node_id": "stanley-quencher-40oz",
                    "parent_node_id": "stanley-quencher",
                    "node_type": "MODEL",
                    "canonical_name": "Stanley Quencher 40 oz",
                    "aliases": ["Quencher 40 oz"],
                    "attributes": [
                        {
                            "name": "capacity",
                            "value": "40 oz",
                            "evidence_refs": [observation_id],
                        },
                        {
                            "name": "region",
                            "value": "US",
                            "evidence_refs": [observation_id],
                        },
                    ],
                    "compatibility_status": "IN_SCOPE",
                    "evidence_refs": [observation_id],
                },
            ],
            "compatibility_dimensions": ["MODEL", "CAPACITY", "REGION"],
            "resolution_notes": ["US 40 oz handle-body boundary selected."],
        }
        anchor = {
            "name": "Stanley Quencher 40 oz",
            "brand": "Stanley",
            "series": "Quencher",
            "model": "40 oz",
            "platform": None,
            "identity_level": "MODEL",
            "compatibility_scope": ["Stanley Quencher 40 oz / US"],
            "aliases": ["Quencher 40 oz"],
            "entity_type": "drinkware",
            "resolution_status": resolution_status,
            "resolution_basis": "HEURISTIC",
            "market_type": "AMAZON_NATIVE",
            "model_tree": model_tree,
            "selected_model_node_ids": ["stanley-quencher-40oz"],
        }
        if heuristic_proposal:
            anchor.update(
                {
                    "name": "Bambu Lab A1 Mini",
                    "brand": "Bambu",
                    "series": None,
                    "model": "Bambu Lab A1 Mini",
                    "entity_type": "proposed_model",
                    "resolution_status": "PROPOSED",
                    "resolution_basis": "HEURISTIC",
                    "model_tree": {
                        "tree_version": "1.0.0",
                        "root_node_ids": [],
                        "nodes": [],
                        "compatibility_dimensions": ["MODEL"],
                        "resolution_notes": [
                            "Heuristic proposal requires official resolution."
                        ],
                    },
                    "selected_model_node_ids": [],
                }
            )
        candidate = {
            "candidate_id": candidate_id,
            "machine_rank": 1,
            "normalized_anchor_key": "stanley-quencher-40oz",
            "anchor": anchor,
            "observation_refs": [observation_id],
            "recurrence": {
                "lookback_week_keys": [
                    "2026-W28",
                    "2026-W29",
                    "2026-W30",
                    "2026-W31",
                ],
                "matched_week_keys": [
                    "2026-W28",
                    "2026-W29",
                    "2026-W30",
                    "2026-W31",
                ],
                "distinct_matching_weeks": 4,
                "required_distinct_weeks": 3,
                "status": "PASS",
            },
            "discovery_channel": "DIRECT_ANCHOR",
            "stage_allocation": "ANCHOR_ONLY",
            "time_state": "VALIDATION_READY",
            "weekly_status": "CONTINUING",
            "market_evidence_eligible": True,
            "evidence_level": "E2",
            "missing_fields": list(missing_fields or []),
            "exclusion_reasons": [],
        }
        anchor_candidates = {
            "schema_version": "1.0.0",
            "batch_id": "aba-anchor-review-2026-W31-us",
            "run_id": "RUN-ABA-US-2026-W31",
            "marketplace": "US",
            "generated_at": "2026-08-02T23:59:59Z",
            "as_of": snapshot["report_period"]["period_end"],
            "source_snapshots": [
                {
                    "snapshot_id": snapshot["snapshot_id"],
                    "week_key": "2026-W31",
                    "raw_sha256": snapshot["raw_file"]["sha256"],
                    "ingestion_state": "ACCEPTED",
                }
            ],
            "recurrence_policy": {
                "lookback_weeks": 4,
                "minimum_distinct_matching_weeks": 3,
                "same_week_duplicates_count_once": True,
            },
            "machine_candidate_limit": 30,
            "machine_candidates": [candidate],
            "review_batch": {
                "review_limit": 10,
                "target_direct_anchor": 6,
                "target_reverse_compatibility": 4,
                "force_exact_total": False,
                "backfill_policy": "DO_NOT_BACKFILL",
                "shortlist": [
                    {
                        "candidate_id": candidate_id,
                        "review_rank": 1,
                        "discovery_channel": "DIRECT_ANCHOR",
                        "recurrence_status": "PASS",
                        "selection_reason": "Human selected for anchor validation.",
                    },
                    {
                        "candidate_id": "anchor-reverse-channel-fixture",
                        "review_rank": 2,
                        "discovery_channel": "REVERSE_COMPATIBILITY",
                        "recurrence_status": "FAIL",
                        "selection_reason": "Keeps both review channels represented.",
                    }
                ],
            },
        }
        anchor_candidates_path = root / "anchor-candidates.json"
        write_json(anchor_candidates_path, anchor_candidates)
        human_selection = {
            "contract_version": "1.0.0",
            "artifact_type": "HumanAnchorSelection",
            "selection_id": "select-stanley-2026-w31",
            "candidate_batch": {
                "artifact_path": "anchor-candidates.json",
                "sha256": hashlib.sha256(
                    anchor_candidates_path.read_bytes()
                ).hexdigest(),
                "batch_id": anchor_candidates["batch_id"],
            },
            "run_id": anchor_candidates["run_id"],
            "marketplace": anchor_candidates["marketplace"],
            "as_of": anchor_candidates["as_of"],
            "status": "CONFIRMED",
            "selected_candidate_ids": [candidate_id],
            "confirmed_by": "fixture-reviewer",
            "confirmed_at": "2026-08-03T09:00:00+08:00",
            "notes": ["Selected for a Stage 2 regression fixture."],
        }
        human_selection_path = root / "human-anchor-selection.json"
        write_json(human_selection_path, human_selection)

        resolved_anchor = copy.deepcopy(anchor)
        resolved_anchor["resolution_status"] = "RESOLVED"
        resolved_anchor["resolution_basis"] = "OFFICIAL_MODEL_TREE"
        if heuristic_proposal:
            resolved_anchor.update(
                {
                    "name": "Bambu Lab A1 Mini",
                    "brand": "Bambu Lab",
                    "series": "A1",
                    "model": "A1 Mini",
                    "entity_type": "3d_printer",
                    "model_tree": copy.deepcopy(model_tree),
                    "selected_model_node_ids": ["stanley-quencher-40oz"],
                }
            )
        proposal_corrections = [
            {
                "field": field,
                "proposed_value": anchor.get(field),
                "resolved_value": resolved_anchor.get(field),
                "reason": "Official model tree corrects the heuristic split.",
                "evidence_refs": [observation_id],
            }
            for field in (
                "brand",
                "series",
                "model",
                "platform",
                "entity_type",
                "market_type",
            )
            if anchor.get(field) != resolved_anchor.get(field)
        ]
        identity_resolution = {
            "contract_version": "1.0.0",
            "artifact_type": "AnchorIdentityResolution",
            "resolution_id": "resolve-stanley-quencher-40oz-us",
            "candidate_batch": {
                "artifact_path": anchor_candidates_path.name,
                "sha256": hashlib.sha256(
                    anchor_candidates_path.read_bytes()
                ).hexdigest(),
                "batch_id": anchor_candidates["batch_id"],
            },
            "candidate_id": candidate_id,
            "run_id": anchor_candidates["run_id"],
            "marketplace": anchor_candidates["marketplace"],
            "as_of": anchor_candidates["as_of"],
            "status": "CONFIRMED",
            "resolved_anchor": resolved_anchor,
            "resolved_boundary_fields": list(candidate["missing_fields"]),
            "resolution_evidence_refs": [observation_id],
            "proposal_corrections": proposal_corrections,
            "resolved_by": "fixture-identity-reviewer",
            "resolved_at": "2026-08-03T09:15:00+08:00",
            "notes": ["Regression fixture model-tree resolution."],
        }
        identity_resolution_path = root / "anchor-identity-resolution.json"
        write_json(identity_resolution_path, identity_resolution)

        score_input = SCORE_FIXTURES.base_input("anchor")
        score_input["run_id"] = anchor_candidates["run_id"]
        score_input["opportunity_id"] = candidate_id
        score_input["as_of"] = anchor_candidates["as_of"]
        score_input["review_date"] = anchor_candidates["as_of"]
        score_input["hero_product"].update(
            {
                "name": resolved_anchor["name"],
                "brand": resolved_anchor["brand"],
                "series": resolved_anchor["series"],
                "model": resolved_anchor["model"],
                "market_type": resolved_anchor["market_type"],
                "compatibility_scope": resolved_anchor["compatibility_scope"],
            }
        )
        score_input["context_binding"] = {
            "anchor_candidate_id": candidate_id,
            "model_tree_sha256": MODULE._canonical_value_sha256(model_tree),
            "selected_model_node_ids": resolved_anchor[
                "selected_model_node_ids"
            ],
        }
        SCORE_FIXTURES.fill_card(score_input, "anchor", 3)
        identity_evidence_id = score_input["cards"]["anchor"]["dimensions"][
            "identity"
        ]["evidence_refs"][0]
        for node in resolved_anchor["model_tree"]["nodes"]:
            node["evidence_refs"] = [identity_evidence_id]
            for attribute in node["attributes"]:
                attribute["evidence_refs"] = [identity_evidence_id]
        identity_resolution["resolved_anchor"] = resolved_anchor
        identity_resolution["resolution_evidence_refs"] = [
            identity_evidence_id
        ]
        for correction in identity_resolution["proposal_corrections"]:
            correction["evidence_refs"] = [identity_evidence_id]
        write_json(identity_resolution_path, identity_resolution)
        score_input["context_binding"]["model_tree_sha256"] = (
            MODULE._canonical_value_sha256(resolved_anchor["model_tree"])
        )
        demand_evidence = next(
            item
            for item in score_input["evidence"]
            if item["id"].startswith("anchor-demand-")
        )
        demand_evidence["evidence_type"] = "installed_base"
        model_search_evidence = next(
            item
            for item in score_input["evidence"]
            if item["id"].startswith("anchor-model-search-")
        )
        model_search_evidence.update(
            {
                "origin_system": "amazon_brand_analytics_search_terms",
                "provider_adapter": "manual_official_export",
                "observation_id": observation_id,
                "independence_key": observation_id,
                "stage_allocation": "ANCHOR_ONLY",
                "market_evidence_eligible": True,
                "source": "Amazon Brand Analytics Search Terms",
                "source_family": "Amazon market data",
                "observed_at": anchor_candidates["as_of"],
                "marketplace": anchor_candidates["marketplace"],
                "entity_or_query": raw_record["keyword_normalized"],
                "time_window_end": anchor_candidates["as_of"],
                "citation": observation_id,
                "locator": observation_id,
                "claim": (
                    "Amazon ABA weekly search-frequency rank for "
                    f'"{raw_record["keyword_normalized"]}" was '
                    f'{raw_record["search_frequency_rank"]} for the week '
                    f'ending {anchor_candidates["as_of"]}.'
                ),
            }
        )
        score_result = SCORE_FIXTURES.evaluate(score_input)
        self.assertEqual(score_result["decision"], "ADVANCE")
        score_input_path = root / "anchor-score-input.json"
        score_result_path = root / "anchor-score-result.json"
        write_json(score_input_path, score_input)
        write_json(score_result_path, score_result)
        evidence_review = {
            "contract_version": "1.0.0",
            "artifact_type": "HumanAnchorEvidenceReview",
            "review_id": "review-stanley-anchor-evidence",
            "anchor_candidate_id": candidate_id,
            "run_id": anchor_candidates["run_id"],
            "marketplace": anchor_candidates["marketplace"],
            "as_of": anchor_candidates["as_of"],
            "score_input": {
                "artifact_path": score_input_path.name,
                "sha256": hashlib.sha256(
                    score_input_path.read_bytes()
                ).hexdigest(),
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
                    MODULE._matching_evidence_refs(score_result)
                )
            ],
            "status": "CONFIRMED",
            "reviewed_by": "fixture-evidence-reviewer",
            "reviewed_at": "2026-08-03T09:30:00+08:00",
            "notes": ["Regression fixture evidence review."],
        }
        evidence_review_path = root / "human-anchor-evidence-review.json"
        write_json(evidence_review_path, evidence_review)

        return {
            "candidate_id": candidate_id,
            "anchor_candidates": anchor_candidates_path,
            "snapshot": snapshot_path,
            "human_selection": human_selection_path,
            "identity_resolution": identity_resolution_path,
            "evidence_review": evidence_review_path,
            "score_input": score_input_path,
            "score_result": score_result_path,
            "output": root / "qualified-anchor.json",
        }

    def build(self, fixture: dict[str, Path | str]) -> dict:
        return MODULE.build_qualified_anchor(
            anchor_candidates_path=fixture["anchor_candidates"],
            candidate_id=fixture["candidate_id"],
            aba_snapshot_path=fixture["snapshot"],
            human_selection_path=fixture["human_selection"],
            identity_resolution_path=fixture["identity_resolution"],
            evidence_review_path=fixture["evidence_review"],
            anchor_score_input_path=fixture["score_input"],
            anchor_score_result_path=fixture["score_result"],
            output_path=fixture["output"],
        )

    def test_builds_schema_valid_qualified_anchor_idempotently(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            artifact = self.build(fixture)
            output = fixture["output"]
            self.assertTrue(output.is_file())
            self.assertEqual(artifact["qualified_decision"], "ADVANCE")
            self.assertEqual(
                artifact["anchor"]["selected_model_node_ids"],
                ["stanley-quencher-40oz"],
            )
            self.assertEqual(
                set(artifact["qualification"]["dimensions"]),
                set(SCORE_FIXTURES.CONTRACT["cards"]["anchor"]["dimensions"]),
            )
            self.assertEqual(artifact["artifact_path"], "qualified-anchor.json")
            self.assertEqual(
                artifact["snapshot_provenance"]["snapshot_path"],
                "aba-snapshot.json",
            )
            self.assertEqual(
                artifact["selection_provenance"]["artifact_path"],
                "human-anchor-selection.json",
            )
            self.assertEqual(
                artifact["identity_resolution_provenance"]["artifact_path"],
                "anchor-identity-resolution.json",
            )
            self.assertEqual(
                MODULE.HANDOFF._validate_against_schema(
                    artifact,
                    MODULE.QUALIFIED_ANCHOR_SCHEMA_PATH,
                    label="QualifiedAnchor",
                ),
                [],
            )
            before = output.read_bytes()
            repeated = self.build(fixture)
            self.assertEqual(repeated, artifact)
            self.assertEqual(output.read_bytes(), before)

    def test_formal_resolution_can_promote_a_proposed_machine_candidate(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(
                Path(temp),
                resolution_status="PROPOSED",
            )
            artifact = self.build(fixture)
            self.assertEqual(
                artifact["anchor"]["resolution_status"],
                "RESOLVED",
            )

    def test_empty_tree_heuristic_can_be_corrected_by_official_resolution(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(
                Path(temp),
                heuristic_proposal=True,
            )
            artifact = self.build(fixture)
            self.assertEqual(artifact["anchor"]["identity"]["brand"], "Bambu Lab")
            self.assertEqual(artifact["anchor"]["identity"]["model"], "A1 Mini")
            self.assertTrue(artifact["anchor"]["model_tree"]["nodes"])

    def test_heuristic_field_changes_require_exact_evidenced_corrections(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(
                Path(temp),
                heuristic_proposal=True,
            )
            resolution_path = fixture["identity_resolution"]
            resolution = json.loads(
                resolution_path.read_text(encoding="utf-8")
            )
            resolution["proposal_corrections"] = resolution[
                "proposal_corrections"
            ][1:]
            write_json(resolution_path, resolution)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "exactly explain every changed heuristic identity field",
            ):
                self.build(fixture)

    def test_formal_resolution_clears_machine_boundary_gaps(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(
                Path(temp),
                resolution_status="PROPOSED",
                missing_fields=["capacity", "region"],
            )
            artifact = self.build(fixture)
            self.assertEqual(artifact["qualified_decision"], "ADVANCE")

    def test_rejects_resolution_that_does_not_clear_every_boundary_gap(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(
                Path(temp),
                resolution_status="PROPOSED",
                missing_fields=["capacity", "region"],
            )
            resolution_path = fixture["identity_resolution"]
            resolution = json.loads(
                resolution_path.read_text(encoding="utf-8")
            )
            resolution["resolved_boundary_fields"] = ["capacity"]
            write_json(resolution_path, resolution)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "clear every candidate missing field",
            ):
                self.build(fixture)

    def test_rejects_proposed_resolved_anchor(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            resolution_path = fixture["identity_resolution"]
            resolution = json.loads(
                resolution_path.read_text(encoding="utf-8")
            )
            resolution["resolved_anchor"]["resolution_status"] = "PROPOSED"
            write_json(resolution_path, resolution)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "resolution_status must equal RESOLVED",
            ):
                self.build(fixture)

    def test_rejects_forged_score_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            result_path = fixture["score_result"]
            result = json.loads(result_path.read_text(encoding="utf-8"))
            result["cards"]["anchor"]["score"] = 99
            write_json(result_path, result)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "does not equal a fresh scorer evaluation",
            ):
                self.build(fixture)

    def test_rejects_score_reuse_after_model_tree_change(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            resolution_path = fixture["identity_resolution"]
            resolution = json.loads(
                resolution_path.read_text(encoding="utf-8")
            )
            resolution["resolved_anchor"]["model_tree"][
                "resolution_notes"
            ].append("Changed after the score was produced.")
            write_json(resolution_path, resolution)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "context_binding",
            ):
                self.build(fixture)

    def test_rejects_non_advance_score_result(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            input_path = fixture["score_input"]
            result_path = fixture["score_result"]
            score_input = json.loads(input_path.read_text(encoding="utf-8"))
            SCORE_FIXTURES.fill_card(score_input, "anchor", 1)
            score_result = SCORE_FIXTURES.evaluate(score_input)
            self.assertNotEqual(score_result["decision"], "ADVANCE")
            write_json(input_path, score_input)
            write_json(result_path, score_result)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "result identity, scope, or decision is invalid",
            ):
                self.build(fixture)

    def test_rejects_score_reused_from_another_run(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            input_path = fixture["score_input"]
            score_input = json.loads(input_path.read_text(encoding="utf-8"))
            score_input["run_id"] = "RUN-OTHER-EXECUTION"
            write_json(input_path, score_input)
            write_json(
                fixture["score_result"],
                SCORE_FIXTURES.evaluate(score_input),
            )
            review_path = fixture["evidence_review"]
            review = json.loads(review_path.read_text(encoding="utf-8"))
            review["score_input"]["sha256"] = hashlib.sha256(
                input_path.read_bytes()
            ).hexdigest()
            write_json(review_path, review)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "score input run_id does not match",
            ):
                self.build(fixture)

    def test_rejects_observation_not_in_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            candidates_path = fixture["anchor_candidates"]
            candidates = json.loads(candidates_path.read_text(encoding="utf-8"))
            candidates["machine_candidates"][0]["observation_refs"] = [
                "amazon_aba:US:2026-08-02:not present"
            ]
            write_json(candidates_path, candidates)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "do not match any observation",
            ):
                self.build(fixture)

    def test_rejects_candidate_not_machine_shortlisted(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            candidates_path = fixture["anchor_candidates"]
            candidates = json.loads(candidates_path.read_text(encoding="utf-8"))
            candidates["review_batch"]["shortlist"][0]["candidate_id"] = (
                "anchor-not-the-selected-candidate"
            )
            write_json(candidates_path, candidates)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "review_batch.shortlist",
            ):
                self.build(fixture)

    def test_rejects_candidate_not_in_confirmed_human_selection(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            selection_path = fixture["human_selection"]
            selection = json.loads(
                selection_path.read_text(encoding="utf-8")
            )
            selection["selected_candidate_ids"] = [
                "anchor-some-other-candidate"
            ]
            write_json(selection_path, selection)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "confirmed human selection",
            ):
                self.build(fixture)

    def test_rejects_extra_human_selection_outside_machine_shortlist(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            selection_path = fixture["human_selection"]
            selection = json.loads(
                selection_path.read_text(encoding="utf-8")
            )
            selection["selected_candidate_ids"].append(
                "anchor-not-in-machine-shortlist"
            )
            write_json(selection_path, selection)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "every human-selected candidate must appear",
            ):
                self.build(fixture)

    def test_rejects_more_than_three_human_deep_dive_selections(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            selection_path = fixture["human_selection"]
            selection = json.loads(
                selection_path.read_text(encoding="utf-8")
            )
            selection["selected_candidate_ids"] = [
                fixture["candidate_id"],
                "anchor-second-candidate",
                "anchor-third-candidate",
                "anchor-fourth-candidate",
            ]
            write_json(selection_path, selection)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "at most 3 items",
            ):
                self.build(fixture)

    def test_rejects_used_evidence_missing_from_human_review(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            review_path = fixture["evidence_review"]
            review = json.loads(review_path.read_text(encoding="utf-8"))
            review["evidence_reviews"].pop()
            write_json(review_path, review)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "exactly cover every evidence record",
            ):
                self.build(fixture)

    def test_rejects_aba_score_claim_that_disagrees_with_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            snapshot_path = fixture["snapshot"]
            snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
            snapshot["observations"][0]["stage_allocation"] = "ECOSYSTEM_ONLY"
            snapshot["observations"][0]["market_evidence_eligible"] = False
            write_json(snapshot_path, snapshot)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "eligible ANCHOR_ONLY observation owned by this candidate",
            ):
                self.build(fixture)

    def test_rejects_forged_aba_claim_even_after_rescoring_and_review(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            input_path = fixture["score_input"]
            score_input = json.loads(input_path.read_text(encoding="utf-8"))
            aba_evidence = next(
                item
                for item in score_input["evidence"]
                if item["origin_system"]
                == "amazon_brand_analytics_search_terms"
            )
            aba_evidence["source"] = "Invented source"
            aba_evidence["observed_at"] = "2026-01-01"
            aba_evidence["marketplace"] = "GB"
            aba_evidence["entity_or_query"] = "different query"
            aba_evidence["claim"] = "Invented rank and demand claim."
            write_json(input_path, score_input)
            write_json(fixture["score_result"], SCORE_FIXTURES.evaluate(score_input))
            review_path = fixture["evidence_review"]
            review = json.loads(review_path.read_text(encoding="utf-8"))
            review["score_input"]["sha256"] = hashlib.sha256(
                input_path.read_bytes()
            ).hexdigest()
            write_json(review_path, review)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "ABA evidence does not match",
            ):
                self.build(fixture)

    def test_rejects_tampered_retained_aba_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            fixture = self.write_fixture(root)
            snapshot = json.loads(
                fixture["snapshot"].read_text(encoding="utf-8")
            )
            raw_path = root / snapshot["raw_file"]["retained_path"]
            with raw_path.open("ab") as handle:
                handle.write(b"tampered")
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "retained raw artifact SHA-256",
            ):
                self.build(fixture)

    def test_rejects_unqualified_model_attribute_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            resolution_path = fixture["identity_resolution"]
            resolution = json.loads(
                resolution_path.read_text(encoding="utf-8")
            )
            resolution["resolved_anchor"]["model_tree"]["nodes"][1][
                "attributes"
            ][0]["evidence_refs"] = ["EV-UNUSED-LOW-QUALITY"]
            resolution["resolution_evidence_refs"].append(
                "EV-UNUSED-LOW-QUALITY"
            )
            write_json(resolution_path, resolution)
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "attribute evidence_refs must resolve",
            ):
                self.build(fixture)

    def test_out_of_scope_sibling_cannot_supply_selected_compatibility_dims(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            resolution_path = fixture["identity_resolution"]
            resolution = json.loads(
                resolution_path.read_text(encoding="utf-8")
            )
            tree = resolution["resolved_anchor"]["model_tree"]
            selected_node = tree["nodes"][1]
            moved_attributes = selected_node["attributes"]
            selected_node["attributes"] = []
            tree["nodes"].append(
                {
                    "node_id": "stanley-quencher-40oz-out-of-scope",
                    "parent_node_id": "stanley-quencher",
                    "node_type": "MODEL",
                    "canonical_name": "Out-of-scope sibling",
                    "aliases": [],
                    "attributes": moved_attributes,
                    "compatibility_status": "OUT_OF_SCOPE",
                    "evidence_refs": selected_node["evidence_refs"],
                }
            )
            write_json(resolution_path, resolution)

            input_path = fixture["score_input"]
            score_input = json.loads(input_path.read_text(encoding="utf-8"))
            score_input["context_binding"]["model_tree_sha256"] = (
                MODULE._canonical_value_sha256(tree)
            )
            write_json(input_path, score_input)
            write_json(fixture["score_result"], SCORE_FIXTURES.evaluate(score_input))
            review_path = fixture["evidence_review"]
            review = json.loads(review_path.read_text(encoding="utf-8"))
            review["score_input"]["sha256"] = hashlib.sha256(
                input_path.read_bytes()
            ).hexdigest()
            write_json(review_path, review)

            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "lineage does not represent compatibility dimensions",
            ):
                self.build(fixture)

    def test_refuses_to_overwrite_non_identical_output(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            fixture = self.write_fixture(Path(temp))
            self.build(fixture)
            output = fixture["output"]
            output.write_text("{}\n", encoding="utf-8")
            with self.assertRaisesRegex(
                MODULE.QualifiedAnchorBuildError,
                "refusing to overwrite non-identical output",
            ):
                self.build(fixture)


if __name__ == "__main__":
    unittest.main()
