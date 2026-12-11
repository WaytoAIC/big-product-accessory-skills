#!/usr/bin/env python3
"""Build one immutable QualifiedAnchor from reviewed, scored local artifacts.

The builder has no network or external-write capability. It only creates the
requested local JSON file and refuses to replace an existing file unless the
existing bytes are identical to the deterministic output.
"""

from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.util
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
HANDOFF_BUILDER_PATH = Path(__file__).with_name("build_opportunity_handoff.py")
ANCHOR_CANDIDATES_SCHEMA_PATH = (
    PACKAGE_ROOT / "schemas" / "anchor-candidates.schema.json"
)
HUMAN_SELECTION_SCHEMA_PATH = (
    PACKAGE_ROOT / "schemas" / "human-anchor-selection.schema.json"
)
ANCHOR_IDENTITY_RESOLUTION_SCHEMA_PATH = (
    PACKAGE_ROOT / "schemas" / "anchor-identity-resolution.schema.json"
)
HUMAN_EVIDENCE_REVIEW_SCHEMA_PATH = (
    PACKAGE_ROOT / "schemas" / "human-anchor-evidence-review.schema.json"
)
QUALIFIED_ANCHOR_SCHEMA_PATH = (
    PACKAGE_ROOT / "schemas" / "qualified-anchor.schema.json"
)
ABA_SNAPSHOT_SCHEMA_PATH = PACKAGE_ROOT / "schemas" / "aba-snapshot.schema.json"
SCORING_CONTRACT_PATH = PACKAGE_ROOT / "contracts" / "scoring.json"
ABA_DISCOVERY_CONTRACT_PATH = (
    PACKAGE_ROOT / "contracts" / "aba-discovery.json"
)


class QualifiedAnchorBuildError(ValueError):
    """Raised when inputs cannot safely produce a QualifiedAnchor."""


def _load_handoff_builder() -> Any:
    spec = importlib.util.spec_from_file_location(
        "big_product_accessory_handoff_for_qualified_anchor",
        HANDOFF_BUILDER_PATH,
    )
    if spec is None or spec.loader is None:
        raise QualifiedAnchorBuildError(
            "cannot load build_opportunity_handoff.py"
        )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


HANDOFF = _load_handoff_builder()
ABA_DISCOVERY_CONTRACT = json.loads(
    ABA_DISCOVERY_CONTRACT_PATH.read_text(encoding="utf-8")
)
ABA_SCORE_PROJECTION = ABA_DISCOVERY_CONTRACT["anchor_score_projection"]


def _absolute(path: Path) -> Path:
    return path.expanduser().absolute()


def _read_input(path: Path, label: str) -> Any:
    path = _absolute(path)
    if path.is_symlink():
        raise QualifiedAnchorBuildError(f"{label} must not be a symlink: {path}")
    if not path.is_file():
        raise QualifiedAnchorBuildError(f"{label} does not exist: {path}")
    try:
        return HANDOFF._load_json(path)
    except ValueError as exc:
        raise QualifiedAnchorBuildError(str(exc)) from exc


def _relative_to_output(output_path: Path, artifact_path: Path) -> str:
    return os.path.relpath(
        _absolute(artifact_path),
        _absolute(output_path).parent,
    )


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
            value,
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
            allow_nan=False,
        )
        + "\n"
    ).encode("utf-8")


