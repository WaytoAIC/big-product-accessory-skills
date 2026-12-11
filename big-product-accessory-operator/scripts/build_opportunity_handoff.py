#!/usr/bin/env python3
"""Build a local, opportunity-only downstream handoff.

The script performs no network calls and has no external write mode. It only
projects human-confirmed ecosystem opportunities into the current
``downstream-consumer`` candidate shape and records immutable source hashes.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import importlib.util
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urlparse


ALLOWED_TOP_LEVEL = {
    "contract_version",
    "run_id",
    "route",
    "source",
    "marketplace",
    "as_of",
    "batch_scope",
    "snapshot_path",
    "snapshot_sha256",
    "candidates",
}
ALLOWED_CANDIDATE_FIELDS = {
    "opportunity_id",
    "decision_scope",
    "qualified_anchor_ref",
    "model_node_ids",
    "scoring_provenance",
    "anchor_product",
    "accessory_keyword",
    "niche",
    "problem_and_scenario",
    "compatibility_scope",
    "value_mechanism",
    "anchor_lifecycle_profile",
    "official_accessory_gap",
    "integration_surface",
    "ecosystem_growth_signal",
    "signal_summary",
    "signal_evidence_ids",
    "competitor_url",
    "competitor_role",
    "competitor_role_evidence_ids",
    "monthly_sales",
    "research_decision",
    "score",
    "coverage",
    "confidence",
    "initial_risks",
    "next_validation",
    "human_confirmation",
}
REQUIRED_CANDIDATE_FIELDS = set(ALLOWED_CANDIDATE_FIELDS)
PROHIBITED_KEYS = {
    "sku_system_id",
    "product_id",
    "record_id",
    "app_token",
    "table_id",
}
ASIN_RE = re.compile(r"(?:/dp/|/gp/product/)([A-Z0-9]{10})(?:[/?#]|$)", re.IGNORECASE)
SHA256_RE = re.compile(r"^[a-f0-9]{64}$")
VALUE_MECHANISMS = {
    "FUNCTION_ENHANCEMENT",
    "PERSONALIZATION",
    "PROTECTION",
    "PAIN_RELIEF",
    "REPLACEMENT_REPAIR",
    "STORAGE_CONVENIENCE",
}
SCORING_CONTRACT_PATH = (
    Path(__file__).resolve().parents[1] / "contracts" / "scoring.json"
)
OPPORTUNITY_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "schemas"
    / "opportunity-candidates.schema.json"
)
QUALIFIED_ANCHOR_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "schemas" / "qualified-anchor.schema.json"
)
HUMAN_SELECTION_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "schemas"
    / "human-anchor-selection.schema.json"
)
HUMAN_EVIDENCE_REVIEW_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "schemas"
    / "human-anchor-evidence-review.schema.json"
)
ANCHOR_IDENTITY_RESOLUTION_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "schemas"
    / "anchor-identity-resolution.schema.json"
)
ANCHOR_CANDIDATES_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "schemas" / "anchor-candidates.schema.json"
)
ABA_SNAPSHOT_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1] / "schemas" / "aba-snapshot.schema.json"
)
HANDOFF_SCHEMA_PATH = (
    Path(__file__).resolve().parents[1]
    / "schemas"
    / "opportunity-handoff.schema.json"
)
SCORER_PATH = Path(__file__).with_name("score_opportunity.py")
COMPETITOR_ROLE_EVIDENCE_TYPES = {
    "amazon_demand",
    "traffic",
    "compatibility",
    "official_spec",
}
EFFECTIVE_E2_PLUS = {"E2", "E3", "E4"}


def _load_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read JSON {path}: {exc}") from exc


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _value_sha256(value: Any) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(
        value, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False
        )
        + "\n"
    ).encode("utf-8")


def _write_bundle(output_dir: Path, files: Mapping[str, bytes]) -> None:
    """Atomically publish an immutable two-file handoff directory."""

    output_dir = output_dir.expanduser().absolute()
    if output_dir.is_symlink():
        raise ValueError(f"handoff output directory must not be a symlink: {output_dir}")
    expected_names = set(files)
    if output_dir.exists():
        if not output_dir.is_dir():
            raise ValueError(f"handoff output exists and is not a directory: {output_dir}")
        existing_names = {item.name for item in output_dir.iterdir()}
        if existing_names == expected_names and all(
            (output_dir / name).is_file()
            and not (output_dir / name).is_symlink()
            and (output_dir / name).read_bytes() == payload
            for name, payload in files.items()
        ):
            return
        if existing_names:
            raise ValueError(
                "refusing to replace a non-identical or incomplete handoff directory"
            )
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(
            prefix=f".{output_dir.name}.",
            dir=output_dir.parent,
        )
    )
    try:
        for name, payload in files.items():
            path = staging / name
            with path.open("xb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
        try:
            os.replace(staging, output_dir)
        except OSError:
            if output_dir.is_dir() and not any(output_dir.iterdir()):
                output_dir.rmdir()
                os.replace(staging, output_dir)
            else:
                raise
    finally:
        if staging.exists():
            shutil.rmtree(staging)


def _walk_prohibited(value: Any, path: str = "$") -> list[str]:
    errors: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key in PROHIBITED_KEYS:
                errors.append(f"{path}.{key} is prohibited in an opportunity-only handoff")
            errors.extend(_walk_prohibited(child, f"{path}.{key}"))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            errors.extend(_walk_prohibited(child, f"{path}[{index}]"))
    return errors


def _nonempty_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _json_equal(left: Any, right: Any) -> bool:
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return float(left) == float(right)
    return type(left) is type(right) and left == right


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


def _schema_type_matches(value: Any, expected: str) -> bool:
    return {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "number": isinstance(value, (int, float)) and not isinstance(value, bool),
        "integer": isinstance(value, int) and not isinstance(value, bool),
        "boolean": isinstance(value, bool),
        "null": value is None,
    }.get(expected, False)


def _resolve_local_ref(root_schema: Mapping[str, Any], reference: str) -> Any:
    if not reference.startswith("#/"):
        raise ValueError(f"unsupported non-local schema reference: {reference}")
    current: Any = root_schema
    for raw_part in reference[2:].split("/"):
        part = raw_part.replace("~1", "/").replace("~0", "~")
        if not isinstance(current, dict) or part not in current:
            raise ValueError(f"unresolvable schema reference: {reference}")
        current = current[part]
    return current


def _schema_errors(
    value: Any,
    schema: Any,
    *,
    root_schema: Mapping[str, Any],
    path: str,
) -> list[str]:
    if not isinstance(schema, dict):
        return [f"{path} schema must be an object"]
    errors: list[str] = []
    if "$ref" in schema:
        try:
            target = _resolve_local_ref(root_schema, str(schema["$ref"]))
        except ValueError as exc:
            return [f"{path}: {exc}"]
        errors.extend(
            _schema_errors(value, target, root_schema=root_schema, path=path)
        )
        schema = {key: item for key, item in schema.items() if key != "$ref"}
        if not schema:
            return errors

    for keyword in ("allOf",):
        branches = schema.get(keyword)
        if isinstance(branches, list):
            for branch in branches:
                errors.extend(
                    _schema_errors(
                        value, branch, root_schema=root_schema, path=path
                    )
                )
    for keyword, required_matches in (("anyOf", 1), ("oneOf", 1)):
        branches = schema.get(keyword)
        if isinstance(branches, list):
            matches = sum(
                not _schema_errors(
                    value, branch, root_schema=root_schema, path=path
                )
                for branch in branches
            )
            invalid = matches < required_matches or (
                keyword == "oneOf" and matches != 1
            )
            if invalid:
                errors.append(f"{path} does not satisfy {keyword}")
    condition = schema.get("if")
    if isinstance(condition, dict):
        condition_matches = not _schema_errors(
            value,
            condition,
            root_schema=root_schema,
            path=path,
        )
        branch_name = "then" if condition_matches else "else"
        branch = schema.get(branch_name)
        if isinstance(branch, dict):
            errors.extend(
                _schema_errors(
                    value,
                    branch,
                    root_schema=root_schema,
                    path=path,
                )
            )

    if "const" in schema and not _json_equal(value, schema["const"]):
        errors.append(f"{path} must equal {schema['const']!r}")
    if "enum" in schema and not any(_json_equal(value, item) for item in schema["enum"]):
        errors.append(f"{path} is outside the allowed enum")
    declared_type = schema.get("type")
    if declared_type is not None:
        allowed_types = (
            [declared_type] if isinstance(declared_type, str) else declared_type
        )
        if not isinstance(allowed_types, list) or not any(
            isinstance(item, str) and _schema_type_matches(value, item)
            for item in allowed_types
        ):
            return errors + [f"{path} has an invalid type"]

    if isinstance(value, dict):
        required = schema.get("required", [])
        if isinstance(required, list):
            for name in required:
                if name not in value:
                    errors.append(f"{path}.{name} is required")
        properties = schema.get("properties", {})
        properties = properties if isinstance(properties, dict) else {}
        for name, child in value.items():
            child_path = f"{path}.{name}"
            if name in properties:
                errors.extend(
                    _schema_errors(
                        child,
                        properties[name],
                        root_schema=root_schema,
                        path=child_path,
                    )
                )
            else:
                additional = schema.get("additionalProperties", True)
                if additional is False:
                    errors.append(f"{child_path} is not allowed")
                elif isinstance(additional, dict):
                    errors.extend(
                        _schema_errors(
                            child,
                            additional,
                            root_schema=root_schema,
                            path=child_path,
                        )
                    )
    elif isinstance(value, list):
        minimum = schema.get("minItems")
        maximum = schema.get("maxItems")
        if isinstance(minimum, int) and len(value) < minimum:
            errors.append(f"{path} must contain at least {minimum} items")
        if isinstance(maximum, int) and len(value) > maximum:
            errors.append(f"{path} must contain at most {maximum} items")
        if schema.get("uniqueItems") is True:
            fingerprints = [
                json.dumps(item, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                for item in value
            ]
            if len(fingerprints) != len(set(fingerprints)):
                errors.append(f"{path} must contain unique items")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, child in enumerate(value):
                errors.extend(
                    _schema_errors(
                        child,
                        item_schema,
                        root_schema=root_schema,
                        path=f"{path}[{index}]",
                    )
                )
        contains = schema.get("contains")
        if isinstance(contains, dict):
            matches = sum(
                not _schema_errors(
                    child,
                    contains,
                    root_schema=root_schema,
                    path=f"{path}[]",
                )
                for child in value
            )
            minimum_contains = schema.get("minContains", 1)
            maximum_contains = schema.get("maxContains")
            if isinstance(minimum_contains, int) and matches < minimum_contains:
                errors.append(
                    f"{path} contains fewer than {minimum_contains} matching items"
                )
            if isinstance(maximum_contains, int) and matches > maximum_contains:
                errors.append(
                    f"{path} contains more than {maximum_contains} matching items"
                )
    elif isinstance(value, str):
        minimum = schema.get("minLength")
        maximum = schema.get("maxLength")
        if isinstance(minimum, int) and len(value) < minimum:
            errors.append(f"{path} is shorter than {minimum} characters")
        if isinstance(maximum, int) and len(value) > maximum:
            errors.append(f"{path} is longer than {maximum} characters")
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and re.search(pattern, value) is None:
            errors.append(f"{path} does not match the required pattern")
        if schema.get("format") == "date":
            try:
                dt.date.fromisoformat(value)
            except ValueError:
                errors.append(f"{path} must be an ISO date")
        elif schema.get("format") == "date-time":
            try:
                parsed_datetime = dt.datetime.fromisoformat(
                    value.replace("Z", "+00:00")
                )
                if parsed_datetime.utcoffset() is None:
                    raise ValueError("timezone offset is required")
            except ValueError:
                errors.append(f"{path} must be an ISO datetime with timezone")
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(schema.get("minimum"), (int, float)) and value < schema["minimum"]:
            errors.append(f"{path} is below the minimum")
        if isinstance(schema.get("maximum"), (int, float)) and value > schema["maximum"]:
            errors.append(f"{path} is above the maximum")
        if isinstance(schema.get("exclusiveMinimum"), (int, float)) and value <= schema[
            "exclusiveMinimum"
        ]:
            errors.append(f"{path} must be above the exclusive minimum")
    return errors


def _validate_against_schema(
    value: Any, schema_path: Path, *, label: str
) -> list[str]:
    try:
        schema = _load_json(schema_path)
    except ValueError as exc:
        return [f"{label} schema cannot be read: {exc}"]
    if not isinstance(schema, dict):
        return [f"{label} schema must be an object"]
    return _schema_errors(value, schema, root_schema=schema, path=label)


def _artifact_path(source_path: Path, value: Any) -> Path | None:
    if not _nonempty_string(value):
        return None
    path = Path(str(value)).expanduser()
    # Keep the final path component unresolved so a symlink artifact cannot
    # silently pass the explicit symlink rejection below.
    return path.absolute() if path.is_absolute() else (source_path.parent / path).absolute()


def _validate_retained_raw_file(
    snapshot: Mapping[str, Any],
    snapshot_path: Path,
    *,
    label: str,
) -> tuple[list[str], Path | None]:
    raw_file = snapshot.get("raw_file")
    if not isinstance(raw_file, dict):
        return [f"{label}.raw_file must be present for an accepted snapshot"], None
    retained_value = raw_file.get("retained_path")
    if not _nonempty_string(retained_value):
        return [f"{label}.raw_file.retained_path must be non-empty"], None
    retained = Path(str(retained_value))
    if retained.is_absolute() or ".." in retained.parts:
        return [
            f"{label}.raw_file.retained_path must stay inside the snapshot directory"
        ], None
    snapshot_root = snapshot_path.parent.resolve()
    cursor = snapshot_root
    for part in retained.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return [f"{label}.raw_file path must not contain symlinks: {cursor}"], None
    try:
        raw_path = cursor.resolve(strict=True)
        raw_path.relative_to(snapshot_root)
    except (FileNotFoundError, ValueError):
        return [
            f"{label}.raw_file.retained_path must resolve inside the snapshot directory"
        ], None
    errors: list[str] = []
    if not raw_path.is_file():
        errors.append(f"{label}.raw_file must resolve to a regular file")
        return errors, None
    if _sha256(raw_path) != raw_file.get("sha256"):
        errors.append(f"{label}.raw_file SHA-256 does not match the retained bytes")
    if raw_path.stat().st_size != raw_file.get("byte_size"):
        errors.append(f"{label}.raw_file byte_size does not match the retained bytes")
    return errors, raw_path


def _validate_sha_artifact(
    *,
    source_path: Path,
    artifact_path: Any,
    expected_sha256: Any,
    label: str,
) -> tuple[list[str], Path | None]:
    errors: list[str] = []
    resolved = _artifact_path(source_path, artifact_path)
    if resolved is None:
        return [f"{label}.path must be a non-empty string"], None
    if not isinstance(expected_sha256, str) or not SHA256_RE.fullmatch(
        expected_sha256
    ):
        errors.append(f"{label}.sha256 must be a lowercase SHA-256")
    if resolved.is_symlink():
        errors.append(f"{label} must not be a symlink: {resolved}")
        return errors, resolved
    if not resolved.is_file():
        errors.append(f"{label} does not exist: {resolved}")
        return errors, resolved
    actual = _sha256(resolved)
    if isinstance(expected_sha256, str) and actual != expected_sha256:
        errors.append(
            f"{label}.sha256 mismatch: expected {expected_sha256}, got {actual}"
        )
    return errors, resolved


def _validate_anchor_qualification(
    qualification: Any,
    *,
    path: str,
) -> list[str]:
    errors: list[str] = []
    if not isinstance(qualification, dict):
        return [f"{path}.qualified anchor qualification must be an object"]
    try:
        scoring = _load_json(SCORING_CONTRACT_PATH)
    except ValueError as exc:
        return [f"{path}.scoring contract cannot be read: {exc}"]
    if not isinstance(scoring, dict):
        return [f"{path}.scoring contract must be an object"]
    scoring_sha = _sha256(SCORING_CONTRACT_PATH)
    if qualification.get("scoring_contract_version") != scoring.get(
        "contract_version"
    ):
        errors.append(
            f"{path}.qualified anchor scoring_contract_version does not match "
            "contracts/scoring.json"
        )
    if qualification.get("scoring_contract_sha256") != scoring_sha:
        errors.append(
            f"{path}.qualified anchor scoring_contract_sha256 does not match "
            "contracts/scoring.json"
        )
    if qualification.get("card") != "anchor":
        errors.append(f"{path}.qualified anchor card must equal anchor")
    anchor_contract = scoring.get("cards", {}).get("anchor")
    if not isinstance(anchor_contract, dict):
        return errors + [f"{path}.scoring contract has no anchor card"]
    expected_dimensions = anchor_contract.get("dimensions")
    dimensions = qualification.get("dimensions")
    if not isinstance(expected_dimensions, dict) or not isinstance(dimensions, dict):
        return errors + [
            f"{path}.qualified anchor dimensions must match the scoring contract"
        ]
    if set(dimensions) != set(expected_dimensions):
        errors.append(
            f"{path}.qualified anchor dimensions must exactly match "
            "contracts/scoring.json"
        )
        return errors

    required_dimensions = set(anchor_contract.get("required_dimensions", []))
    used_evidence: dict[str, str] = {}
    covered_weight = 0.0
    covered_points = 0.0
    rating_max = float(scoring.get("scale", {}).get("max", 4))
    for name, definition in expected_dimensions.items():
        dimension = dimensions.get(name)
        dimension_path = f"{path}.qualified anchor dimension {name}"
        if not isinstance(dimension, dict) or set(dimension) != {
            "score",
            "coverage",
            "evidence_refs",
        }:
            errors.append(f"{dimension_path} is incomplete")
            continue
        score = dimension.get("score")
        coverage = dimension.get("coverage")
        refs = dimension.get("evidence_refs")
        if (
            not isinstance(refs, list)
            or len(refs) != len(set(refs))
            or any(not _nonempty_string(ref) for ref in refs)
        ):
            errors.append(f"{dimension_path}.evidence_refs is invalid")
            refs = []
        for ref in refs:
            previous = used_evidence.get(str(ref))
            if previous is not None and previous != name:
                errors.append(
                    f"{dimension_path} reuses evidence {ref!r} from dimension {previous}"
                )
            else:
                used_evidence[str(ref)] = name
        covered = coverage == 100
        missing = coverage == 0
        numeric_score = isinstance(score, (int, float)) and not isinstance(score, bool)
        if covered:
            if not numeric_score or not 0 <= float(score) <= rating_max or not refs:
                errors.append(
                    f"{dimension_path} requires a 0..{rating_max:g} score and "
                    "evidence when coverage is 100"
                )
                continue
            weight = float(definition.get("weight", 0))
            covered_weight += weight
            covered_points += float(score) / rating_max * weight
        elif missing:
            if score is not None or refs:
                errors.append(
                    f"{dimension_path} must use score=null and no evidence when "
                    "coverage is 0"
                )
        else:
            errors.append(f"{dimension_path}.coverage must equal 0 or 100")
        if name in required_dimensions and not covered:
            errors.append(f"{dimension_path} is required and must be covered")

    total_weight = float(anchor_contract.get("total_weight", 0))
    expected_coverage = (
        round(covered_weight / total_weight * 100, 2) if total_weight else 0.0
    )
    expected_score = (
        round(covered_points / covered_weight * 100, 2)
        if covered_weight
        else None
    )
    score = qualification.get("score")
    coverage = qualification.get("coverage")
    if (
        not isinstance(score, (int, float))
        or isinstance(score, bool)
        or expected_score is None
        or abs(float(score) - expected_score) > 1e-6
    ):
        errors.append(
            f"{path}.qualified anchor score must equal recomputed score "
            f"{expected_score}"
        )
    if (
        not isinstance(coverage, (int, float))
        or isinstance(coverage, bool)
        or abs(float(coverage) - expected_coverage) > 1e-6
    ):
        errors.append(
            f"{path}.qualified anchor coverage must equal recomputed coverage "
            f"{expected_coverage}"
        )
    gate = anchor_contract.get("market_gate", {})
    if (
        expected_score is None
        or expected_score < float(gate.get("advance_at", 75))
        or expected_coverage < float(gate.get("min_coverage", 80))
    ):
        errors.append(
            f"{path}.qualified anchor does not pass the current anchor market gate"
        )
    return errors


def _load_scorer_module() -> Any:
    spec = importlib.util.spec_from_file_location(
        "big_product_accessory_score_for_handoff", SCORER_PATH
    )
    if spec is None or spec.loader is None:
        raise ValueError("cannot load score_opportunity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _validate_scoring_provenance(
    provenance: Any,
    *,
    source_path: Path,
    label: str,
    expected_run_id: str,
    expected_opportunity_id: str,
    expected_scope: str,
    expected_decision: str,
) -> tuple[list[str], Mapping[str, Any] | None]:
    errors: list[str] = []
    if not isinstance(provenance, dict):
        return [f"{label} must be an object"], None
    expected_fields = {
        "input_path",
        "input_sha256",
        "result_path",
        "result_sha256",
        "run_id",
        "opportunity_id",
        "decision_scope",
        "decision",
    }
    if set(provenance) != expected_fields:
        errors.append(f"{label} fields do not match the scoring provenance contract")
    input_errors, input_path = _validate_sha_artifact(
        source_path=source_path,
        artifact_path=provenance.get("input_path"),
        expected_sha256=provenance.get("input_sha256"),
        label=f"{label}.input",
    )
    result_errors, result_path = _validate_sha_artifact(
        source_path=source_path,
        artifact_path=provenance.get("result_path"),
        expected_sha256=provenance.get("result_sha256"),
        label=f"{label}.result",
    )
    errors.extend(input_errors)
    errors.extend(result_errors)
    if (
        provenance.get("run_id") != expected_run_id
        or provenance.get("opportunity_id") != expected_opportunity_id
        or provenance.get("decision_scope") != expected_scope
        or provenance.get("decision") != expected_decision
    ):
        errors.append(
            f"{label} run_id, identity, scope, or decision does not match "
            "the object"
        )
    if input_path is None or result_path is None:
        return errors, None
    if not input_path.is_file() or not result_path.is_file():
        return errors, None
    try:
        scoring_input = _load_json(input_path)
        stored_result = _load_json(result_path)
        scoring_contract = _load_json(SCORING_CONTRACT_PATH)
        scorer = _load_scorer_module()
        recomputed = scorer.evaluate(scoring_input, scoring_contract)
    except (ValueError, OSError) as exc:
        errors.append(f"{label} cannot be recomputed: {exc}")
        return errors, None
    if (
        not isinstance(scoring_input, dict)
        or scoring_input.get("run_id") != expected_run_id
    ):
        errors.append(f"{label}.input run_id does not match the object")
    if stored_result != recomputed:
        errors.append(f"{label}.result does not equal a fresh scorer evaluation")
    if not isinstance(stored_result, dict):
        return errors + [f"{label}.result must be an object"], None
    if stored_result.get("ok") is not True or stored_result.get("errors") != []:
        errors.append(f"{label}.result is not a successful score evaluation")
    if not (
        stored_result.get("run_id") == expected_run_id
        and stored_result.get("opportunity_id") == expected_opportunity_id
        and stored_result.get("decision_scope") == expected_scope
        and stored_result.get("decision") == expected_decision
    ):
        errors.append(f"{label}.result identity, scope, or decision is invalid")
    return errors, stored_result


def _scoring_input_from_provenance(
    provenance: Any,
    *,
    source_path: Path,
) -> Mapping[str, Any] | None:
    if not isinstance(provenance, dict):
        return None
    input_path = _artifact_path(source_path, provenance.get("input_path"))
    if input_path is None or input_path.is_symlink() or not input_path.is_file():
        return None
    try:
        value = _load_json(input_path)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _qualified_snapshot_from_batch(
    data: Mapping[str, Any], *, source_path: Path
) -> Mapping[str, Any] | None:
    qualified_path = _artifact_path(source_path, data.get("snapshot_path"))
    if (
        qualified_path is None
        or qualified_path.is_symlink()
        or not qualified_path.is_file()
    ):
        return None
    expected_sha = data.get("snapshot_sha256")
    if (
        not isinstance(expected_sha, str)
        or _sha256(qualified_path) != expected_sha
    ):
        return None
    try:
        value = _load_json(qualified_path)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _validate_ecosystem_score_binding(
    *,
    data: Mapping[str, Any],
    candidate: Mapping[str, Any],
    score_input: Mapping[str, Any] | None,
    qualified: Mapping[str, Any] | None,
    path: str,
) -> list[str]:
    if not isinstance(score_input, Mapping):
        return [f"{path}.ecosystem score input cannot be loaded"]
    errors: list[str] = []
    if score_input.get("marketplace") != data.get("marketplace"):
        errors.append(
            f"{path}.ecosystem score input marketplace does not match the batch"
        )
    if score_input.get("as_of") != data.get("as_of"):
        errors.append(
            f"{path}.ecosystem score input as_of does not match the batch"
        )
    if score_input.get("currency") != "USD":
        errors.append(
            f"{path}.ecosystem score input currency must be USD for Amazon US"
        )

    candidate_anchor = candidate.get("anchor_product")
    candidate_anchor = (
        candidate_anchor if isinstance(candidate_anchor, Mapping) else {}
    )
    expected_hero = {
        "name": candidate_anchor.get("name"),
        "brand": candidate_anchor.get("brand"),
        "model": candidate_anchor.get("model"),
        "series": candidate_anchor.get("series"),
        "market_type": candidate_anchor.get("market_type"),
        "compatibility_scope": candidate.get("compatibility_scope"),
    }
    if score_input.get("hero_product") != expected_hero:
        errors.append(
            f"{path}.ecosystem score input hero_product is not bound to the "
            "opportunity and QualifiedAnchor"
        )

    qualified_anchor = (
        qualified.get("anchor") if isinstance(qualified, Mapping) else None
    )
    expected_context = {
        "anchor_candidate_id": candidate_anchor.get("anchor_id"),
        "model_tree_sha256": _value_sha256(
            qualified_anchor.get("model_tree")
            if isinstance(qualified_anchor, Mapping)
            else None
        ),
        "selected_model_node_ids": candidate.get("model_node_ids"),
    }
    if not isinstance(qualified_anchor, Mapping):
        errors.append(
            f"{path}.ecosystem score input cannot bind a missing QualifiedAnchor"
        )
    elif score_input.get("context_binding") != expected_context:
        errors.append(
            f"{path}.ecosystem score input context_binding does not match the "
            "QualifiedAnchor model tree and opportunity model nodes"
        )
    return errors


def _validate_competitor_role_evidence(
    *,
    candidate: Mapping[str, Any],
    score_input: Mapping[str, Any] | None,
    score_result: Mapping[str, Any] | None,
    path: str,
) -> list[str]:
    errors: list[str] = []
    refs = candidate.get("competitor_role_evidence_ids")
    if not isinstance(refs, list):
        return [f"{path}.competitor_role_evidence_ids must be an array"]
    if len(refs) != len(set(refs)) or any(
        not _nonempty_string(ref) for ref in refs
    ):
        errors.append(
            f"{path}.competitor_role_evidence_ids must contain unique, "
            "non-empty evidence ids"
        )
    competitor_url = candidate.get("competitor_url")
    if competitor_url is None:
        if refs:
            errors.append(
                f"{path}.competitor_role_evidence_ids must be empty when "
                "competitor_url is null"
            )
        return errors
    if not refs:
        return errors + [
            f"{path}.competitor_role_evidence_ids must be non-empty when "
            "competitor_url is set"
        ]
    if not isinstance(score_input, dict) or not isinstance(score_result, dict):
        return errors + [
            f"{path}.competitor_role_evidence_ids cannot be verified without "
            "the bound scoring input and result"
        ]
    competitor_match = ASIN_RE.search(str(competitor_url))
    competitor_asin = (
        competitor_match.group(1).upper() if competitor_match is not None else None
    )
    if competitor_asin is None:
        errors.append(
            f"{path}.competitor_url must contain an Amazon /dp/{{ASIN}} or "
            "/gp/product/{ASIN} detail path"
        )

    used_ids = _matching_evidence_refs(score_result)
    evidence_by_id = {
        str(evidence.get("id")): evidence
        for evidence in score_input.get("evidence", [])
        if isinstance(evidence, dict) and evidence.get("id")
    }
    effective_levels = score_result.get("evidence_effective_levels", {})
    for evidence_id in refs:
        evidence_id = str(evidence_id)
        evidence = evidence_by_id.get(evidence_id)
        if evidence_id not in used_ids:
            errors.append(
                f"{path}.competitor_role_evidence_ids contains evidence not "
                f"actually used by the opportunity score: {evidence_id}"
            )
        if not isinstance(evidence, dict):
            errors.append(
                f"{path}.competitor_role_evidence_ids is not present in the "
                f"opportunity score input: {evidence_id}"
            )
            continue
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
        if effective_level not in EFFECTIVE_E2_PLUS:
            errors.append(
                f"{path}.competitor role evidence must have an effective "
                f"E2+ level: {evidence_id}"
            )
        if evidence.get("claim_type") != "FACT":
            errors.append(
                f"{path}.competitor role evidence must be a FACT: {evidence_id}"
            )
        if evidence.get("market_evidence_eligible") is not True:
            errors.append(
                f"{path}.competitor role evidence must be market-evidence "
                f"eligible: {evidence_id}"
            )
        if evidence.get("stage_allocation") != "ECOSYSTEM_ONLY":
            errors.append(
                f"{path}.competitor role evidence must be allocated only to "
                f"the accessory ecosystem: {evidence_id}"
            )
        if evidence.get("evidence_type") not in COMPETITOR_ROLE_EVIDENCE_TYPES:
            errors.append(
                f"{path}.competitor role evidence must establish an accessory "
                f"or compatibility role: {evidence_id}"
            )
        if (
            competitor_asin is not None
            and str(evidence.get("entity_or_query") or "").strip().upper()
            != competitor_asin
        ):
            errors.append(
                f"{path}.competitor role evidence must bind "
                f"entity_or_query exactly to ASIN {competitor_asin}: {evidence_id}"
            )
    return errors


def _validate_model_tree(
    anchor: Mapping[str, Any], *, path: str
) -> tuple[list[str], dict[str, Mapping[str, Any]]]:
    errors: list[str] = []
    tree = anchor.get("model_tree")
    if not isinstance(tree, dict):
        return [f"{path}.model_tree must be an object"], {}
    nodes = tree.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return [f"{path}.model_tree.nodes must be non-empty"], {}
    node_by_id: dict[str, Mapping[str, Any]] = {}
    for index, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(f"{path}.model_tree.nodes[{index}] must be an object")
            continue
        node_id = node.get("node_id")
        if not _nonempty_string(node_id):
            errors.append(f"{path}.model_tree.nodes[{index}].node_id is invalid")
        elif str(node_id) in node_by_id:
            errors.append(f"{path}.model_tree has duplicate node_id {node_id}")
        else:
            node_by_id[str(node_id)] = node
        node_refs = node.get("evidence_refs")
        if (
            not isinstance(node_refs, list)
            or not node_refs
            or len(node_refs) != len(set(node_refs))
            or any(not _nonempty_string(ref) for ref in node_refs)
        ):
            errors.append(
                f"{path}.model_tree.nodes[{index}].evidence_refs is invalid"
            )
        attributes = node.get("attributes")
        if not isinstance(attributes, list):
            errors.append(
                f"{path}.model_tree.nodes[{index}].attributes must be an array"
            )
            continue
        for attribute_index, attribute in enumerate(attributes):
            attribute_path = (
                f"{path}.model_tree.nodes[{index}].attributes[{attribute_index}]"
            )
            if not isinstance(attribute, dict):
                errors.append(f"{attribute_path} must be an object")
                continue
            refs = attribute.get("evidence_refs")
            if (
                not isinstance(refs, list)
                or not refs
                or len(refs) != len(set(refs))
                or any(not _nonempty_string(ref) for ref in refs)
            ):
                errors.append(f"{attribute_path}.evidence_refs is invalid")
    roots = tree.get("root_node_ids")
    if not isinstance(roots, list) or not roots:
        errors.append(f"{path}.model_tree.root_node_ids must be non-empty")
        roots = []
    for root in roots:
        node = node_by_id.get(str(root))
        if node is None:
            errors.append(f"{path}.model_tree root {root!r} does not exist")
        elif node.get("parent_node_id") is not None:
            errors.append(f"{path}.model_tree root {root!r} must have no parent")
    declared_roots = {str(item) for item in roots}
    actual_roots = {
        node_id
        for node_id, node in node_by_id.items()
        if node.get("parent_node_id") is None
    }
    if declared_roots != actual_roots:
        errors.append(
            f"{path}.model_tree root_node_ids must exactly equal all parentless nodes"
        )
    for node_id, node in node_by_id.items():
        parent = node.get("parent_node_id")
        if parent is not None and str(parent) not in node_by_id:
            errors.append(f"{path}.model_tree node {node_id!r} has a missing parent")
        seen: set[str] = set()
        current: str | None = node_id
        while current is not None:
            if current in seen:
                errors.append(f"{path}.model_tree contains a cycle at {current!r}")
                break
            seen.add(current)
            current_node = node_by_id.get(current)
            if current_node is None:
                break
            parent_value = current_node.get("parent_node_id")
            current = str(parent_value) if parent_value is not None else None
        if seen and not (seen & declared_roots):
            errors.append(
                f"{path}.model_tree node {node_id!r} is not reachable from a root"
            )
    selected = anchor.get("selected_model_node_ids")
    if not isinstance(selected, list) or not selected:
        errors.append(f"{path}.selected_model_node_ids must be non-empty")
        selected = []
    for node_id in selected:
        node = node_by_id.get(str(node_id))
        if node is None:
            errors.append(f"{path}.selected model node {node_id!r} does not exist")
        elif node.get("compatibility_status") != "IN_SCOPE":
            errors.append(f"{path}.selected model node {node_id!r} is not IN_SCOPE")
    identity_level = anchor.get("identity_level")
    if identity_level is None:
        identity = anchor.get("identity")
        identity_level = (
            identity.get("identity_level")
            if isinstance(identity, dict)
            else None
        )
    selected_types = {
        str(node_by_id[str(node_id)].get("node_type") or "").upper()
        for node_id in selected
        if str(node_id) in node_by_id
    }
    required_selected_types = {
        "MODEL": {"MODEL"},
        "SERIES": {"SERIES", "MODEL"},
        "PLATFORM": {"PLATFORM", "SERIES", "MODEL"},
    }
    allowed_types = required_selected_types.get(str(identity_level))
    if allowed_types is not None and not (selected_types & allowed_types):
        errors.append(
            f"{path}.selected model nodes are not specific enough for "
            f"identity_level {identity_level}"
        )
    declared_dimensions = tree.get("compatibility_dimensions")
    if not isinstance(declared_dimensions, list) or not declared_dimensions:
        errors.append(f"{path}.model_tree.compatibility_dimensions must be non-empty")
    else:
        declared_dimension_set = {str(item) for item in declared_dimensions}
        for selected_node_id in selected:
            current_id = str(selected_node_id)
            if current_id not in node_by_id:
                continue
            lineage_dimensions: set[str] = set()
            lineage_seen: set[str] = set()
            while current_id not in lineage_seen:
                lineage_seen.add(current_id)
                current_node = node_by_id.get(current_id)
                if current_node is None:
                    break
                if current_node.get("compatibility_status") == "OUT_OF_SCOPE":
                    errors.append(
                        f"{path}.selected model node {selected_node_id!r} has "
                        f"OUT_OF_SCOPE node {current_id!r} in its lineage"
                    )
                node_type = str(
                    current_node.get("node_type") or ""
                ).strip().upper()
                if node_type:
                    lineage_dimensions.add(node_type)
                for attribute in current_node.get("attributes", []):
                    if not isinstance(attribute, dict):
                        continue
                    attribute_name = re.sub(
                        r"[^A-Z0-9]+",
                        "_",
                        str(attribute.get("name") or "").strip().upper(),
                    ).strip("_")
                    if attribute_name:
                        lineage_dimensions.add(attribute_name)
                parent = current_node.get("parent_node_id")
                if parent is None:
                    break
                current_id = str(parent)
            missing_dimensions = sorted(
                declared_dimension_set - lineage_dimensions
            )
            if missing_dimensions:
                errors.append(
                    f"{path}.selected model node {selected_node_id!r} lineage "
                    "does not represent compatibility dimensions: "
                    + ", ".join(missing_dimensions)
                )
    return errors, node_by_id


def _model_tree_evidence_refs(anchor: Mapping[str, Any]) -> set[str]:
    refs: set[str] = set()
    tree = anchor.get("model_tree")
    nodes = tree.get("nodes", []) if isinstance(tree, dict) else []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        refs.update(
            str(ref)
            for ref in node.get("evidence_refs", [])
            if isinstance(ref, str) and ref
        )
        for attribute in node.get("attributes", []):
            if not isinstance(attribute, dict):
                continue
            refs.update(
                str(ref)
                for ref in attribute.get("evidence_refs", [])
                if isinstance(ref, str) and ref
            )
    return refs


def _resolved_identity_projection(
    resolved_anchor: Mapping[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    tree = resolved_anchor.get("model_tree")
    nodes = tree.get("nodes", []) if isinstance(tree, dict) else []
    selected = set(resolved_anchor.get("selected_model_node_ids", []))
    node_by_id = {
        str(node.get("node_id")): node
        for node in nodes
        if isinstance(node, dict) and node.get("node_id")
    }
    context_nodes: list[Mapping[str, Any]] = []
    context_ids: set[str] = set()
    for selected_id in selected:
        lineage: list[Mapping[str, Any]] = []
        current = node_by_id.get(str(selected_id))
        lineage_ids: set[str] = set()
        while current is not None:
            current_id = str(current.get("node_id"))
            if current_id in lineage_ids:
                break
            lineage_ids.add(current_id)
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
    identity = {
        "canonical_name": resolved_anchor.get("name"),
        "brand": resolved_anchor.get("brand"),
        "series": resolved_anchor.get("series"),
        "model": resolved_anchor.get("model"),
        "platform": resolved_anchor.get("platform"),
        "generation": inferred["generation"],
        "model_year": inferred["model_year"],
        "size": inferred["size"],
        "region": inferred["region"],
        "variant": inferred["variant"],
        "identity_level": resolved_anchor.get("identity_level"),
        "compatibility_scope": list(
            resolved_anchor.get("compatibility_scope", [])
        ),
        "exclusions": exclusions,
    }
    aliases = [
        {
            "value": alias,
            "alias_type": "SEARCH_ALIAS",
            "marketplace": None,
        }
        for alias in resolved_anchor.get("aliases", [])
        if isinstance(alias, str) and alias
    ]
    return identity, aliases


def _validate_identity_resolution_provenance(
    *,
    qualified: Mapping[str, Any],
    qualified_path: Path,
    qualified_anchor: Mapping[str, Any] | None,
    selection: Mapping[str, Any] | None,
    selection_path: Path | None,
    path: str,
) -> list[str]:
    errors: list[str] = []
    provenance = qualified.get("identity_resolution_provenance")
    if not isinstance(provenance, dict):
        return [
            f"{path}.qualified anchor identity_resolution_provenance is required"
        ]
    artifact_errors, resolution_path = _validate_sha_artifact(
        source_path=qualified_path,
        artifact_path=provenance.get("artifact_path"),
        expected_sha256=provenance.get("sha256"),
        label=f"{path}.qualified anchor identity resolution",
    )
    errors.extend(artifact_errors)
    if resolution_path is None or not resolution_path.is_file():
        return errors
    try:
        resolution = _load_json(resolution_path)
    except ValueError as exc:
        return errors + [
            f"{path}.qualified anchor identity resolution cannot be read: {exc}"
        ]
    errors.extend(
        _validate_against_schema(
            resolution,
            ANCHOR_IDENTITY_RESOLUTION_SCHEMA_PATH,
            label=f"{path}.qualified anchor identity resolution",
        )
    )
    if not isinstance(resolution, dict):
        return errors + [
            f"{path}.qualified anchor identity resolution must be an object"
        ]

    for field in ("resolution_id", "status", "resolved_by", "resolved_at"):
        if resolution.get(field) != provenance.get(field):
            errors.append(
                f"{path}.qualified anchor identity resolution {field} "
                "does not match provenance"
            )
    if resolution.get("candidate_id") != qualified.get("qualified_anchor_id"):
        errors.append(
            f"{path}.qualified anchor identity resolution candidate_id "
            "does not match QualifiedAnchor"
        )
    for field in ("run_id", "marketplace", "as_of"):
        if resolution.get(field) != qualified.get(field):
            errors.append(
                f"{path}.qualified anchor identity resolution {field} "
                "does not match QualifiedAnchor"
            )

    resolution_batch = resolution.get("candidate_batch")
    resolution_candidate: Mapping[str, Any] | None = None
    selection_batch = (
        selection.get("candidate_batch")
        if isinstance(selection, dict)
        else None
    )
    if not isinstance(resolution_batch, dict):
        errors.append(
            f"{path}.qualified anchor identity resolution candidate_batch "
            "must be an object"
        )
    else:
        batch_errors, resolution_batch_path = _validate_sha_artifact(
            source_path=resolution_path,
            artifact_path=resolution_batch.get("artifact_path"),
            expected_sha256=resolution_batch.get("sha256"),
            label=(
                f"{path}.qualified anchor identity resolution candidate_batch"
            ),
        )
        errors.extend(batch_errors)
        if resolution_batch_path is not None and resolution_batch_path.is_file():
            try:
                resolution_batch_document = _load_json(resolution_batch_path)
            except ValueError as exc:
                errors.append(
                    f"{path}.qualified anchor identity resolution candidate "
                    f"batch cannot be read: {exc}"
                )
            else:
                if isinstance(resolution_batch_document, dict):
                    for item in resolution_batch_document.get(
                        "machine_candidates", []
                    ):
                        if (
                            isinstance(item, Mapping)
                            and item.get("candidate_id")
                            == resolution.get("candidate_id")
                        ):
                            resolution_candidate = item
                            break
                if resolution_candidate is None:
                    errors.append(
                        f"{path}.qualified anchor identity resolution candidate "
                        "is missing from the bound machine batch"
                    )
        if isinstance(selection_batch, dict):
            for field in ("sha256", "batch_id"):
                if resolution_batch.get(field) != selection_batch.get(field):
                    errors.append(
                        f"{path}.qualified anchor identity resolution "
                        f"candidate_batch {field} does not match selection"
                    )
            selection_batch_path = (
                _artifact_path(
                    selection_path,
                    selection_batch.get("artifact_path"),
                )
                if selection_path is not None
                else None
            )
            if (
                resolution_batch_path is not None
                and selection_batch_path is not None
                and resolution_batch_path.absolute()
                != selection_batch_path.absolute()
            ):
                errors.append(
                    f"{path}.qualified anchor identity resolution "
                    "candidate_batch path does not match selection"
                )

    resolved_anchor = resolution.get("resolved_anchor")
    if not isinstance(resolved_anchor, dict):
        return errors + [
            f"{path}.qualified anchor identity resolution resolved_anchor "
            "must be an object"
        ]
    try:
        candidate_schema = _load_json(ANCHOR_CANDIDATES_SCHEMA_PATH)
        anchor_schema = _resolve_local_ref(
            candidate_schema, "#/$defs/anchorIdentity"
        )
        errors.extend(
            _schema_errors(
                resolved_anchor,
                anchor_schema,
                root_schema=candidate_schema,
                path=(
                    f"{path}.qualified anchor identity resolution."
                    "resolved_anchor"
                ),
            )
        )
    except ValueError as exc:
        errors.append(
            f"{path}.qualified anchor identity resolution schema cannot be "
            f"loaded: {exc}"
        )
    if resolved_anchor.get("resolution_status") != "RESOLVED":
        errors.append(
            f"{path}.qualified anchor identity resolution must contain a "
            "RESOLVED anchor"
        )
    if resolved_anchor.get("resolution_basis") not in {
        "OFFICIAL_MODEL_TREE",
        "HUMAN_VERIFIED",
    }:
        errors.append(
            f"{path}.qualified anchor identity resolution must use an "
            "official or human-verified basis"
        )
    tree_errors, _ = _validate_model_tree(
        resolved_anchor,
        path=(
            f"{path}.qualified anchor identity resolution.resolved_anchor"
        ),
    )
    errors.extend(tree_errors)
    declared_refs = {
        str(ref)
        for ref in resolution.get("resolution_evidence_refs", [])
        if isinstance(ref, str) and ref
    }
    tree_refs = _model_tree_evidence_refs(resolved_anchor)
    if not tree_refs or declared_refs != tree_refs:
        errors.append(
            f"{path}.qualified anchor identity resolution evidence refs "
            "must exactly match the resolved model tree"
        )
    if isinstance(resolution_candidate, Mapping):
        proposed_anchor = resolution_candidate.get("anchor")
        corrections = resolution.get("proposal_corrections")
        corrections = corrections if isinstance(corrections, list) else []
        identity_fields = (
            "brand",
            "series",
            "model",
            "platform",
            "entity_type",
            "market_type",
        )
        if isinstance(proposed_anchor, Mapping):
            if proposed_anchor.get("resolution_status") == "RESOLVED":
                if corrections:
                    errors.append(
                        f"{path}.qualified anchor confirmed identity must not "
                        "declare proposal corrections"
                    )
                for field in identity_fields:
                    if resolved_anchor.get(field) != proposed_anchor.get(field):
                        errors.append(
                            f"{path}.qualified anchor identity resolution "
                            f"changes confirmed field {field}"
                        )
            elif proposed_anchor.get("resolution_status") == "PROPOSED":
                expected_changes = {
                    field
                    for field in identity_fields
                    if proposed_anchor.get(field) != resolved_anchor.get(field)
                }
                correction_fields: set[str] = set()
                for correction in corrections:
                    if not isinstance(correction, Mapping):
                        continue
                    field = correction.get("field")
                    if not isinstance(field, str):
                        continue
                    correction_fields.add(field)
                    refs = correction.get("evidence_refs")
                    if (
                        correction.get("proposed_value")
                        != proposed_anchor.get(field)
                        or correction.get("resolved_value")
                        != resolved_anchor.get(field)
                        or not isinstance(refs, list)
                        or not refs
                        or not set(str(item) for item in refs) <= declared_refs
                    ):
                        errors.append(
                            f"{path}.qualified anchor proposal correction for "
                            f"{field} is not bound to its values and evidence"
                        )
                if correction_fields != expected_changes:
                    errors.append(
                        f"{path}.qualified anchor proposal corrections do not "
                        "exactly explain the changed heuristic fields"
                    )

    if not isinstance(qualified_anchor, dict):
        return errors
    if qualified_anchor.get("model_tree") != resolved_anchor.get("model_tree"):
        errors.append(
            f"{path}.qualified anchor model_tree does not match the formal "
            "identity resolution"
        )
    if qualified_anchor.get("selected_model_node_ids") != resolved_anchor.get(
        "selected_model_node_ids"
    ):
        errors.append(
            f"{path}.qualified anchor selected model nodes do not match the "
            "formal identity resolution"
        )
    if qualified_anchor.get("market_type") != resolved_anchor.get("market_type"):
        errors.append(
            f"{path}.qualified anchor market_type does not match the formal "
            "identity resolution"
        )
    expected_identity, expected_aliases = _resolved_identity_projection(
        resolved_anchor
    )
    qualified_identity = qualified_anchor.get("identity")
    if not isinstance(qualified_identity, dict):
        errors.append(f"{path}.qualified anchor identity must be an object")
    else:
        for field, expected in expected_identity.items():
            if qualified_identity.get(field) != expected:
                errors.append(
                    f"{path}.qualified anchor identity.{field} does not match "
                    "the formal identity resolution"
                )
    if qualified_anchor.get("aliases") != expected_aliases:
        errors.append(
            f"{path}.qualified anchor aliases do not match the formal "
            "identity resolution"
        )
    expected_status = (
        "RESOLVED_WITH_EXCLUSIONS"
        if expected_identity["exclusions"]
        else "RESOLVED"
    )
    if qualified_anchor.get("resolution_status") != expected_status:
        errors.append(
            f"{path}.qualified anchor resolution_status does not match the "
            "formal identity resolution"
        )
    return errors


def _validate_qualified_anchor(
    *,
    data: Mapping[str, Any],
    source_path: Path,
    candidate: Mapping[str, Any],
    path: str,
) -> list[str]:
    errors: list[str] = []
    ref = candidate.get("qualified_anchor_ref")
    if not isinstance(ref, dict):
        return [f"{path}.qualified_anchor_ref must be an object"]
    allowed_ref = {
        "qualified_anchor_id",
        "artifact_path",
        "sha256",
        "qualified_decision",
        "score",
        "coverage",
    }
    if set(ref) != allowed_ref:
        errors.append(
            f"{path}.qualified_anchor_ref fields must equal "
            + ", ".join(sorted(allowed_ref))
        )
    artifact_errors, qualified_path = _validate_sha_artifact(
        source_path=source_path,
        artifact_path=ref.get("artifact_path"),
        expected_sha256=ref.get("sha256"),
        label=f"{path}.qualified_anchor_ref",
    )
    errors.extend(artifact_errors)
    if qualified_path is None or not qualified_path.is_file():
        return errors
    try:
        qualified = _load_json(qualified_path)
    except ValueError as exc:
        errors.append(f"{path}.qualified_anchor_ref cannot be read: {exc}")
        return errors
    if not isinstance(qualified, dict):
        return errors + [f"{path}.qualified_anchor_ref artifact must be an object"]
    valid_model_tree_evidence: set[str] = set()
    selection: Mapping[str, Any] | None = None
    selection_path: Path | None = None
    evidence_review: Mapping[str, Any] | None = None
    evidence_review_path: Path | None = None
    errors.extend(
        _validate_against_schema(
            qualified,
            QUALIFIED_ANCHOR_SCHEMA_PATH,
            label=f"{path}.qualified_anchor",
        )
    )
    if qualified.get("contract_version") != "1.0.0":
        errors.append(f"{path}.qualified anchor contract_version must equal 1.0.0")
    if qualified.get("artifact_type") != "QualifiedAnchor":
        errors.append(f"{path}.qualified anchor artifact_type is invalid")
    if qualified.get("qualified_decision") != "ADVANCE":
        errors.append(f"{path}.qualified anchor decision must equal ADVANCE")
    if ref.get("qualified_decision") != "ADVANCE":
        errors.append(f"{path}.qualified_anchor_ref decision must equal ADVANCE")
    anchor = candidate.get("anchor_product")
    candidate_anchor_id = anchor.get("anchor_id") if isinstance(anchor, dict) else None
    qualified_anchor = qualified.get("anchor")
    qualified_anchor_id = (
        qualified_anchor.get("anchor_id")
        if isinstance(qualified_anchor, dict)
        else None
    )
    identifiers = {
        str(ref.get("qualified_anchor_id") or ""),
        str(qualified.get("qualified_anchor_id") or ""),
        str(candidate_anchor_id or ""),
        str(qualified_anchor_id or ""),
    }
    if "" in identifiers or len(identifiers) != 1:
        errors.append(
            f"{path} anchor ids must match candidate, reference, and QualifiedAnchor"
        )
    self_reference = _artifact_path(
        qualified_path,
        qualified.get("artifact_path"),
    )
    if (
        self_reference is None
        or self_reference.is_symlink()
        or self_reference != qualified_path.absolute()
    ):
        errors.append(
            f"{path}.qualified anchor artifact_path must resolve to its own artifact"
        )
    selection_provenance = qualified.get("selection_provenance")
    if not isinstance(selection_provenance, dict):
        errors.append(f"{path}.qualified anchor selection_provenance is required")
    else:
        selection_errors, selection_path = _validate_sha_artifact(
            source_path=qualified_path,
            artifact_path=selection_provenance.get("artifact_path"),
            expected_sha256=selection_provenance.get("sha256"),
            label=f"{path}.qualified anchor selection_provenance",
        )
        errors.extend(selection_errors)
        if selection_path is not None and selection_path.is_file():
            try:
                loaded_selection = _load_json(selection_path)
            except ValueError as exc:
                errors.append(
                    f"{path}.qualified anchor selection cannot be read: {exc}"
                )
            else:
                if isinstance(loaded_selection, dict):
                    selection = loaded_selection
                errors.extend(
                    _validate_against_schema(
                        loaded_selection,
                        HUMAN_SELECTION_SCHEMA_PATH,
                        label=f"{path}.qualified anchor human selection",
                    )
                )
                if isinstance(loaded_selection, dict):
                    for field in (
                        "selection_id",
                        "status",
                        "confirmed_by",
                        "confirmed_at",
                    ):
                        if loaded_selection.get(field) != selection_provenance.get(field):
                            errors.append(
                                f"{path}.qualified anchor selection {field} "
                                "does not match provenance"
                            )
                    selected_candidates = loaded_selection.get(
                        "selected_candidate_ids", []
                    )
                    if not isinstance(selected_candidates, list):
                        selected_candidates = []
                    if qualified.get("qualified_anchor_id") not in set(
                        selected_candidates
                    ):
                        errors.append(
                            f"{path}.qualified anchor is not in the confirmed "
                            "human selection"
                        )
                    for field in ("run_id", "marketplace", "as_of"):
                        if loaded_selection.get(field) != qualified.get(field):
                            errors.append(
                                f"{path}.qualified anchor selection {field} "
                                "does not match QualifiedAnchor"
                            )
                    candidate_batch = loaded_selection.get("candidate_batch")
                    if isinstance(candidate_batch, dict):
                        batch_errors, batch_path = _validate_sha_artifact(
                            source_path=selection_path,
                            artifact_path=candidate_batch.get("artifact_path"),
                            expected_sha256=candidate_batch.get("sha256"),
                            label=(
                                f"{path}.qualified anchor selection "
                                "candidate_batch"
                            ),
                        )
                        errors.extend(batch_errors)
                        if batch_path is not None and batch_path.is_file():
                            try:
                                batch = _load_json(batch_path)
                            except ValueError as exc:
                                errors.append(
                                    f"{path}.qualified anchor candidate batch "
                                    f"cannot be read: {exc}"
                                )
                            else:
                                if not isinstance(batch, dict) or not (
                                    batch.get("batch_id")
                                    == candidate_batch.get("batch_id")
                                    and batch.get("run_id")
                                    == qualified.get("run_id")
                                    and batch.get("marketplace")
                                    == qualified.get("marketplace")
                                    and batch.get("as_of")
                                    == qualified.get("as_of")
                                ):
                                    errors.append(
                                        f"{path}.qualified anchor candidate batch "
                                        "identity does not match selection"
                                    )
    errors.extend(
        _validate_identity_resolution_provenance(
            qualified=qualified,
            qualified_path=qualified_path,
            qualified_anchor=(
                qualified_anchor if isinstance(qualified_anchor, dict) else None
            ),
            selection=selection,
            selection_path=selection_path,
            path=path,
        )
    )
    evidence_review_provenance = qualified.get("evidence_review_provenance")
    if not isinstance(evidence_review_provenance, dict):
        errors.append(
            f"{path}.qualified anchor evidence_review_provenance is required"
        )
    else:
        review_errors, evidence_review_path = _validate_sha_artifact(
            source_path=qualified_path,
            artifact_path=evidence_review_provenance.get("artifact_path"),
            expected_sha256=evidence_review_provenance.get("sha256"),
            label=f"{path}.qualified anchor evidence review",
        )
        errors.extend(review_errors)
        if evidence_review_path is not None and evidence_review_path.is_file():
            try:
                loaded_review = _load_json(evidence_review_path)
            except ValueError as exc:
                errors.append(
                    f"{path}.qualified anchor evidence review cannot be read: {exc}"
                )
            else:
                if isinstance(loaded_review, dict):
                    evidence_review = loaded_review
                errors.extend(
                    _validate_against_schema(
                        loaded_review,
                        HUMAN_EVIDENCE_REVIEW_SCHEMA_PATH,
                        label=f"{path}.qualified anchor evidence review",
                    )
                )
                if isinstance(loaded_review, dict):
                    field_map = {
                        "review_id": "review_id",
                        "status": "status",
                        "reviewed_by": "reviewed_by",
                        "reviewed_at": "reviewed_at",
                    }
                    for review_field, provenance_field in field_map.items():
                        if loaded_review.get(
                            review_field
                        ) != evidence_review_provenance.get(provenance_field):
                            errors.append(
                                f"{path}.qualified anchor evidence review "
                                f"{review_field} does not match provenance"
                            )
                    if loaded_review.get(
                        "anchor_candidate_id"
                    ) != qualified.get("qualified_anchor_id"):
                        errors.append(
                            f"{path}.qualified anchor evidence review candidate "
                            "does not match QualifiedAnchor"
                        )
                    for field in ("run_id", "marketplace", "as_of"):
                        if loaded_review.get(field) != qualified.get(field):
                            errors.append(
                                f"{path}.qualified anchor evidence review {field} "
                                "does not match QualifiedAnchor"
                            )
    for field in ("run_id", "marketplace", "as_of"):
        if qualified.get(field) != data.get(field):
            errors.append(f"{path}.qualified anchor {field} does not match batch")
    qualification = qualified.get("qualification")
    errors.extend(_validate_anchor_qualification(qualification, path=path))
    if isinstance(qualification, dict) and (
        qualification.get("score") != ref.get("score")
        or qualification.get("coverage") != ref.get("coverage")
    ):
        errors.append(
            f"{path}.qualified anchor score/coverage do not match reference"
        )
    score_errors, anchor_score_result = _validate_scoring_provenance(
        qualified.get("scoring_provenance"),
        source_path=qualified_path,
        label=f"{path}.qualified anchor scoring_provenance",
        expected_run_id=str(qualified.get("run_id") or ""),
        expected_opportunity_id=str(qualified.get("qualified_anchor_id") or ""),
        expected_scope="anchor",
        expected_decision="ADVANCE",
    )
    errors.extend(score_errors)
    anchor_scoring = qualified.get("scoring_provenance")
    anchor_input_path = (
        _artifact_path(qualified_path, anchor_scoring.get("input_path"))
        if isinstance(anchor_scoring, dict)
        else None
    )
    if anchor_input_path is not None and anchor_input_path.is_file():
        try:
            anchor_score_input = _load_json(anchor_input_path)
        except ValueError as exc:
            errors.append(
                f"{path}.qualified anchor score input cannot be read: {exc}"
            )
        else:
            qualified_anchor_for_binding = qualified.get("anchor")
            expected_context = {
                "anchor_candidate_id": qualified.get("qualified_anchor_id"),
                "model_tree_sha256": _value_sha256(
                    qualified_anchor_for_binding.get("model_tree")
                    if isinstance(qualified_anchor_for_binding, dict)
                    else None
                ),
                "selected_model_node_ids": (
                    qualified_anchor_for_binding.get(
                        "selected_model_node_ids", []
                    )
                    if isinstance(qualified_anchor_for_binding, dict)
                    else []
                ),
            }
            if not isinstance(anchor_score_input, dict) or (
                anchor_score_input.get("context_binding") != expected_context
            ):
                errors.append(
                    f"{path}.qualified anchor score input is not bound to "
                    "the QualifiedAnchor model tree"
                )
            if isinstance(anchor_score_input, dict) and isinstance(
                anchor_score_result, dict
            ):
                identity_dimension = (
                    anchor_score_result.get("cards", {})
                    .get("anchor", {})
                    .get("dimensions", {})
                    .get("identity", {})
                )
                identity_refs = (
                    identity_dimension.get("matching_evidence_refs", [])
                    if isinstance(identity_dimension, dict)
                    else []
                )
                effective_levels = anchor_score_result.get(
                    "evidence_effective_levels", {}
                )
                evidence_by_id = {
                    str(item.get("id")): item
                    for item in anchor_score_input.get("evidence", [])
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
    if evidence_review is not None:
        score_input_ref = evidence_review.get("score_input")
        if not isinstance(score_input_ref, dict):
            errors.append(
                f"{path}.qualified anchor evidence review score_input is invalid"
            )
        elif evidence_review_path is not None:
            review_input_errors, reviewed_score_input = _validate_sha_artifact(
                source_path=evidence_review_path,
                artifact_path=score_input_ref.get("artifact_path"),
                expected_sha256=score_input_ref.get("sha256"),
                label=f"{path}.qualified anchor evidence review score_input",
            )
            errors.extend(review_input_errors)
            if (
                reviewed_score_input is not None
                and anchor_input_path is not None
                and reviewed_score_input.absolute()
                != anchor_input_path.absolute()
            ):
                errors.append(
                    f"{path}.qualified anchor evidence review does not bind "
                    "the anchor score input"
                )
        reviews = evidence_review.get("evidence_reviews")
        reviewed_ids = (
            {
                str(item.get("evidence_id"))
                for item in reviews
                if isinstance(item, dict) and item.get("evidence_id")
            }
            if isinstance(reviews, list)
            else set()
        )
        used_ids = _matching_evidence_refs(anchor_score_result)
        if not used_ids or reviewed_ids != used_ids:
            errors.append(
                f"{path}.qualified anchor evidence review must exactly cover "
                "all evidence used by the anchor score and gates"
            )
        effective_levels = (
            anchor_score_result.get("evidence_effective_levels", {})
            if isinstance(anchor_score_result, dict)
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
                    f"{path}.qualified anchor evidence review contains used "
                    f"evidence below E2: {evidence_id}"
                )
    if isinstance(qualification, dict) and isinstance(anchor_score_result, dict):
        score_card = anchor_score_result.get("cards", {}).get("anchor", {})
        if (
            qualification.get("score") != score_card.get("score")
            or qualification.get("coverage") != score_card.get("coverage")
        ):
            errors.append(
                f"{path}.qualified anchor qualification does not match anchor score result"
            )
        result_dimensions = score_card.get("dimensions", {})
        qualification_dimensions = qualification.get("dimensions", {})
        if isinstance(result_dimensions, dict) and isinstance(
            qualification_dimensions, dict
        ):
            for name, dimension in qualification_dimensions.items():
                result_dimension = result_dimensions.get(name, {})
                expected_dimension = {
                    "score": (
                        result_dimension.get("value")
                        if result_dimension.get("status") == "COVERED"
                        else None
                    ),
                    "coverage": (
                        100 if result_dimension.get("status") == "COVERED" else 0
                    ),
                    "evidence_refs": result_dimension.get(
                        "matching_evidence_refs", []
                    ),
                }
                if dimension != expected_dimension:
                    errors.append(
                        f"{path}.qualified anchor dimension {name} does not match "
                        "the score result"
                    )
    if not isinstance(qualified_anchor, dict):
        errors.append(f"{path}.qualified anchor anchor must be an object")
    else:
        tree_errors, node_by_id = _validate_model_tree(
            qualified_anchor, path=f"{path}.qualified anchor"
        )
        errors.extend(tree_errors)
        if qualified_anchor.get("resolution_status") not in {
            "RESOLVED",
            "RESOLVED_WITH_EXCLUSIONS",
        }:
            errors.append(f"{path}.qualified anchor resolution_status is invalid")
        identity = qualified_anchor.get("identity")
        candidate_anchor = candidate.get("anchor_product")
        if isinstance(identity, dict) and isinstance(candidate_anchor, dict):
            alignment = {
                "name": "canonical_name",
                "brand": "brand",
                "series": "series",
                "model": "model",
            }
            for candidate_field, identity_field in alignment.items():
                if candidate_anchor.get(candidate_field) != identity.get(identity_field):
                    errors.append(
                        f"{path}.anchor_product.{candidate_field} does not match "
                        "QualifiedAnchor identity"
                    )
            if candidate_anchor.get("market_type") != qualified_anchor.get(
                "market_type"
            ):
                errors.append(
                    f"{path}.anchor_product.market_type does not match QualifiedAnchor"
                )
            if candidate_anchor.get("anchor_asin_status") != identity.get(
                "anchor_asin_status"
            ):
                errors.append(
                    f"{path}.anchor_product.anchor_asin_status does not match "
                    "QualifiedAnchor identity"
                )
            candidate_scope = candidate.get("compatibility_scope")
            qualified_scope = identity.get("compatibility_scope")
            if not isinstance(candidate_scope, list) or not isinstance(
                qualified_scope, list
            ) or not set(candidate_scope) <= set(qualified_scope):
                errors.append(
                    f"{path}.compatibility_scope is outside QualifiedAnchor scope"
                )
            qualified_asins = {
                str(item.get("value")).upper()
                for item in identity.get("identifiers", [])
                if isinstance(item, dict) and item.get("type") == "ASIN"
            }
            candidate_asins = {
                str(item).upper() for item in candidate_anchor.get("anchor_asins", [])
            }
            if candidate_asins != qualified_asins:
                errors.append(
                    f"{path}.anchor_product.anchor_asins must exactly match "
                    "QualifiedAnchor ASIN identifiers"
                )
        candidate_model_nodes = candidate.get("model_node_ids")
        selected_model_nodes = set(
            qualified_anchor.get("selected_model_node_ids", [])
        )
        if (
            not isinstance(candidate_model_nodes, list)
            or not candidate_model_nodes
            or not set(candidate_model_nodes) <= selected_model_nodes
        ):
            errors.append(
                f"{path}.model_node_ids must be a non-empty subset of "
                "QualifiedAnchor selected nodes"
            )
        for node_id in candidate_model_nodes if isinstance(candidate_model_nodes, list) else []:
            node = node_by_id.get(str(node_id))
            if node is None or node.get("compatibility_status") != "IN_SCOPE":
                errors.append(
                    f"{path}.model_node_ids contains a missing or out-of-scope node"
                )
    snapshot_provenance = qualified.get("snapshot_provenance")
    if not isinstance(snapshot_provenance, dict):
        errors.append(f"{path}.qualified anchor snapshot_provenance is required")
    else:
        provenance_errors, snapshot_path = _validate_sha_artifact(
            source_path=qualified_path,
            artifact_path=snapshot_provenance.get("snapshot_path"),
            expected_sha256=snapshot_provenance.get("sha256"),
            label=f"{path}.qualified anchor snapshot_provenance",
        )
        errors.extend(provenance_errors)
        raw_provenance_errors, provenance_raw_path = _validate_sha_artifact(
            source_path=qualified_path,
            artifact_path=snapshot_provenance.get("raw_file_path"),
            expected_sha256=snapshot_provenance.get("raw_file_sha256"),
            label=f"{path}.qualified anchor raw_file_provenance",
        )
        errors.extend(raw_provenance_errors)
        if snapshot_provenance.get("origin_system") != (
            "amazon_brand_analytics_search_terms"
        ):
            errors.append(f"{path}.qualified anchor origin_system is invalid")
        if not isinstance(snapshot_provenance.get("source_observation_ids"), list) or not (
            snapshot_provenance.get("source_observation_ids")
        ):
            errors.append(
                f"{path}.qualified anchor source_observation_ids must be non-empty"
            )
        if snapshot_path is not None and snapshot_path.is_file():
            try:
                snapshot = _load_json(snapshot_path)
            except ValueError as exc:
                errors.append(f"{path}.qualified anchor snapshot cannot be read: {exc}")
            else:
                errors.extend(
                    _validate_against_schema(
                        snapshot,
                        ABA_SNAPSHOT_SCHEMA_PATH,
                        label=f"{path}.qualified anchor snapshot",
                    )
                )
                if isinstance(snapshot, dict):
                    raw_errors, snapshot_raw_path = _validate_retained_raw_file(
                        snapshot,
                        snapshot_path,
                        label=f"{path}.qualified anchor snapshot",
                    )
                    errors.extend(raw_errors)
                    raw_file = snapshot.get("raw_file")
                    snapshot_raw_sha = (
                        raw_file.get("sha256")
                        if isinstance(raw_file, dict)
                        else None
                    )
                    if (
                        snapshot_raw_sha
                        != snapshot_provenance.get("raw_file_sha256")
                    ):
                        errors.append(
                            f"{path}.qualified anchor raw-file SHA does not match "
                            "the ABA snapshot"
                        )
                    if (
                        snapshot_raw_path is not None
                        and provenance_raw_path is not None
                        and snapshot_raw_path != provenance_raw_path.resolve()
                    ):
                        errors.append(
                            f"{path}.qualified anchor raw-file path does not match "
                            "the ABA snapshot retained path"
                        )
                    if snapshot.get("snapshot_id") != snapshot_provenance.get(
                        "snapshot_id"
                    ):
                        errors.append(
                            f"{path}.qualified anchor snapshot_id does not match"
                        )
                    if not (
                        snapshot.get("origin_system")
                        == "amazon_brand_analytics_search_terms"
                        and snapshot.get("provider_adapter")
                        == snapshot_provenance.get("provider_adapter")
                        and snapshot.get("marketplace") == data.get("marketplace")
                        and snapshot.get("ingestion_state") == "ACCEPTED"
                        and snapshot.get("market_evidence_eligible") is True
                    ):
                        errors.append(
                            f"{path}.qualified anchor snapshot is not an accepted, "
                            "eligible ABA snapshot for this market"
                        )
                    observation_ids = {
                        str(item.get("observation_id"))
                        for item in snapshot.get("observations", [])
                        if isinstance(item, dict)
                    }
                    referenced_ids = set(
                        snapshot_provenance.get("source_observation_ids", [])
                    )
                    if not referenced_ids <= observation_ids:
                        errors.append(
                            f"{path}.qualified anchor source_observation_ids are "
                            "not present in the ABA snapshot"
                        )
                    observation_by_id = {
                        str(item.get("observation_id")): item
                        for item in snapshot.get("observations", [])
                        if isinstance(item, dict) and item.get("observation_id")
                    }
                    valid_model_tree_evidence.update(
                        observation_id
                        for observation_id in referenced_ids
                        if (
                            observation_id in observation_by_id
                            and observation_by_id[observation_id].get(
                                "market_evidence_eligible"
                            )
                            is True
                        )
                    )
    if isinstance(qualified_anchor, dict):
        model_tree = qualified_anchor.get("model_tree")
        nodes = model_tree.get("nodes", []) if isinstance(model_tree, dict) else []
        for node_index, node in enumerate(nodes):
            if not isinstance(node, dict):
                continue
            refs = node.get("evidence_refs")
            if (
                not isinstance(refs, list)
                or not set(refs) <= valid_model_tree_evidence
            ):
                errors.append(
                    f"{path}.qualified anchor model-tree node[{node_index}] "
                    "references evidence outside eligible ABA observations or "
                    "used E2+ identity evidence"
                )
            for attribute_index, attribute in enumerate(
                node.get("attributes", [])
            ):
                refs = (
                    attribute.get("evidence_refs")
                    if isinstance(attribute, dict)
                    else None
                )
                if (
                    not isinstance(refs, list)
                    or not set(refs) <= valid_model_tree_evidence
                ):
                    errors.append(
                        f"{path}.qualified anchor model-tree "
                        f"node[{node_index}].attributes[{attribute_index}] "
                        "references evidence outside eligible ABA observations "
                        "or used E2+ identity evidence"
                    )
    return errors


def _validate_source(data: Any, source_path: Path | None = None) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["source must be a JSON object"]
    errors.extend(
        _validate_against_schema(
            data, OPPORTUNITY_SCHEMA_PATH, label="opportunity batch"
        )
    )
    unknown = sorted(set(data) - ALLOWED_TOP_LEVEL)
    if unknown:
        errors.append("unknown top-level fields: " + ", ".join(unknown))
    if data.get("contract_version") != "1.0.0":
        errors.append("contract_version must equal 1.0.0")
    if data.get("marketplace") != "US":
        errors.append("marketplace must equal US for the v3 route")
    if data.get("batch_scope") != "ONE_QUALIFIED_ANCHOR":
        errors.append("batch_scope must equal ONE_QUALIFIED_ANCHOR")
    route = data.get("route")
    source = data.get("source")
    if not _nonempty_string(route) or re.search(r"[,，\x00-\x1f]", str(route)):
        errors.append("route must be one specific, control-free route label")
    if source != "Amazon ABA":
        errors.append(
            "source must equal Amazon ABA for this official weekly discovery route"
        )
    try:
        dt.date.fromisoformat(str(data.get("as_of")))
    except ValueError:
        errors.append("as_of must use YYYY-MM-DD")
    for field in ("run_id", "snapshot_path"):
        if not _nonempty_string(data.get(field)):
            errors.append(f"{field} must be a non-empty string")
    if not isinstance(data.get("snapshot_sha256"), str) or not SHA256_RE.fullmatch(
        str(data.get("snapshot_sha256"))
    ):
        errors.append("snapshot_sha256 must be a lowercase SHA-256")
    if source_path is not None:
        snapshot_errors, _ = _validate_sha_artifact(
            source_path=source_path,
            artifact_path=data.get("snapshot_path"),
            expected_sha256=data.get("snapshot_sha256"),
            label="snapshot",
        )
        errors.extend(snapshot_errors)
    qualified_snapshot = (
        _qualified_snapshot_from_batch(data, source_path=source_path)
        if source_path is not None
        else None
    )
    candidates = data.get("candidates")
    if not isinstance(candidates, list):
        errors.append("candidates must be an array")
        return errors
    expected_routes: set[str] = set()
    for item in candidates:
        if not isinstance(item, dict) or not isinstance(
            item.get("anchor_product"), dict
        ):
            continue
        anchor_product = item["anchor_product"]
        brand = str(anchor_product.get("brand") or "").strip()
        series = str(anchor_product.get("series") or "").strip()
        name = str(anchor_product.get("name") or "").strip()
        if series:
            route_base = (
                series
                if brand and series.casefold().startswith(brand.casefold())
                else " ".join(part for part in (brand, series) if part)
            )
        else:
            route_base = name
        if route_base:
            expected_routes.add(f"{route_base} 配件")
    if len(expected_routes) != 1 or route not in expected_routes:
        errors.append(
            "route must equal '<QualifiedAnchor brand + series> 配件' (or the "
            "canonical name when series is absent) for the single-anchor batch"
        )
    seen_ids: set[str] = set()
    for index, candidate in enumerate(candidates):
        path = f"candidates[{index}]"
        if not isinstance(candidate, dict):
            errors.append(f"{path} must be an object")
            continue
        unknown_fields = sorted(set(candidate) - ALLOWED_CANDIDATE_FIELDS)
        if unknown_fields:
            errors.append(f"{path} has unknown fields: {', '.join(unknown_fields)}")
        missing_fields = sorted(REQUIRED_CANDIDATE_FIELDS - set(candidate))
        if missing_fields:
            errors.append(f"{path} is missing fields: {', '.join(missing_fields)}")
        opportunity_id = candidate.get("opportunity_id")
        if not _nonempty_string(opportunity_id):
            errors.append(f"{path}.opportunity_id must be a non-empty string")
        elif opportunity_id in seen_ids:
            errors.append(f"{path}.opportunity_id is duplicated: {opportunity_id}")
        else:
            seen_ids.add(str(opportunity_id))
        if candidate.get("decision_scope") != "ecosystem":
            errors.append(f"{path}.decision_scope must equal ecosystem")
        score_input: Mapping[str, Any] | None = None
        score_result: Mapping[str, Any] | None = None
        if source_path is not None:
            scoring_errors, score_result = _validate_scoring_provenance(
                candidate.get("scoring_provenance"),
                source_path=source_path,
                label=f"{path}.scoring_provenance",
                expected_run_id=str(data.get("run_id") or ""),
                expected_opportunity_id=str(opportunity_id or ""),
                expected_scope="ecosystem",
                expected_decision=str(candidate.get("research_decision") or ""),
            )
            errors.extend(scoring_errors)
            score_input = _scoring_input_from_provenance(
                candidate.get("scoring_provenance"),
                source_path=source_path,
            )
            errors.extend(
                _validate_ecosystem_score_binding(
                    data=data,
                    candidate=candidate,
                    score_input=score_input,
                    qualified=qualified_snapshot,
                    path=path,
                )
            )
            if isinstance(score_result, dict):
                ecosystem_card = score_result.get("cards", {}).get("ecosystem", {})
                if (
                    candidate.get("score") != ecosystem_card.get("score")
                    or candidate.get("coverage") != ecosystem_card.get("coverage")
                ):
                    errors.append(
                        f"{path}.score/coverage do not match the ecosystem score result"
                    )
                evidence_ids = set(
                    score_result.get("evidence_effective_levels", {})
                )
                signal_ids = candidate.get("signal_evidence_ids")
                if isinstance(signal_ids, list) and not set(signal_ids) <= evidence_ids:
                    errors.append(
                        f"{path}.signal_evidence_ids are not present in the score input"
                    )
        if source_path is not None:
            errors.extend(
                _validate_qualified_anchor(
                    data=data,
                    source_path=source_path,
                    candidate=candidate,
                    path=path,
                )
            )
            ref = candidate.get("qualified_anchor_ref")
            if isinstance(ref, dict) and (
                ref.get("artifact_path") != data.get("snapshot_path")
                or ref.get("sha256") != data.get("snapshot_sha256")
            ):
                errors.append(
                    f"{path}.qualified_anchor_ref must equal the batch snapshot path and SHA"
                )
        for field in (
            "accessory_keyword",
            "niche",
            "problem_and_scenario",
            "signal_summary",
            "next_validation",
        ):
            if not _nonempty_string(candidate.get(field)):
                errors.append(f"{path}.{field} must be a non-empty string")
        keyword = candidate.get("accessory_keyword")
        if isinstance(keyword, str) and not re.search(r"[A-Za-z]", keyword):
            errors.append(f"{path}.accessory_keyword must contain an English search term")
        for field in ("compatibility_scope", "value_mechanism", "signal_evidence_ids"):
            value = candidate.get(field)
            if not isinstance(value, list) or not value:
                errors.append(f"{path}.{field} must be a non-empty array")
        model_node_ids = candidate.get("model_node_ids")
        if not isinstance(model_node_ids, list) or not model_node_ids:
            errors.append(f"{path}.model_node_ids must be a non-empty array")
        mechanisms = candidate.get("value_mechanism")
        if isinstance(mechanisms, list) and (
            len(mechanisms) != len(set(mechanisms))
            or any(value not in VALUE_MECHANISMS for value in mechanisms)
        ):
            errors.append(f"{path}.value_mechanism contains invalid values")
        anchor = candidate.get("anchor_product")
        if not isinstance(anchor, dict):
            errors.append(f"{path}.anchor_product must be an object")
        else:
            for field in (
                "anchor_id",
                "name",
                "brand",
                "series",
                "model",
                "market_type",
                "anchor_asin_status",
                "anchor_asins",
            ):
                if field not in anchor:
                    errors.append(f"{path}.anchor_product is missing {field}")
            if anchor.get("market_type") not in {
                "AMAZON_NATIVE",
                "HYBRID",
                "EXTERNAL",
            }:
                errors.append(f"{path}.anchor_product.market_type is invalid")
            if not isinstance(anchor.get("anchor_asins"), list):
                errors.append(f"{path}.anchor_product.anchor_asins must be an array")
            if anchor.get("anchor_asin_status") not in {
                "KNOWN",
                "UNKNOWN",
                "NOT_APPLICABLE",
            }:
                errors.append(
                    f"{path}.anchor_product.anchor_asin_status is invalid"
                )
        lifecycle = candidate.get("anchor_lifecycle_profile")
        if (
            not isinstance(lifecycle, dict)
            or set(lifecycle) != {"status", "evidence_ids"}
            or lifecycle.get("status")
            not in {"ACTIVE", "MATURE", "DECLINING", "UNKNOWN"}
            or not isinstance(lifecycle.get("evidence_ids"), list)
        ):
            errors.append(f"{path}.anchor_lifecycle_profile is invalid")
        official_gap = candidate.get("official_accessory_gap")
        if (
            not isinstance(official_gap, dict)
            or set(official_gap) != {"status", "evidence_ids"}
            or official_gap.get("status")
            not in {"SUPPORTED", "NOT_SUPPORTED", "UNKNOWN"}
            or not isinstance(official_gap.get("evidence_ids"), list)
        ):
            errors.append(f"{path}.official_accessory_gap is invalid")
        growth = candidate.get("ecosystem_growth_signal")
        if (
            not isinstance(growth, dict)
            or set(growth) != {"status", "diagnostic_only", "evidence_ids"}
            or growth.get("status")
            not in {"GROWING", "STABLE", "DECLINING", "UNKNOWN"}
            or growth.get("diagnostic_only") is not True
            or not isinstance(growth.get("evidence_ids"), list)
        ):
            errors.append(f"{path}.ecosystem_growth_signal is invalid")
        if candidate.get("research_decision") not in {"ADVANCE", "HOLD", "NO_GO"}:
            errors.append(f"{path}.research_decision is invalid")
        if candidate.get("confidence") not in {"HIGH", "MEDIUM", "LOW"}:
            errors.append(f"{path}.confidence is invalid")
        confirmation = candidate.get("human_confirmation")
        if not isinstance(confirmation, dict):
            errors.append(f"{path}.human_confirmation must be an object")
        elif confirmation.get("status") == "CONFIRMED":
            if not _nonempty_string(confirmation.get("confirmed_by")):
                errors.append(f"{path}.human_confirmation.confirmed_by is required")
            try:
                parsed_confirmation = dt.datetime.fromisoformat(
                    str(confirmation.get("confirmed_at")).replace("Z", "+00:00")
                )
                if parsed_confirmation.utcoffset() is None:
                    raise ValueError("timezone offset is required")
            except ValueError:
                errors.append(
                    f"{path}.human_confirmation.confirmed_at must be an ISO datetime"
                )
        competitor_url = candidate.get("competitor_url")
        competitor_role = candidate.get("competitor_role")
        errors.extend(
            _validate_competitor_role_evidence(
                candidate=candidate,
                score_input=score_input,
                score_result=score_result,
                path=path,
            )
        )
        if competitor_url is not None:
            parsed = urlparse(str(competitor_url))
            if parsed.scheme != "https" or not parsed.netloc:
                errors.append(f"{path}.competitor_url must be an HTTPS URL or null")
            if (parsed.hostname or "").lower() not in {
                "amazon.com",
                "www.amazon.com",
            }:
                errors.append(
                    f"{path}.competitor_url must use the Amazon US detail domain"
                )
            if competitor_role != "ACCESSORY":
                errors.append(
                    f"{path}.competitor_role must be ACCESSORY when competitor_url is set"
                )
            match = ASIN_RE.search(str(competitor_url))
            if match is None:
                errors.append(
                    f"{path}.competitor_url must contain a concrete Amazon "
                    "detail-page ASIN"
                )
            anchor = candidate.get("anchor_product")
            anchor_asins = (
                anchor.get("anchor_asins", []) if isinstance(anchor, dict) else []
            )
            anchor_asin_status = (
                anchor.get("anchor_asin_status")
                if isinstance(anchor, dict)
                else None
            )
            if anchor_asin_status == "UNKNOWN":
                errors.append(
                    f"{path}.competitor_url cannot be projected while anchor "
                    "ASIN status is UNKNOWN"
                )
            if match and match.group(1).upper() in {
                str(value).upper() for value in anchor_asins
            }:
                errors.append(
                    f"{path}.competitor_url points to an anchor ASIN; it must point "
                    "to an accessory competitor"
                )
        elif competitor_role != "NONE":
            errors.append(
                f"{path}.competitor_role must be NONE when competitor_url is null"
            )
        if candidate.get("monthly_sales") is not None:
            errors.append(
                f"{path}.monthly_sales must remain null until a dedicated "
                "three-month measured-sales evidence contract exists"
            )
    errors.extend(_walk_prohibited(data))
    return errors


def build_handoff(
    source_path: Path,
    output_dir: Path,
    extra_artifacts: Mapping[str, Path] | None = None,
    consumer_reference: str = "downstream-consumer/README.md",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate source and build deterministic payload + manifest."""

    data = _load_json(source_path)
    errors = _validate_source(data, source_path)
    if errors:
        raise ValueError("\n".join(errors))

    selected: list[Mapping[str, Any]] = []
    for candidate in data["candidates"]:
        confirmation = candidate["human_confirmation"]
        if (
            candidate["decision_scope"] == "ecosystem"
            and candidate["research_decision"] == "ADVANCE"
            and confirmation["status"] == "CONFIRMED"
        ):
            selected.append(candidate)
    if not selected:
        raise ValueError(
            "no ecosystem + ADVANCE + human-confirmed accessory opportunities to hand off"
        )

    payload_candidates: list[dict[str, Any]] = []
    provenance: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    as_of = str(data["as_of"])
    snapshot_path = str(data["snapshot_path"])
    qualified_source_path = _artifact_path(source_path, snapshot_path)
    if qualified_source_path is None:
        raise ValueError("snapshot_path cannot be resolved")
    qualified_manifest_path = os.path.relpath(
        qualified_source_path.resolve(), output_dir.resolve()
    )
    for candidate in selected:
        signal = " ".join(str(candidate["signal_summary"]).split())
        if as_of not in signal:
            signal = f"截至 {as_of}，{signal}"
        evidence_ids = candidate.get("signal_evidence_ids", [])
        if isinstance(evidence_ids, list) and evidence_ids:
            evidence_marker = str(evidence_ids[0])
            if evidence_marker not in signal:
                signal = f"{signal}；证据 {evidence_marker}"
        if len(signal) < 8:
            raise ValueError(f"{candidate['opportunity_id']}: signal is shorter than 8 characters")
        anchor_product = candidate["anchor_product"]
        key_material = (
            str(anchor_product["anchor_id"]).strip().casefold()
            + "\n"
            + str(candidate["opportunity_id"]).strip().casefold()
        )
        candidate_key = hashlib.sha256(key_material.encode("utf-8")).hexdigest()
        if candidate_key in seen_keys:
            raise ValueError(
                f"duplicate downstream anchor+opportunity projection: "
                f"{candidate['opportunity_id']}"
            )
        seen_keys.add(candidate_key)
        projected = {
            "keyword": str(candidate["accessory_keyword"]).strip(),
            "niche": str(candidate["niche"]).strip(),
            "signal": signal,
        }
        if candidate.get("competitor_url") is not None:
            projected["competitorUrl"] = candidate["competitor_url"]
        payload_candidates.append(projected)
        qualified_ref = dict(candidate["qualified_anchor_ref"])
        qualified_ref["artifact_path"] = qualified_manifest_path
        score_ref = dict(candidate["scoring_provenance"])
        for field in ("input_path", "result_path"):
            score_artifact = _artifact_path(source_path, score_ref[field])
            if score_artifact is None:
                raise ValueError(
                    f"{candidate['opportunity_id']}: scoring {field} cannot be resolved"
                )
            score_ref[field] = os.path.relpath(
                score_artifact.resolve(), output_dir.resolve()
            )
        provenance.append(
            {
                "candidate_key": candidate_key,
                "opportunity_id": candidate["opportunity_id"],
                "snapshot_path": qualified_manifest_path,
                "qualified_anchor_ref": qualified_ref,
                "model_node_ids": candidate["model_node_ids"],
                "scoring_provenance": score_ref,
                "compatibility_scope": candidate["compatibility_scope"],
                "anchor_asin_status": candidate["anchor_product"][
                    "anchor_asin_status"
                ],
                "evidence_ids": candidate["signal_evidence_ids"],
                "competitor_role_evidence_ids": candidate[
                    "competitor_role_evidence_ids"
                ],
                "research_decision": "ADVANCE",
                "human_confirmation_status": "CONFIRMED",
                "limitations": list(candidate.get("initial_risks", [])),
            }
        )

    payload = {
        "route": data["route"],
        "source": data["source"],
        "candidates": payload_candidates,
    }
    candidate_path = output_dir / "candidates.json"
    candidate_payload = _json_bytes(payload)

    source_artifacts: dict[str, dict[str, str]] = {
        "opportunity_candidates": {
            "path": os.path.relpath(source_path.resolve(), output_dir.resolve()),
            "sha256": _sha256(source_path),
        },
        "qualified_anchor": {
            "path": qualified_manifest_path,
            "sha256": str(data["snapshot_sha256"]),
        }
    }
    for name, path in sorted((extra_artifacts or {}).items()):
        if name in source_artifacts:
            raise ValueError(f"source artifact name is reserved: {name}")
        if path.is_symlink():
            raise ValueError(f"source artifact must not be a symlink: {path}")
        if not path.is_file():
            raise ValueError(f"source artifact does not exist: {path}")
        source_artifacts[name] = {
            "path": os.path.relpath(path.resolve(), output_dir.resolve()),
            "sha256": _sha256(path),
        }
    manifest = {
        "handoff_contract_version": "1.0.0",
        "handoff_type": "OPPORTUNITY_ONLY",
        "run_id": data["run_id"],
        "route": data["route"],
        "source": data["source"],
        "marketplace": "US",
        "as_of": as_of,
        "consumer_contract": {
            "owner": "downstream-consumer",
            "reference": consumer_reference,
            "validation_status": "LOCAL_PROJECTION_ONLY",
        },
        "consumer_registration_status": "NOT_REGISTERED",
        "source_artifacts": source_artifacts,
        "candidate_artifact": {
            "path": "candidates.json",
            "sha256": hashlib.sha256(candidate_payload).hexdigest(),
            "candidate_count": len(payload_candidates),
        },
        "provenance": provenance,
        "boundary": {
            "external_action_status": "NOT_AUTHORIZED",
            "submission_mode": "DRY_RUN_ONLY",
            "external_write_performed": False,
            "prohibited_actions": [
                "PURCHASE_SAMPLE_LIST_LAUNCH_SCALE",
                "DOWNSTREAM_POOL_WRITE",
            ],
        },
    }
    manifest_errors = _validate_against_schema(
        manifest,
        HANDOFF_SCHEMA_PATH,
        label="handoff-manifest",
    )
    if manifest_errors:
        raise ValueError("\n".join(manifest_errors))
    _write_bundle(
        output_dir,
        {
            "candidates.json": candidate_payload,
            "handoff-manifest.json": _json_bytes(manifest),
        },
    )
    return payload, manifest


def _parse_artifact(value: str) -> tuple[str, Path]:
    if "=" not in value:
        raise argparse.ArgumentTypeError("artifact must use NAME=PATH")
    name, path = value.split("=", 1)
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise argparse.ArgumentTypeError("artifact NAME must be lowercase snake_case")
    return name, Path(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="opportunity-candidates.json")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument(
        "--artifact",
        action="append",
        default=[],
        type=_parse_artifact,
        metavar="NAME=PATH",
        help="optional local provenance artifact; repeatable",
    )
    parser.add_argument(
        "--consumer-reference",
        default="downstream-consumer/README.md",
        help="informational reference; the consumer remains the contract owner",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        build_handoff(
            args.source,
            args.output_dir,
            dict(args.artifact),
            args.consumer_reference,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 2
    print(args.output_dir / "candidates.json")
    print(args.output_dir / "handoff-manifest.json")
    print("external write performed: false")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
