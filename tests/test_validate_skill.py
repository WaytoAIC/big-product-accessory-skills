from __future__ import annotations

import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "big-product-accessory-operator"
SOURCE_PACKAGE = ROOT / PACKAGE_NAME
VALIDATOR_PATH = SOURCE_PACKAGE / "scripts" / "validate_skill.py"

SPEC = importlib.util.spec_from_file_location("validate_skill_under_test", VALIDATOR_PATH)
assert SPEC is not None and SPEC.loader is not None
VALIDATOR = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VALIDATOR)


class ValidateSkillTests(unittest.TestCase):
    def make_fixture(self, temp: str) -> tuple[Path, Path]:
        fixture_root = Path(temp)
        package = fixture_root / PACKAGE_NAME
        shutil.copytree(SOURCE_PACKAGE, package)
        manifest = fixture_root / "suite-manifest.json"
        shutil.copy2(ROOT / "suite-manifest.json", manifest)
        return package, manifest

    def validate(self, package: Path, manifest: Path) -> dict[str, Any]:
        return VALIDATOR.validate(package, manifest, strict=True)

    def test_current_package_passes_strict_validation(self) -> None:
        result = VALIDATOR.validate(SOURCE_PACKAGE, ROOT / "suite-manifest.json", strict=True)
        self.assertTrue(result["ok"], result["errors"])

    def test_illegal_frontmatter_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            path = package / "SKILL.md"
            text = path.read_text(encoding="utf-8").replace(
                "name: big-product-accessory-operator", "name: wrong-name", 1
            )
            path.write_text(text, encoding="utf-8")
            result = self.validate(package, manifest)
            self.assertFalse(result["ok"])
            self.assertTrue(any("frontmatter name" in error for error in result["errors"]))

    def test_template_required_field_placeholder_and_projection_are_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            opportunity_path = package / "templates" / "opportunity-input.template.json"
            opportunity = json.loads(opportunity_path.read_text(encoding="utf-8"))
            opportunity.pop("owner")
            opportunity_path.write_text(json.dumps(opportunity, ensure_ascii=False, indent=2), encoding="utf-8")

            reddit_path = package / "templates" / "reddit-monitor-adapter.template.yaml"
            reddit = json.loads(reddit_path.read_text(encoding="utf-8"))
            reddit["integration_metadata"]["evidence_projection_required_fields"].remove(
                "conflict_status"
            )
            reddit_path.write_text(json.dumps(reddit, ensure_ascii=False, indent=2), encoding="utf-8")

            result = self.validate(package, manifest)
            self.assertFalse(result["ok"])
            joined = "\n".join(result["errors"])
            self.assertIn("missing required field: owner", joined)
            self.assertIn("missing required placeholder: owner", joined)
            self.assertIn("missing values: conflict_status", joined)

    def test_csv_contract_and_row_width_are_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            path = package / "templates" / "unit-economics-summary.template.csv"
            header = path.read_text(encoding="utf-8").splitlines()[0].split(",")
            header.remove("expected_ad_spend_per_unit")
            path.write_text(",".join(header) + "\nwrong,width\n", encoding="utf-8")
            result = self.validate(package, manifest)
            joined = "\n".join(result["errors"])
            self.assertIn("row width mismatch", joined)
            self.assertIn("expected_ad_spend_per_unit", joined)

    def test_monitoring_safe_hold_contract_is_exact(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            path = package / "templates" / "monitoring-plan.template.yaml"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["alert_policy"]["allowed_trigger_decisions"] = ["HOLD", "PILOT"]
            document["alert_policy"]["external_action_status"] = "AUTHORIZED"
            document["never_auto_decisions"] = ["SCALE"]
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
            result = self.validate(package, manifest)
            joined = "\n".join(result["errors"])
            self.assertIn("allowed_trigger_decisions must equal [HOLD]", joined)
            self.assertIn("alert policy external_action_status", joined)
            self.assertIn("never_auto_decisions must be exactly", joined)

    def test_reddit_subreddit_prefix_is_exact(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            path = package / "templates" / "reddit-monitor-adapter.template.yaml"
            document = json.loads(path.read_text(encoding="utf-8"))
            document["setup_answers"]["must_watch_subreddits"] = ["{{primary_subreddit}}"]
            document["monitor_groups"][0]["subreddits"]["core"][0]["name"] = "reddit/test"
            path.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
            result = self.validate(package, manifest)
            joined = "\n".join(result["errors"])
            self.assertIn("must_watch_subreddits must use exact r/name syntax", joined)
            self.assertIn("name must use exact r/name syntax", joined)

    def test_gate_definitions_claim_conflict_and_required_dimension_are_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            scoring_path = package / "contracts" / "scoring.json"
            scoring = json.loads(scoring_path.read_text(encoding="utf-8"))
            scoring["decision_policy"]["gate_definitions"]["IP_AUTHORIZATION_BLOCK"].pop(
                "criteria"
            )
            scoring["cards"]["anchor"].pop("required_dimensions")
            scoring_path.write_text(json.dumps(scoring, ensure_ascii=False, indent=2), encoding="utf-8")

            schema_path = package / "schemas" / "opportunity-input.schema.json"
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            schema["$defs"]["evidence"]["required"].remove("claim_id")
            schema_path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")

            result = self.validate(package, manifest)
            joined = "\n".join(result["errors"])
            self.assertIn("missing fields: criteria", joined)
            self.assertIn("anchor.identity must be a required dimension", joined)
            self.assertIn("claim_id", joined)

    def test_seed_fixture_cannot_be_made_market_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            fixture_path = package / "fixtures" / "aba-anchor-seeds.json"
            fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
            fixture["anchor_seeds"][0]["market_evidence_eligible"] = True
            fixture_path.write_text(
                json.dumps(fixture, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            result = self.validate(package, manifest)
            self.assertFalse(result["ok"])
            self.assertTrue(
                any("market-evidence eligible" in error for error in result["errors"])
            )

    def test_period_binding_headers_and_identity_resolution_are_enforced(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            discovery_path = package / "contracts" / "aba-discovery.json"
            discovery = json.loads(
                discovery_path.read_text(encoding="utf-8")
            )
            discovery["report_input"]["embedded_report_period_policy"][
                "required_for_manual_export"
            ] = False
            discovery_path.write_text(
                json.dumps(discovery, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            snapshot_path = package / "schemas" / "aba-snapshot.schema.json"
            snapshot_schema = json.loads(
                snapshot_path.read_text(encoding="utf-8")
            )
            snapshot_schema["$defs"]["quality"]["required"].remove(
                "raw_headers"
            )
            snapshot_path.write_text(
                json.dumps(snapshot_schema, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            resolution_path = (
                package
                / "schemas"
                / "anchor-identity-resolution.schema.json"
            )
            resolution_schema = json.loads(
                resolution_path.read_text(encoding="utf-8")
            )
            resolution_schema["properties"]["status"]["const"] = "DRAFT"
            resolution_path.write_text(
                json.dumps(resolution_schema, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            result = self.validate(package, manifest)
            joined = "\n".join(result["errors"])
            self.assertIn("embedded report period", joined)
            self.assertIn("raw and normalized headers", joined)
            self.assertIn(
                "identity resolution status must be fixed to CONFIRMED",
                joined,
            )

    def test_aba_provider_streaming_limits_are_machine_contract_bound(self) -> None:
        for case, field, value in (
            ("boolean_gzip_cap", "max_provider_gzip_bytes", True),
            ("logical_cap", "max_provider_uncompressed_bytes", 4294967296),
            ("click_rows", "max_provider_click_rows", 15000001),
            ("search_terms", "max_provider_search_terms", 5000001),
            ("object_bytes", "max_provider_json_object_bytes", 2097152),
            ("compression_ratio", "max_provider_compression_ratio", 201),
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temp:
                package, manifest = self.make_fixture(temp)
                path = package / "contracts" / "aba-discovery.json"
                contract = json.loads(path.read_text(encoding="utf-8"))
                contract["limits"][field] = value
                path.write_text(
                    json.dumps(contract, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                result = self.validate(package, manifest)
                self.assertTrue(
                    any(
                        "bounded streaming contract" in error
                        for error in result["errors"]
                    )
                )

    def test_scoring_contract_prohibited_content_signatures_are_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            path = package / "contracts" / "scoring.json"
            contract = json.loads(path.read_text(encoding="utf-8"))
            signatures = contract["score_semantics"][
                "prohibited_evidence_content"
            ]["signatures"]
            signatures[0]["pattern"] = "never-match-the-required-probes"
            signatures.pop()
            path.write_text(
                json.dumps(contract, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            result = self.validate(package, manifest)
            joined = "\n".join(result["errors"])
            self.assertIn(
                "prohibited evidence content signatures must exactly cover",
                joined,
            )
            self.assertIn("does not match required probe", joined)

    def test_opportunity_score_input_run_id_contract_is_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            schema_path = package / "schemas" / "opportunity-input.schema.json"
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            schema["required"].remove("run_id")
            schema["properties"]["run_id"]["pattern"] = ".*"
            schema_path.write_text(
                json.dumps(schema, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            template_path = package / "templates" / "opportunity-input.template.json"
            template = json.loads(template_path.read_text(encoding="utf-8"))
            template["run_id"] = "   "
            template_path.write_text(
                json.dumps(template, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            result = self.validate(package, manifest)
            joined = "\n".join(result["errors"])
            self.assertIn("opportunity schema must require run_id", joined)
            self.assertIn(
                "opportunity schema run_id must be a non-blank string", joined
            )
            self.assertIn(
                "opportunity-input.template.json run_id must be a non-empty string",
                joined,
            )

    def test_lingxing_adapter_origin_and_success_codes_are_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            path = package / "contracts" / "lingxing-aba-adapter.json"
            contract = json.loads(path.read_text(encoding="utf-8"))
            contract["origin_system"] = "lingxing"
            contract["api"]["aba_report"]["success_code_variants"][0][
                "literal"
            ] = False
            path.write_text(
                json.dumps(contract, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            result = self.validate(package, manifest)
            joined = "\n".join(result["errors"])
            self.assertIn("preserve the Amazon ABA origin", joined)
            self.assertIn("success-code variants", joined)

    def test_lingxing_adapter_code_variants_and_weekly_date_are_exact(self) -> None:
        for case in (
            "token_float",
            "token_padded_string",
            "extra_token_variant",
            "wrong_weekly_date_semantics",
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temp:
                package, manifest = self.make_fixture(temp)
                path = package / "contracts" / "lingxing-aba-adapter.json"
                contract = json.loads(path.read_text(encoding="utf-8"))
                token = contract["api"]["access_token"]
                report = contract["api"]["aba_report"]
                if case == "token_float":
                    token["success_code_variants"][0]["literal"] = 200.0
                elif case == "token_padded_string":
                    token["success_code_variants"][1]["literal"] = " 200"
                elif case == "extra_token_variant":
                    token["success_code_variants"].append(
                        {"json_type": "string", "literal": "+200"}
                    )
                else:
                    report["request_date_semantics"] = "ISO_WEEK_MONDAY"
                path.write_text(
                    json.dumps(contract, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                result = self.validate(package, manifest)
                self.assertTrue(
                    any(
                        "success-code variants" in error
                        for error in result["errors"]
                    )
                )

    def test_lingxing_provider_native_gzip_contract_is_exact(self) -> None:
        for case in (
            "boolean_limit",
            "wrong_calendar",
            "persist_logical_json",
            "compression_ratio",
            "legacy_memory_limit",
            "streaming_required",
            "immutable_publication",
        ):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as temp:
                package, manifest = self.make_fixture(temp)
                path = package / "contracts" / "lingxing-aba-adapter.json"
                contract = json.loads(path.read_text(encoding="utf-8"))
                if case == "boolean_limit":
                    contract["download_safety"]["maximum_download_bytes"] = True
                elif case == "wrong_calendar":
                    contract["provider_payload"]["period_calendar"] = (
                        "ISO_MONDAY_SUNDAY"
                    )
                elif case == "persist_logical_json":
                    contract["download_safety"]["persist_logical_json"] = True
                elif case == "compression_ratio":
                    contract["download_safety"]["maximum_compression_ratio"] = 201
                elif case == "legacy_memory_limit":
                    contract["download_safety"][
                        "maximum_legacy_in_memory_bytes"
                    ] = 8589934592
                elif case == "streaming_required":
                    contract["download_safety"][
                        "provider_native_streaming_required"
                    ] = False
                else:
                    contract["download_safety"]["immutable_publication"] = (
                        "CHECK_THEN_REPLACE"
                    )
                path.write_text(
                    json.dumps(contract, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                result = self.validate(package, manifest)
                self.assertTrue(
                    any(
                        "provider-native GZIP" in error
                        for error in result["errors"]
                    )
                )

    def test_qualified_anchor_scoring_contract_hash_is_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            path = package / "templates" / "qualified-anchor.template.json"
            template = json.loads(path.read_text(encoding="utf-8"))
            template["qualification"]["scoring_contract_sha256"] = "f" * 64
            path.write_text(
                json.dumps(template, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            result = self.validate(package, manifest)
            self.assertTrue(
                any(
                    "scoring_contract_sha256 must match" in error
                    for error in result["errors"]
                )
            )

    def test_artifact_builders_and_handoff_limit_are_enforced(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            contract_path = package / "contracts" / "aba-discovery.json"
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
            contract["artifacts"]["qualified_anchor_builder"] = "../scripts/other.py"
            contract_path.write_text(
                json.dumps(contract, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            schema_path = (
                package / "schemas" / "opportunity-candidates.schema.json"
            )
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            schema["properties"]["candidates"]["maxItems"] = 51
            schema_path.write_text(
                json.dumps(schema, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            result = self.validate(package, manifest)
            joined = "\n".join(result["errors"])
            self.assertIn("canonical paths", joined)
            self.assertIn("cap downstream projection at 50 rows", joined)

    def test_aba_score_projection_is_machine_contract_bound(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            contract_path = package / "contracts" / "aba-discovery.json"
            contract = json.loads(contract_path.read_text(encoding="utf-8"))
            contract["anchor_score_projection"]["claim_template"] = (
                "Free-form claim supplied by caller."
            )
            contract_path.write_text(
                json.dumps(contract, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            result = self.validate(package, manifest)
            self.assertFalse(result["ok"])
            self.assertTrue(
                any(
                    "anchor score projection" in error
                    for error in result["errors"]
                )
            )

    def test_unknown_placeholder_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            path = package / "templates" / "research-brief.template.md"
            path.write_text(path.read_text(encoding="utf-8") + "\n{{not_registered}}\n", encoding="utf-8")
            result = self.validate(package, manifest)
            self.assertTrue(any("unregistered placeholder" in error for error in result["errors"]))

    def test_symlink_is_reported_as_error_without_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package, manifest = self.make_fixture(temp)
            link = package / "templates" / "symlink.md"
            os.symlink(package / "README.md", link)
            result = self.validate(package, manifest)
            self.assertFalse(result["ok"])
            self.assertTrue(any("symlink" in error for error in result["errors"]))


if __name__ == "__main__":
    unittest.main()