def _canonical_value_sha256(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _write_once(path: Path, payload: bytes) -> None:
    path = _absolute(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise QualifiedAnchorBuildError(
            f"output must not be a symlink: {path}"
        )
    if path.exists():
        if not path.is_file():
            raise QualifiedAnchorBuildError(
                f"output exists and is not a file: {path}"
            )
        if path.read_bytes() == payload:
            return
        raise QualifiedAnchorBuildError(
            f"refusing to overwrite non-identical output: {path}"
        )

    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
            temporary = Path(handle.name)
        try:
            os.link(temporary, path)
        except FileExistsError:
            if path.is_file() and path.read_bytes() == payload:
                return
            raise QualifiedAnchorBuildError(
                f"refusing to overwrite concurrently created output: {path}"
            )
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def _find_candidate(document: Mapping[str, Any], candidate_id: str) -> Mapping[str, Any]:
    candidates = document.get("machine_candidates")
    if not isinstance(candidates, list):
        raise QualifiedAnchorBuildError(
            "anchor-candidates.machine_candidates must be an array"
        )
    matches = [
        item
        for item in candidates
        if isinstance(item, dict) and item.get("candidate_id") == candidate_id
    ]
    if len(matches) != 1:
        raise QualifiedAnchorBuildError(
            f"candidate_id must match exactly one machine candidate: {candidate_id}"
        )
    return matches[0]


def _validate_snapshot(
    *,
    anchor_batch: Mapping[str, Any],
    candidate: Mapping[str, Any],
    snapshot: Mapping[str, Any],
) -> list[str]:
    errors: list[str] = []
    if not (
        snapshot.get("origin_system")
        == "amazon_brand_analytics_search_terms"
        and snapshot.get("ingestion_state") == "ACCEPTED"
        and snapshot.get("market_evidence_eligible") is True
    ):
        errors.append(
            "ABA snapshot must be an accepted, market-evidence-eligible official snapshot"
        )
    if snapshot.get("marketplace") != anchor_batch.get("marketplace"):
        errors.append("ABA snapshot marketplace does not match anchor-candidates")
    report_period = snapshot.get("report_period")
    if (
        isinstance(report_period, dict)
        and report_period.get("period_end") != anchor_batch.get("as_of")
    ):
        errors.append("ABA snapshot period end does not match anchor-candidates as_of")

    snapshot_id = snapshot.get("snapshot_id")
    source_refs = anchor_batch.get("source_snapshots")
    if not isinstance(source_refs, list):
        source_refs = []
    matching_sources = [
        item
        for item in source_refs
        if isinstance(item, dict) and item.get("snapshot_id") == snapshot_id
    ]
    if len(matching_sources) != 1:
        errors.append(
            "ABA snapshot_id must match exactly one anchor-candidates source snapshot"
        )
    else:
        raw_file = snapshot.get("raw_file")
        raw_sha = raw_file.get("sha256") if isinstance(raw_file, dict) else None
        if matching_sources[0].get("raw_sha256") != raw_sha:
            errors.append(
                "ABA snapshot raw SHA does not match anchor-candidates source snapshot"
            )

    snapshot_by_id = {
        str(item.get("observation_id")): item
        for item in snapshot.get("observations", [])
        if isinstance(item, dict) and item.get("observation_id")
    }
    snapshot_observations = set(snapshot_by_id)
    candidate_observations = {
        str(item)
        for item in candidate.get("observation_refs", [])
        if isinstance(item, str) and item
    }
    matched = candidate_observations & snapshot_observations
    if not matched:
        errors.append(
            "candidate observation_refs do not match any observation in the ABA snapshot"
        )
    if not candidate_observations <= snapshot_observations:
        errors.append(
            "candidate observation_refs must be limited to the supplied current "
            "ABA snapshot; historical recurrence remains metadata, not score evidence"
        )
    expected_stage = candidate.get("stage_allocation")
    for observation_id in matched:
        observation = snapshot_by_id[observation_id]
        if not (
            observation.get("market_evidence_eligible") is True
            and observation.get("stage_allocation") == expected_stage
        ):
            errors.append(
                "candidate observation_refs must point to eligible observations "
                "with the same stage allocation"
            )
    return errors


def _validate_retained_raw_file(
    snapshot: Mapping[str, Any],
    snapshot_path: Path,
) -> tuple[list[str], Path | None]:
    errors: list[str] = []
    raw_file = snapshot.get("raw_file")
    if not isinstance(raw_file, dict):
        return ["accepted ABA snapshot must include raw_file provenance"], None
    retained_value = raw_file.get("retained_path")
    if not isinstance(retained_value, str) or not retained_value.strip():
        return ["ABA snapshot raw_file.retained_path must be non-empty"], None
    retained = Path(retained_value)
    if retained.is_absolute() or ".." in retained.parts:
        return [
            "ABA snapshot raw_file.retained_path must stay inside the snapshot directory"
        ], None
    snapshot_root = snapshot_path.parent.resolve()
    cursor = snapshot_root
    for part in retained.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return [f"ABA retained raw file path must not contain symlinks: {cursor}"], None
    try:
        raw_path = cursor.resolve(strict=True)
        raw_path.relative_to(snapshot_root)
    except (FileNotFoundError, ValueError):
        return [
            "ABA snapshot raw_file.retained_path must resolve to a retained file "
            "inside the snapshot directory"
        ], None
    if not raw_path.is_file():
        return ["ABA snapshot retained raw artifact must be a regular file"], None
    expected_sha = raw_file.get("sha256")
    if HANDOFF._sha256(raw_path) != expected_sha:
        errors.append("ABA retained raw artifact SHA-256 does not match snapshot")
    if raw_path.stat().st_size != raw_file.get("byte_size"):
        errors.append("ABA retained raw artifact byte size does not match snapshot")
    return errors, raw_path


def _validate_human_selection(
    *,
    selection: Mapping[str, Any],
    selection_path: Path,
    anchor_batch: Mapping[str, Any],
    anchor_candidates_path: Path,
    candidate_id: str,
) -> list[str]:
    errors = HANDOFF._validate_against_schema(
        selection,
        HUMAN_SELECTION_SCHEMA_PATH,
        label="human anchor selection",
    )
    candidate_batch = selection.get("candidate_batch")
    if not isinstance(candidate_batch, dict):
        return errors + ["human selection candidate_batch must be an object"]
    artifact_errors, referenced_batch = HANDOFF._validate_sha_artifact(
        source_path=selection_path,
        artifact_path=candidate_batch.get("artifact_path"),
        expected_sha256=candidate_batch.get("sha256"),
        label="human selection candidate_batch",
    )
    errors.extend(artifact_errors)
    if (
        referenced_batch is not None
        and referenced_batch.absolute() != anchor_candidates_path.absolute()
    ):
        errors.append(
            "human selection candidate_batch must reference the supplied "
            "anchor-candidates artifact"
        )
    if candidate_batch.get("batch_id") != anchor_batch.get("batch_id"):
        errors.append("human selection batch_id does not match anchor-candidates")
    for field in ("run_id", "marketplace", "as_of"):
        if selection.get(field) != anchor_batch.get(field):
            errors.append(
                f"human selection {field} does not match anchor-candidates"
            )
    selected = selection.get("selected_candidate_ids")
    if not isinstance(selected, list) or candidate_id not in selected:
        errors.append(
            "candidate_id must appear in the confirmed human selection"
        )
    shortlist = (
        anchor_batch.get("review_batch", {}).get("shortlist", [])
        if isinstance(anchor_batch.get("review_batch"), dict)
        else []
    )
    shortlist_ids = {
        str(item.get("candidate_id"))
        for item in shortlist
        if isinstance(item, dict) and item.get("candidate_id")
    }
    machine_candidate_ids = {
        str(item.get("candidate_id"))
        for item in anchor_batch.get("machine_candidates", [])
        if isinstance(item, dict) and item.get("candidate_id")
    }
    if isinstance(selected, list):
        selected_ids = {
            str(item) for item in selected if isinstance(item, str) and item
        }
        if not selected_ids <= shortlist_ids:
            errors.append(
                "every human-selected candidate must appear in "
                "anchor-candidates.review_batch.shortlist"
            )
        if not selected_ids <= machine_candidate_ids:
            errors.append(
                "every human-selected candidate must appear in "
                "anchor-candidates.machine_candidates"
            )
    if selection.get("status") != "CONFIRMED":
        errors.append("human anchor selection status must equal CONFIRMED")
    return errors


def _model_tree_evidence_refs(anchor: Mapping[str, Any]) -> set[str]:
    refs: set[str] = set()
    tree = anchor.get("model_tree")
    nodes = tree.get("nodes", []) if isinstance(tree, dict) else []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        for ref in node.get("evidence_refs", []):
            if isinstance(ref, str) and ref:
                refs.add(ref)
        for attribute in node.get("attributes", []):
            if not isinstance(attribute, dict):
                continue
            for ref in attribute.get("evidence_refs", []):
                if isinstance(ref, str) and ref:
                    refs.add(ref)
    return refs


def _validate_identity_resolution(
    *,
    resolution: Mapping[str, Any],
    resolution_path: Path,
    anchor_batch: Mapping[str, Any],
    anchor_candidates_path: Path,
    candidate: Mapping[str, Any],
    candidate_id: str,
) -> tuple[list[str], Mapping[str, Any]]:
    errors = HANDOFF._validate_against_schema(
        resolution,
        ANCHOR_IDENTITY_RESOLUTION_SCHEMA_PATH,
        label="anchor identity resolution",
    )
    candidate_batch = resolution.get("candidate_batch")
    if not isinstance(candidate_batch, dict):
        errors.append("anchor identity resolution candidate_batch must be an object")
    else:
        artifact_errors, referenced_batch = HANDOFF._validate_sha_artifact(
            source_path=resolution_path,
            artifact_path=candidate_batch.get("artifact_path"),
            expected_sha256=candidate_batch.get("sha256"),
            label="anchor identity resolution candidate_batch",
        )
        errors.extend(artifact_errors)
        if (
            referenced_batch is not None
            and referenced_batch.absolute() != anchor_candidates_path.absolute()
        ):
            errors.append(
                "anchor identity resolution must reference the supplied "
                "anchor-candidates artifact"
            )
        if candidate_batch.get("batch_id") != anchor_batch.get("batch_id"):
            errors.append(
                "anchor identity resolution batch_id does not match anchor-candidates"
            )
    if resolution.get("candidate_id") != candidate_id:
        errors.append(
            "anchor identity resolution candidate_id does not match the selected candidate"
        )
    for field in ("run_id", "marketplace", "as_of"):
        if resolution.get(field) != anchor_batch.get(field):
            errors.append(
                f"anchor identity resolution {field} does not match anchor-candidates"
            )
    if resolution.get("status") != "CONFIRMED":
        errors.append("anchor identity resolution status must equal CONFIRMED")

    resolved_anchor = resolution.get("resolved_anchor")
    if not isinstance(resolved_anchor, dict):
        return errors + ["anchor identity resolution resolved_anchor must be an object"], {}
    try:
        candidate_schema = HANDOFF._load_json(ANCHOR_CANDIDATES_SCHEMA_PATH)
        anchor_schema = HANDOFF._resolve_local_ref(
            candidate_schema, "#/$defs/anchorIdentity"
        )
        errors.extend(
            HANDOFF._schema_errors(
                resolved_anchor,
                anchor_schema,
                root_schema=candidate_schema,
                path="anchor identity resolution.resolved_anchor",
            )
        )
    except ValueError as exc:
        errors.append(f"cannot validate resolved_anchor schema: {exc}")
    if resolved_anchor.get("resolution_status") != "RESOLVED":
        errors.append(
            "anchor identity resolution resolved_anchor.resolution_status "
            "must equal RESOLVED"
        )
    if resolved_anchor.get("resolution_basis") not in {
        "OFFICIAL_MODEL_TREE",
        "HUMAN_VERIFIED",
    }:
        errors.append(
            "anchor identity resolution must use OFFICIAL_MODEL_TREE or "
            "HUMAN_VERIFIED resolution_basis"
        )
    proposed_anchor = candidate.get("anchor")
    identity_fields = (
        "brand",
        "series",
        "model",
        "platform",
        "entity_type",
        "market_type",
    )
    if isinstance(proposed_anchor, dict):
        if proposed_anchor.get("resolution_status") == "RESOLVED":
            for field in identity_fields:
                if resolved_anchor.get(field) != proposed_anchor.get(field):
                    errors.append(
                        "anchor identity resolution cannot change the confirmed "
                        f"machine candidate's {field}"
                    )
    unresolved = {
        str(item)
        for item in candidate.get("missing_fields", [])
        if isinstance(item, str) and item
    }
    resolved_fields = {
        str(item)
        for item in resolution.get("resolved_boundary_fields", [])
        if isinstance(item, str) and item
    }
    if not unresolved <= resolved_fields:
        errors.append(
            "anchor identity resolution must clear every candidate missing field"
        )
    declared_refs = {
        str(item)
        for item in resolution.get("resolution_evidence_refs", [])
        if isinstance(item, str) and item
    }
    corrections = resolution.get("proposal_corrections")
    if not isinstance(corrections, list):
        errors.append(
            "anchor identity resolution proposal_corrections must be an array"
        )
        corrections = []
    if isinstance(proposed_anchor, dict):
        proposed_status = proposed_anchor.get("resolution_status")
        if proposed_status == "RESOLVED" and corrections:
            errors.append(
                "confirmed machine identities must not declare proposal corrections"
            )
        elif proposed_status == "PROPOSED":
            expected_changed_fields = {
                field
                for field in identity_fields
                if proposed_anchor.get(field) != resolved_anchor.get(field)
            }
            correction_by_field: dict[str, Mapping[str, Any]] = {}
            for index, correction in enumerate(corrections):
                if not isinstance(correction, Mapping):
                    errors.append(
                        "anchor identity resolution proposal_corrections"
                        f"[{index}] must be an object"
                    )
                    continue
                field = correction.get("field")
                if not isinstance(field, str) or field not in identity_fields:
                    errors.append(
                        "anchor identity resolution proposal correction field "
                        "is invalid"
                    )
                    continue
                if field in correction_by_field:
                    errors.append(
                        "anchor identity resolution has duplicate proposal "
                        f"correction for {field}"
                    )
                    continue
                correction_by_field[field] = correction
                if correction.get("proposed_value") != proposed_anchor.get(field):
                    errors.append(
                        "anchor identity resolution proposal correction does "
                        f"not bind the original {field}"
                    )
                if correction.get("resolved_value") != resolved_anchor.get(field):
                    errors.append(
                        "anchor identity resolution proposal correction does "
                        f"not bind the resolved {field}"
                    )
                evidence_refs = correction.get("evidence_refs")
                if (
                    not isinstance(evidence_refs, list)
                    or not evidence_refs
                    or not set(str(item) for item in evidence_refs) <= declared_refs
                ):
                    errors.append(
                        "anchor identity resolution proposal correction "
                        f"evidence_refs for {field} must be non-empty and drawn "
                        "from resolution_evidence_refs"
                    )
            if set(correction_by_field) != expected_changed_fields:
                errors.append(
                    "anchor identity resolution proposal_corrections must "
                    "exactly explain every changed heuristic identity field"
                )
    tree_refs = _model_tree_evidence_refs(resolved_anchor)
    if not tree_refs or declared_refs != tree_refs:
        errors.append(
            "anchor identity resolution resolution_evidence_refs must exactly "
            "equal all model-tree node and attribute evidence refs"
        )
    tree_errors, _ = HANDOFF._validate_model_tree(
        resolved_anchor,
        path="anchor identity resolution.resolved_anchor",
    )
    errors.extend(tree_errors)
    model_tree = resolved_anchor.get("model_tree")
    declared_dimensions = (
        model_tree.get("compatibility_dimensions", [])
        if isinstance(model_tree, dict)
        else []
    )
    normalized_declared_dimensions = {
        re.sub(r"[^A-Z0-9]+", "_", str(item).strip().upper()).strip("_")
        for item in declared_dimensions
        if isinstance(item, str) and item
    }
    normalized_resolved_fields = {
        re.sub(r"[^A-Z0-9]+", "_", item.strip().upper()).strip("_")
        for item in resolved_fields
    }
    if not normalized_resolved_fields <= normalized_declared_dimensions:
        errors.append(
            "anchor identity resolution resolved_boundary_fields must be "
            "represented by model_tree.compatibility_dimensions"
        )
    return errors, resolved_anchor


def _matching_evidence_refs(value: Any) -> set[str]:
    refs: set[str] = set()
    if isinstance(value, dict):
        matching = value.get("matching_evidence_refs")
        if isinstance(matching, list):
            refs.update(
                str(item) for item in matching if isinstance(item, str) and item
            )
        for child in value.values():
            refs.update(_matching_evidence_refs(child))
    elif isinstance(value, list):
        for child in value:
            refs.update(_matching_evidence_refs(child))
    return refs


def _validate_evidence_review(
    *,
    review: Mapping[str, Any],
    review_path: Path,
    anchor_batch: Mapping[str, Any],
    candidate_id: str,
    anchor_score_input_path: Path,
    score_result: Mapping[str, Any] | None,
) -> list[str]:
    errors = HANDOFF._validate_against_schema(
        review,
        HUMAN_EVIDENCE_REVIEW_SCHEMA_PATH,
        label="human anchor evidence review",
    )
    for field in ("run_id", "marketplace", "as_of"):
        if review.get(field) != anchor_batch.get(field):
            errors.append(
                f"human anchor evidence review {field} does not match "
                "anchor-candidates"
            )
    if review.get("anchor_candidate_id") != candidate_id:
        errors.append(
            "human anchor evidence review candidate does not match candidate_id"
        )
    score_input_ref = review.get("score_input")
    if not isinstance(score_input_ref, dict):
        errors.append("human anchor evidence review score_input must be an object")
    else:
        artifact_errors, reviewed_score_input = HANDOFF._validate_sha_artifact(
            source_path=review_path,
            artifact_path=score_input_ref.get("artifact_path"),
            expected_sha256=score_input_ref.get("sha256"),
            label="human anchor evidence review score_input",
        )
        errors.extend(artifact_errors)
        if (
            reviewed_score_input is not None
            and reviewed_score_input.absolute()
            != anchor_score_input_path.absolute()
        ):
            errors.append(
                "human anchor evidence review must bind the supplied anchor "
                "score input"
            )
    reviews = review.get("evidence_reviews")
    reviewed_ids = (
        {
            str(item.get("evidence_id"))
            for item in reviews
            if isinstance(item, dict) and item.get("evidence_id")
        }
        if isinstance(reviews, list)
        else set()
    )
    used_ids = _matching_evidence_refs(score_result) if score_result else set()
    if not used_ids:
        errors.append(
            "human anchor evidence review cannot confirm a score with no "
            "matching evidence"
        )
    if reviewed_ids != used_ids:
        errors.append(
            "human anchor evidence review must exactly cover every evidence "
            "record used by the anchor score and gates"
        )
    effective_levels = (
        score_result.get("evidence_effective_levels", {})
        if isinstance(score_result, dict)
        else {}
    )
    for evidence_id in used_ids:
        level_record = (
            effective_levels.get(evidence_id)
            if isinstance(effective_levels, dict)
            else None
        )
        effective_level = (
            level_record.get("effective_level")
            if isinstance(level_record, dict)
            else level_record
        )
        if effective_level not in {"E2", "E3", "E4"}:
            errors.append(
                "human anchor evidence review can only confirm used E2+ "
                f"evidence: {evidence_id}"
            )
    if review.get("status") != "CONFIRMED":
        errors.append("human anchor evidence review status must equal CONFIRMED")
    return errors


def _validate_score_identity(
    *,
    score_input: Mapping[str, Any],
    anchor_batch: Mapping[str, Any],
    candidate: Mapping[str, Any],
    resolved_anchor: Mapping[str, Any],
    candidate_id: str,
    accepted_snapshot_observations: Mapping[str, Mapping[str, Any]],
    candidate_observation_ids: set[str],
) -> list[str]:
    errors: list[str] = []
    if score_input.get("opportunity_id") != candidate_id:
        errors.append("anchor score input opportunity_id does not match candidate_id")
    if score_input.get("decision_scope") != "anchor":
        errors.append("anchor score input decision_scope must equal anchor")
    for field in ("run_id", "marketplace", "as_of"):
        if score_input.get(field) != anchor_batch.get(field):
            errors.append(f"anchor score input {field} does not match anchor-candidates")

    candidate_anchor = resolved_anchor
    hero = score_input.get("hero_product")
    if not isinstance(candidate_anchor, dict) or not isinstance(hero, dict):
        errors.append("candidate anchor and score-input hero_product must be objects")
        return errors
    field_map = {
        "name": "name",
        "brand": "brand",
        "series": "series",
        "model": "model",
        "market_type": "market_type",
    }
    for hero_field, candidate_field in field_map.items():
        if hero.get(hero_field) != candidate_anchor.get(candidate_field):
            errors.append(
                f"anchor score input hero_product.{hero_field} does not match candidate"
            )
    hero_scope = hero.get("compatibility_scope")
    candidate_scope = candidate_anchor.get("compatibility_scope")
    if not isinstance(hero_scope, list) or not isinstance(candidate_scope, list) or set(
        hero_scope
    ) != set(candidate_scope):
        errors.append(
            "anchor score input compatibility_scope does not match candidate"
        )

    context_binding = score_input.get("context_binding")
    expected_binding = {
        "anchor_candidate_id": candidate_id,
        "model_tree_sha256": _canonical_value_sha256(
            candidate_anchor.get("model_tree")
        ),
        "selected_model_node_ids": list(
            candidate_anchor.get("selected_model_node_ids", [])
        ),
    }
    if context_binding != expected_binding:
        errors.append(
            "anchor score input context_binding does not match the candidate "
            "model tree and selected nodes"
        )

    for index, evidence in enumerate(score_input.get("evidence", [])):
        if not isinstance(evidence, dict):
            continue
        is_amazon_demand = evidence.get("evidence_type") == "amazon_demand"
        is_aba_origin = (
            evidence.get("origin_system")
            == "amazon_brand_analytics_search_terms"
        )
        if is_amazon_demand and not is_aba_origin:
            errors.append(
                "anchor score input amazon_demand evidence must use the official "
                f"Amazon ABA origin at evidence[{index}]"
            )
            continue
        if not is_aba_origin:
            continue
        observation_id = evidence.get("observation_id")
        snapshot_observation = accepted_snapshot_observations.get(
            str(observation_id)
        )
        if not (
            snapshot_observation is not None
            and observation_id in candidate_observation_ids
            and snapshot_observation.get("stage_allocation")
            == ABA_SCORE_PROJECTION.get("eligible_stage")
            and snapshot_observation.get("market_evidence_eligible") is True
        ):
            errors.append(
                "anchor score input ABA evidence must reference an eligible "
                "ANCHOR_ONLY observation owned by this candidate in the "
                "supplied snapshot at "
                f"evidence[{index}]"
            )
            continue
        period_end = str(anchor_batch.get("as_of") or "")
        normalized_query = str(
            snapshot_observation.get("normalized_search_term") or ""
        )
        rank = snapshot_observation.get("search_frequency_rank")
        if not isinstance(rank, int) or rank < 1:
            errors.append(
                "anchor score input ABA evidence cannot score an observation "
                f"without a positive search-frequency rank at evidence[{index}]"
            )
            continue
        expected_fields = {
            "origin_system": snapshot_observation.get("origin_system"),
            "provider_adapter": snapshot_observation.get("provider_adapter"),
            "observation_id": snapshot_observation.get("observation_id"),
            "independence_key": snapshot_observation.get("independence_key"),
            "stage_allocation": snapshot_observation.get("stage_allocation"),
            "market_evidence_eligible": snapshot_observation.get(
                "market_evidence_eligible"
            ),
            "source": ABA_SCORE_PROJECTION.get("source"),
            "source_family": ABA_SCORE_PROJECTION.get("source_family"),
            "observed_at": period_end,
            "marketplace": anchor_batch.get("marketplace"),
            "entity_or_query": normalized_query,
            "time_window_end": period_end,
            "citation": snapshot_observation.get("observation_id"),
            "locator": snapshot_observation.get("observation_id"),
            "claim": str(ABA_SCORE_PROJECTION.get("claim_template")).format(
                normalized_search_term=normalized_query,
                search_frequency_rank=rank,
                period_end=period_end,
            ),
        }
        for field, expected_value in expected_fields.items():
            if evidence.get(field) != expected_value:
                errors.append(
                    "anchor score input ABA evidence does not match the "
                    f"snapshot's {field} at evidence[{index}]"
                )
    return errors


def _identity_from_candidate(
    anchor: Mapping[str, Any],
    identifiers: list[dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tree = anchor.get("model_tree")
    nodes = tree.get("nodes", []) if isinstance(tree, dict) else []
    selected = set(anchor.get("selected_model_node_ids", []))
    selected_nodes = [
        node
        for node in nodes
        if isinstance(node, dict) and node.get("node_id") in selected
    ]
    node_by_id = {
        str(node.get("node_id")): node
        for node in nodes
        if isinstance(node, dict) and node.get("node_id")
    }
    context_nodes: list[Mapping[str, Any]] = []
    context_ids: set[str] = set()
    for selected_node in selected_nodes:
        lineage: list[Mapping[str, Any]] = []
        current: Mapping[str, Any] | None = selected_node
        while current is not None:
            lineage.append(current)
            parent = current.get("parent_node_id")
            current = (
                node_by_id.get(str(parent))
                if parent is not None
                else None
            )
        for node in reversed(lineage):
            node_id = str(node.get("node_id"))
            if node_id not in context_ids:
                context_ids.add(node_id)
                context_nodes.append(node)

    inferred: dict[str, str | None] = {
        "generation": None,
        "model_year": None,
        "size": None,
        "region": None,
        "variant": None,
    }
    dimension_map = {
        "GENERATION": "generation",
        "MODEL_YEAR": "model_year",
        "SIZE": "size",
        "CAPACITY": "size",
        "REGION": "region",
        "VARIANT": "variant",
        "TRIM": "variant",
        "EDITION": "variant",
    }
    for node in context_nodes:
        target = dimension_map.get(str(node.get("node_type") or "").upper())
        if target and inferred[target] is None:
            inferred[target] = str(node.get("canonical_name") or "") or None
        for attribute in node.get("attributes", []):
            if not isinstance(attribute, dict):
                continue
            name = str(attribute.get("name") or "").strip().lower()
            if name in inferred and inferred[name] is None:
                value = str(attribute.get("value") or "").strip()
                inferred[name] = value or None

    exclusions = sorted(
        {
            str(node.get("canonical_name"))
            for node in nodes
            if isinstance(node, dict)
            and node.get("compatibility_status") == "OUT_OF_SCOPE"
            and node.get("canonical_name")
        }
    )
    aliases = [
        {
            "value": value,
            "alias_type": "SEARCH_ALIAS",
            "marketplace": None,
        }
        for value in anchor.get("aliases", [])
        if isinstance(value, str) and value
    ]
    market_type = str(anchor.get("market_type") or "")
    anchor_asin_status = (
        "KNOWN"
        if identifiers
        else ("NOT_APPLICABLE" if market_type == "EXTERNAL" else "UNKNOWN")
    )
    return {
        "canonical_name": anchor.get("name"),
        "brand": anchor.get("brand"),
        "series": anchor.get("series"),
        "model": anchor.get("model"),
        "platform": anchor.get("platform"),
        "generation": inferred["generation"],
        "model_year": inferred["model_year"],
        "size": inferred["size"],
        "region": inferred["region"],
        "variant": inferred["variant"],
        "identity_level": anchor.get("identity_level"),
        "compatibility_scope": list(anchor.get("compatibility_scope", [])),
        "exclusions": exclusions,
        "anchor_asin_status": anchor_asin_status,
        "identifiers": identifiers,
    }, aliases


def _qualification_from_result(score_result: Mapping[str, Any]) -> dict[str, Any]:
    try:
        card = score_result["cards"]["anchor"]
        dimensions = card["dimensions"]
    except (KeyError, TypeError) as exc:
        raise QualifiedAnchorBuildError(
            "anchor score result has no anchor card dimensions"
        ) from exc
    scoring_contract = _read_input(SCORING_CONTRACT_PATH, "scoring contract")
    if not isinstance(scoring_contract, dict):
        raise QualifiedAnchorBuildError("scoring contract must be an object")
    projected_dimensions: dict[str, Any] = {}
    for name in scoring_contract.get("cards", {}).get("anchor", {}).get(
        "dimensions", {}
    ):
        result_dimension = dimensions.get(name)
        if not isinstance(result_dimension, dict):
            raise QualifiedAnchorBuildError(
                f"anchor score result is missing dimension: {name}"
            )
        covered = result_dimension.get("status") == "COVERED"
        projected_dimensions[name] = {
            "score": result_dimension.get("value") if covered else None,
            "coverage": 100 if covered else 0,
            "evidence_refs": (
                list(result_dimension.get("matching_evidence_refs", []))
                if covered
                else []
            ),
        }
    return {
        "scoring_contract_version": scoring_contract.get("contract_version"),
        "scoring_contract_sha256": HANDOFF._sha256(SCORING_CONTRACT_PATH),
        "card": "anchor",
        "score": card.get("score"),
        "coverage": card.get("coverage"),
        "dimensions": projected_dimensions,
    }


def build_qualified_anchor(
    *,
    anchor_candidates_path: Path,
    candidate_id: str,
    aba_snapshot_path: Path,
    human_selection_path: Path,
    identity_resolution_path: Path,
    evidence_review_path: Path,
    anchor_score_input_path: Path,
    anchor_score_result_path: Path,
    output_path: Path,
) -> dict[str, Any]:
    """Validate all upstream artifacts and create one QualifiedAnchor."""

    anchor_candidates_path = _absolute(anchor_candidates_path)
    aba_snapshot_path = _absolute(aba_snapshot_path)
    human_selection_path = _absolute(human_selection_path)
    identity_resolution_path = _absolute(identity_resolution_path)
    evidence_review_path = _absolute(evidence_review_path)
    anchor_score_input_path = _absolute(anchor_score_input_path)
    anchor_score_result_path = _absolute(anchor_score_result_path)
    output_path = _absolute(output_path)

    anchor_batch = _read_input(anchor_candidates_path, "anchor-candidates artifact")
    snapshot = _read_input(aba_snapshot_path, "ABA snapshot")
    human_selection = _read_input(
        human_selection_path, "human anchor selection"
    )
    identity_resolution = _read_input(
        identity_resolution_path, "anchor identity resolution"
    )
    evidence_review = _read_input(
        evidence_review_path, "human anchor evidence review"
    )
    score_input = _read_input(anchor_score_input_path, "anchor score input")
    _read_input(anchor_score_result_path, "anchor score result")
    if not isinstance(anchor_batch, dict):
        raise QualifiedAnchorBuildError("anchor-candidates artifact must be an object")
    if not isinstance(snapshot, dict):
        raise QualifiedAnchorBuildError("ABA snapshot must be an object")
    if not isinstance(human_selection, dict):
        raise QualifiedAnchorBuildError(
            "human anchor selection must be an object"
        )
    if not isinstance(identity_resolution, dict):
        raise QualifiedAnchorBuildError(
            "anchor identity resolution must be an object"
        )
    if not isinstance(evidence_review, dict):
        raise QualifiedAnchorBuildError(
            "human anchor evidence review must be an object"
        )
    if not isinstance(score_input, dict):
        raise QualifiedAnchorBuildError("anchor score input must be an object")

    errors: list[str] = []
    errors.extend(
        HANDOFF._validate_against_schema(
            anchor_batch,
            ANCHOR_CANDIDATES_SCHEMA_PATH,
            label="anchor-candidates artifact",
        )
    )
    errors.extend(
        HANDOFF._validate_against_schema(
            snapshot,
            ABA_SNAPSHOT_SCHEMA_PATH,
            label="ABA snapshot",
        )
    )
    candidate = _find_candidate(anchor_batch, candidate_id)
    review_batch = anchor_batch.get("review_batch")
    shortlist = (
        review_batch.get("shortlist", [])
        if isinstance(review_batch, dict)
        else []
    )
    if not any(
        isinstance(item, dict)
        and item.get("candidate_id") == candidate_id
        for item in shortlist
    ):
        errors.append(
            "candidate_id must appear in anchor-candidates.review_batch.shortlist "
            "before human deep-dive selection"
        )
    errors.extend(
        _validate_human_selection(
            selection=human_selection,
            selection_path=human_selection_path,
            anchor_batch=anchor_batch,
            anchor_candidates_path=anchor_candidates_path,
            candidate_id=candidate_id,
        )
    )
    resolution_errors, candidate_anchor = _validate_identity_resolution(
        resolution=identity_resolution,
        resolution_path=identity_resolution_path,
        anchor_batch=anchor_batch,
        anchor_candidates_path=anchor_candidates_path,
        candidate=candidate,
        candidate_id=candidate_id,
    )
    errors.extend(resolution_errors)
    if candidate.get("market_evidence_eligible") is not True:
        errors.append("candidate must be market-evidence eligible")
    if candidate.get("exclusion_reasons"):
        errors.append("candidate with exclusion_reasons cannot become QualifiedAnchor")
    errors.extend(
        _validate_snapshot(
            anchor_batch=anchor_batch,
            candidate=candidate,
            snapshot=snapshot,
        )
    )
    raw_file_errors, retained_raw_path = _validate_retained_raw_file(
        snapshot,
        aba_snapshot_path,
    )
    errors.extend(raw_file_errors)
    tree_errors, _ = HANDOFF._validate_model_tree(
        candidate_anchor,
        path="candidate.anchor",
    )
    errors.extend(tree_errors)

    snapshot_observations = {
        str(item.get("observation_id")): item
        for item in snapshot.get("observations", [])
        if isinstance(item, dict) and item.get("observation_id")
    }
    candidate_observations = {
        str(item)
        for item in candidate.get("observation_refs", [])
        if isinstance(item, str) and item
    }
    model_tree = candidate_anchor.get("model_tree")
    nodes = model_tree.get("nodes", []) if isinstance(model_tree, dict) else []
    matched_observations = sorted(
        candidate_observations & set(snapshot_observations)
    )
    errors.extend(
        _validate_score_identity(
            score_input=score_input,
            anchor_batch=anchor_batch,
            candidate=candidate,
            resolved_anchor=candidate_anchor,
            candidate_id=candidate_id,
            accepted_snapshot_observations=snapshot_observations,
            candidate_observation_ids=candidate_observations,
        )
    )

    scoring_provenance = {
        "input_path": _relative_to_output(output_path, anchor_score_input_path),
        "input_sha256": HANDOFF._sha256(anchor_score_input_path),
        "result_path": _relative_to_output(output_path, anchor_score_result_path),
        "result_sha256": HANDOFF._sha256(anchor_score_result_path),
        "run_id": anchor_batch.get("run_id"),
        "opportunity_id": candidate_id,
        "decision_scope": "anchor",
        "decision": "ADVANCE",
    }
    score_errors, score_result = HANDOFF._validate_scoring_provenance(
        scoring_provenance,
        source_path=output_path,
        label="QualifiedAnchor scoring_provenance",
        expected_run_id=str(anchor_batch.get("run_id") or ""),
        expected_opportunity_id=candidate_id,
        expected_scope="anchor",
        expected_decision="ADVANCE",
    )
    errors.extend(score_errors)
    if score_result is None:
        errors.append("anchor score result could not be verified")
    errors.extend(
        _validate_evidence_review(
            review=evidence_review,
            review_path=evidence_review_path,
            anchor_batch=anchor_batch,
            candidate_id=candidate_id,
            anchor_score_input_path=anchor_score_input_path,
            score_result=score_result,
        )
    )
    valid_model_tree_evidence: set[str] = set()
    if isinstance(score_result, dict):
        identity_dimension = (
            score_result.get("cards", {})
            .get("anchor", {})
            .get("dimensions", {})
            .get("identity", {})
        )
        identity_refs = (
            identity_dimension.get("matching_evidence_refs", [])
            if isinstance(identity_dimension, dict)
            else []
        )
        effective_levels = score_result.get("evidence_effective_levels", {})
        evidence_by_id = {
            str(item.get("id")): item
            for item in score_input.get("evidence", [])
            if isinstance(item, dict) and item.get("id")
        }
        for evidence_id in identity_refs:
            evidence = evidence_by_id.get(str(evidence_id))
            level_record = (
                effective_levels.get(str(evidence_id))
                if isinstance(effective_levels, dict)
                else None
            )
            level = (
                level_record.get("effective_level")
                if isinstance(level_record, dict)
                else level_record
            )
            if (
                isinstance(evidence, dict)
                and level in {"E2", "E3", "E4"}
                and evidence.get("claim_type") == "FACT"
                and evidence.get("evidence_type")
                in {"official_spec", "compatibility"}
                and evidence.get("market_evidence_eligible") is True
            ):
                valid_model_tree_evidence.add(str(evidence_id))
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        refs = node.get("evidence_refs")
        if not isinstance(refs, list) or not set(refs) <= valid_model_tree_evidence:
            errors.append(
                "resolved model-tree evidence_refs must resolve to used E2+ "
                f"official-spec or compatibility evidence at node[{index}]"
            )
        for attribute_index, attribute in enumerate(node.get("attributes", [])):
            attribute_refs = (
                attribute.get("evidence_refs")
                if isinstance(attribute, dict)
                else None
            )
            if (
                not isinstance(attribute_refs, list)
                or not set(attribute_refs) <= valid_model_tree_evidence
            ):
                errors.append(
                    "resolved model-tree attribute evidence_refs must resolve "
                    "to used E2+ official-spec or compatibility "
                    f"evidence at node[{index}].attributes[{attribute_index}]"
                )

    known_anchor_asins = sorted(
        {
            str(product.get("asin")).upper()
            for observation in snapshot.get("observations", [])
            if isinstance(observation, dict)
            and observation.get("observation_id") in candidate_observations
            for product in observation.get("clicked_products", [])
            if isinstance(product, dict)
            and product.get("role") == "HERO_PRODUCT"
            and isinstance(product.get("asin"), str)
        }
    )
    identifiers = [
        {
            "type": "ASIN",
            "value": asin,
            "marketplace": str(anchor_batch.get("marketplace") or "US"),
        }
        for asin in known_anchor_asins
    ]
    identity, aliases = _identity_from_candidate(
        candidate_anchor,
        identifiers,
    )
    model_tree = copy.deepcopy(candidate_anchor.get("model_tree"))
    selected_model_node_ids = list(
        candidate_anchor.get("selected_model_node_ids", [])
    )
    resolution_status = (
        "RESOLVED_WITH_EXCLUSIONS"
        if identity.get("exclusions")
        else "RESOLVED"
    )
    qualification = (
        _qualification_from_result(score_result)
        if isinstance(score_result, dict)
        else {}
    )
    artifact: dict[str, Any] = {
        "contract_version": "1.0.0",
        "artifact_type": "QualifiedAnchor",
        "qualified_anchor_id": candidate_id,
        "artifact_path": output_path.name,
        "run_id": anchor_batch.get("run_id"),
        "marketplace": anchor_batch.get("marketplace"),
        "as_of": anchor_batch.get("as_of"),
        "generated_at": anchor_batch.get("generated_at"),
        "selection_provenance": {
            "selection_id": human_selection.get("selection_id"),
            "artifact_path": _relative_to_output(
                output_path, human_selection_path
            ),
            "sha256": HANDOFF._sha256(human_selection_path),
            "status": human_selection.get("status"),
            "confirmed_by": human_selection.get("confirmed_by"),
            "confirmed_at": human_selection.get("confirmed_at"),
        },
        "identity_resolution_provenance": {
            "resolution_id": identity_resolution.get("resolution_id"),
            "artifact_path": _relative_to_output(
                output_path, identity_resolution_path
            ),
            "sha256": HANDOFF._sha256(identity_resolution_path),
            "status": identity_resolution.get("status"),
            "resolved_by": identity_resolution.get("resolved_by"),
            "resolved_at": identity_resolution.get("resolved_at"),
        },
        "evidence_review_provenance": {
            "review_id": evidence_review.get("review_id"),
            "artifact_path": _relative_to_output(
                output_path, evidence_review_path
            ),
            "sha256": HANDOFF._sha256(evidence_review_path),
            "status": evidence_review.get("status"),
            "reviewed_by": evidence_review.get("reviewed_by"),
            "reviewed_at": evidence_review.get("reviewed_at"),
        },
        "snapshot_provenance": {
            "snapshot_id": snapshot.get("snapshot_id"),
            "snapshot_path": _relative_to_output(output_path, aba_snapshot_path),
            "sha256": HANDOFF._sha256(aba_snapshot_path),
            "raw_file_path": (
                _relative_to_output(output_path, retained_raw_path)
                if retained_raw_path is not None
                else str(
                    (
                        snapshot.get("raw_file")
                        if isinstance(snapshot.get("raw_file"), dict)
                        else {}
                    ).get("retained_path")
                    or ""
                )
            ),
            "raw_file_sha256": (
                snapshot.get("raw_file")
                if isinstance(snapshot.get("raw_file"), dict)
                else {}
            ).get("sha256"),
            "origin_system": snapshot.get("origin_system"),
            "provider_adapter": snapshot.get("provider_adapter"),
            "source_observation_ids": matched_observations,
        },
        "scoring_provenance": scoring_provenance,
        "anchor": {
            "anchor_id": candidate_id,
            "identity": identity,
            "aliases": aliases,
            "model_tree": model_tree,
            "selected_model_node_ids": selected_model_node_ids,
            "resolution_status": resolution_status,
            "market_type": candidate_anchor.get("market_type"),
        },
        "qualification": qualification,
        "qualified_decision": "ADVANCE",
    }
    errors.extend(
        HANDOFF._validate_against_schema(
            artifact,
            QUALIFIED_ANCHOR_SCHEMA_PATH,
            label="QualifiedAnchor",
        )
    )
    errors.extend(
        HANDOFF._validate_anchor_qualification(
            qualification,
            path="QualifiedAnchor",
        )
    )
    artifact_tree_errors, _ = HANDOFF._validate_model_tree(
        artifact["anchor"],
        path="QualifiedAnchor.anchor",
    )
    errors.extend(artifact_tree_errors)
    if errors:
        raise QualifiedAnchorBuildError("\n".join(dict.fromkeys(errors)))

    _write_once(output_path, _json_bytes(artifact))
    return artifact


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--anchor-candidates", required=True, type=Path)
    parser.add_argument("--candidate-id", required=True)
    parser.add_argument("--aba-snapshot", required=True, type=Path)
    parser.add_argument("--human-selection", required=True, type=Path)
    parser.add_argument("--identity-resolution", required=True, type=Path)
    parser.add_argument("--evidence-review", required=True, type=Path)
    parser.add_argument("--anchor-score-input", required=True, type=Path)
    parser.add_argument("--anchor-score-result", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        artifact = build_qualified_anchor(
            anchor_candidates_path=args.anchor_candidates,
            candidate_id=args.candidate_id,
            aba_snapshot_path=args.aba_snapshot,
            human_selection_path=args.human_selection,
            identity_resolution_path=args.identity_resolution,
            evidence_review_path=args.evidence_review,
            anchor_score_input_path=args.anchor_score_input,
            anchor_score_result_path=args.anchor_score_result,
            output_path=args.output,
        )
    except (OSError, QualifiedAnchorBuildError, ValueError) as exc:
        print(f"QUALIFIED_ANCHOR_ERROR: {exc}")
        return 2
    output = _absolute(args.output)
    print(
        "QUALIFIED_ANCHOR_OK: "
        f"{artifact['qualified_anchor_id']} -> {output} "
        f"sha256={HANDOFF._sha256(output)}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
