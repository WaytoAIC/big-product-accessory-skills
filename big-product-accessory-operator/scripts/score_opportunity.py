#!/usr/bin/env python3
"""Recompute v3 opportunity scores and apply decision gates.

The implementation intentionally uses only the Python standard library. A
dimension contributes to score and coverage only when its rating is present
and at least one referenced evidence item reaches the required evidence level.
Missing values remain ``None`` and are never coerced to zero.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
import unicodedata
from pathlib import Path
from typing import Any, Iterable, Mapping


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONTRACT = ROOT / "contracts" / "scoring.json"
EVIDENCE_ID_RE = re.compile(r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$")
SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
GATE_STATUSES = {"PASS", "FAIL", "UNKNOWN", "NOT_APPLICABLE"}
TOP_LEVEL_FIELDS = {
    "contract_version",
    "run_id",
    "decision_scope",
    "opportunity_id",
    "hero_product",
    "context_binding",
    "marketplace",
    "currency",
    "as_of",
    "timezone",
    "owner",
    "review_date",
    "evidence",
    "cards",
    "gates",
}
HERO_PRODUCT_FIELDS = {
    "name",
    "brand",
    "model",
    "series",
    "market_type",
    "compatibility_scope",
}
EVIDENCE_FIELDS = {
    "id",
    "level",
    "claim_type",
    "evidence_type",
    "source",
    "source_family",
    "independence_key",
    "origin_system",
    "provider_adapter",
    "observation_id",
    "stage_allocation",
    "market_evidence_eligible",
    "observed_at",
    "marketplace",
    "entity_or_query",
    "claim_id",
    "claim",
    "conflict_group_id",
    "conflict_status",
    "locator",
    "citation",
    "method",
    "spec_or_batch_id",
    "time_window_end",
    "verified_at",
    "test_or_quote_id",
    "notes",
}


class DuplicateKeyError(ValueError):
    """Raised when JSON contains a duplicate object key."""


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise DuplicateKeyError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_json(path: str | Path) -> Any:
    """Load UTF-8 JSON while rejecting duplicate keys."""

    if str(path) == "-":
        text = sys.stdin.read()
        label = "stdin"
    else:
        file_path = Path(path)
        text = file_path.read_text(encoding="utf-8")
        label = str(file_path)
    try:
        return json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except (json.JSONDecodeError, DuplicateKeyError) as exc:
        raise ValueError(f"invalid JSON in {label}: {exc}") from exc


def _is_int_rating(value: Any, minimum: int, maximum: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and minimum <= value <= maximum


def _as_string_list(value: Any, path: str, errors: list[str]) -> list[str]:
    if not isinstance(value, list):
        errors.append(f"{path} must be an array")
        return []
    result: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item:
            errors.append(f"{path}[{index}] must be a non-empty string")
            continue
        if item in seen:
            errors.append(f"{path} contains duplicate reference: {item}")
            continue
        seen.add(item)
        result.append(item)
    return result


def _validate_date(value: Any, path: str, errors: list[str]) -> None:
    if not isinstance(value, str):
        errors.append(f"{path} must be an ISO date string")
        return
    try:
        dt.date.fromisoformat(value)
    except ValueError:
        errors.append(f"{path} must use YYYY-MM-DD")


def _validate_nullable_string(
    container: Mapping[str, Any], field: str, path: str, errors: list[str]
) -> None:
    if field in container and container[field] is not None and not isinstance(container[field], str):
        errors.append(f"{path}.{field} must be a string or null")


def _validate_metadata(data: Mapping[str, Any], contract: Mapping[str, Any], errors: list[str]) -> None:
    for field in sorted(set(data) - TOP_LEVEL_FIELDS):
        errors.append(f"input has unknown top-level field: {field}")
    expected_version = contract.get("contract_version")
    if data.get("contract_version") != expected_version:
        errors.append(
            f"contract_version must equal {expected_version!r}, got {data.get('contract_version')!r}"
        )

    run_id = data.get("run_id")
    if not isinstance(run_id, str) or not run_id.strip():
        errors.append("run_id must be a non-empty string")

    decision_scope = data.get("decision_scope")
    valid_scopes = contract.get("decision_policy", {}).get("scope_cards", {})
    if decision_scope not in valid_scopes:
        errors.append(f"decision_scope must be one of {', '.join(valid_scopes)}")

    opportunity_id = data.get("opportunity_id")
    if not isinstance(opportunity_id, str) or not SLUG_RE.fullmatch(opportunity_id):
        errors.append("opportunity_id must be a lowercase hyphenated slug")

    hero = data.get("hero_product")
    if not isinstance(hero, dict):
        errors.append("hero_product must be an object")
    else:
        for field in sorted(set(hero) - HERO_PRODUCT_FIELDS):
            errors.append(f"hero_product has unknown field: {field}")
        if not isinstance(hero.get("name"), str) or len(hero["name"].strip()) < 2:
            errors.append("hero_product.name must contain at least two characters")
        for field in ("brand", "model", "series"):
            _validate_nullable_string(hero, field, "hero_product", errors)
        if hero.get("market_type") not in {"AMAZON_NATIVE", "HYBRID", "EXTERNAL"}:
            errors.append(
                "hero_product.market_type must be AMAZON_NATIVE, HYBRID, or EXTERNAL"
            )
        scope = hero.get("compatibility_scope")
        if not isinstance(scope, list) or any(not isinstance(item, str) or not item for item in scope):
            errors.append("hero_product.compatibility_scope must be an array of non-empty strings")
        elif not scope:
            errors.append("hero_product.compatibility_scope must contain at least one boundary")
        elif len(scope) != len(set(scope)):
            errors.append("hero_product.compatibility_scope must contain unique values")

    context_binding = data.get("context_binding")
    if context_binding is not None:
        if not isinstance(context_binding, dict):
            errors.append("context_binding must be an object or null")
        else:
            allowed_context_fields = {
                "anchor_candidate_id",
                "model_tree_sha256",
                "selected_model_node_ids",
            }
            for field in sorted(set(context_binding) - allowed_context_fields):
                errors.append(f"context_binding has unknown field: {field}")
            anchor_candidate_id = context_binding.get("anchor_candidate_id")
            if not isinstance(anchor_candidate_id, str) or not SLUG_RE.fullmatch(
                anchor_candidate_id
            ):
                errors.append(
                    "context_binding.anchor_candidate_id must be a lowercase slug"
                )
            model_tree_sha = context_binding.get("model_tree_sha256")
            if not isinstance(model_tree_sha, str) or not re.fullmatch(
                r"[a-f0-9]{64}", model_tree_sha
            ):
                errors.append(
                    "context_binding.model_tree_sha256 must be a lowercase SHA-256"
                )
            selected_nodes = context_binding.get("selected_model_node_ids")
            if (
                not isinstance(selected_nodes, list)
                or not selected_nodes
                or any(
                    not isinstance(item, str) or not SLUG_RE.fullmatch(item)
                    for item in selected_nodes
                )
                or len(selected_nodes) != len(set(selected_nodes))
            ):
                errors.append(
                    "context_binding.selected_model_node_ids must be a non-empty "
                    "unique slug array"
                )

    marketplace = data.get("marketplace")
    if not isinstance(marketplace, str) or not re.fullmatch(r"[A-Z]{2}", marketplace):
        errors.append("marketplace must be a two-letter uppercase code")
    currency = data.get("currency")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        errors.append("currency must be a three-letter uppercase code")
    timezone = data.get("timezone")
    if not isinstance(timezone, str) or not re.fullmatch(
        r"(?:UTC|[A-Za-z_]+(?:/[A-Za-z0-9_+.-]+)+)", timezone
    ):
        errors.append("timezone must be an IANA-style timezone")
    if not isinstance(data.get("owner"), str) or not data["owner"].strip():
        errors.append("owner must be a non-empty string")
    _validate_date(data.get("as_of"), "as_of", errors)
    _validate_date(data.get("review_date"), "review_date", errors)


def _compile_prohibited_content_signatures(
    contract: Mapping[str, Any], errors: list[str]
) -> tuple[list[str], list[tuple[str, re.Pattern[str]]]]:
    policy = (
        contract.get("score_semantics", {}).get("prohibited_evidence_content")
    )
    if not isinstance(policy, dict):
        errors.append(
            "scoring contract must define score_semantics.prohibited_evidence_content"
        )
        return [], []
    if policy.get("action") != "REJECT_INPUT":
        errors.append("prohibited evidence content action must be REJECT_INPUT")
    if policy.get("scan_scope") != "ALL_STRING_FIELDS":
        errors.append(
            "prohibited evidence content scan_scope must be ALL_STRING_FIELDS"
        )
    normalization = policy.get("normalization")
    if normalization != ["NFKC", "CASEFOLD"]:
        errors.append(
            "prohibited evidence content normalization must be NFKC then CASEFOLD"
        )
        normalization = []

    raw_signatures = policy.get("signatures")
    if not isinstance(raw_signatures, list) or not raw_signatures:
        errors.append("prohibited evidence content signatures must be a non-empty array")
        return list(normalization), []

    compiled: list[tuple[str, re.Pattern[str]]] = []
    seen_ids: set[str] = set()
    for index, signature in enumerate(raw_signatures):
        path = f"score_semantics.prohibited_evidence_content.signatures[{index}]"
        if not isinstance(signature, dict):
            errors.append(f"{path} must be an object")
            continue
        signature_id = signature.get("id")
        pattern = signature.get("pattern")
        if (
            not isinstance(signature_id, str)
            or not EVIDENCE_ID_RE.fullmatch(signature_id)
        ):
            errors.append(f"{path}.id must be an alphanumeric hyphenated identifier")
            continue
        if signature_id in seen_ids:
            errors.append(f"{path}.id is duplicated: {signature_id}")
            continue
        seen_ids.add(signature_id)
        if not isinstance(pattern, str) or not pattern:
            errors.append(f"{path}.pattern must be a non-empty regular expression")
            continue
        try:
            compiled.append((signature_id, re.compile(pattern)))
        except re.error as exc:
            errors.append(f"{path}.pattern is invalid: {exc}")
    return list(normalization), compiled


def _normalize_prohibited_content(value: str, normalization: Iterable[str]) -> str:
    normalized = value
    for operation in normalization:
        if operation == "NFKC":
            normalized = unicodedata.normalize("NFKC", normalized)
        elif operation == "CASEFOLD":
            normalized = normalized.casefold()
    return normalized


def _match_prohibited_content(
    item: Mapping[str, Any],
    normalization: Iterable[str],
    signatures: Iterable[tuple[str, re.Pattern[str]]],
) -> dict[str, list[str]]:
    matches: dict[str, list[str]] = {}
    string_fields = {
        field: _normalize_prohibited_content(value, normalization)
        for field, value in item.items()
        if isinstance(value, str)
    }
    for signature_id, pattern in signatures:
        matched_fields = sorted(
            field for field, value in string_fields.items() if pattern.search(value)
        )
        if matched_fields:
            matches[signature_id] = matched_fields
    return matches


def _index_evidence(
    data: Mapping[str, Any], contract: Mapping[str, Any], errors: list[str]
) -> dict[str, dict[str, Any]]:
    raw_evidence = data.get("evidence")
    if not isinstance(raw_evidence, list):
        errors.append("evidence must be an array")
        return {}

    valid_levels = contract.get("evidence_levels", {})
    valid_types = set(contract.get("evidence_types", []))
    type_policies = contract.get("evidence_type_policies", {})
    claim_type_policies = contract.get("claim_type_policies", {})
    stage_policy = (
        contract.get("score_semantics", {}).get("observation_stage_policy", {})
    )
    prohibited_normalization, prohibited_signatures = (
        _compile_prohibited_content_signatures(contract, errors)
    )
    try:
        as_of = dt.date.fromisoformat(str(data.get("as_of")))
    except ValueError:
        as_of = None
    result: dict[str, dict[str, Any]] = {}
    observation_stages: dict[str, str] = {}
    observation_claims: set[tuple[str, str]] = set()
    for index, item in enumerate(raw_evidence):
        path = f"evidence[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{path} must be an object")
            continue
        for field in sorted(set(item) - EVIDENCE_FIELDS):
            errors.append(f"{path} has unknown field: {field}")
        evidence_id = item.get("id")
        if not isinstance(evidence_id, str) or not EVIDENCE_ID_RE.fullmatch(evidence_id):
            errors.append(f"{path}.id must be an alphanumeric hyphenated identifier")
            continue
        if evidence_id in result:
            errors.append(f"duplicate evidence id: {evidence_id}")
            continue
        prohibited_content_matches = _match_prohibited_content(
            item, prohibited_normalization, prohibited_signatures
        )
        for signature_id, fields in prohibited_content_matches.items():
            errors.append(
                f"{path} contains prohibited illustrative content signature "
                f"{signature_id!r} in fields: {', '.join(fields)}"
            )
        level = item.get("level")
        if not isinstance(level, str) or level not in valid_levels:
            errors.append(f"{path}.level must be one of {', '.join(valid_levels)}")
            level = "E0"
        evidence_type = item.get("evidence_type")
        if not isinstance(evidence_type, str) or evidence_type not in valid_types:
            errors.append(f"{path}.evidence_type must be one of {', '.join(sorted(valid_types))}")
            evidence_type = "other"
        claim_type = item.get("claim_type")
        if not isinstance(claim_type, str) or claim_type not in claim_type_policies:
            errors.append(
                f"{path}.claim_type must be one of {', '.join(claim_type_policies)}"
            )
            claim_type = "HYPOTHESIS"
        evidence_marketplace = item.get("marketplace")
        if evidence_marketplace not in {data.get("marketplace"), "GLOBAL"}:
            errors.append(
                f"{path}.marketplace must equal the opportunity marketplace or GLOBAL"
            )
        for field in (
            "source",
            "source_family",
            "independence_key",
            "claim",
            "claim_id",
            "entity_or_query",
            "origin_system",
            "provider_adapter",
            "observation_id",
        ):
            if not isinstance(item.get(field), str) or not item[field].strip():
                errors.append(f"{path}.{field} must be a non-empty string")
        stage_allocation = item.get("stage_allocation")
        if stage_allocation not in {
            "DISCOVERY_ONLY",
            "ANCHOR_ONLY",
            "ECOSYSTEM_ONLY",
            "NOT_APPLICABLE",
        }:
            errors.append(
                f"{path}.stage_allocation must be DISCOVERY_ONLY, ANCHOR_ONLY, "
                "ECOSYSTEM_ONLY, or NOT_APPLICABLE"
            )
            stage_allocation = "DISCOVERY_ONLY"
        market_evidence_eligible = item.get("market_evidence_eligible")
        if not isinstance(market_evidence_eligible, bool):
            errors.append(f"{path}.market_evidence_eligible must be boolean")
            market_evidence_eligible = False
        non_scoreable_origins = set(
            stage_policy.get("non_scoreable_origin_systems", [])
        )
        origin_system = item.get("origin_system")
        if origin_system in non_scoreable_origins:
            if market_evidence_eligible:
                errors.append(
                    f"{path}.origin_system {origin_system!r} is non-scoreable; "
                    "historical HTML and Seed Fixtures cannot enter market scoring"
                )
            market_evidence_eligible = False
        observation_id = item.get("observation_id")
        if isinstance(observation_id, str) and observation_id.strip():
            previous_stage = observation_stages.get(observation_id)
            if previous_stage is not None and previous_stage != stage_allocation:
                errors.append(
                    f"{path}.observation_id {observation_id!r} is allocated to both "
                    f"{previous_stage} and {stage_allocation}"
                )
            observation_stages.setdefault(observation_id, str(stage_allocation))
        if item.get("origin_system") == "amazon_brand_analytics_search_terms":
            if not isinstance(observation_id, str) or not observation_id.startswith("amazon_aba:"):
                errors.append(
                    f"{path}.observation_id must use the amazon_aba: canonical key "
                    "for official ABA observations"
                )
            if item.get("independence_key") != observation_id:
                errors.append(
                    f"{path}.independence_key must equal observation_id for official ABA observations"
                )
            if stage_allocation == "NOT_APPLICABLE":
                errors.append(
                    f"{path}.stage_allocation cannot be NOT_APPLICABLE for official ABA observations"
                )
        claim_id = item.get("claim_id")
        if isinstance(claim_id, str) and not EVIDENCE_ID_RE.fullmatch(claim_id):
            errors.append(f"{path}.claim_id must be an alphanumeric hyphenated identifier")
        if (
            isinstance(observation_id, str)
            and observation_id.strip()
            and isinstance(claim_id, str)
            and claim_id.strip()
        ):
            observation_claim_key = (observation_id, claim_id)
            if observation_claim_key in observation_claims:
                errors.append(
                    f"{path} duplicates observation_id + claim_id: "
                    f"{observation_id!r} / {claim_id!r}"
                )
            observation_claims.add(observation_claim_key)
        conflict_status = item.get("conflict_status")
        if conflict_status not in {"NONE", "UNRESOLVED", "RESOLVED"}:
            errors.append(f"{path}.conflict_status must be NONE, UNRESOLVED, or RESOLVED")
            conflict_status = "NONE"
        conflict_group_id = item.get("conflict_group_id")
        if conflict_group_id is not None and (
            not isinstance(conflict_group_id, str) or not conflict_group_id.strip()
        ):
            errors.append(f"{path}.conflict_group_id must be null or a non-empty string")
        if isinstance(conflict_group_id, str) and conflict_group_id.strip() and conflict_status == "NONE":
            errors.append(f"{path}.conflict_status cannot be NONE when conflict_group_id is set")
        if conflict_status in {"UNRESOLVED", "RESOLVED"} and not (
            isinstance(conflict_group_id, str) and conflict_group_id.strip()
        ):
            errors.append(
                f"{path}.conflict_group_id is required when conflict_status is {conflict_status}"
            )
        for field in (
            "locator",
            "notes",
            "spec_or_batch_id",
            "citation",
            "method",
            "test_or_quote_id",
        ):
            _validate_nullable_string(item, field, path, errors)
        _validate_date(item.get("observed_at"), f"{path}.observed_at", errors)
        if item.get("time_window_end") is not None:
            _validate_date(item.get("time_window_end"), f"{path}.time_window_end", errors)
        if item.get("verified_at") is not None:
            _validate_date(item.get("verified_at"), f"{path}.verified_at", errors)

        normalized = dict(item)
        normalized["level"] = level
        normalized["claim_type"] = claim_type
        normalized["evidence_type"] = evidence_type
        normalized["conflict_status"] = conflict_status
        normalized["stage_allocation"] = stage_allocation
        normalized["market_evidence_eligible"] = market_evidence_eligible
        normalized["prohibited_content_signatures"] = sorted(
            prohibited_content_matches
        )
        effective_rank = int(valid_levels.get(level, {}).get("rank", 0))
        downgrade_reasons: list[str] = []
        if prohibited_content_matches:
            effective_rank = 0
            downgrade_reasons.append(
                "prohibited illustrative content cannot enter scoring"
            )
        if not market_evidence_eligible:
            effective_rank = 0
            downgrade_reasons.append(
                "fixture or seed observations are not eligible for market scoring"
            )
        claim_type_cap = claim_type_policies.get(claim_type, {}).get("max_effective_level")
        if claim_type_cap in valid_levels:
            capped_rank = int(valid_levels[claim_type_cap]["rank"])
            if effective_rank > capped_rank:
                effective_rank = capped_rank
                downgrade_reasons.append(
                    f"claim type {claim_type} is capped at {claim_type_cap}"
                )
        policy = type_policies.get(evidence_type, {}) if isinstance(type_policies, dict) else {}
        max_effective_level = policy.get("max_effective_level")
        if max_effective_level in valid_levels:
            effective_rank = min(effective_rank, int(valid_levels[max_effective_level]["rank"]))
            if int(valid_levels.get(level, {}).get("rank", 0)) > effective_rank:
                downgrade_reasons.append(
                    f"evidence type {evidence_type} is capped at {max_effective_level}"
                )
        if effective_rank >= int(valid_levels.get("E2", {}).get("rank", 2)):
            locator = item.get("locator")
            if not isinstance(locator, str) or not locator.strip():
                effective_rank = min(effective_rank, 1)
                downgrade_reasons.append("E2+ evidence requires a non-empty locator")
            observed_date: dt.date | None
            time_window_end_date: dt.date | None
            verified_date: dt.date | None
            try:
                observed_date = dt.date.fromisoformat(str(item.get("observed_at")))
            except ValueError:
                observed_date = None
            try:
                time_window_end_date = (
                    dt.date.fromisoformat(str(item.get("time_window_end")))
                    if item.get("time_window_end") is not None
                    else None
                )
            except ValueError:
                time_window_end_date = None
            try:
                verified_date = (
                    dt.date.fromisoformat(str(item.get("verified_at")))
                    if item.get("verified_at") is not None
                    else None
                )
            except ValueError:
                verified_date = None
            freshness_field = policy.get("freshness_date_field")
            if freshness_field == "verified_at":
                freshness_date = verified_date
                if freshness_date is None:
                    effective_rank = min(effective_rank, 1)
                    downgrade_reasons.append(
                        "verified_at is required to establish current official specification"
                    )
            else:
                freshness_date = time_window_end_date or observed_date
            if as_of is not None:
                for date_field, date_value in (
                    ("observed_at", observed_date),
                    ("time_window_end", time_window_end_date),
                    ("verified_at", verified_date),
                ):
                    if date_value is not None and date_value > as_of:
                        effective_rank = min(effective_rank, 1)
                        downgrade_reasons.append(f"{date_field} is later than as_of")
            if as_of is not None and freshness_date is not None:
                age_days = (as_of - freshness_date).days
                max_age = policy.get("max_age_days")
                if isinstance(max_age, int) and age_days > max_age:
                    effective_rank = min(effective_rank, 1)
                    downgrade_reasons.append(f"evidence is stale: {age_days} days > {max_age}")
            if policy.get("current_spec_required"):
                spec = item.get("spec_or_batch_id")
                if not isinstance(spec, str) or not spec.strip():
                    effective_rank = min(effective_rank, 1)
                    downgrade_reasons.append("current spec_or_batch_id is required")
        if conflict_status == "UNRESOLVED" and effective_rank > 2:
            effective_rank = 2
            downgrade_reasons.append("UNRESOLVED conflict evidence is capped at E2")
        if level == "E4":
            missing_required = [
                field
                for field in policy.get("e4_required_fields", [])
                if not isinstance(item.get(field), str) or not str(item.get(field)).strip()
            ]
            any_of = policy.get("e4_any_of_fields", [])
            any_of_ok = any(
                isinstance(item.get(field), str) and str(item.get(field)).strip() for field in any_of
            )
            if missing_required or (any_of and not any_of_ok):
                effective_rank = min(effective_rank, 3)
                if missing_required:
                    downgrade_reasons.append("E4 missing fields: " + ", ".join(missing_required))
                if any_of and not any_of_ok:
                    downgrade_reasons.append("E4 requires one of: " + ", ".join(any_of))
        if effective_rank == 3:
            effective_rank = 2
            downgrade_reasons.append("a single evidence record cannot be effective E3; E3 requires composite qualification")
        rank_to_level = {
            int(definition["rank"]): name for name, definition in valid_levels.items()
        }
        normalized["reported_level"] = level
        normalized["effective_level"] = rank_to_level.get(effective_rank, "E0")
        normalized["effective_level_reasons"] = downgrade_reasons
        result[evidence_id] = normalized
    return result


def _highest_level(
    refs: Iterable[str],
    evidence: Mapping[str, Mapping[str, Any]],
    level_ranks: Mapping[str, int],
    allowed_types: set[str] | None = None,
) -> tuple[str | None, int]:
    highest_name: str | None = None
    highest_rank = -1
    for ref in refs:
        item = evidence.get(ref)
        if item is None:
            continue
        if allowed_types is not None and item.get("evidence_type") not in allowed_types:
            continue
        level = item.get("effective_level", item.get("level"))
        rank = level_ranks.get(str(level), -1)
        if rank > highest_rank:
            highest_name = str(level)
            highest_rank = rank
    return highest_name, highest_rank


def _matching_refs(
    refs: Iterable[str], evidence: Mapping[str, Mapping[str, Any]], allowed_types: set[str]
) -> list[str]:
    return [
        ref
        for ref in refs
        if ref in evidence and evidence[ref].get("evidence_type") in allowed_types
    ]


def _stage_eligible_refs(
    refs: Iterable[str],
    evidence: Mapping[str, Mapping[str, Any]],
    card_name: str,
    contract: Mapping[str, Any],
) -> tuple[list[str], list[str]]:
    """Return refs eligible for a card and refs excluded by discovery-stage policy."""

    policy = contract.get("score_semantics", {}).get("observation_stage_policy", {})
    aba_origin = policy.get("aba_origin_system")
    allowed_by_card = policy.get("allowed_by_card", {})
    allowed_stages = set(allowed_by_card.get(card_name, []))
    never_score = set(policy.get("never_score", []))
    eligible: list[str] = []
    excluded: list[str] = []
    for ref in refs:
        item = evidence.get(ref)
        if item is None:
            continue
        if item.get("market_evidence_eligible") is False:
            excluded.append(ref)
            continue
        stage = item.get("stage_allocation")
        if stage in never_score:
            excluded.append(ref)
            continue
        if item.get("origin_system") == aba_origin and stage not in allowed_stages:
            excluded.append(ref)
            continue
        eligible.append(ref)
    return eligible, excluded


def _dimension_evidence_qualification(
    refs: Iterable[str],
    evidence: Mapping[str, Mapping[str, Any]],
    allowed_types: set[str],
    required_level: str,
    level_ranks: Mapping[str, int],
    composite_contract: Mapping[str, Any],
) -> tuple[bool, str | None, int]:
    """Return qualification, displayed level, and independent supporting count.

    E3 dimension coverage is composite: at least two matching records at E2+
    with distinct independence keys that support the same atomic claim. A
    single record self-labelled E3/E4, records for different claims, and
    unresolved conflict records do not satisfy this cross-source requirement.
    E4 execution evidence remains a direct one-record gate and is evaluated by
    the normal rank rule.
    """

    matching = _matching_refs(refs, evidence, allowed_types)
    if required_level == "E3":
        independent_by_claim: dict[str, dict[str, str]] = {}
        minimum_level = str(composite_contract.get("minimum_each_level", "E2"))
        distinct_by = str(composite_contract.get("distinct_by", "independence_key"))
        same_claim_by = str(composite_contract.get("same_claim_by", "claim_id"))
        excluded_conflicts = set(composite_contract.get("exclude_conflict_statuses", []))
        minimum_records = int(composite_contract.get("minimum_records", 2))
        for ref in matching:
            item = evidence[ref]
            if item.get("conflict_status") in excluded_conflicts:
                continue
            effective_level = item.get("effective_level", item.get("level"))
            if level_ranks.get(str(effective_level), -1) < level_ranks[minimum_level]:
                continue
            key = str(item.get(distinct_by, ""))
            claim_key = str(item.get(same_claim_by, ""))
            if key and claim_key:
                independent_by_claim.setdefault(claim_key, {}).setdefault(key, ref)
        count = max((len(items) for items in independent_by_claim.values()), default=0)
        return (
            count >= minimum_records,
            "E3" if count >= minimum_records else None,
            count,
        )
    highest_level, highest_rank = _highest_level(matching, evidence, level_ranks, allowed_types)
    return highest_rank >= level_ranks[required_level], highest_level, len(matching)


def _required_evidence_level(
    dimension_contract: Mapping[str, Any], rating: int, contract: Mapping[str, Any]
) -> str:
    base = str(dimension_contract["min_evidence_level"])
    rating_rules = contract.get("score_semantics", {}).get("rating_min_evidence_level", {})
    rating_level = rating_rules.get(str(rating), "DIMENSION_MIN")
    if rating_level == "DIMENSION_MIN":
        return base
    levels = contract["evidence_levels"]
    if levels[str(rating_level)]["rank"] > levels[base]["rank"]:
        return str(rating_level)
    return base


def _score_cards(
    data: Mapping[str, Any],
    contract: Mapping[str, Any],
    evidence: Mapping[str, Mapping[str, Any]],
    errors: list[str],
    warnings: list[str],
) -> dict[str, Any]:
    cards_input = data.get("cards")
    if not isinstance(cards_input, dict):
        errors.append("cards must be an object")
        cards_input = {}
    for name in sorted(set(cards_input) - set(contract.get("cards", {}))):
        errors.append(f"cards has unknown card: {name}")

    scale = contract["scale"]
    minimum = int(scale["min"])
    maximum = int(scale["max"])
    round_digits = int(contract["score_semantics"].get("round_digits", 2))
    level_ranks = {
        name: int(definition["rank"]) for name, definition in contract["evidence_levels"].items()
    }
    results: dict[str, Any] = {}
    evidence_card_usage: dict[str, set[str]] = {}

    for card_name, card_contract in contract["cards"].items():
        card_path = f"cards.{card_name}"
        raw_card = cards_input.get(card_name)
        if not isinstance(raw_card, dict):
            errors.append(f"{card_path} must be an object")
            raw_card = {}
        for field in sorted(set(raw_card) - {"dimensions"}):
            errors.append(f"{card_path} has unknown field: {field}")
        raw_dimensions = raw_card.get("dimensions")
        if not isinstance(raw_dimensions, dict):
            errors.append(f"{card_path}.dimensions must be an object")
            raw_dimensions = {}

        expected_dimensions = card_contract["dimensions"]
        unknown = sorted(set(raw_dimensions) - set(expected_dimensions))
        for name in unknown:
            errors.append(f"{card_path}.dimensions has unknown dimension: {name}")

        covered_weight = 0.0
        covered_points = 0.0
        dimension_results: dict[str, Any] = {}
        evidence_dimension_usage: dict[str, str] = {}
        for dimension_name, dimension_contract in expected_dimensions.items():
            path = f"{card_path}.dimensions.{dimension_name}"
            raw_dimension = raw_dimensions.get(dimension_name)
            if not isinstance(raw_dimension, dict):
                errors.append(f"{path} must be present as an object; use value: null when unknown")
                raw_dimension = {"value": None, "evidence_refs": []}
            for field in sorted(set(raw_dimension) - {"value", "evidence_refs", "notes"}):
                errors.append(f"{path} has unknown field: {field}")
            for required_field in ("value", "evidence_refs"):
                if required_field not in raw_dimension:
                    errors.append(f"{path} missing required field: {required_field}")
            _validate_nullable_string(raw_dimension, "notes", path, errors)

            value = raw_dimension.get("value")
            refs = _as_string_list(raw_dimension.get("evidence_refs", []), f"{path}.evidence_refs", errors)
            for ref in refs:
                if ref not in evidence:
                    errors.append(f"{path}.evidence_refs references unknown evidence id: {ref}")
                previous_dimension = evidence_dimension_usage.get(ref)
                if previous_dimension is not None and previous_dimension != dimension_name:
                    errors.append(
                        f"{path}.evidence_refs reuses {ref} already referenced by "
                        f"{card_path}.dimensions.{previous_dimension}; one atomic evidence record "
                        "cannot score multiple dimensions in the same card"
                    )
                else:
                    evidence_dimension_usage[ref] = dimension_name
            weight = float(dimension_contract["weight"])
            status = "MISSING"
            required_level: str | None = None
            highest_level: str | None = None
            achieved_level: str | None = None
            qualification_basis: str | None = None
            independent_count = 0
            contribution: float | None = None
            matching_refs: list[str] = []
            stage_excluded_refs: list[str] = []

            if value is None:
                if refs:
                    warnings.append(f"{path} has evidence refs but value is null; refs are not scored")
            elif not _is_int_rating(value, minimum, maximum):
                errors.append(f"{path}.value must be null or an integer from {minimum} to {maximum}")
                status = "INVALID"
            else:
                required_level = _required_evidence_level(dimension_contract, int(value), contract)
                allowed_types = set(dimension_contract.get("allowed_evidence_types", []))
                typed_refs = _matching_refs(refs, evidence, allowed_types)
                matching_refs, stage_excluded_refs = _stage_eligible_refs(
                    typed_refs, evidence, card_name, contract
                )
                if stage_excluded_refs:
                    warnings.append(
                        f"{path} excludes stage-ineligible or fixture evidence: "
                        + ", ".join(stage_excluded_refs)
                    )
                for ref in matching_refs:
                    evidence_card_usage.setdefault(ref, set()).add(card_name)
                if (
                    card_name == "anchor"
                    and dimension_name == "demand"
                    and data.get("hero_product", {}).get("market_type") == "EXTERNAL"
                    and not any(
                        evidence.get(ref, {}).get("evidence_type") == "installed_base"
                        for ref in matching_refs
                    )
                ):
                    matching_refs = []
                    warnings.append(
                        f"{path} excludes demand evidence: EXTERNAL anchors require "
                        "installed_base evidence"
                    )
                evidence_qualified, achieved_level, independent_count = _dimension_evidence_qualification(
                    matching_refs,
                    evidence,
                    allowed_types,
                    required_level,
                    level_ranks,
                    contract["score_semantics"].get("e3_composite_requirement", {}),
                )
                qualification_basis = "COMPOSITE" if required_level == "E3" else "DIRECT"
                highest_level, _ = _highest_level(matching_refs, evidence, level_ranks, allowed_types)
                if refs and evidence_qualified:
                    status = "COVERED"
                    contribution = float(value) / maximum * weight
                    covered_points += contribution
                    covered_weight += weight
                else:
                    status = "INSUFFICIENT_EVIDENCE"
                    warnings.append(
                        f"{path} rating {value} is excluded: requires {required_level}, "
                        f"highest matching evidence is {highest_level or 'none'}; "
                        f"allowed types are {', '.join(sorted(allowed_types))}"
                    )

            dimension_results[dimension_name] = {
                "value": value,
                "weight": weight,
                "status": status,
                "required_evidence_level": required_level,
                "highest_evidence_level": highest_level,
                "achieved_evidence_level": achieved_level,
                "qualification_basis": qualification_basis,
                "independent_evidence_count": independent_count,
                "evidence_refs": refs,
                "matching_evidence_refs": matching_refs if value is not None else [],
                "stage_excluded_evidence_refs": (
                    stage_excluded_refs if value is not None else []
                ),
                "weighted_points": None if contribution is None else round(contribution, round_digits),
            }

        total_weight = float(card_contract["total_weight"])
        coverage = covered_weight / total_weight * 100 if total_weight else 0.0
        score = covered_points / covered_weight * 100 if covered_weight else None
        required_dimensions = list(card_contract.get("required_dimensions", []))
        uncovered_required_dimensions = [
            name
            for name in required_dimensions
            if dimension_results.get(name, {}).get("status") != "COVERED"
        ]
        results[card_name] = {
            "score": None if score is None else round(score, round_digits),
            "coverage": round(coverage, round_digits),
            "raw_score": score,
            "raw_coverage": coverage,
            "covered_weight": round(covered_weight, round_digits),
            "total_weight": round(total_weight, round_digits),
            "market_gate": card_contract["market_gate"],
            "required_dimensions": required_dimensions,
            "uncovered_required_dimensions": uncovered_required_dimensions,
            "dimensions": dimension_results,
        }
    if contract.get("score_semantics", {}).get("cross_card_evidence_reuse_policy") == "ALLOWED_WITH_WARNING":
        for evidence_id, card_names in sorted(evidence_card_usage.items()):
            if len(card_names) > 1:
                warnings.append(
                    f"evidence {evidence_id} is reused across cards "
                    f"{', '.join(sorted(card_names))}; verify that its one atomic claim is relevant to each use"
                )
    return results


def _gate_refs(
    gate: Mapping[str, Any],
    path: str,
    evidence: Mapping[str, Mapping[str, Any]],
    errors: list[str],
) -> list[str]:
    refs = _as_string_list(gate.get("evidence_refs", []), f"{path}.evidence_refs", errors)
    for ref in refs:
        if ref not in evidence:
            errors.append(f"{path}.evidence_refs references unknown evidence id: {ref}")
    return refs


def _evaluate_gates(
    data: Mapping[str, Any],
    contract: Mapping[str, Any],
    evidence: Mapping[str, Mapping[str, Any]],
    errors: list[str],
    warnings: list[str],
    decision_scope: str,
) -> dict[str, Any]:
    raw_gates = data.get("gates")
    if not isinstance(raw_gates, dict):
        errors.append("gates must be an object")
        raw_gates = {}
    for field in sorted(set(raw_gates) - {"hard_vetoes", "conditional_holds", "execution"}):
        errors.append(f"gates has unknown field: {field}")
    level_ranks = {
        name: int(definition["rank"]) for name, definition in contract["evidence_levels"].items()
    }
    gate_definitions = contract["decision_policy"].get("gate_definitions", {})

    def evaluate_list(name: str) -> list[dict[str, Any]]:
        raw_items = raw_gates.get(name)
        if not isinstance(raw_items, list):
            errors.append(f"gates.{name} must be an array")
            return []
        results: list[dict[str, Any]] = []
        seen_codes: set[str] = set()
        expected_class = "HARD_VETO" if name == "hard_vetoes" else "CONDITIONAL_HOLD"
        class_definitions = {
            code: definition
            for code, definition in gate_definitions.items()
            if isinstance(definition, dict) and definition.get("gate_class") == expected_class
        }
        registered_codes = set(gate_definitions)
        applicable_definitions = {
            code: definition
            for code, definition in class_definitions.items()
            if decision_scope in definition.get("applicable_scopes", [])
        }
        for index, raw_item in enumerate(raw_items):
            path = f"gates.{name}[{index}]"
            if not isinstance(raw_item, dict):
                errors.append(f"{path} must be an object")
                continue
            for field in sorted(set(raw_item) - {"code", "status", "evidence_refs", "notes"}):
                errors.append(f"{path} has unknown field: {field}")
            for required_field in ("code", "status", "evidence_refs"):
                if required_field not in raw_item:
                    errors.append(f"{path} missing required field: {required_field}")
            code = raw_item.get("code")
            if not isinstance(code, str) or not re.fullmatch(r"[A-Z][A-Z0-9_]+", code):
                errors.append(f"{path}.code must be an uppercase underscore identifier")
                code = f"INVALID_{index}"
            if code in seen_codes:
                errors.append(f"{path}.code is duplicated: {code}")
            seen_codes.add(code)
            if code not in registered_codes:
                errors.append(f"{path}.code is not registered in scoring contract: {code}")
                definition: Mapping[str, Any] = {}
            else:
                definition = gate_definitions[code]
                if definition.get("gate_class") != expected_class:
                    errors.append(
                        f"{path}.code belongs to {definition.get('gate_class')}, not {expected_class}"
                    )
            status = raw_item.get("status")
            if status not in GATE_STATUSES:
                errors.append(f"{path}.status must be one of {', '.join(sorted(GATE_STATUSES))}")
                status = "UNKNOWN"
            refs = _gate_refs(raw_item, path, evidence, errors)
            notes = raw_item.get("notes")
            _validate_nullable_string(raw_item, "notes", path, errors)
            if status == "NOT_APPLICABLE" and (not isinstance(notes, str) or not notes.strip()):
                errors.append(f"{path}.notes must explain NOT_APPLICABLE")
            applicable = decision_scope in definition.get("applicable_scopes", [])
            allowed_types = set(definition.get("allowed_evidence_types", []))
            typed_refs = _matching_refs(refs, evidence, allowed_types)
            matching_refs, stage_excluded_refs = _stage_eligible_refs(
                typed_refs, evidence, decision_scope, contract
            )
            if stage_excluded_refs:
                warnings.append(
                    f"{path} excludes stage-ineligible or fixture evidence: "
                    + ", ".join(stage_excluded_refs)
                )
            unresolved_gate_refs = sorted(
                ref
                for ref in matching_refs
                if evidence.get(ref, {}).get("conflict_status") == "UNRESOLVED"
            )
            highest_level, highest_rank = _highest_level(
                matching_refs, evidence, level_ranks, allowed_types
            )
            required_level = str(definition.get("min_evidence_level", "E2"))
            evidence_sufficient = highest_rank >= level_ranks.get(required_level, 2)
            effective_status = status if applicable else "OUT_OF_SCOPE"
            if applicable and status == "PASS" and not evidence_sufficient:
                effective_status = "UNKNOWN"
                warnings.append(
                    f"{path} PASS is treated as UNKNOWN: requires {required_level} evidence"
                )
            elif applicable and status == "FAIL" and not evidence_sufficient:
                effective_status = "UNKNOWN"
                warnings.append(f"{path} FAIL is treated as UNKNOWN: requires {required_level} evidence")
            if applicable and status in {"PASS", "FAIL"} and unresolved_gate_refs:
                effective_status = "UNKNOWN"
                warnings.append(
                    f"{path} {status} is treated as UNKNOWN because it references unresolved "
                    f"conflict evidence: {', '.join(unresolved_gate_refs)}"
                )
            if applicable and status == "NOT_APPLICABLE" and not definition.get(
                "allow_not_applicable", False
            ):
                effective_status = "UNKNOWN"
                warnings.append(f"{path} NOT_APPLICABLE is not allowed for this gate code")
            results.append(
                {
                    "code": code,
                    "gate_class": definition.get("gate_class"),
                    "applicable": applicable,
                    "applicable_scopes": definition.get("applicable_scopes", []),
                    "status": status,
                    "effective_status": effective_status,
                    "required_evidence_level": required_level,
                    "evidence_refs": refs,
                    "matching_evidence_refs": matching_refs,
                    "stage_excluded_evidence_refs": stage_excluded_refs,
                    "unresolved_conflict_evidence_refs": unresolved_gate_refs,
                    "allowed_evidence_types": sorted(allowed_types),
                    "highest_evidence_level": highest_level,
                }
            )
        for missing_code in sorted(set(applicable_definitions) - seen_codes):
            definition = applicable_definitions[missing_code]
            warnings.append(
                f"gates.{name} is missing {missing_code}; synthesized as UNKNOWN for "
                f"{decision_scope} scope"
            )
            results.append(
                {
                    "code": missing_code,
                    "gate_class": expected_class,
                    "applicable": True,
                    "applicable_scopes": definition.get("applicable_scopes", []),
                    "status": "UNKNOWN",
                    "effective_status": "UNKNOWN",
                    "required_evidence_level": definition.get("min_evidence_level"),
                    "evidence_refs": [],
                    "matching_evidence_refs": [],
                    "stage_excluded_evidence_refs": [],
                    "unresolved_conflict_evidence_refs": [],
                    "allowed_evidence_types": sorted(
                        definition.get("allowed_evidence_types", [])
                    ),
                    "highest_evidence_level": None,
                    "synthesized": True,
                }
            )
        return results

    execution_contract = contract["decision_policy"]["execution_gates"]
    raw_execution = raw_gates.get("execution")
    if not isinstance(raw_execution, dict):
        errors.append("gates.execution must be an object")
        raw_execution = {}
    unknown_execution = sorted(set(raw_execution) - set(execution_contract))
    for name in unknown_execution:
        errors.append(f"gates.execution has unknown gate: {name}")

    execution_results: dict[str, Any] = {}
    required_count = len(execution_contract)
    for gate_name, gate_contract in execution_contract.items():
        path = f"gates.execution.{gate_name}"
        raw_gate = raw_execution.get(gate_name)
        if not isinstance(raw_gate, dict):
            errors.append(f"{path} must be present as an object")
            raw_gate = {"code": gate_name.upper(), "status": "UNKNOWN", "evidence_refs": []}
        for field in sorted(set(raw_gate) - {"status", "evidence_refs", "notes"}):
            errors.append(f"{path} has unknown field: {field}")
        for required_field in ("status", "evidence_refs"):
            if required_field not in raw_gate:
                errors.append(f"{path} missing required field: {required_field}")
        status = raw_gate.get("status")
        if status not in GATE_STATUSES:
            errors.append(f"{path}.status must be one of {', '.join(sorted(GATE_STATUSES))}")
            status = "UNKNOWN"
        refs = _gate_refs(raw_gate, path, evidence, errors)
        notes = raw_gate.get("notes")
        _validate_nullable_string(raw_gate, "notes", path, errors)
        if status == "NOT_APPLICABLE" and (not isinstance(notes, str) or not notes.strip()):
            errors.append(f"{path}.notes must explain NOT_APPLICABLE")
        allowed_types = set(gate_contract.get("allowed_evidence_types", []))
        typed_refs = _matching_refs(refs, evidence, allowed_types)
        matching_refs, stage_excluded_refs = _stage_eligible_refs(
            typed_refs, evidence, "sku", contract
        )
        if stage_excluded_refs:
            warnings.append(
                f"{path} excludes stage-ineligible or fixture evidence: "
                + ", ".join(stage_excluded_refs)
            )
        highest_level, highest_rank = _highest_level(
            matching_refs, evidence, level_ranks, allowed_types
        )
        required_level = str(gate_contract["min_evidence_level"])
        evidence_sufficient = highest_rank >= level_ranks[required_level]
        applicable = decision_scope == "sku"
        effective_status = status if applicable else "OUT_OF_SCOPE"
        if applicable and status == "NOT_APPLICABLE":
            effective_status = "UNKNOWN"
            warnings.append(f"{path} NOT_APPLICABLE cannot clear a required execution gate")
        if applicable and status == "PASS" and not evidence_sufficient:
            effective_status = "UNKNOWN"
            warnings.append(f"{path} PASS is treated as UNKNOWN: requires {required_level} evidence")
        elif applicable and status == "FAIL" and not evidence_sufficient:
            effective_status = "UNKNOWN"
            warnings.append(f"{path} FAIL is treated as UNKNOWN: requires {required_level} evidence")
        execution_results[gate_name] = {
            "applicable": applicable,
            "status": status,
            "effective_status": effective_status,
            "required_evidence_level": required_level,
            "highest_evidence_level": highest_level,
            "evidence_refs": refs,
            "matching_evidence_refs": matching_refs,
            "stage_excluded_evidence_refs": stage_excluded_refs,
            "allowed_evidence_types": sorted(allowed_types),
        }

    hard_results = evaluate_list("hard_vetoes")
    conditional_results = evaluate_list("conditional_holds")
    gate_uses: list[tuple[str, dict[str, Any]]] = []
    gate_uses.extend(
        (f"HARD_VETO:{item['code']}", item)
        for item in hard_results
        if item.get("applicable")
    )
    gate_uses.extend(
        (f"CONDITIONAL_HOLD:{item['code']}", item)
        for item in conditional_results
        if item.get("applicable")
    )
    gate_uses.extend(
        (f"EXECUTION:{name}", item)
        for name, item in execution_results.items()
        if item.get("applicable")
    )
    usage_by_ref: dict[str, list[tuple[str, dict[str, Any]]]] = {}
    for gate_id, gate in gate_uses:
        stage_excluded = set(gate.get("stage_excluded_evidence_refs", []))
        for ref in gate.get("evidence_refs", []):
            if ref in stage_excluded:
                continue
            usage_by_ref.setdefault(ref, []).append((gate_id, gate))
    for evidence_id, uses in sorted(usage_by_ref.items()):
        distinct_gate_ids = sorted({gate_id for gate_id, _ in uses})
        if len(distinct_gate_ids) < 2:
            continue
        for _, gate in uses:
            gate["effective_status"] = "UNKNOWN"
            gate.setdefault("ambiguous_reused_evidence_refs", []).append(evidence_id)
        warnings.append(
            f"evidence {evidence_id} is cited by multiple applicable gates "
            f"{', '.join(distinct_gate_ids)}; every affected gate is treated as UNKNOWN"
        )

    required_pass_count = sum(
        1 for item in execution_results.values() if item["effective_status"] == "PASS"
    )
    return {
        "hard_vetoes": hard_results,
        "conditional_holds": conditional_results,
        "execution": execution_results,
        "execution_required_count": required_count,
        "execution_pass_count": required_pass_count,
        "execution_all_required_pass": required_count > 0 and required_count == required_pass_count,
    }


def _unresolved_conflicts_in_scope(
    cards: Mapping[str, Any],
    gates: Mapping[str, Any],
    evidence: Mapping[str, Mapping[str, Any]],
    contract: Mapping[str, Any],
    decision_scope: str,
) -> list[str]:
    """Return unresolved-conflict evidence referenced by the active decision scope."""

    referenced: set[str] = set()
    for card_name in contract["decision_policy"]["scope_cards"].get(decision_scope, []):
        for dimension in cards.get(card_name, {}).get("dimensions", {}).values():
            referenced.update(dimension.get("matching_evidence_refs", []))
    for gate_class in ("hard_vetoes", "conditional_holds"):
        for gate in gates.get(gate_class, []):
            if gate.get("applicable"):
                referenced.update(gate.get("matching_evidence_refs", []))
    if decision_scope == "sku":
        for gate in gates.get("execution", {}).values():
            referenced.update(gate.get("matching_evidence_refs", []))
    return sorted(
        evidence_id
        for evidence_id in referenced
        if evidence.get(evidence_id, {}).get("conflict_status") == "UNRESOLVED"
    )


def _decide(
    cards: Mapping[str, Any],
    gates: Mapping[str, Any],
    contract: Mapping[str, Any],
    decision_scope: str,
    compatibility_scope_resolved: bool,
    unresolved_conflict_refs: list[str],
) -> tuple[str, list[str]]:
    policy = contract["decision_policy"]
    reasons: list[str] = []

    hard_failures = [item["code"] for item in gates["hard_vetoes"] if item["effective_status"] == "FAIL"]
    if hard_failures:
        reasons.append("hard veto failed: " + ", ".join(hard_failures))
        return str(policy["hard_veto_status"]), reasons

    if unresolved_conflict_refs:
        reasons.append(
            "unresolved conflicting evidence is referenced in the active scope: "
            + ", ".join(unresolved_conflict_refs)
        )
        return "HOLD", reasons

    hard_unknown = [
        item["code"] for item in gates["hard_vetoes"] if item["effective_status"] == "UNKNOWN"
    ]
    if hard_unknown:
        reasons.append("hard veto unresolved: " + ", ".join(hard_unknown))
        return str(policy["conditional_hold_status"]), reasons

    conditional_hold = [
        item["code"]
        for item in gates["conditional_holds"]
        if item["effective_status"] in {"FAIL", "UNKNOWN"}
    ]
    if conditional_hold:
        reasons.append("conditional gate unresolved or failed: " + ", ".join(conditional_hold))
        return str(policy["conditional_hold_status"]), reasons

    required_dimension_blocks: list[str] = []
    for card_name in policy["scope_cards"][decision_scope]:
        missing = cards[card_name].get("uncovered_required_dimensions", [])
        if missing:
            required_dimension_blocks.append(f"{card_name}: {', '.join(missing)}")
    if required_dimension_blocks:
        reasons.append(
            "required dimensions are not COVERED: " + "; ".join(required_dimension_blocks)
        )
        return "HOLD", reasons

    if not compatibility_scope_resolved:
        reasons.append("hero_product.compatibility_scope is empty or still marked UNKNOWN")
        return "HOLD", reasons

    no_go_cards: list[str] = []
    hold_cards: list[str] = []
    applicable_cards = policy["scope_cards"][decision_scope]
    for card_name in applicable_cards:
        card_result = cards[card_name]
        gate = card_result["market_gate"]
        score = card_result["raw_score"]
        coverage = card_result["raw_coverage"]
        if coverage < float(gate["min_coverage"]):
            hold_cards.append(
                f"{card_name} coverage {coverage:.6f} < {float(gate['min_coverage']):.6f}"
            )
            continue
        if score is None:
            hold_cards.append(f"{card_name} score unavailable")
        elif score < float(gate["no_go_below"]):
            no_go_cards.append(
                f"{card_name} score {score:.6f} < {float(gate['no_go_below']):.6f}"
            )
        elif score < float(gate["advance_at"]):
            hold_cards.append(
                f"{card_name} score {score:.6f} < {float(gate['advance_at']):.6f}"
            )

    if no_go_cards:
        reasons.extend(no_go_cards)
        return "NO_GO", reasons
    if hold_cards:
        reasons.extend(hold_cards)
        return "HOLD", reasons

    if decision_scope != "sku":
        reasons.append(f"{decision_scope} scope market gates passed; advance to the next scope")
        return str(policy["market_pass_execution_incomplete_status"]), reasons

    sku_result = cards["sku"]
    sku_gate = sku_result["market_gate"]
    pilot_score_ok = (
        sku_result["raw_score"] is not None
        and sku_result["raw_score"] >= float(sku_gate["pilot_at"])
    )
    pilot_coverage_ok = sku_result["raw_coverage"] >= float(sku_gate["pilot_min_coverage"])
    execution_ok = bool(gates["execution_all_required_pass"])
    if execution_ok and pilot_score_ok and pilot_coverage_ok:
        reasons.append("all market, SKU pilot, and four required execution gates passed")
        return str(policy["all_execution_gates_pass_status"]), reasons

    failed_execution = [
        name for name, item in gates["execution"].items() if item["effective_status"] == "FAIL"
    ]
    if failed_execution:
        reasons.append("execution gate failed: " + ", ".join(failed_execution))
        return "HOLD", reasons

    if not execution_ok:
        reasons.append("market gates passed; execution validation is incomplete")
    if not pilot_score_ok:
        reasons.append(
            f"SKU pilot score requires {float(sku_gate['pilot_at']):.2f}, got {sku_result['score']}"
        )
    if not pilot_coverage_ok:
        reasons.append(
            f"SKU pilot coverage requires {float(sku_gate['pilot_min_coverage']):.2f}, "
            f"got {sku_result['coverage']:.2f}"
        )
    return str(policy["market_pass_execution_incomplete_status"]), reasons


def evaluate(data: Mapping[str, Any], contract: Mapping[str, Any]) -> dict[str, Any]:
    """Validate, score, and decide an opportunity input."""

    errors: list[str] = []
    warnings: list[str] = []
    if not isinstance(data, dict):
        return {"ok": False, "decision": None, "errors": ["input must be a JSON object"], "warnings": []}
    if not isinstance(contract, dict):
        return {"ok": False, "decision": None, "errors": ["scoring contract must be an object"], "warnings": []}

    _validate_metadata(data, contract, errors)
    evidence = _index_evidence(data, contract, errors)
    cards = _score_cards(data, contract, evidence, errors, warnings)
    decision_scope = data.get("decision_scope")
    gates = _evaluate_gates(
        data,
        contract,
        evidence,
        errors,
        warnings,
        decision_scope if isinstance(decision_scope, str) else "anchor",
    )
    active_scope = decision_scope if isinstance(decision_scope, str) else "anchor"
    unresolved_conflict_refs = _unresolved_conflicts_in_scope(
        cards, gates, evidence, contract, active_scope
    )
    if errors:
        decision = None
        reasons: list[str] = []
    else:
        compatibility_scope = data.get("hero_product", {}).get("compatibility_scope", [])
        compatibility_scope_resolved = bool(compatibility_scope) and not any(
            isinstance(item, str) and item.strip().upper().startswith("UNKNOWN")
            for item in compatibility_scope
        )
        decision, reasons = _decide(
            cards,
            gates,
            contract,
            str(decision_scope),
            compatibility_scope_resolved,
            unresolved_conflict_refs,
        )
    if unresolved_conflict_refs:
        if decision == "HOLD":
            warnings.append(
                "active-scope references include UNRESOLVED conflict evidence; decision is forced to HOLD: "
                + ", ".join(unresolved_conflict_refs)
            )
        else:
            warnings.append(
                "active-scope references include UNRESOLVED conflict evidence: "
                + ", ".join(unresolved_conflict_refs)
                + f"; final decision is {decision or 'INVALID'} after decision precedence"
            )

    return {
        "ok": not errors,
        "contract_version": contract.get("contract_version"),
        "run_id": data.get("run_id"),
        "opportunity_id": data.get("opportunity_id"),
        "decision_scope": data.get("decision_scope"),
        "decision": decision,
        "scale_requires_manual_decision": True,
        "cards": cards,
        "evidence_effective_levels": {
            evidence_id: {
                "reported_level": item.get("reported_level"),
                "effective_level": item.get("effective_level"),
                "evidence_type": item.get("evidence_type"),
                "claim_type": item.get("claim_type"),
                "marketplace": item.get("marketplace"),
                "entity_or_query": item.get("entity_or_query"),
                "claim_id": item.get("claim_id"),
                "source_family": item.get("source_family"),
                "independence_key": item.get("independence_key"),
                "origin_system": item.get("origin_system"),
                "provider_adapter": item.get("provider_adapter"),
                "observation_id": item.get("observation_id"),
                "stage_allocation": item.get("stage_allocation"),
                "market_evidence_eligible": item.get("market_evidence_eligible"),
                "prohibited_content_signatures": item.get(
                    "prohibited_content_signatures", []
                ),
                "conflict_group_id": item.get("conflict_group_id"),
                "conflict_status": item.get("conflict_status"),
                "downgrade_reasons": item.get("effective_level_reasons", []),
            }
            for evidence_id, item in evidence.items()
        },
        "gates": gates,
        "unresolved_conflict_evidence_refs": unresolved_conflict_refs,
        "unresolved_conflicts": [
            {
                "evidence_id": evidence_id,
                "conflict_group_id": evidence[evidence_id].get("conflict_group_id"),
                "claim_id": evidence[evidence_id].get("claim_id"),
            }
            for evidence_id in unresolved_conflict_refs
        ],
        "reasons": reasons,
        "warnings": warnings,
        "errors": errors,
    }


def _format_human(result: Mapping[str, Any]) -> str:
    lines = [
        f"Run: {result.get('run_id') or '-'}",
        f"Opportunity: {result.get('opportunity_id') or '-'}",
        f"Decision: {result.get('decision') or 'INVALID'}",
    ]
    cards = result.get("cards", {})
    for name in ("anchor", "ecosystem", "sku"):
        card = cards.get(name, {})
        score = card.get("score")
        score_text = "n/a" if score is None else f"{score:.2f}"
        coverage = float(card.get("coverage", 0))
        lines.append(f"- {name}: score={score_text}, coverage={coverage:.2f}%")
    if result.get("reasons"):
        lines.append("Reasons:")
        lines.extend(f"- {item}" for item in result["reasons"])
    if result.get("warnings"):
        lines.append("Warnings:")
        lines.extend(f"- {item}" for item in result["warnings"])
    if result.get("errors"):
        lines.append("Errors:")
        lines.extend(f"- {item}" for item in result["errors"])
    lines.append("SCALE is never assigned automatically.")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", help="Opportunity JSON file, or - for stdin")
    parser.add_argument("--contract", default=str(DEFAULT_CONTRACT), help="Scoring contract JSON")
    parser.add_argument("--format", choices=("human", "json"), default="human")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        data = load_json(args.input)
        contract = load_json(args.contract)
        result = evaluate(data, contract)
    except (OSError, ValueError) as exc:
        result = {
            "ok": False,
            "decision": None,
            "errors": [str(exc)],
            "warnings": [],
            "reasons": [],
            "cards": {},
        }

    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(_format_human(result))
    return 0 if result.get("ok") else 2


if __name__ == "__main__":
    raise SystemExit(main())
