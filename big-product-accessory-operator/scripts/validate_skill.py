#!/usr/bin/env python3
"""Strict, dependency-free validator for the big-product accessory skill suite."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
import unicodedata
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping, Sequence
from urllib.parse import unquote


PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_]*)\s*\}\}")
LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
TEXT_SUFFIXES = {".md", ".json", ".yaml", ".yml", ".csv", ".py", ".sh", ".txt"}
FRONTMATTER_KEYS = {"name", "version", "description"}
INSTALLED_MANIFEST_NAME = ".big-product-accessory-suite-manifest.json"


class DuplicateKeyError(ValueError):
    pass


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _load_json(path: Path) -> Any:
    text = path.read_text(encoding="utf-8")
    return json.loads(text, object_pairs_hook=_reject_duplicate_keys)


def _parse_scalar(value: str, line_number: int) -> str:
    value = value.strip()
    if not value:
        raise ValueError(f"frontmatter line {line_number} has an empty value")
    if value.startswith('"'):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError(f"frontmatter line {line_number} has invalid quoted text: {exc}") from exc
        if not isinstance(parsed, str):
            raise ValueError(f"frontmatter line {line_number} must be a string")
        return parsed
    if value.startswith("'"):
        if len(value) < 2 or not value.endswith("'"):
            raise ValueError(f"frontmatter line {line_number} has an unterminated quote")
        return value[1:-1].replace("''", "'")
    if value[0] in "[{&*!|>@`" or value in {"null", "true", "false", "~"}:
        raise ValueError(f"frontmatter line {line_number} must use a plain or quoted scalar string")
    return value


def parse_frontmatter(path: Path) -> tuple[dict[str, str], str]:
    """Parse the deliberately constrained, flat SKILL.md frontmatter."""

    text = path.read_text(encoding="utf-8")
    if text.startswith("\ufeff"):
        raise ValueError("SKILL.md must not start with a UTF-8 BOM")
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise ValueError("SKILL.md must start with an exact --- frontmatter delimiter")
    try:
        closing = lines.index("---", 1)
    except ValueError as exc:
        raise ValueError("SKILL.md frontmatter is missing its closing --- delimiter") from exc
    if closing == 1:
        raise ValueError("SKILL.md frontmatter is empty")

    fields: dict[str, str] = {}
    for offset, line in enumerate(lines[1:closing], start=2):
        if not line or line.lstrip().startswith("#"):
            continue
        match = re.fullmatch(r"([A-Za-z][A-Za-z0-9_-]*):[ \t]*(.+)", line)
        if not match:
            raise ValueError(f"frontmatter line {offset} is not a flat key: value pair")
        key, raw_value = match.groups()
        if key in fields:
            raise ValueError(f"frontmatter contains duplicate key: {key}")
        fields[key] = _parse_scalar(raw_value, offset)
    return fields, "\n".join(lines[closing + 1 :])


def _safe_relative(value: str) -> bool:
    path = PurePosixPath(value)
    return not path.is_absolute() and ".." not in path.parts and value not in {"", "."}


def _find_manifest(root: Path, explicit: Path | None) -> Path:
    if explicit is not None:
        return explicit.resolve()
    candidates = [
        root / "suite-manifest.json",
        root.parent / INSTALLED_MANIFEST_NAME,
        root.parent / "suite-manifest.json",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate.resolve()
    raise ValueError("suite-manifest.json not found; pass --manifest explicitly")


def _find_package(manifest: Mapping[str, Any], root: Path) -> Mapping[str, Any]:
    packages = manifest.get("packages")
    if not isinstance(packages, list):
        raise ValueError("suite manifest packages must be an array")
    matches = [item for item in packages if isinstance(item, dict) and item.get("source") == root.name]
    if len(matches) != 1:
        raise ValueError(f"suite manifest must contain exactly one package with source {root.name!r}")
    return matches[0]


def _expand_whitelist(root: Path, patterns: Iterable[str], errors: list[str]) -> set[Path]:
    files: set[Path] = set()
    for pattern in patterns:
        if not isinstance(pattern, str) or not _safe_relative(pattern):
            errors.append(f"manifest include pattern is unsafe: {pattern!r}")
            continue
        for match in root.glob(pattern):
            if match.is_symlink():
                errors.append(f"manifest include resolves to a symlink: {match.relative_to(root)}")
            elif match.is_file():
                files.add(match.resolve())
    return files


def _validate_manifest_and_files(
    root: Path,
    manifest: Mapping[str, Any],
    package: Mapping[str, Any],
    strict: bool,
    errors: list[str],
) -> tuple[set[Path], bool]:
    suite = manifest.get("suite")
    if not isinstance(suite, dict) or not isinstance(suite.get("version"), str):
        errors.append("suite manifest must define suite.version")
    if manifest.get("manifest_version") != suite.get("version") if isinstance(suite, dict) else True:
        errors.append("manifest_version must equal suite.version")

    name = package.get("name")
    version = package.get("version")
    source = package.get("source")
    target = package.get("target")
    if not all(isinstance(value, str) and value for value in (name, version, source, target)):
        errors.append("package name/version/source/target must be non-empty strings")
    if source != root.name:
        errors.append(f"package source {source!r} does not match root directory {root.name!r}")
    if target != f"skills/{name}":
        errors.append(f"package target must equal skills/{name}")
    if not isinstance(target, str) or not _safe_relative(target):
        errors.append(f"package target is unsafe: {target!r}")

    required = package.get("required_files")
    include = package.get("include")
    if not isinstance(required, list) or not isinstance(include, list):
        errors.append("package required_files and include must be arrays")
        return set(), bool(package.get("compatibility_package"))

    allowed = _expand_whitelist(root, include, errors)
    for relative in required:
        if not isinstance(relative, str) or not _safe_relative(relative):
            errors.append(f"required file path is unsafe: {relative!r}")
            continue
        path = root / relative
        if path.is_symlink() or not path.is_file():
            errors.append(f"missing required regular file: {relative}")
        elif path.resolve() not in allowed:
            errors.append(f"required file is not covered by include whitelist: {relative}")

    if strict:
        for path in sorted(root.rglob("*"), key=str):
            if path.is_symlink():
                errors.append(f"symlink is not allowed in a skill package: {path.relative_to(root)}")
            elif path.parent.name == "__pycache__" and path.suffix == ".pyc":
                continue  # Python 跑过脚本就会生成，不算包内容
            elif path.is_file() and path.resolve() not in allowed:
                errors.append(f"file is not covered by manifest whitelist: {path.relative_to(root)}")
    return allowed, bool(package.get("compatibility_package"))


def _validate_frontmatter(
    root: Path, package: Mapping[str, Any], errors: list[str]
) -> None:
    path = root / "SKILL.md"
    if not path.is_file():
        return
    try:
        fields, body = parse_frontmatter(path)
    except (OSError, UnicodeError, ValueError) as exc:
        errors.append(str(exc))
        return
    missing = FRONTMATTER_KEYS - set(fields)
    unknown = set(fields) - FRONTMATTER_KEYS
    if missing:
        errors.append("frontmatter missing keys: " + ", ".join(sorted(missing)))
    if unknown:
        errors.append("frontmatter has unknown keys: " + ", ".join(sorted(unknown)))
    if fields.get("name") != package.get("name"):
        errors.append(f"frontmatter name must equal {package.get('name')!r}")
    if fields.get("version") != package.get("version"):
        errors.append(f"frontmatter version must equal manifest version {package.get('version')!r}")
    if not fields.get("description", "").strip():
        errors.append("frontmatter description must not be empty")
    if not body.strip():
        errors.append("SKILL.md body must not be empty")


def _validate_json_files(files: Iterable[Path], errors: list[str]) -> dict[Path, Any]:
    parsed: dict[Path, Any] = {}
    for path in sorted((item for item in files if item.suffix == ".json"), key=str):
        try:
            parsed[path] = _load_json(path)
        except (OSError, UnicodeError, json.JSONDecodeError, DuplicateKeyError) as exc:
            errors.append(f"invalid JSON in {path}: {exc}")
    return parsed


def _validate_scoring(root: Path, parsed: Mapping[Path, Any], errors: list[str]) -> None:
    path = (root / "contracts/scoring.json").resolve()
    contract = parsed.get(path)
    if not isinstance(contract, dict):
        errors.append("contracts/scoring.json must be a JSON object")
        return
    if contract.get("contract_version") != "3.0.0":
        errors.append("scoring contract_version must equal 3.0.0")
    scale = contract.get("scale", {})
    if scale.get("min") != 0 or scale.get("max") != 4:
        errors.append("scoring scale must span integer ratings 0 through 4")
    anchors = scale.get("anchors", {})
    if set(anchors) != {"0", "1", "2", "3", "4"}:
        errors.append("scoring scale must define anchors 0,1,2,3,4")
    semantics = contract.get("score_semantics", {})
    if semantics.get("missing_value", "not-null") is not None or semantics.get("missing_is_zero") is not False:
        errors.append("missing ratings must be null and missing_is_zero must be false")
    rating_levels = semantics.get("rating_min_evidence_level", {})
    composite = semantics.get("e3_composite_requirement", {})
    if not (
        composite.get("minimum_records") == 2
        and composite.get("minimum_each_level") == "E2"
        and composite.get("distinct_by") == "independence_key"
        and composite.get("same_claim_by") == "claim_id"
        and composite.get("exclude_conflict_statuses") == ["UNRESOLVED"]
    ):
        errors.append(
            "E3 composite scoring must require two E2 records with distinct independence_key, "
            "the same claim_id, and no unresolved conflicts"
        )
    if semantics.get("atomic_claim_field") != "claim_id":
        errors.append("score semantics atomic_claim_field must equal claim_id")
    if semantics.get("same_card_evidence_reuse_allowed") is not False:
        errors.append("same-card evidence reuse must be disabled")
    if semantics.get("cross_card_evidence_reuse_policy") != "ALLOWED_WITH_WARNING":
        errors.append("cross-card evidence reuse must require a warning")
    prohibited_content = semantics.get("prohibited_evidence_content", {})
    if not isinstance(prohibited_content, dict):
        errors.append("prohibited evidence content policy must be an object")
    else:
        if prohibited_content.get("action") != "REJECT_INPUT":
            errors.append("prohibited evidence content action must be REJECT_INPUT")
        if prohibited_content.get("scan_scope") != "ALL_STRING_FIELDS":
            errors.append(
                "prohibited evidence content must scan ALL_STRING_FIELDS"
            )
        if prohibited_content.get("normalization") != ["NFKC", "CASEFOLD"]:
            errors.append(
                "prohibited evidence content normalization must be NFKC then CASEFOLD"
            )
        raw_signatures = prohibited_content.get("signatures")
        expected_probes = {
            "illustrative-weight-split-35-25-25-15": [
                "35/25/25/15",
                "35% / 25% / 25% / 15%",
                "[35, 25, 25, 15]",
            ],
            "illustrative-accessory-potential-index": ["配件潜力指数"],
            "unlocated-niq-2025": ["NIQ 2025"],
            "illustrative-future-trend-percentage": [
                "未来趋势预计增长 75%",
                "未来趋势百分比",
                "future_trend_percentages",
            ],
            "illustrative-future-trend-array-ai": [
                "[30, 50, 75, 90]",
            ],
            "illustrative-future-trend-array-sustainability": [
                "[40, 60, 80, 95]",
            ],
            "illustrative-future-trend-array-personalization": [
                "[20, 45, 70, 85]",
            ],
        }
        signatures_by_id: dict[str, Any] = {}
        if not isinstance(raw_signatures, list):
            errors.append(
                "prohibited evidence content signatures must be an array"
            )
        else:
            for index, signature in enumerate(raw_signatures):
                if not isinstance(signature, dict):
                    errors.append(
                        "prohibited evidence content signature "
                        f"{index} must be an object"
                    )
                    continue
                signature_id = signature.get("id")
                if not isinstance(signature_id, str) or signature_id in signatures_by_id:
                    errors.append(
                        "prohibited evidence content signature IDs must be unique strings"
                    )
                    continue
                signatures_by_id[signature_id] = signature
            if set(signatures_by_id) != set(expected_probes):
                errors.append(
                    "prohibited evidence content signatures must exactly cover "
                    "illustrative 35/25/25/15, accessory-potential index, "
                    "NIQ 2025, and future-trend percentages/arrays"
                )
            for signature_id, probes in expected_probes.items():
                signature = signatures_by_id.get(signature_id, {})
                pattern = signature.get("pattern")
                if not isinstance(pattern, str) or not pattern:
                    errors.append(
                        f"prohibited evidence signature {signature_id} must define a regex"
                    )
                    continue
                try:
                    compiled = re.compile(pattern)
                except re.error as exc:
                    errors.append(
                        f"prohibited evidence signature {signature_id} regex is invalid: {exc}"
                    )
                    continue
                for probe in probes:
                    normalized_probe = unicodedata.normalize(
                        "NFKC", probe
                    ).casefold()
                    if compiled.search(normalized_probe) is None:
                        errors.append(
                            f"prohibited evidence signature {signature_id} "
                            f"does not match required probe {probe!r}"
                        )
    stage_policy = semantics.get("observation_stage_policy", {})
    if stage_policy.get("allowed_by_card") != {
        "anchor": ["ANCHOR_ONLY"],
        "ecosystem": ["ECOSYSTEM_ONLY"],
        "sku": ["NOT_APPLICABLE"],
    }:
        errors.append("observation stage policy must keep ABA signals in one scoring stage")
    if stage_policy.get("never_score") != ["DISCOVERY_ONLY"]:
        errors.append("DISCOVERY_ONLY observations must never score")
    if stage_policy.get("market_evidence_field") != "market_evidence_eligible":
        errors.append("observation stage policy must enforce market_evidence_eligible")
    if stage_policy.get("non_scoreable_origin_systems") != [
        "historical_method_html",
        "seed_reference_fixture",
    ]:
        errors.append(
            "historical HTML and Seed Fixture origin systems must be permanently non-scoreable"
        )

    levels = contract.get("evidence_levels", {})
    if list(levels) != ["E0", "E1", "E2", "E3", "E4"]:
        errors.append("evidence levels must be ordered E0 through E4")
    elif [levels[name].get("rank") for name in levels] != [0, 1, 2, 3, 4]:
        errors.append("evidence level ranks must be 0 through 4")
    if set(rating_levels) != {"0", "1", "2", "3", "4"} or any(
        value not in {"DIMENSION_MIN", *levels.keys()} for value in rating_levels.values()
    ):
        errors.append("rating_min_evidence_level must define valid rules for ratings 0 through 4")
    elif rating_levels.get("4") != "E3":
        errors.append("rating 4 must require at least E3 evidence")
    evidence_types = contract.get("evidence_types")
    if not isinstance(evidence_types, list) or not evidence_types or len(evidence_types) != len(set(evidence_types)):
        errors.append("evidence_types must be a non-empty unique array")
        evidence_type_set: set[str] = set()
    else:
        evidence_type_set = set(evidence_types)
        if "other" not in evidence_type_set:
            errors.append("evidence_types must register other for unscored observations")
        if "installed_base" not in evidence_type_set:
            errors.append("evidence_types must register installed_base")
    claim_type_policies = contract.get("claim_type_policies")
    expected_claim_caps = {"FACT": "E4", "INFERENCE": "E1", "HYPOTHESIS": "E0"}
    if not isinstance(claim_type_policies, dict) or set(claim_type_policies) != set(
        expected_claim_caps
    ):
        errors.append("claim_type_policies must define FACT, INFERENCE, and HYPOTHESIS")
    else:
        for claim_type, cap in expected_claim_caps.items():
            if claim_type_policies[claim_type].get("max_effective_level") != cap:
                errors.append(f"claim type {claim_type} must be capped at {cap}")

    schema = parsed.get((root / "schemas/opportunity-input.schema.json").resolve())
    try:
        schema_types = schema["$defs"]["evidence"]["properties"]["evidence_type"]["enum"]
    except (KeyError, TypeError):
        errors.append("opportunity schema must declare the evidence.evidence_type enum")
    else:
        schema_required = set(schema.get("required", []))
        expected_run_id_schema = {
            "type": "string",
            "minLength": 1,
            "pattern": r".*\S.*",
        }
        if "run_id" not in schema_required:
            errors.append("opportunity schema must require run_id")
        if schema.get("properties", {}).get("run_id") != expected_run_id_schema:
            errors.append(
                "opportunity schema run_id must be a non-blank string"
            )
        if schema_types != evidence_types:
            errors.append(
                "opportunity schema evidence.evidence_type enum must exactly match scoring evidence_types"
            )
        evidence_required = set(schema["$defs"]["evidence"].get("required", []))
        if not {
            "evidence_type",
            "source_family",
            "independence_key",
            "origin_system",
            "provider_adapter",
            "observation_id",
            "stage_allocation",
            "market_evidence_eligible",
            "claim_id",
            "claim_type",
            "marketplace",
            "entity_or_query",
            "conflict_status",
        } <= evidence_required:
            errors.append(
                "opportunity schema evidence must require evidence_type, source_family, "
                "independence_key, origin_system, provider_adapter, observation_id, "
                "stage_allocation, market_evidence_eligible, claim_id, claim_type, "
                "marketplace, entity_or_query, and conflict_status"
            )
        claim_type_enum = schema["$defs"]["evidence"]["properties"].get("claim_type", {}).get(
            "enum"
        )
        if claim_type_enum != ["FACT", "INFERENCE", "HYPOTHESIS"]:
            errors.append("opportunity schema claim_type enum is invalid")
        trace_fields = {
            "spec_or_batch_id",
            "time_window_end",
            "locator",
            "citation",
            "method",
            "test_or_quote_id",
            "verified_at",
        }
        schema_evidence_properties = set(schema["$defs"]["evidence"]["properties"])
        if not trace_fields <= schema_evidence_properties:
            errors.append("opportunity schema evidence is missing freshness/traceability fields")
        conflict_enum = schema["$defs"]["evidence"]["properties"].get("conflict_status", {}).get(
            "enum"
        )
        if conflict_enum != ["NONE", "UNRESOLVED", "RESOLVED"]:
            errors.append("opportunity schema conflict_status enum is invalid")
        if "conflict_group_id" not in schema_evidence_properties:
            errors.append("opportunity schema evidence must define conflict_group_id")
        if len(schema["$defs"]["evidence"].get("allOf", [])) < 2:
            errors.append("opportunity schema must enforce both conflict field implications")
        stage_enum = (
            schema["$defs"]["evidence"]["properties"]
            .get("stage_allocation", {})
            .get("enum")
        )
        if stage_enum != [
            "DISCOVERY_ONLY",
            "ANCHOR_ONLY",
            "ECOSYSTEM_ONLY",
            "NOT_APPLICABLE",
        ]:
            errors.append("opportunity schema stage_allocation enum is invalid")
        hero_schema = schema.get("$defs", {}).get("heroProduct", {})
        if "market_type" not in set(hero_schema.get("required", [])):
            errors.append("opportunity schema hero_product must require market_type")
    try:
        gate_schema = schema["$defs"]["gate"]
        execution_gate_schema = schema["$defs"]["executionGate"]
        for label, definition in (("gate", gate_schema), ("executionGate", execution_gate_schema)):
            statuses = definition["properties"]["status"]["enum"]
            if statuses != ["PASS", "FAIL", "UNKNOWN", "NOT_APPLICABLE"]:
                errors.append(f"schema {label} status enum is invalid")
            if not definition.get("allOf"):
                errors.append(f"schema {label} must require notes for NOT_APPLICABLE")
    except (KeyError, TypeError):
        errors.append("opportunity schema gate definitions are incomplete")

    type_policies = contract.get("evidence_type_policies")
    if not isinstance(type_policies, dict) or set(type_policies) != evidence_type_set:
        errors.append("evidence_type_policies must cover every registered evidence type")
    else:
        for evidence_type, policy in type_policies.items():
            if not isinstance(policy, dict):
                errors.append(f"evidence policy {evidence_type} must be an object")
                continue
            if not isinstance(policy.get("max_age_days"), int) or policy["max_age_days"] < 0:
                errors.append(f"evidence policy {evidence_type} max_age_days must be non-negative")
            if not isinstance(policy.get("current_spec_required"), bool):
                errors.append(f"evidence policy {evidence_type} current_spec_required must be boolean")
            for field in ("e4_required_fields", "e4_any_of_fields"):
                values = policy.get(field)
                if not isinstance(values, list) or any(not isinstance(item, str) for item in values):
                    errors.append(f"evidence policy {evidence_type} {field} must be a string array")
            cap = policy.get("max_effective_level")
            if cap is not None and cap not in levels:
                errors.append(f"evidence policy {evidence_type} has unknown max_effective_level")
        for evidence_type in {
            "official_spec",
            "amazon_demand",
            "installed_base",
            "voc",
            "trend",
            "traffic",
        }:
            if type_policies.get(evidence_type, {}).get("max_effective_level") != "E2":
                errors.append(f"research evidence type {evidence_type} must be capped at E2")
        if type_policies.get("other", {}).get("max_effective_level") != "E1":
            errors.append("evidence type other must be capped at E1")
        if type_policies.get("amazon_demand", {}).get("max_age_days") != 30:
            errors.append("amazon_demand freshness must use the conservative 30-day limit")
        if type_policies.get("official_spec", {}).get("freshness_date_field") != "verified_at":
            errors.append("official_spec freshness must use verified_at")

    cards = contract.get("cards")
    if not isinstance(cards, dict) or not cards:
        errors.append("scoring contract cards must be a non-empty object")
        return
    card_order = list(cards)
    for card_name, card in cards.items():
        if not isinstance(card, dict):
            errors.append(f"card {card_name} must be an object")
            continue
        dimensions = card.get("dimensions")
        if not isinstance(dimensions, dict) or not dimensions:
            errors.append(f"card {card_name} dimensions must be non-empty")
            continue
        required_dimensions = card.get("required_dimensions")
        if required_dimensions is not None and (
            not isinstance(required_dimensions, list)
            or not required_dimensions
            or len(required_dimensions) != len(set(required_dimensions))
            or not set(required_dimensions) <= set(dimensions)
        ):
            errors.append(f"card {card_name} required_dimensions must be a non-empty dimension subset")
        if card_name == "anchor":
            if not isinstance(required_dimensions, list) or "identity" not in required_dimensions:
                errors.append("anchor.identity must be a required dimension")
            if not isinstance(required_dimensions, list) or set(required_dimensions) != {
                "identity",
                "demand",
                "lifecycle",
                "accessory_propensity",
            }:
                errors.append(
                    "anchor.identity, demand, lifecycle, and accessory_propensity "
                    "must be required dimensions"
                )
        weights: list[float] = []
        for dimension_name, dimension in dimensions.items():
            if not isinstance(dimension, dict):
                errors.append(f"{card_name}.{dimension_name} must be an object")
                continue
            weight = dimension.get("weight")
            if not isinstance(weight, (int, float)) or isinstance(weight, bool) or weight <= 0:
                errors.append(f"{card_name}.{dimension_name} weight must be positive")
            else:
                weights.append(float(weight))
            minimum_level = dimension.get("min_evidence_level")
            if minimum_level not in levels:
                errors.append(f"{card_name}.{dimension_name} has unknown min_evidence_level")
            allowed = dimension.get("allowed_evidence_types")
            if not isinstance(allowed, list) or not allowed:
                errors.append(f"{card_name}.{dimension_name} allowed_evidence_types must be non-empty")
            elif len(allowed) != len(set(allowed)) or not set(allowed) <= evidence_type_set:
                errors.append(f"{card_name}.{dimension_name} allowed_evidence_types are invalid")
            elif "other" in allowed:
                errors.append(f"{card_name}.{dimension_name} must not score evidence type other")
        total_weight = card.get("total_weight")
        if total_weight != 100 or abs(sum(weights) - float(total_weight or 0)) > 1e-9:
            errors.append(f"{card_name} dimension weights must sum to total_weight=100")
        market_gate = card.get("market_gate")
        if not isinstance(market_gate, dict):
            errors.append(f"{card_name}.market_gate must be an object")
        else:
            no_go = market_gate.get("no_go_below")
            advance = market_gate.get("advance_at")
            coverage = market_gate.get("min_coverage")
            if not all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in (no_go, advance, coverage)):
                errors.append(f"{card_name}.market_gate thresholds must be numeric")
            elif not (0 <= no_go < advance <= 100 and 0 <= coverage <= 100):
                errors.append(f"{card_name}.market_gate threshold ordering is invalid")
            if "pilot_at" in market_gate:
                pilot_at = market_gate.get("pilot_at")
                pilot_coverage = market_gate.get("pilot_min_coverage")
                if not (
                    isinstance(pilot_at, (int, float))
                    and isinstance(pilot_coverage, (int, float))
                    and advance <= pilot_at <= 100
                    and coverage <= pilot_coverage <= 100
                ):
                    errors.append(f"{card_name}.market_gate pilot thresholds are invalid")

    policy = contract.get("decision_policy")
    if not isinstance(policy, dict):
        errors.append("decision_policy must be an object")
        return
    automatic = policy.get("automatic_statuses")
    if not isinstance(automatic, list) or set(automatic) != {"NO_GO", "HOLD", "ADVANCE", "PILOT"}:
        errors.append("automatic statuses must contain only NO_GO, HOLD, ADVANCE, PILOT")
    if policy.get("precedence") != [
        "hard_veto",
        "conditional_hold",
        "market_gate",
        "execution_gate",
    ]:
        errors.append("decision precedence must be hard_veto, conditional_hold, market_gate, execution_gate")
    if policy.get("hard_veto_status") != "NO_GO":
        errors.append("hard veto status must be NO_GO")
    if policy.get("conditional_hold_status") != "HOLD":
        errors.append("conditional hold status must be HOLD")
    if policy.get("market_pass_execution_incomplete_status") != "ADVANCE":
        errors.append("market pass with incomplete execution must be ADVANCE")
    if policy.get("all_execution_gates_pass_status") != "PILOT":
        errors.append("all execution gates passed status must be PILOT")
    if policy.get("never_auto") != "SCALE":
        errors.append("SCALE must never be automatic")
    if policy.get("market_gate_policy") != {
        "coverage_below_min": "HOLD",
        "score_below_no_go": "NO_GO",
        "score_between_no_go_and_advance": "HOLD",
    }:
        errors.append("market_gate_policy must preserve HOLD/NO_GO/HOLD threshold semantics")

    scopes = policy.get("scope_cards")
    if not isinstance(scopes, dict) or set(scopes) != set(cards):
        errors.append("scope_cards keys must match card names")
    else:
        for index, card_name in enumerate(card_order):
            if scopes.get(card_name) != card_order[: index + 1]:
                errors.append(f"scope_cards.{card_name} must contain its ordered prerequisite cards")

    execution = policy.get("execution_gates")
    if not isinstance(execution, dict) or len(execution) != 4:
        errors.append("decision_policy must define exactly four execution gates")
    else:
        execution_types: list[str] = []
        sku_dimensions = cards.get("sku", {}).get("dimensions", {})
        for gate_name, gate in execution.items():
            if gate_name not in sku_dimensions:
                errors.append(f"execution gate {gate_name} has no matching SKU dimension")
            if gate.get("min_evidence_level") != "E4":
                errors.append(f"execution gate {gate_name} must require E4")
            allowed = gate.get("allowed_evidence_types")
            if not isinstance(allowed, list) or len(allowed) != 1 or allowed[0] not in evidence_type_set:
                errors.append(f"execution gate {gate_name} must have one registered evidence type")
            else:
                execution_types.append(allowed[0])
        if len(execution_types) != len(set(execution_types)):
            errors.append("execution gates must use distinct evidence types")

    legacy_gate_fields = {
        "hard_veto_codes",
        "hard_veto_evidence_types",
        "conditional_hold_codes",
        "conditional_hold_evidence_types",
        "not_applicable_allowed_codes",
        "gate_min_evidence_level",
    }
    if legacy_gate_fields & set(policy):
        errors.append("gate definitions must not duplicate truth in legacy code/type fields")
    definitions = policy.get("gate_definitions")
    if not isinstance(definitions, dict) or not definitions:
        errors.append("decision_policy.gate_definitions must be a non-empty object")
    else:
        expected_fields = {
            "gate_class",
            "description",
            "applicable_scopes",
            "allowed_evidence_types",
            "min_evidence_level",
            "allow_not_applicable",
            "criteria",
        }
        classes_seen: set[str] = set()
        for code, definition in definitions.items():
            if not re.fullmatch(r"[A-Z][A-Z0-9_]+", code):
                errors.append(f"gate definition code is invalid: {code!r}")
            if not isinstance(definition, dict):
                errors.append(f"gate definition {code} must be an object")
                continue
            missing_fields = expected_fields - set(definition)
            unknown_fields = set(definition) - expected_fields
            if missing_fields:
                errors.append(f"gate definition {code} missing fields: {', '.join(sorted(missing_fields))}")
            if unknown_fields:
                errors.append(f"gate definition {code} has unknown fields: {', '.join(sorted(unknown_fields))}")
            gate_class = definition.get("gate_class")
            if gate_class not in {"HARD_VETO", "CONDITIONAL_HOLD", "WARNING"}:
                errors.append(f"gate definition {code} has invalid gate_class")
            else:
                classes_seen.add(gate_class)
            if not isinstance(definition.get("description"), str) or not definition["description"].strip():
                errors.append(f"gate definition {code} description must be non-empty")
            applicable = definition.get("applicable_scopes")
            if (
                not isinstance(applicable, list)
                or not applicable
                or len(applicable) != len(set(applicable))
                or not set(applicable) <= set(card_order)
            ):
                errors.append(f"gate definition {code} applicable_scopes are invalid")
            allowed = definition.get("allowed_evidence_types")
            if (
                not isinstance(allowed, list)
                or not allowed
                or len(allowed) != len(set(allowed))
                or not set(allowed) <= evidence_type_set
                or "other" in allowed
            ):
                errors.append(f"gate definition {code} allowed_evidence_types are invalid")
            minimum_level = definition.get("min_evidence_level")
            if minimum_level not in levels or levels.get(minimum_level, {}).get("rank", -1) < 2:
                errors.append(f"gate definition {code} min_evidence_level must be E2 or stronger")
            if definition.get("allow_not_applicable") is not False:
                errors.append(f"gate definition {code} must set allow_not_applicable=false")
            criteria = definition.get("criteria")
            if not isinstance(criteria, dict) or set(criteria) != {"PASS", "FAIL", "UNKNOWN"}:
                errors.append(f"gate definition {code} criteria must define PASS, FAIL, and UNKNOWN")
            elif any(not isinstance(value, str) or not value.strip() for value in criteria.values()):
                errors.append(f"gate definition {code} criteria text must be non-empty")
        if not {"HARD_VETO", "CONDITIONAL_HOLD"} <= classes_seen:
            errors.append("gate definitions must include hard-veto and conditional-hold classes")


def _validate_aba_discovery(
    root: Path, parsed: Mapping[Path, Any], errors: list[str]
) -> None:
    contract = parsed.get((root / "contracts/aba-discovery.json").resolve())
    if not isinstance(contract, dict):
        errors.append("contracts/aba-discovery.json must be a JSON object")
        return
    if contract.get("contract_version") != "3.0.0":
        errors.append("ABA discovery contract_version must equal 3.0.0")
    if contract.get("marketplace") != "US":
        errors.append("ABA discovery v3 must default to marketplace US")
    report_input = contract.get("report_input", {})
    if report_input.get("origin_system") != "amazon_brand_analytics_search_terms":
        errors.append("ABA origin_system must identify the official Search Terms report")
    if report_input.get("minimum_fields") != [
        "search_term",
        "search_frequency_rank",
        "report_period",
    ]:
        errors.append("ABA input must require search term, rank, and report period")
    if report_input.get("required_tabular_headers") != [
        "search_term",
        "search_frequency_rank",
    ]:
        errors.append("ABA tabular input must require search term and rank headers")
    if (
        report_input.get("report_period_input")
        != "EXPLICIT_WEEK_ARGUMENT_PLUS_VERIFIABLE_SOURCE_BINDING"
    ):
        errors.append(
            "ABA report period must bind the explicit week to report or "
            "verified provider metadata"
        )
    embedded_period_policy = report_input.get(
        "embedded_report_period_policy", {}
    )
    if not (
        embedded_period_policy.get("required_for_manual_export") is True
        and embedded_period_policy.get("verified_provider_metadata_allowed")
        is True
        and set(embedded_period_policy.get("accepted_bindings", []))
        == {
            "ISO_WEEK_KEY",
            "ISO_DATE_WITHIN_WEEK",
            "ISO_DATE_RANGE_MATCHING_WEEK",
            "PERIOD_START_MATCHING_MONDAY",
            "PERIOD_END_MATCHING_SUNDAY",
        }
        and embedded_period_policy.get(
            "cadence_label_without_date_is_sufficient"
        )
        is False
        and embedded_period_policy.get("mismatch_action")
        == "REJECT_SNAPSHOT"
    ):
        errors.append(
            "ABA embedded report period must be bound to the explicit week "
            "and fail closed on mismatch"
        )
    if set(report_input.get("accepted_file_extensions", [])) != {".csv", ".xlsx"}:
        errors.append("ABA discovery must accept exactly .csv and .xlsx")
    adapters = report_input.get("provider_adapters")
    adapters_by_name = {
        item.get("provider_adapter"): item
        for item in adapters or []
        if isinstance(item, dict)
    }
    if set(adapters_by_name) != {
        "lingxing_erp_openapi",
        "manual_official_export",
    }:
        errors.append(
            "ABA discovery must define LingXing automation and manual export fallback"
        )
    else:
        if not (
            adapters_by_name["lingxing_erp_openapi"].get("mode")
            == "AUTOMATED_PULL"
            and adapters_by_name["lingxing_erp_openapi"].get(
                "preferred_when_configured"
            )
            is True
            and adapters_by_name["manual_official_export"].get("mode")
            == "FILE_UPLOAD_FALLBACK"
            and adapters_by_name["manual_official_export"].get(
                "preferred_when_configured"
            )
            is False
        ):
            errors.append(
                "ABA provider routing must prefer configured LingXing automation "
                "and retain manual fallback"
            )
    if report_input.get("provider_adapter_changes_origin_system") is not False:
        errors.append("ABA provider adapters must not change origin_system")
    provider_limits = contract.get("limits", {})
    expected_provider_limits = {
        "max_provider_gzip_bytes": 1073741824,
        "max_provider_uncompressed_bytes": 8589934592,
        "max_provider_click_rows": 15000000,
        "max_provider_search_terms": 5000000,
        "max_provider_json_object_bytes": 1048576,
        "max_provider_compression_ratio": 200,
    }
    if not (
        isinstance(provider_limits, dict)
        and set(provider_limits) == set(expected_provider_limits)
        and all(
            type(provider_limits.get(key)) is int
            and provider_limits.get(key) == expected
            for key, expected in expected_provider_limits.items()
        )
    ):
        errors.append(
            "ABA provider GZIP, expansion, row, object, and compression-ratio "
            "limits must match the bounded streaming contract"
        )
    artifacts = contract.get("artifacts", {})
    if not (
        artifacts.get("qualified_anchor_schema")
        == "../schemas/qualified-anchor.schema.json"
        and artifacts.get("human_anchor_selection_schema")
        == "../schemas/human-anchor-selection.schema.json"
        and artifacts.get("anchor_identity_resolution_schema")
        == "../schemas/anchor-identity-resolution.schema.json"
        and artifacts.get("human_anchor_evidence_review_schema")
        == "../schemas/human-anchor-evidence-review.schema.json"
        and artifacts.get("qualified_anchor_builder")
        == "../scripts/build_qualified_anchor.py"
        and artifacts.get("opportunity_schema")
        == "../schemas/opportunity-candidates.schema.json"
        and artifacts.get("opportunity_handoff_schema")
        == "../schemas/opportunity-handoff.schema.json"
        and artifacts.get("opportunity_handoff_builder")
        == "../scripts/build_opportunity_handoff.py"
    ):
        errors.append(
            "ABA artifact schemas and local-only builders must use the canonical paths"
        )
    states = set(contract.get("ingestion_state_machine", {}).get("states", []))
    if states != {
        "MISSING_SNAPSHOT",
        "ACCEPTED",
        "IDEMPOTENT_REPLAY",
        "CONFLICT",
        "QUARANTINED",
    }:
        errors.append("ABA ingestion state machine is incomplete")
    conflict = contract.get("idempotency_and_conflict", {})
    if (
        conflict.get("same_period_same_sha256") != "IDEMPOTENT_REPLAY"
        or conflict.get("same_period_different_sha256") != "CONFLICT"
        or conflict.get("same_sha256_different_period") != "QUARANTINED"
        or conflict.get("overwrite_prior_snapshot") is not False
    ):
        errors.append("ABA snapshot idempotency/conflict policy is invalid")
    quality = contract.get("quality_quarantine", {})
    if not (
        quality.get("comparison_window") == "PREVIOUS_FOUR_ACCEPTED_WEEKS"
        and quality.get("baseline_metric") == "MEDIAN_ROW_COUNT"
        and quality.get("minimum_row_count_ratio") == 0.7
        and quality.get("below_threshold_state") == "QUARANTINED"
    ):
        errors.append(
            "ABA quarantine must use 70% of the previous four accepted weeks' median row count"
        )
    missing = contract.get("missing_value_policy", {})
    if missing.get("missing_is_zero") is not False or missing.get(
        "missing_is_negative_evidence"
    ) is not False:
        errors.append("missing ABA rows or values must not mean zero demand")
    allocation = contract.get("stage_allocation", {})
    if (
        allocation.get("exactly_one_value_required") is not True
        or allocation.get("same_observation_may_appear_in_multiple_stages") is not False
        or set(allocation.get("allowed_values", []))
        != {"DISCOVERY_ONLY", "ANCHOR_ONLY", "ECOSYSTEM_ONLY"}
    ):
        errors.append("ABA observation stage allocation must be exclusive")
    projection = contract.get("anchor_score_projection", {})
    if projection != {
        "eligible_stage": "ANCHOR_ONLY",
        "requires_positive_search_frequency_rank": True,
        "source": "Amazon Brand Analytics Search Terms",
        "source_family": "Amazon market data",
        "observed_at_from": "report_period.period_end",
        "marketplace_from": "snapshot.marketplace",
        "entity_or_query_from": "observation.normalized_search_term",
        "time_window_end_from": "report_period.period_end",
        "citation_from": "observation.observation_id",
        "locator_from": "observation.observation_id",
        "claim_template": (
            "Amazon ABA weekly search-frequency rank for "
            '"{normalized_search_term}" was {search_frequency_rank} for the '
            "week ending {period_end}."
        ),
    }:
        errors.append(
            "ABA anchor score projection must bind canonical snapshot fields "
            "without free-text rewrites"
        )
    recurrence = contract.get("recurrence_gate", {})
    if (
        recurrence.get("lookback_weeks") != 4
        or recurrence.get("minimum_distinct_matching_weeks") != 3
    ):
        errors.append("ABA repeat observation must require at least 3 of the latest 4 weeks")
    pipeline = contract.get("candidate_pipeline", {})
    if (
        pipeline.get("machine_candidate_limit") != 30
        or pipeline.get("review_candidate_limit") != 10
        or pipeline.get("force_fill_machine_limit") is not False
    ):
        errors.append("ABA candidate limits must remain 30 machine and 10 review")
    mix = contract.get("review_mix", {})
    if not (
        mix.get("target_direct_anchor") == 6
        and mix.get("target_reverse_compatibility") == 4
        and mix.get("force_exact_total") is False
        and mix.get("backfill_policy") == "DO_NOT_BACKFILL"
    ):
        errors.append("ABA review mix must target 6 direct + 4 reverse without backfill")
    time_state = contract.get("candidate_time_state", {})
    if time_state.get("ordered_states") != [
        "SEED_ONLY",
        "ABA_OBSERVED",
        "ENTITY_RESOLVED",
        "REPEAT_OBSERVED",
        "VALIDATION_READY",
    ]:
        errors.append("ABA candidate time-state sequence is invalid")
    if time_state.get("absence_means_zero_demand") is not False:
        errors.append("not_observed_in_report must not be interpreted as zero demand")

    fixture = parsed.get((root / "fixtures/aba-anchor-seeds.json").resolve())
    if not isinstance(fixture, dict):
        errors.append("fixtures/aba-anchor-seeds.json must be a JSON object")
    else:
        defaults = fixture.get("fixture_defaults", {})
        if not (
            defaults.get("usage") == "SEED_ONLY"
            and defaults.get("evidence_level") == "E0"
            and defaults.get("stage_allocation") == "DISCOVERY_ONLY"
            and defaults.get("market_evidence_eligible") is False
            and defaults.get("origin_system") == "seed_reference_fixture"
            and defaults.get("provider_adapter") == "bundled_seed_fixture"
        ):
            errors.append("ABA fixture defaults must be SEED_ONLY + E0 and non-scoreable")
        seeds = fixture.get("anchor_seeds")
        negatives = fixture.get("negative_fixtures")
        if not isinstance(seeds, list) or not isinstance(negatives, list):
            errors.append("ABA fixture must contain anchor_seeds and negative_fixtures arrays")
        else:
            ids: set[str] = set()
            for label, rows, id_field in (
                ("anchor seed", seeds, "seed_id"),
                ("negative fixture", negatives, "fixture_id"),
            ):
                for index, row in enumerate(rows):
                    if not isinstance(row, dict):
                        errors.append(f"ABA {label} {index} must be an object")
                        continue
                    row_id = row.get(id_field)
                    if not isinstance(row_id, str) or not row_id:
                        errors.append(f"ABA {label} {index} must define {id_field}")
                    elif row_id in ids:
                        errors.append(f"duplicate ABA fixture id: {row_id}")
                    else:
                        ids.add(row_id)
                    if not (
                        row.get("usage") == "SEED_ONLY"
                        and row.get("evidence_level") == "E0"
                        and row.get("stage_allocation") == "DISCOVERY_ONLY"
                        and row.get("market_evidence_eligible") is False
                    ):
                        errors.append(f"ABA fixture {row_id or index} is market-evidence eligible")
            html_seeds = [
                row for row in seeds if row.get("source_kind") == "HTML_METHOD_SOURCE"
            ]
            if len(html_seeds) != 9 or fixture.get("html_seed_count") != 9:
                errors.append("ABA fixture must preserve exactly 9 HTML seed cases")
        assertions = fixture.get("golden_assertions", {})
        for required_id in (
            "seed-html-iphone-15",
            "seed-html-tesla-model-3",
            "seed-html-tesla-model-y",
            "seed-html-stanley-quencher",
            "seed-html-ninja-af400",
            "seed-html-playstation-5",
            "seed-html-xbox-series-x",
            "seed-html-sony-alpha",
            "seed-html-canon-eos-r",
            "seed-plan-ray-ban-meta",
            "seed-plan-winnebago-revel-44e-2024",
        ):
            if required_id not in assertions:
                errors.append(f"ABA golden assertions missing {required_id}")
        seed_by_id = {
            row.get("seed_id"): row
            for row in seeds or []
            if isinstance(row, dict) and isinstance(row.get("seed_id"), str)
        }
        for seed_id, assertion in assertions.items():
            if not isinstance(assertion, dict):
                errors.append(f"ABA golden assertion {seed_id} must be an object")
                continue
            required_fields = assertion.get("required_boundary_fields")
            if isinstance(required_fields, list):
                actual_fields = seed_by_id.get(seed_id, {}).get(
                    "required_boundary_fields"
                )
                if actual_fields != required_fields:
                    errors.append(
                        f"ABA fixture {seed_id} must expose its golden compatibility boundaries"
                    )
        if assertions.get("seed-html-sony-alpha", {}).get(
            "direct_identity_gate_allowed"
        ) is not False:
            errors.append("Sony Alpha fixture must not pass the identity gate directly")
        if seed_by_id.get("seed-html-sony-alpha", {}).get("always_ambiguous") is not True:
            errors.append("Sony Alpha fixture must be ambiguous until body or E-mount resolution")
        if assertions.get("seed-html-canon-eos-r", {}).get(
            "must_trigger_ambiguity"
        ) is not True:
            errors.append("Canon EOS R fixture must trigger ambiguity")
        if seed_by_id.get("seed-html-canon-eos-r", {}).get("always_ambiguous") is not True:
            errors.append("Canon EOS R fixture must be ambiguous until body or RF-system resolution")
        if not fixture.get("forbidden_html_metrics"):
            errors.append("ABA fixture must register forbidden illustrative HTML metrics")

    snapshot_schema = parsed.get((root / "schemas/aba-snapshot.schema.json").resolve())
    candidate_schema = parsed.get((root / "schemas/anchor-candidates.schema.json").resolve())
    selection_schema = parsed.get(
        (root / "schemas/human-anchor-selection.schema.json").resolve()
    )
    identity_resolution_schema = parsed.get(
        (root / "schemas/anchor-identity-resolution.schema.json").resolve()
    )
    if not all(
        isinstance(item, dict)
        for item in (
            snapshot_schema,
            candidate_schema,
            selection_schema,
            identity_resolution_schema,
        )
    ):
        errors.append(
            "ABA snapshot, anchor-candidate, human-selection, and "
            "identity-resolution schemas must be JSON objects"
        )
    else:
        snapshot_states = (
            snapshot_schema.get("properties", {})
            .get("ingestion_state", {})
            .get("enum", [])
        )
        if set(snapshot_states) != states:
            errors.append("ABA snapshot schema states must match the discovery contract")
        if "provider_adapter" not in set(snapshot_schema.get("required", [])):
            errors.append("ABA snapshot schema must require provider_adapter")
        report_period_required = set(
            snapshot_schema.get("$defs", {})
            .get("reportPeriod", {})
            .get("required", [])
        )
        if not {"binding_source", "binding_sha256"} <= report_period_required:
            errors.append(
                "ABA snapshot report period must retain its binding source and SHA"
            )
        quality_required = set(
            snapshot_schema.get("$defs", {})
            .get("quality", {})
            .get("required", [])
        )
        if not {"raw_headers", "normalized_headers"} <= quality_required:
            errors.append(
                "ABA snapshot quality must retain raw and normalized headers"
            )
        provider_values = (
            snapshot_schema.get("properties", {})
            .get("provider_adapter", {})
            .get("enum", [])
        )
        if set(provider_values) != {
            "lingxing_erp_openapi",
            "manual_official_export",
        }:
            errors.append(
                "ABA snapshot schema provider_adapter enum must match provider routing"
            )
        anchor_identity = (
            candidate_schema.get("$defs", {}).get("anchorIdentity", {})
        )
        if not {
            "aliases",
            "resolution_status",
            "resolution_basis",
            "market_type",
            "model_tree",
            "selected_model_node_ids",
        } <= set(anchor_identity.get("required", [])):
            errors.append(
                "anchor-candidates schema must require aliases, model tree, and resolution fields"
            )
        review = (
            candidate_schema.get("$defs", {})
            .get("reviewBatch", {})
            .get("properties", {})
        )
        if (
            review.get("review_limit", {}).get("const") != 10
            or review.get("target_direct_anchor", {}).get("const") != 6
            or review.get("target_reverse_compatibility", {}).get("const") != 4
        ):
            errors.append("anchor-candidates schema review quotas are invalid")
        if "run_id" not in set(candidate_schema.get("required", [])):
            errors.append("anchor-candidates schema must carry the Stage 0 run_id")
        if "shortlist" not in review or "selections" in review:
            errors.append(
                "anchor-candidates review batch must expose a machine shortlist, "
                "not a human selection"
            )
        selected_ids = selection_schema.get("properties", {}).get(
            "selected_candidate_ids", {}
        )
        if not (
            selection_schema.get("properties", {}).get("status", {}).get("const")
            == "CONFIRMED"
            and selected_ids.get("minItems") == 1
            and selected_ids.get("maxItems") == 3
            and selected_ids.get("uniqueItems") is True
        ):
            errors.append(
                "human anchor selection must confirm exactly 1 to 3 unique candidates"
            )
        resolution_required = set(identity_resolution_schema.get("required", []))
        if not {
            "candidate_batch",
            "candidate_id",
            "run_id",
            "marketplace",
            "as_of",
            "status",
            "resolved_anchor",
            "resolved_boundary_fields",
            "resolution_evidence_refs",
            "proposal_corrections",
            "resolved_by",
            "resolved_at",
        } <= resolution_required:
            errors.append(
                "anchor identity resolution schema is missing its candidate, "
                "boundary, evidence, or reviewer bindings"
            )
        if (
            identity_resolution_schema.get("properties", {})
            .get("status", {})
            .get("const")
            != "CONFIRMED"
        ):
            errors.append(
                "anchor identity resolution status must be fixed to CONFIRMED"
            )


def _validate_lingxing_adapter(
    root: Path, parsed: Mapping[Path, Any], errors: list[str]
) -> None:
    def exact_code_variants(
        value: Any, expected: Sequence[tuple[str, Any]]
    ) -> bool:
        if not isinstance(value, list) or len(value) != len(expected):
            return False
        for variant, (json_type, literal) in zip(value, expected):
            if (
                not isinstance(variant, dict)
                or set(variant) != {"json_type", "literal"}
                or type(variant.get("json_type")) is not str
                or variant.get("json_type") != json_type
            ):
                return False
            actual_literal = variant.get("literal")
            if json_type == "integer":
                if type(actual_literal) is not int or actual_literal != literal:
                    return False
            elif json_type == "string":
                if type(actual_literal) is not str or actual_literal != literal:
                    return False
            else:
                return False
        return True

    contract = parsed.get(
        (root / "contracts/lingxing-aba-adapter.json").resolve()
    )
    if not isinstance(contract, dict):
        errors.append("contracts/lingxing-aba-adapter.json must be a JSON object")
        return
    if contract.get("contract_version") != "2.0.0":
        errors.append("LingXing ABA adapter contract_version must equal 2.0.0")
    if not (
        contract.get("origin_system")
        == "amazon_brand_analytics_search_terms"
        and contract.get("provider_adapter") == "lingxing_erp_openapi"
    ):
        errors.append("LingXing adapter must preserve the Amazon ABA origin")
    api = contract.get("api", {})
    token = api.get("access_token", {}) if isinstance(api, dict) else {}
    report = api.get("aba_report", {}) if isinstance(api, dict) else {}
    if not (
        api.get("host") == "https://openapi.lingxing.com"
        and token.get("method") == "POST"
        and token.get("path") == "/api/auth-server/oauth/access-token"
        and exact_code_variants(
            token.get("success_code_variants"),
            (("integer", 200), ("string", "200")),
        )
        and report.get("method") == "POST"
        and report.get("path") == "/pb/openapi/newad/abaReport"
        and report.get("header", {}).get("X-API-VERSION") == "2"
        and exact_code_variants(
            report.get("success_code_variants"),
            (("integer", 0),),
        )
        and report.get("request_date_semantics")
        == "AMAZON_WEEK_SUNDAY_START_WITHIN_LAST_45_DAYS"
        and report.get("response_validation", {})
        == {
            "report_period": "EXACT_WEEK",
            "country": "EXACT_REQUEST_VALUE",
            "data_start_time": "EXACT_REQUEST_VALUE",
        }
    ):
        errors.append(
            "LingXing adapter API host, paths, version, success-code variants, "
            "or weekly date semantics drifted"
        )
    download = contract.get("download_safety", {})
    payload = contract.get("provider_payload", {})
    marketplace_ids = (
        payload.get("marketplace_ids", {})
        if isinstance(payload, dict)
        else {}
    )
    if not (
        isinstance(download, dict)
        and type(download.get("maximum_download_bytes")) is int
        and download.get("maximum_download_bytes") == 1073741824
        and type(download.get("maximum_extracted_bytes")) is int
        and download.get("maximum_extracted_bytes") == 8589934592
        and type(download.get("maximum_legacy_in_memory_bytes")) is int
        and download.get("maximum_legacy_in_memory_bytes") == 134217728
        and download.get("provider_native_streaming_required") is True
        and type(download.get("maximum_compression_ratio")) is int
        and download.get("maximum_compression_ratio") == 200
        and download.get("compression_ratio_enforced_during_stream") is True
        and download.get("immutable_publication") == "ATOMIC_NO_CLOBBER"
        and download.get("provider_native_container") == "GZIP_JSON"
        and download.get("provider_native_extension") == ".json.gz"
        and download.get("validate_gzip_crc_to_eof") is True
        and download.get("persist_logical_json") is False
        and isinstance(payload, dict)
        and payload.get("report_type")
        == "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT"
        and payload.get("data_array")
        == "dataByDepartmentAndSearchTerm"
        and payload.get("report_period") == "WEEK"
        and payload.get("period_calendar")
        == "AMAZON_SUNDAY_SATURDAY"
        and payload.get("iso_week_key_basis") == "PERIOD_END"
        and marketplace_ids == {"US": "ATVPDKIKX0DER"}
    ):
        errors.append(
            "LingXing provider-native GZIP payload or resource limits drifted"
        )
    auth = contract.get("authentication", {})
    if not (
        auth.get("credential_source") == "environment_only"
        and set(auth.get("environment_variables", []))
        == {"LINGXING_APP_ID", "LINGXING_APP_SECRET"}
        and auth.get("persist_credentials") is False
        and auth.get("persist_access_token") is False
        and auth.get("application_error_policy")
        == "FAIL_CLOSED_WITHOUT_REMOTE_MESSAGE_OR_BODY"
    ):
        errors.append("LingXing credential and fail-closed policy is invalid")
    signature = contract.get("signature", {})
    if not (
        signature.get("key_order") == "ASCII_ASCENDING"
        and signature.get("digest") == "MD5_UPPERCASE_HEX"
        and signature.get("encryption") == "AES_ECB_PKCS7"
        and signature.get("encoding") == "BASE64"
    ):
        errors.append("LingXing request-signing contract is invalid")
    provenance = contract.get("provenance", {})
    if not (
        provenance.get("hash_algorithm") == "SHA-256"
        and provenance.get("canonical_observation_id")
        == "amazon_aba:{marketplace}:{period_end}:{normalized_keyword}"
        and provenance.get("archive_provider_delivery") is True
        and provenance.get("archive_provider_gzip") is True
        and provenance.get("persist_logical_json") is False
    ):
        errors.append("LingXing ABA provenance contract is incomplete")
    download_safety = contract.get("download_safety", {})
    if not (
        download_safety.get("https_only") is True
        and download_safety.get("allowed_ports") == [443]
        and download_safety.get("redirects") == "REJECT"
        and download_safety.get("public_network_targets_only") is True
        and download_safety.get("dns_resolution_binding")
        == "PIN_VALIDATED_IP_TO_TLS_CONNECTION"
        and download_safety.get("tls_server_identity")
        == "ORIGINAL_HOSTNAME"
        and type(download_safety.get("maximum_download_bytes")) is int
        and download_safety.get("maximum_download_bytes") == 1073741824
        and type(download_safety.get("maximum_extracted_bytes")) is int
        and download_safety.get("maximum_extracted_bytes") == 8589934592
        and type(download_safety.get("maximum_legacy_in_memory_bytes")) is int
        and download_safety.get("maximum_legacy_in_memory_bytes") == 134217728
        and download_safety.get("provider_native_streaming_required") is True
        and type(download_safety.get("maximum_compression_ratio")) is int
        and download_safety.get("maximum_compression_ratio") == 200
        and download_safety.get("compression_ratio_enforced_during_stream")
        is True
        and download_safety.get("size_limits_are_hard_caps") is True
        and download_safety.get("validate_report_container_structure") is True
        and download_safety.get("validate_gzip_crc_to_eof") is True
        and download_safety.get("persist_logical_json") is False
        and download_safety.get("immutable_publication")
        == "ATOMIC_NO_CLOBBER"
        and download_safety.get("archive_directory_mode") == "0700"
        and download_safety.get("archive_file_mode") == "0600"
    ):
        errors.append(
            "LingXing streaming download and private-archive safety policy drifted"
        )
    boundary = contract.get("route_boundary", {})
    if not (
        boundary.get("may_write_downstream_product_row") is False
        and boundary.get("may_trigger_procurement_sampling_listing_ads_or_scale")
        is False
    ):
        errors.append("LingXing adapter must not authorize downstream execution")


def _validate_opportunity_handoff_schemas(
    root: Path, parsed: Mapping[Path, Any], errors: list[str]
) -> None:
    opportunity = parsed.get(
        (root / "schemas/opportunity-candidates.schema.json").resolve()
    )
    handoff = parsed.get(
        (root / "schemas/opportunity-handoff.schema.json").resolve()
    )
    qualified = parsed.get(
        (root / "schemas/qualified-anchor.schema.json").resolve()
    )
    if not all(
        isinstance(item, dict) for item in (opportunity, handoff, qualified)
    ):
        errors.append(
            "QualifiedAnchor, opportunity-candidates, and downstream handoff schemas are required"
        )
        return
    if "identity_resolution_provenance" not in set(
        qualified.get("required", [])
    ):
        errors.append(
            "QualifiedAnchor schema must require identity_resolution_provenance"
        )
    candidate = opportunity.get("$defs", {}).get("candidate", {})
    required = set(candidate.get("required", []))
    if not {
        "compatibility_scope",
        "value_mechanism",
        "anchor_lifecycle_profile",
        "official_accessory_gap",
        "integration_surface",
        "ecosystem_growth_signal",
        "competitor_role",
        "research_decision",
        "human_confirmation",
        "qualified_anchor_ref",
        "model_node_ids",
        "scoring_provenance",
    } <= required:
        errors.append("opportunity candidate schema is missing v3 opportunity fields")
    if not {
        "route",
        "source",
        "batch_scope",
        "snapshot_path",
        "snapshot_sha256",
    } <= set(
        opportunity.get("required", [])
    ):
        errors.append(
            "opportunity candidate batch must require route/source, one-anchor "
            "scope, snapshot path, and SHA-256"
        )
    if (
        opportunity.get("properties", {})
        .get("candidates", {})
        .get("maxItems")
        != 50
    ):
        errors.append("opportunity candidate batch must cap downstream projection at 50 rows")
    qualified_required = set(qualified.get("required", []))
    if not {
        "qualified_anchor_id",
        "selection_provenance",
        "snapshot_provenance",
        "scoring_provenance",
        "anchor",
        "qualification",
        "qualified_decision",
    } <= qualified_required:
        errors.append("QualifiedAnchor schema is missing identity or qualification gates")
    qualified_anchor_required = set(
        qualified.get("$defs", {}).get("anchor", {}).get("required", [])
    )
    if "selected_model_node_ids" not in qualified_anchor_required:
        errors.append("QualifiedAnchor must preserve selected model node IDs")
    qualified_dimensions = set(
        qualified.get("$defs", {})
        .get("qualification", {})
        .get("properties", {})
        .get("dimensions", {})
        .get("required", [])
    )
    scoring = parsed.get((root / "contracts/scoring.json").resolve())
    expected_anchor_dimensions = set(
        scoring.get("cards", {}).get("anchor", {}).get("dimensions", {})
        if isinstance(scoring, dict)
        else {}
    )
    required_anchor_dimensions = set(
        scoring.get("cards", {}).get("anchor", {}).get("required_dimensions", [])
        if isinstance(scoring, dict)
        else []
    )
    if qualified_dimensions != expected_anchor_dimensions:
        errors.append(
            "QualifiedAnchor dimensions must exactly match the scoring contract"
        )
    if not {
        "identity",
        "demand",
        "lifecycle",
        "accessory_propensity",
    } <= required_anchor_dimensions <= qualified_dimensions:
        errors.append(
            "QualifiedAnchor must preserve the four required anchor dimensions"
        )
    qualification_required = set(
        qualified.get("$defs", {}).get("qualification", {}).get("required", [])
    )
    if "scoring_contract_sha256" not in qualification_required:
        errors.append("QualifiedAnchor must pin contracts/scoring.json by SHA-256")
    qualification_dimension_score_type = (
        qualified.get("$defs", {})
        .get("qualificationDimension", {})
        .get("properties", {})
        .get("score", {})
        .get("type", [])
    )
    if set(qualification_dimension_score_type) != {"integer", "null"}:
        errors.append("QualifiedAnchor dimension scores must be integer or null")
    anchor_gate = (
        scoring.get("cards", {}).get("anchor", {}).get("market_gate", {})
        if isinstance(scoring, dict)
        else {}
    )
    expected_score_minimum = anchor_gate.get("advance_at")
    expected_coverage_minimum = anchor_gate.get("min_coverage")
    threshold_pairs = (
        (
            qualified.get("$defs", {})
            .get("qualification", {})
            .get("properties", {}),
            "QualifiedAnchor",
        ),
        (
            opportunity.get("$defs", {})
            .get("candidate", {})
            .get("properties", {})
            .get("qualified_anchor_ref", {})
            .get("properties", {}),
            "opportunity qualified_anchor_ref",
        ),
        (
            handoff.get("$defs", {})
            .get("qualifiedAnchorRef", {})
            .get("properties", {}),
            "handoff qualifiedAnchorRef",
        ),
    )
    for properties, label in threshold_pairs:
        if not (
            properties.get("score", {}).get("minimum")
            == expected_score_minimum
            and properties.get("coverage", {}).get("minimum")
            == expected_coverage_minimum
        ):
            errors.append(
                f"{label} thresholds must match the anchor scoring contract"
            )
    boundary = handoff.get("properties", {}).get("boundary", {}).get("properties", {})
    if not (
        boundary.get("external_action_status", {}).get("const") == "NOT_AUTHORIZED"
        and boundary.get("submission_mode", {}).get("const") == "DRY_RUN_ONLY"
        and boundary.get("external_write_performed", {}).get("const") is False
    ):
        errors.append("downstream handoff schema must prohibit external writes")
    if not {"route", "source"} <= set(handoff.get("required", [])):
        errors.append("downstream handoff must preserve the concrete route and source")
    validation_status = (
        handoff.get("properties", {})
        .get("consumer_contract", {})
        .get("properties", {})
        .get("validation_status", {})
        .get("const")
    )
    if validation_status != "LOCAL_PROJECTION_ONLY":
        errors.append(
            "downstream consumer validation status must remain LOCAL_PROJECTION_ONLY"
        )
    prohibited = boundary.get("prohibited_actions", {})
    required_prohibitions = {
        branch["contains"].get("const")
        for branch in prohibited.get("allOf", [])
        if isinstance(branch, dict)
        and isinstance(branch.get("contains"), dict)
    }
    if not (
        prohibited.get("uniqueItems") is True
        and {
            "PURCHASE_SAMPLE_LIST_LAUNCH_SCALE",
            "DOWNSTREAM_POOL_WRITE",
        }
        <= required_prohibitions
    ):
        errors.append(
            "downstream handoff must explicitly prohibit pool writes and execution"
        )
    source_artifact_required = set(
        handoff.get("properties", {})
        .get("source_artifacts", {})
        .get("required", [])
    )
    if not {"opportunity_candidates", "qualified_anchor"} <= source_artifact_required:
        errors.append(
            "downstream handoff schema must require opportunity and QualifiedAnchor artifacts"
        )
    candidate_count = (
        handoff.get("properties", {})
        .get("candidate_artifact", {})
        .get("allOf", [{}, {}])
    )
    candidate_count_limit = None
    if (
        isinstance(candidate_count, list)
        and len(candidate_count) > 1
        and isinstance(candidate_count[1], dict)
    ):
        candidate_count_limit = (
            candidate_count[1]
            .get("properties", {})
            .get("candidate_count", {})
            .get("maximum")
        )
    provenance_limit = (
        handoff.get("properties", {})
        .get("provenance", {})
        .get("maxItems")
    )
    if candidate_count_limit != 50 or provenance_limit != 50:
        errors.append("downstream handoff schema must cap candidate count at 50")
    handoff_provenance_required = set(
        handoff.get("properties", {})
        .get("provenance", {})
        .get("items", {})
        .get("required", [])
    )
    if not {"qualified_anchor_ref", "model_node_ids", "scoring_provenance"} <= (
        handoff_provenance_required
    ):
        errors.append(
            "downstream handoff provenance must preserve anchor, model, and score refs"
        )


def _validate_registry(root: Path, parsed: Mapping[Path, Any], errors: list[str]) -> set[str]:
    path = (root / "contracts/placeholder-registry.json").resolve()
    registry = parsed.get(path)
    if not isinstance(registry, dict):
        errors.append("placeholder registry must be a JSON object")
        return set()
    if registry.get("contract_version") != "2.0.0":
        errors.append("placeholder registry contract_version must equal 2.0.0")
    placeholders = registry.get("placeholders")
    if not isinstance(placeholders, dict) or not placeholders:
        errors.append("placeholder registry must define a non-empty placeholders object")
        return set(placeholders or {})
    for name, definition in placeholders.items():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
            errors.append(f"invalid placeholder registry name: {name!r}")
        if not isinstance(definition, dict) or definition.get("type") != "string":
            errors.append(f"placeholder {name!r} must declare type string")
    return set(placeholders)


def _get_field(document: Any, dotted: str) -> tuple[bool, Any]:
    current = document
    for part in dotted.split("."):
        if not isinstance(current, dict) or part not in current:
            return False, None
        current = current[part]
    return True, current


def _template_placeholders(text: str, path: Path, registry: set[str], errors: list[str]) -> set[str]:
    matches = set(PLACEHOLDER_RE.findall(text))
    remainder = PLACEHOLDER_RE.sub("", text)
    if "{{" in remainder or "}}" in remainder:
        errors.append(f"malformed placeholder syntax in {path}")
    for unknown in sorted(matches - registry):
        errors.append(f"unregistered placeholder {unknown!r} in {path}")
    return matches


def _validate_opportunity_template(document: Any, scoring: Any, path: Path, errors: list[str]) -> None:
    if not isinstance(document, dict) or not isinstance(scoring, dict):
        return
    expected_version = scoring.get("contract_version")
    if document.get("contract_version") != expected_version:
        errors.append(f"{path} contract_version must equal {expected_version}")
    if (
        not isinstance(document.get("run_id"), str)
        or not document["run_id"].strip()
    ):
        errors.append(f"{path} run_id must be a non-empty string")
    if document.get("hero_product", {}).get("market_type") not in {
        "AMAZON_NATIVE",
        "HYBRID",
        "EXTERNAL",
    }:
        errors.append(f"{path} hero_product.market_type is invalid")
    if document.get("decision_scope") not in {"anchor", "ecosystem", "sku"}:
        errors.append(f"{path} decision_scope must be anchor, ecosystem, or sku")
    cards = document.get("cards")
    if not isinstance(cards, dict):
        return
    for card_name, card_contract in scoring.get("cards", {}).items():
        raw_card = cards.get(card_name)
        dimensions = raw_card.get("dimensions") if isinstance(raw_card, dict) else None
        if not isinstance(dimensions, dict) or set(dimensions) != set(card_contract["dimensions"]):
            errors.append(f"{path} {card_name} dimensions do not match scoring contract")
            continue
        for name, value in dimensions.items():
            if not isinstance(value, dict) or set(value) - {"value", "evidence_refs", "notes"}:
                errors.append(f"{path} {card_name}.{name} has invalid fields")
            elif "value" not in value or "evidence_refs" not in value:
                errors.append(f"{path} {card_name}.{name} must contain value and evidence_refs")
    execution = document.get("gates", {}).get("execution") if isinstance(document.get("gates"), dict) else None
    expected_execution = set(scoring.get("decision_policy", {}).get("execution_gates", {}))
    if not isinstance(execution, dict) or set(execution) != expected_execution:
        errors.append(f"{path} execution gates do not match scoring contract")
    else:
        for name, gate in execution.items():
            if not isinstance(gate, dict) or gate.get("status") not in {
                "PASS",
                "FAIL",
                "UNKNOWN",
                "NOT_APPLICABLE",
            }:
                errors.append(f"{path} execution gate {name} has invalid status")
            elif not isinstance(gate.get("evidence_refs"), list):
                errors.append(f"{path} execution gate {name} evidence_refs must be an array")


def _validate_templates(
    root: Path,
    parsed: Mapping[Path, Any],
    registry: set[str],
    errors: list[str],
) -> None:
    contract_path = (root / "contracts/template-contracts.json").resolve()
    contract = parsed.get(contract_path)
    if not isinstance(contract, dict):
        errors.append("template contracts must be a JSON object")
        return
    if contract.get("contract_version") != "3.0.0":
        errors.append("template-contracts contract_version must equal 3.0.0")
    templates_contract = contract.get("templates")
    if not isinstance(templates_contract, dict) or not templates_contract:
        errors.append("template-contracts must declare canonical machine templates")
        return

    projection_required = {
        "evidence_level",
        "claim_id",
        "claim_type",
        "statement",
        "evidence_type",
        "source_name",
        "source_family",
        "independence_key",
        "origin_system",
        "provider_adapter",
        "observation_id",
        "stage_allocation",
        "market_evidence_eligible",
        "marketplace",
        "entity_or_query",
        "as_of",
        "method",
        "locator",
        "citation",
        "conflict_group_id",
        "conflict_status",
        "verified_at",
    }
    for adapter in (
        "templates/reddit-monitor-adapter.template.yaml",
        "templates/competitor-monitor-adapter.template.yaml",
    ):
        definition = templates_contract.get(adapter, {})
        required_projection = definition.get("required_array_values", {}).get(
            "integration_metadata.evidence_projection_required_fields", []
        )
        if not isinstance(required_projection, list) or not projection_required <= set(
            required_projection
        ):
            errors.append(f"{adapter} contract is missing required evidence projection fields")

    parsed_templates: dict[str, Any] = {}
    template_root = root / "templates"
    for path in sorted(template_root.glob("*"), key=str):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            errors.append(f"cannot read template {path}: {exc}")
            continue
        _template_placeholders(text, path, registry, errors)
        if path.suffix in {".json", ".yaml", ".yml"}:
            try:
                parsed_templates[path.relative_to(root).as_posix()] = json.loads(
                    text, object_pairs_hook=_reject_duplicate_keys
                )
            except (json.JSONDecodeError, DuplicateKeyError) as exc:
                label = "JSON" if path.suffix == ".json" else "JSON-compatible YAML"
                errors.append(f"{path} is not valid {label}: {exc}")
        elif path.suffix == ".md":
            if not text.lstrip().startswith("# "):
                errors.append(f"Markdown template must start with an H1 heading: {path}")

    for relative, template_contract in templates_contract.items():
        document = parsed_templates.get(relative)
        if document is None:
            errors.append(f"canonical machine template is missing or invalid: {relative}")
            continue
        required_fields = template_contract.get("required_fields", [])
        for field in required_fields:
            present, _ = _get_field(document, field)
            if not present:
                errors.append(f"{relative} missing required field: {field}")
        for field, required_values in template_contract.get("required_array_values", {}).items():
            present, actual_values = _get_field(document, field)
            if not present or not isinstance(actual_values, list):
                errors.append(f"{relative} required array is missing: {field}")
            else:
                missing_values = set(required_values) - set(actual_values)
                if missing_values:
                    errors.append(
                        f"{relative} {field} missing values: {', '.join(sorted(missing_values))}"
                    )
                if field.endswith("evidence_projection_required_fields") and "fact_or_inference" in actual_values:
                    errors.append(f"{relative} must use claim_type only, not fact_or_inference")
        text = (root / relative).read_text(encoding="utf-8")
        present_placeholders = set(PLACEHOLDER_RE.findall(text))
        for name in template_contract.get("required_placeholders", []):
            if name not in present_placeholders:
                errors.append(f"{relative} missing required placeholder: {name}")

    scoring = parsed.get((root / "contracts/scoring.json").resolve())
    opportunity = parsed_templates.get("templates/opportunity-input.template.json")
    _validate_opportunity_template(
        opportunity,
        scoring,
        root / "templates/opportunity-input.template.json",
        errors,
    )
    qualified_template = parsed_templates.get(
        "templates/qualified-anchor.template.json"
    )
    if isinstance(qualified_template, dict) and isinstance(scoring, dict):
        qualification = qualified_template.get("qualification", {})
        scoring_path = root / "contracts/scoring.json"
        scoring_sha = hashlib.sha256(scoring_path.read_bytes()).hexdigest()
        if qualification.get("scoring_contract_sha256") != scoring_sha:
            errors.append(
                "QualifiedAnchor template scoring_contract_sha256 must match "
                "contracts/scoring.json"
            )
        expected_dimensions = set(
            scoring.get("cards", {}).get("anchor", {}).get("dimensions", {})
        )
        actual_dimensions = set(qualification.get("dimensions", {}))
        if actual_dimensions != expected_dimensions:
            errors.append(
                "QualifiedAnchor template dimensions must match contracts/scoring.json"
            )
        if qualified_template.get("artifact_path") != "qualified-anchor.json":
            errors.append(
                "QualifiedAnchor template artifact_path must be sibling-relative"
            )
        if not isinstance(
            qualified_template.get("snapshot_provenance", {}).get("snapshot_path"),
            str,
        ) or qualified_template["snapshot_provenance"]["snapshot_path"].startswith(
            ("runs/", "/")
        ):
            errors.append(
                "QualifiedAnchor template snapshot_path must be artifact-relative"
            )
    opportunity_batch = parsed_templates.get(
        "templates/opportunity-candidates.template.json"
    )
    if isinstance(opportunity_batch, dict):
        if opportunity_batch.get("batch_scope") != "ONE_QUALIFIED_ANCHOR":
            errors.append(
                "opportunity candidate template must use ONE_QUALIFIED_ANCHOR"
            )
        if opportunity_batch.get("snapshot_path") != "qualified-anchor.json":
            errors.append(
                "opportunity candidate template snapshot_path must be sibling-relative"
            )
    monitoring = parsed_templates.get("templates/monitoring-plan.template.yaml")
    if isinstance(monitoring, dict):
        if monitoring.get("enabled") is not False:
            errors.append("monitoring plan must default enabled=false")
        if monitoring.get("external_action_status") != "NOT_AUTHORIZED":
            errors.append("monitoring plan must default external_action_status=NOT_AUTHORIZED")
        alert_policy = monitoring.get("alert_policy", {})
        if alert_policy.get("external_action_status") != "NOT_AUTHORIZED":
            errors.append("monitoring plan alert policy external_action_status must be NOT_AUTHORIZED")
        expected_never_auto = {"ADVANCE", "PILOT", "NO_GO", "SCALE"}
        top_never_auto = monitoring.get("never_auto_decisions")
        alert_never_auto = alert_policy.get("never_auto_decisions")
        if not isinstance(top_never_auto, list) or set(top_never_auto) != expected_never_auto:
            errors.append("monitoring plan never_auto_decisions must be exactly ADVANCE/PILOT/NO_GO/SCALE")
        if not isinstance(alert_never_auto, list) or set(alert_never_auto) != expected_never_auto:
            errors.append("monitoring alert policy never_auto_decisions must match the exact top-level set")
        if alert_policy.get("allowed_trigger_decisions") != ["HOLD"]:
            errors.append("monitoring plan allowed_trigger_decisions must equal [HOLD]")

    reddit = parsed_templates.get("templates/reddit-monitor-adapter.template.yaml")
    if isinstance(reddit, dict):
        subreddit_pattern = re.compile(r"^r/[A-Za-z0-9_]{2,21}$")

        def valid_subreddit_name(value: Any) -> bool:
            if not isinstance(value, str):
                return False
            rendered = PLACEHOLDER_RE.sub("aa", value)
            return subreddit_pattern.fullmatch(rendered) is not None

        must_watch = reddit.get("setup_answers", {}).get("must_watch_subreddits")
        if not isinstance(must_watch, list) or not must_watch or any(
            not valid_subreddit_name(item) for item in must_watch
        ):
            errors.append("Reddit setup_answers.must_watch_subreddits must use exact r/name syntax")
        groups = reddit.get("monitor_groups")
        if not isinstance(groups, list) or not groups:
            errors.append("Reddit adapter must contain at least one monitor_group")
        else:
            keyword_buckets = {
                "category",
                "pain_points",
                "feature_requests",
                "use_cases",
                "buying_intent",
                "competitor_keywords",
            }
            for index, group in enumerate(groups):
                if not isinstance(group, dict):
                    errors.append(f"Reddit monitor_groups[{index}] must be an object")
                    continue
                if group.get("enabled") is not False:
                    errors.append(f"Reddit monitor_groups[{index}] must default enabled=false")
                keywords = group.get("keywords")
                if not isinstance(keywords, dict) or not keyword_buckets <= set(keywords):
                    errors.append(f"Reddit monitor_groups[{index}] lacks standard keyword buckets")
                core = group.get("subreddits", {}).get("core")
                if not isinstance(core, list) or not core or any(
                    not isinstance(item, dict) or not {"name", "priority", "note"} <= set(item)
                    for item in core
                ):
                    errors.append(f"Reddit monitor_groups[{index}] core subreddit must be an object")
                for bucket_name, bucket in group.get("subreddits", {}).items():
                    if not isinstance(bucket, list):
                        continue
                    for bucket_index, item in enumerate(bucket):
                        if not isinstance(item, dict) or not valid_subreddit_name(item.get("name")):
                            errors.append(
                                f"Reddit monitor_groups[{index}].subreddits.{bucket_name}"
                                f"[{bucket_index}].name must use exact r/name syntax"
                            )
        if reddit.get("monitoring_defaults", {}).get("dedupe_across_modes") is not True:
            errors.append("Reddit adapter must enable dedupe_across_modes")
        if reddit.get("integration_metadata", {}).get("external_action_status") != "NOT_AUTHORIZED":
            errors.append("Reddit adapter external_action_status must be NOT_AUTHORIZED")

    competitor = parsed_templates.get("templates/competitor-monitor-adapter.template.yaml")
    if isinstance(competitor, dict):
        if competitor.get("enabled") is not False:
            errors.append("competitor adapter must default enabled=false")
        if competitor.get("monitor_type") != "multi-asin":
            errors.append("competitor adapter monitor_type must be multi-asin")
        asins = competitor.get("targets", {}).get("asins")
        if not isinstance(asins, list) or len(asins) < 2 or len(asins) != len(set(asins)):
            errors.append("competitor adapter must contain at least two unique ASINs")
        if competitor.get("mcp") not in {"sellersprite-mcp", "sorftime_mcp"}:
            errors.append("competitor adapter mcp is outside the downstream enum")
        cadences = competitor.get("cadences")
        if not isinstance(cadences, list) or not cadences or not set(cadences) <= {"daily", "weekly"}:
            errors.append("competitor adapter cadences must use daily/weekly")
        outputs = competitor.get("outputs")
        if not isinstance(outputs, dict) or not {"daily_doc", "weekly_doc", "snapshot_dir"} <= set(outputs):
            errors.append("competitor adapter outputs are incomplete")
        if not isinstance(competitor.get("memory"), dict):
            errors.append("competitor adapter memory must be an object")
        layers = competitor.get("analysis_layers")
        if not isinstance(layers, list) or "monitoring" not in layers or not set(layers) <= {
            "monitoring",
            "profit-model",
            "strategy-radar",
        }:
            errors.append("competitor adapter analysis_layers are invalid")
        if not isinstance(competitor.get("focus"), list) or not competitor["focus"]:
            errors.append("competitor adapter focus must be a non-empty array")
        if competitor.get("integration_metadata", {}).get("external_action_status") != "NOT_AUTHORIZED":
            errors.append("competitor adapter external_action_status must be NOT_AUTHORIZED")

    handoff = parsed_templates.get("templates/opportunity-handoff.template.json")
    if isinstance(handoff, dict):
        if handoff.get("handoff_type") != "OPPORTUNITY_ONLY":
            errors.append("downstream handoff type must be OPPORTUNITY_ONLY")
        boundary = handoff.get("boundary", {})
        if boundary.get("external_action_status") != "NOT_AUTHORIZED":
            errors.append("downstream handoff must remain NOT_AUTHORIZED")
        if boundary.get("submission_mode") != "DRY_RUN_ONLY":
            errors.append("downstream handoff must remain DRY_RUN_ONLY")
        if boundary.get("external_write_performed") is not False:
            errors.append("downstream handoff external_write_performed must be false")


def _validate_csv_files(files: Iterable[Path], errors: list[str]) -> None:
    required_columns = {
        "evidence-ledger.template.csv": {
            "opportunity_id",
            "hypothesis_id",
            "evidence_id",
            "sku_id",
            "claim_id",
            "claim_type",
            "statement",
            "evidence_level",
            "evidence_type",
            "conflict_status",
            "source_family",
            "independence_key",
            "origin_system",
            "provider_adapter",
            "observation_id",
            "stage_allocation",
            "market_evidence_eligible",
            "marketplace",
            "entity_or_query",
            "observed_at",
            "verified_at",
            "retrieved_at",
            "raw_reference",
            "locator",
            "limitations",
            "confidence",
        },
        "compatibility-matrix.template.csv": {
            "brand",
            "platform",
            "generation",
            "model",
            "size",
            "model_year",
            "region",
            "product_version",
            "real_device_tested",
            "test_status",
            "tolerance_requirement_mm",
            "measured_tolerance_mm",
            "failure_mode",
            "evidence_id",
        },
        "unit-economics.template.csv": {
            "opportunity_id",
            "evidence_id",
            "sku_id",
            "marketplace",
            "scenario",
            "record_type",
            "line_item",
            "amount_original",
            "currency_original",
            "fx_rate_to_decision",
            "fx_source",
            "fx_as_of",
            "amount_decision",
            "decision_currency",
            "formula",
            "assumption_status",
            "evidence_ids",
            "unknown_reason",
        },
        "unit-economics-summary.template.csv": {
            "opportunity_id",
            "hypothesis_id",
            "sku_id",
            "marketplace",
            "marketplace_currency",
            "sourcing_currency",
            "decision_currency",
            "scenario",
            "selling_price",
            "realized_revenue_per_unit",
            "landed_cost_per_unit",
            "variable_sales_cost_per_unit",
            "expected_ad_spend_per_unit",
            "expected_return_and_service_reserve",
            "contribution_profit_per_unit",
            "contribution_margin",
            "fixed_launch_cost",
            "operating_profit_per_unit",
            "operating_margin",
            "first_batch_cash_commitment",
            "cash_at_risk",
            "break_even_units",
            "evidence_ids",
            "unknown_costs",
            "owner",
            "review_date",
        },
    }
    for path in sorted((item for item in files if item.suffix == ".csv"), key=str):
        try:
            with path.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.reader(handle))
        except (OSError, UnicodeError, csv.Error) as exc:
            errors.append(f"invalid CSV in {path}: {exc}")
            continue
        if not rows or not rows[0]:
            errors.append(f"CSV has no header: {path}")
            continue
        width = len(rows[0])
        if any(not value for value in rows[0]) or len(set(rows[0])) != width:
            errors.append(f"CSV header has empty or duplicate columns: {path}")
        for index, row in enumerate(rows[1:], start=2):
            if len(row) != width:
                errors.append(f"CSV row width mismatch in {path} line {index}: expected {width}, got {len(row)}")
        missing = required_columns.get(path.name, set()) - set(rows[0])
        if missing:
            errors.append(f"CSV {path.name} missing required columns: {', '.join(sorted(missing))}")
        if path.name == "evidence-ledger.template.csv" and "fact_or_inference" in rows[0]:
            errors.append("evidence-ledger.template.csv must use claim_type only, not fact_or_inference")


def _without_fenced_code(text: str) -> str:
    output: list[str] = []
    fence: str | None = None
    for line in text.splitlines():
        stripped = line.lstrip()
        if fence is None and (stripped.startswith("```") or stripped.startswith("~~~")):
            fence = stripped[:3]
            continue
        if fence is not None:
            if stripped.startswith(fence):
                fence = None
            continue
        output.append(line)
    return "\n".join(output)


def _validate_markdown_links(files: Iterable[Path], errors: list[str]) -> None:
    for path in sorted((item for item in files if item.suffix == ".md"), key=str):
        try:
            text = _without_fenced_code(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError) as exc:
            errors.append(f"cannot read Markdown file {path}: {exc}")
            continue
        for raw_target in LINK_RE.findall(text):
            target = raw_target.strip()
            if target.startswith("<") and target.endswith(">"):
                target = target[1:-1]
            target = target.split(" ", 1)[0]
            if not target or target.startswith(("#", "http://", "https://", "mailto:")):
                continue
            if "{{" in target:
                continue
            local = unquote(target.split("#", 1)[0])
            if local and not (path.parent / local).exists():
                errors.append(f"broken local Markdown link in {path}: {target}")


def _scan_sensitive(files: Iterable[Path], errors: list[str]) -> None:
    private_paths = [
        re.compile(r"/Users/[A-Za-z0-9._-]+/"),
        re.compile(r"/home/[A-Za-z0-9._-]+/"),
        re.compile(r"[A-Za-z]:\\\\Users\\\\[A-Za-z0-9._-]+\\\\"),
    ]
    token_patterns = [
        re.compile(r"sk-[A-Za-z0-9_-]{20,}"),
        re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
        re.compile(r"AKIA[A-Z0-9]{16}"),
        re.compile(r"xox[baprs]-[A-Za-z0-9-]{20,}"),
    ]
    assignment = re.compile(
        r"(?i)(?:api[_-]?key|access[_-]?token|secret|password)\s*[:=]\s*[\"']?([^\s,;\"']+)"
    )
    safe_fragments = ("{{", "${", "<", "example", "placeholder", "redacted", "changeme", "null")
    for path in sorted((item for item in files if item.suffix in TEXT_SUFFIXES), key=str):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            errors.append(f"cannot scan {path}: {exc}")
            continue
        for pattern in private_paths:
            if pattern.search(text):
                errors.append(f"private absolute path found in {path}")
                break
        for pattern in token_patterns:
            if pattern.search(text):
                errors.append(f"credential-like token found in {path}")
                break
        for match in assignment.finditer(text):
            value = match.group(1).lower()
            if not any(fragment in value for fragment in safe_fragments):
                errors.append(f"credential-like assignment found in {path}")
                break


def validate(root: Path, manifest_path: Path | None = None, strict: bool = False) -> dict[str, Any]:
    root = root.resolve()
    errors: list[str] = []
    warnings: list[str] = []
    try:
        manifest_file = _find_manifest(root, manifest_path)
        manifest = _load_json(manifest_file)
        if not isinstance(manifest, dict):
            raise ValueError("suite manifest must be a JSON object")
        package = _find_package(manifest, root)
    except (OSError, UnicodeError, json.JSONDecodeError, DuplicateKeyError, ValueError) as exc:
        return {
            "ok": False,
            "root": str(root),
            "package": None,
            "version": None,
            "errors": [str(exc)],
            "warnings": warnings,
        }

    allowed, compatibility = _validate_manifest_and_files(root, manifest, package, strict, errors)
    _validate_frontmatter(root, package, errors)
    parsed = _validate_json_files(allowed, errors)
    _validate_csv_files(allowed, errors)
    _validate_markdown_links(allowed, errors)
    _scan_sensitive(allowed, errors)
    if not compatibility:
        _validate_scoring(root, parsed, errors)
        _validate_aba_discovery(root, parsed, errors)
        _validate_lingxing_adapter(root, parsed, errors)
        _validate_opportunity_handoff_schemas(root, parsed, errors)
        registry = _validate_registry(root, parsed, errors)
        _validate_templates(root, parsed, registry, errors)

    return {
        "ok": not errors,
        "root": str(root),
        "package": package.get("name"),
        "version": package.get("version"),
        "strict": strict,
        "errors": errors,
        "warnings": warnings,
    }


def _human(report: Mapping[str, Any]) -> str:
    state = "VALIDATION_OK" if report.get("ok") else "VALIDATION_FAILED"
    lines = [
        f"{state}: {report.get('package') or '-'} {report.get('version') or ''}".rstrip(),
        f"Root: {report.get('root')}",
    ]
    if report.get("errors"):
        lines.append("Errors:")
        lines.extend(f"- {item}" for item in report["errors"])
    if report.get("warnings"):
        lines.append("Warnings:")
        lines.extend(f"- {item}" for item in report["warnings"])
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="Skill package root")
    parser.add_argument("--manifest", type=Path, help="Suite manifest; defaults to the root parent")
    parser.add_argument("--strict", action="store_true", help="Reject files outside the manifest whitelist")
    parser.add_argument("--format", choices=("human", "json"), default="human")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = validate(args.root, args.manifest, args.strict)
    if args.format == "json":
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(_human(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
