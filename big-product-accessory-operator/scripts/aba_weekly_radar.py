#!/usr/bin/env python3
"""Ingest Amazon ABA exports and build a conservative weekly anchor radar.

The module intentionally uses only the Python standard library.  It accepts
CSV and the small, tabular subset of XLSX needed by an ABA export, archives the
source by SHA-256, and never treats a partial or conflicting snapshot as market
evidence.
"""

from __future__ import annotations

import argparse
import codecs
import copy
import csv
import gzip
import hashlib
import io
import json
import os
import posixpath
import re
import statistics
import sys
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Iterator, Mapping, Sequence
from xml.etree import ElementTree


SKILL_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CONTRACT_PATH = SKILL_ROOT / "contracts" / "aba-discovery.json"
DEFAULT_FIXTURE_PATH = SKILL_ROOT / "fixtures" / "aba-anchor-seeds.json"

DIRECT_CHANNEL = "DIRECT_ANCHOR"
REVERSE_CHANNEL = "REVERSE_COMPATIBILITY"
NO_CHANNEL = "NONE"

ANCHOR_STAGE = "ANCHOR_ONLY"
ECOSYSTEM_STAGE = "ECOSYSTEM_ONLY"
DISCOVERY_STAGE = "DISCOVERY_ONLY"

ACCEPTED_STATUS = "ACCEPTED"
CONFLICT_STATUS = "CONFLICT"
QUARANTINED_STATUS = "QUARANTINED"
IDEMPOTENT_STATUS = "IDEMPOTENT_REPLAY"
MISSING_SNAPSHOT_STATUS = "MISSING_SNAPSHOT"
MANUAL_EXPORT_ADAPTER = "manual_official_export"
LINGXING_ERP_ADAPTER = "lingxing_erp_openapi"
SUPPORTED_PROVIDER_ADAPTERS = {
    MANUAL_EXPORT_ADAPTER,
    LINGXING_ERP_ADAPTER,
}


class RadarError(ValueError):
    """Stable, user-facing failure with a machine-readable code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class DiscoveryConfig:
    quarantine_row_ratio: Decimal = Decimal("0.70")
    completeness_history_weeks: int = 4
    repeat_window_weeks: int = 4
    repeat_min_weeks: int = 3
    candidate_pool_limit: int = 30
    direct_shortlist_limit: int = 6
    reverse_shortlist_limit: int = 4
    max_file_bytes: int = 64 * 1024 * 1024
    max_uncompressed_xlsx_bytes: int = 128 * 1024 * 1024
    max_rows: int = 1_000_000
    max_columns: int = 128
    header_scan_rows: int = 30
    max_provider_gzip_bytes: int = 1024 * 1024 * 1024
    max_provider_uncompressed_bytes: int = 8 * 1024 * 1024 * 1024
    max_provider_click_rows: int = 15_000_000
    max_provider_search_terms: int = 5_000_000
    max_provider_json_object_bytes: int = 1024 * 1024
    max_provider_compression_ratio: int = 200

    @classmethod
    def from_contract(cls, contract: Mapping[str, Any]) -> "DiscoveryConfig":
        thresholds = _first_mapping(
            contract.get("thresholds"),
            contract.get("quality_quarantine"),
            _nested(contract, "weekly_radar", "thresholds"),
            _nested(contract, "radar", "thresholds"),
        )
        limits = _first_mapping(
            contract.get("limits"),
            _nested(contract, "weekly_radar", "limits"),
            _nested(contract, "radar", "limits"),
        )
        shortlist = _first_mapping(
            contract.get("shortlist"),
            contract.get("review_mix"),
            _nested(contract, "weekly_radar", "shortlist"),
            _nested(contract, "radar", "shortlist"),
        )
        recurrence = _first_mapping(
            contract.get("recurrence_gate"),
            _nested(contract, "weekly_radar", "recurrence_gate"),
        )
        pipeline = _first_mapping(
            contract.get("candidate_pipeline"),
            _nested(contract, "weekly_radar", "candidate_pipeline"),
        )

        def integer(
            mappings: Sequence[Mapping[str, Any]],
            names: Sequence[str],
            default: int,
            *,
            minimum: int = 1,
        ) -> int:
            for mapping in mappings:
                for name in names:
                    value = mapping.get(name)
                    if isinstance(value, bool):
                        continue
                    if isinstance(value, int) and value >= minimum:
                        return value
            return default

        ratio = cls.quarantine_row_ratio
        for name in (
            "quarantine_row_ratio",
            "row_completeness_ratio",
            "snapshot_isolation_ratio",
            "minimum_row_count_ratio",
        ):
            value = thresholds.get(name)
            if value is None:
                continue
            try:
                parsed = Decimal(str(value))
            except InvalidOperation as exc:
                raise RadarError("INVALID_CONTRACT", f"{name} must be numeric") from exc
            if Decimal("0") < parsed <= Decimal("1"):
                ratio = parsed
                break

        return cls(
            quarantine_row_ratio=ratio,
            completeness_history_weeks=integer(
                [thresholds],
                ["completeness_history_weeks", "quarantine_history_weeks"],
                cls.completeness_history_weeks,
            ),
            repeat_window_weeks=integer(
                [recurrence, thresholds, shortlist],
                ["lookback_weeks", "repeat_window_weeks", "history_window_weeks"],
                cls.repeat_window_weeks,
            ),
            repeat_min_weeks=integer(
                [recurrence, thresholds, shortlist],
                [
                    "minimum_distinct_matching_weeks",
                    "repeat_min_weeks",
                    "minimum_observed_weeks",
                ],
                cls.repeat_min_weeks,
            ),
            candidate_pool_limit=integer(
                [pipeline, shortlist, limits],
                ["machine_candidate_limit", "candidate_pool_limit", "pool_limit"],
                cls.candidate_pool_limit,
            ),
            direct_shortlist_limit=integer(
                [shortlist, limits],
                [
                    "maximum_direct_anchor",
                    "target_direct_anchor",
                    "direct_limit",
                    "direct_shortlist_limit",
                ],
                cls.direct_shortlist_limit,
            ),
            reverse_shortlist_limit=integer(
                [shortlist, limits],
                [
                    "maximum_reverse_compatibility",
                    "target_reverse_compatibility",
                    "reverse_limit",
                    "reverse_shortlist_limit",
                ],
                cls.reverse_shortlist_limit,
            ),
            max_file_bytes=integer(
                [limits], ["max_file_bytes"], cls.max_file_bytes
            ),
            max_uncompressed_xlsx_bytes=integer(
                [limits],
                ["max_uncompressed_xlsx_bytes"],
                cls.max_uncompressed_xlsx_bytes,
            ),
            max_rows=integer([limits], ["max_rows"], cls.max_rows),
            max_columns=integer([limits], ["max_columns"], cls.max_columns),
            header_scan_rows=integer(
                [limits], ["header_scan_rows"], cls.header_scan_rows
            ),
            max_provider_gzip_bytes=integer(
                [limits],
                ["max_provider_gzip_bytes"],
                cls.max_provider_gzip_bytes,
            ),
            max_provider_uncompressed_bytes=integer(
                [limits],
                ["max_provider_uncompressed_bytes"],
                cls.max_provider_uncompressed_bytes,
            ),
            max_provider_click_rows=integer(
                [limits],
                ["max_provider_click_rows"],
                cls.max_provider_click_rows,
            ),
            max_provider_search_terms=integer(
                [limits],
                ["max_provider_search_terms"],
                cls.max_provider_search_terms,
            ),
            max_provider_json_object_bytes=integer(
                [limits],
                ["max_provider_json_object_bytes"],
                cls.max_provider_json_object_bytes,
            ),
            max_provider_compression_ratio=integer(
                [limits],
                ["max_provider_compression_ratio"],
                cls.max_provider_compression_ratio,
            ),
        )


DEFAULT_CONTRACT: dict[str, Any] = {
    "contract_version": "builtin-conservative-v1",
    "thresholds": {
        "quarantine_row_ratio": "0.70",
        "completeness_history_weeks": 4,
        "repeat_window_weeks": 4,
        "repeat_min_weeks": 3,
    },
    "shortlist": {
        "candidate_pool_limit": 30,
        "direct_limit": 6,
        "reverse_limit": 4,
    },
}


def _nested(mapping: Mapping[str, Any], *keys: str) -> Mapping[str, Any]:
    value: Any = mapping
    for key in keys:
        if not isinstance(value, Mapping):
            return {}
        value = value.get(key)
    return value if isinstance(value, Mapping) else {}


def _first_mapping(*values: Any) -> Mapping[str, Any]:
    for value in values:
        if isinstance(value, Mapping):
            return value
    return {}


def _load_json(path: Path) -> Any:
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise RadarError(
                    "DUPLICATE_JSON_KEY", f"duplicate key {key!r} in {path}"
                )
            result[key] = value
        return result

    try:
        return json.loads(
            path.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicates
        )
    except RadarError:
        raise
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RadarError("INVALID_JSON", f"cannot load {path}: {exc}") from exc


def load_contract(path: Path | None = None) -> tuple[dict[str, Any], DiscoveryConfig]:
    contract_path = DEFAULT_CONTRACT_PATH if path is None else path
    if contract_path.is_file():
        loaded = _load_json(contract_path)
        if not isinstance(loaded, dict):
            raise RadarError("INVALID_CONTRACT", "ABA discovery contract must be an object")
        contract = loaded
    else:
        contract = copy.deepcopy(DEFAULT_CONTRACT)
    return contract, DiscoveryConfig.from_contract(contract)


def normalize_text(value: Any) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    text = text.replace("’", "'").replace("–", "-").replace("—", "-")
    text = re.sub(r"[\u200b-\u200d\ufeff]", "", text)
    text = re.sub(r"[^a-z0-9\u4e00-\u9fff#+./'\-]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def normalize_search_term(value: Any) -> str:
    """Canonical observation key; punctuation variants must not double count."""

    text = normalize_text(value)
    text = re.sub(r"[-./+'_]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _header_key(value: Any) -> str:
    text = normalize_text(value)
    text = text.replace("#", " ").replace("_", " ").replace("-", " ")
    return re.sub(r"\s+", " ", text).strip()


def _default_header_aliases() -> dict[str, list[str]]:
    aliases: dict[str, list[str]] = {
        "keyword": [
            "keyword",
            "search term",
            "search query",
            "customer search term",
            "搜索词",
            "搜索查询",
        ],
        "search_frequency_rank": [
            "search frequency rank",
            "search term rank",
            "search rank",
            "sfr",
            "搜索频率排名",
            "搜索词排名",
        ],
        "report_period": [
            "report period",
            "reporting period",
            "week",
            "week key",
            "报告周期",
            "报告周",
        ],
        "period_start": [
            "report start date",
            "report period start",
            "week start date",
            "start date",
            "data start time",
            "数据开始时间",
            "开始日期",
        ],
        "period_end": [
            "report end date",
            "report period end",
            "week end date",
            "end date",
            "data end time",
            "数据结束时间",
            "结束日期",
        ],
    }
    for index in range(1, 4):
        aliases[f"clicked_asin_{index}"] = [
            f"clicked asin {index}",
            f"{index} clicked asin",
            f"#{index} clicked asin",
            f"click asin {index}",
            f"点击量最高的 asin #{index}",
            f"点击 asin {index}",
        ]
        aliases[f"product_title_{index}"] = [
            f"product title {index}",
            f"{index} product title",
            f"#{index} product title",
            f"clicked product title {index}",
            f"商品名称 #{index}",
            f"商品标题 {index}",
        ]
        aliases[f"click_share_{index}"] = [
            f"click share {index}",
            f"{index} click share",
            f"#{index} click share",
            f"点击份额 #{index}",
            f"点击份额 {index}",
        ]
        aliases[f"conversion_share_{index}"] = [
            f"conversion share {index}",
            f"{index} conversion share",
            f"#{index} conversion share",
            f"转化份额 #{index}",
            f"转化份额 {index}",
        ]
    for canonical in list(aliases):
        aliases[canonical].append(canonical)
    return aliases


def _contract_header_aliases(contract: Mapping[str, Any]) -> dict[str, list[str]]:
    result = _default_header_aliases()
    candidates: list[Any] = [
        contract.get("header_aliases"),
        _nested(contract, "source_profiles", "amazon_aba", "header_aliases"),
        _nested(contract, "source_profiles", "amazon_brand_analytics", "header_aliases"),
        _nested(contract, "ingest", "header_aliases"),
    ]
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        for canonical, values in candidate.items():
            if not isinstance(canonical, str):
                continue
            if isinstance(values, str):
                additions = [values]
            elif isinstance(values, list) and all(isinstance(item, str) for item in values):
                additions = values
            else:
                continue
            result.setdefault(canonical, []).extend(additions)
    return result


def _alias_index(aliases: Mapping[str, Sequence[str]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for canonical, values in aliases.items():
        for value in values:
            key = _header_key(value)
            previous = result.get(key)
            if previous is not None and previous != canonical:
                raise RadarError(
                    "HEADER_ALIAS_CONFLICT",
                    f"header alias {value!r} maps to both {previous} and {canonical}",
                )
            result[key] = canonical
    return result


def _check_input_size(path: Path, config: DiscoveryConfig) -> None:
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise RadarError("INPUT_UNREADABLE", f"cannot stat {path}: {exc}") from exc
    if size > config.max_file_bytes:
        raise RadarError(
            "INPUT_TOO_LARGE",
            f"{path.name} is {size} bytes; maximum is {config.max_file_bytes}",
        )


def _csv_encoding(path: Path) -> str:
    try:
        with path.open("rb") as handle:
            prefix = handle.read(4)
    except OSError as exc:
        raise RadarError("INPUT_UNREADABLE", f"cannot read {path}: {exc}") from exc
    if prefix.startswith(b"\xff\xfe") or prefix.startswith(b"\xfe\xff"):
        return "utf-16"
    return "utf-8-sig"


def _read_csv_matrix(path: Path, config: DiscoveryConfig) -> list[list[str]]:
    matrix: list[list[str]] = []
    try:
        with path.open(
            "r", encoding=_csv_encoding(path), newline=""
        ) as handle:
            reader = csv.reader(handle)
            for row_number, row in enumerate(reader, start=1):
                if row_number > config.max_rows + config.header_scan_rows:
                    raise RadarError(
                        "ROW_LIMIT_EXCEEDED",
                        f"CSV has more than {config.max_rows} data rows",
                    )
                if len(row) > config.max_columns:
                    raise RadarError(
                        "COLUMN_LIMIT_EXCEEDED",
                        f"CSV row {row_number} has {len(row)} columns",
                    )
                matrix.append(row)
    except RadarError:
        raise
    except (OSError, UnicodeError, csv.Error) as exc:
        raise RadarError("INVALID_CSV", f"cannot parse {path}: {exc}") from exc
    return matrix


_SPREADSHEET_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RELATIONSHIP_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _safe_zip_member(name: str) -> str:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise RadarError("UNSAFE_XLSX", f"unsafe member path {name!r}")
    return path.as_posix()


def _xlsx_column_index(reference: str) -> int:
    match = re.match(r"([A-Za-z]+)", reference)
    if match is None:
        raise RadarError("INVALID_XLSX", f"invalid cell reference {reference!r}")
    value = 0
    for character in match.group(1).upper():
        value = value * 26 + ord(character) - ord("A") + 1
    return value - 1


def _xml_texts(element: ElementTree.Element) -> str:
    return "".join(
        item.text or ""
        for item in element.iter()
        if item.tag.rsplit("}", 1)[-1] == "t"
    )


def _read_xlsx_matrix(
    path: Path, config: DiscoveryConfig, sheet_name: str | None
) -> list[list[str]]:
    if path.suffix.lower() != ".xlsx":
        raise RadarError("UNSUPPORTED_FORMAT", "only .xlsx is supported for Excel input")
    try:
        workbook = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        raise RadarError("INVALID_XLSX", f"cannot open {path}: {exc}") from exc

    with workbook:
        members = {item.filename: item for item in workbook.infolist()}
        total_size = 0
        for item in members.values():
            _safe_zip_member(item.filename)
            total_size += item.file_size
            if total_size > config.max_uncompressed_xlsx_bytes:
                raise RadarError(
                    "XLSX_EXPANSION_LIMIT",
                    "XLSX uncompressed content exceeds the configured limit",
                )

        required = {"xl/workbook.xml", "xl/_rels/workbook.xml.rels"}
        missing = sorted(required - set(members))
        if missing:
            raise RadarError("INVALID_XLSX", f"missing XLSX members: {', '.join(missing)}")

        try:
            workbook_root = ElementTree.fromstring(workbook.read("xl/workbook.xml"))
            relationships_root = ElementTree.fromstring(
                workbook.read("xl/_rels/workbook.xml.rels")
            )
        except (KeyError, ElementTree.ParseError) as exc:
            raise RadarError("INVALID_XLSX", f"invalid workbook XML: {exc}") from exc

        relationships: dict[str, str] = {}
        for item in relationships_root:
            if item.attrib.get("TargetMode") == "External":
                continue
            relation_id = item.attrib.get("Id")
            target = item.attrib.get("Target")
            if not relation_id or not target:
                continue
            if target.startswith("/"):
                member = target.lstrip("/")
            else:
                member = posixpath.normpath(posixpath.join("xl", target))
            _safe_zip_member(member)
            if not member.startswith("xl/"):
                raise RadarError("UNSAFE_XLSX", f"worksheet target escapes xl/: {target}")
            relationships[relation_id] = member

        sheets: list[tuple[str, str]] = []
        for item in workbook_root.iter():
            if item.tag.rsplit("}", 1)[-1] != "sheet":
                continue
            name = item.attrib.get("name", "")
            relation_id = item.attrib.get(f"{{{_RELATIONSHIP_NS}}}id")
            if relation_id and relation_id in relationships:
                sheets.append((name, relationships[relation_id]))
        if not sheets:
            raise RadarError("INVALID_XLSX", "workbook contains no readable worksheet")
        if sheet_name is None:
            selected_name, worksheet_member = sheets[0]
        else:
            matches = [item for item in sheets if item[0] == sheet_name]
            if len(matches) != 1:
                available = ", ".join(name for name, _ in sheets)
                raise RadarError(
                    "SHEET_NOT_FOUND",
                    f"sheet {sheet_name!r} not found; available: {available}",
                )
            selected_name, worksheet_member = matches[0]
        if worksheet_member not in members:
            raise RadarError(
                "INVALID_XLSX",
                f"worksheet {selected_name!r} points to missing {worksheet_member}",
            )

        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in members:
            try:
                shared_root = ElementTree.fromstring(
                    workbook.read("xl/sharedStrings.xml")
                )
            except ElementTree.ParseError as exc:
                raise RadarError("INVALID_XLSX", f"invalid shared strings: {exc}") from exc
            for item in shared_root:
                if item.tag.rsplit("}", 1)[-1] == "si":
                    shared_strings.append(_xml_texts(item))

        try:
            worksheet_root = ElementTree.fromstring(workbook.read(worksheet_member))
        except ElementTree.ParseError as exc:
            raise RadarError("INVALID_XLSX", f"invalid worksheet XML: {exc}") from exc

        matrix: list[list[str]] = []
        row_count = 0
        for row in worksheet_root.iter():
            if row.tag.rsplit("}", 1)[-1] != "row":
                continue
            row_count += 1
            if row_count > config.max_rows + config.header_scan_rows:
                raise RadarError(
                    "ROW_LIMIT_EXCEEDED",
                    f"XLSX has more than {config.max_rows} data rows",
                )
            values: dict[int, str] = {}
            next_column = 0
            for cell in row:
                if cell.tag.rsplit("}", 1)[-1] != "c":
                    continue
                reference = cell.attrib.get("r")
                column = _xlsx_column_index(reference) if reference else next_column
                next_column = column + 1
                if column >= config.max_columns:
                    raise RadarError(
                        "COLUMN_LIMIT_EXCEEDED",
                        f"XLSX row {row_count} exceeds {config.max_columns} columns",
                    )
                cell_type = cell.attrib.get("t")
                raw_value: str | None = None
                if cell_type == "inlineStr":
                    raw_value = _xml_texts(cell)
                else:
                    value_element = next(
                        (
                            item
                            for item in cell
                            if item.tag.rsplit("}", 1)[-1] == "v"
                        ),
                        None,
                    )
                    if value_element is not None:
                        raw_value = value_element.text or ""
                if raw_value is None:
                    raw_value = ""
                if cell_type == "s" and raw_value:
                    try:
                        raw_value = shared_strings[int(raw_value)]
                    except (ValueError, IndexError) as exc:
                        raise RadarError(
                            "INVALID_XLSX", f"invalid shared string index {raw_value!r}"
                        ) from exc
                elif cell_type == "b":
                    raw_value = "TRUE" if raw_value == "1" else "FALSE"
                values[column] = raw_value
            if values:
                width = max(values) + 1
                matrix.append([values.get(index, "") for index in range(width)])
            else:
                matrix.append([])
        return matrix


def read_tabular(
    path: Path,
    *,
    config: DiscoveryConfig,
    sheet_name: str | None = None,
) -> list[list[str]]:
    path = path.expanduser().resolve()
    _check_input_size(path, config)
    suffix = path.suffix.lower()
    if suffix == ".csv":
        return _read_csv_matrix(path, config)
    if suffix == ".xlsx":
        return _read_xlsx_matrix(path, config, sheet_name)
    raise RadarError(
        "UNSUPPORTED_FORMAT",
        f"{suffix or '<none>'} is unsupported; use UTF-8 CSV or .xlsx",
    )


_LINGXING_REPORT_TYPE = "GET_BRAND_ANALYTICS_SEARCH_TERMS_REPORT"
_US_MARKETPLACE_ID = "ATVPDKIKX0DER"
_LINGXING_ARRAY_KEY = "dataByDepartmentAndSearchTerm"
_LINGXING_JSON_FIELDS = [
    "departmentName",
    "searchTerm",
    "searchFrequencyRank",
    "clickedAsin",
    "clickedItemName",
    "clickShareRank",
    "clickShare",
    "conversionShare",
]


def _is_lingxing_json_gzip(path: Path) -> bool:
    if path.name.lower().endswith(".json.gz"):
        return True
    try:
        with path.open("rb") as handle:
            return handle.read(2) == b"\x1f\x8b"
    except OSError as exc:
        raise RadarError("INPUT_UNREADABLE", f"cannot read {path}: {exc}") from exc


def _iter_lingxing_json_events(
    path: Path, config: DiscoveryConfig
) -> Iterator[tuple[str, Mapping[str, Any]]]:
    """Yield one report-spec event followed by every provider click row.

    LingXing returns the native SP-API report as a gzip-compressed JSON object,
    which is several gigabytes when expanded. This parser keeps only a bounded
    text buffer and lets ``json.JSONDecoder`` decode one array object at a time.
    Reaching EOF also verifies the gzip CRC.
    """

    decoder = json.JSONDecoder()
    utf8_decoder = codecs.getincrementaldecoder("utf-8")("strict")
    chunk_bytes = 256 * 1024
    decompressed_bytes = 0
    eof = False
    try:
        compressed_size = path.stat().st_size
    except OSError as exc:
        raise RadarError(
            "INPUT_UNREADABLE", f"cannot stat LingXing gzip report: {exc}"
        ) from exc
    if compressed_size <= 0:
        raise RadarError(
            "INVALID_PROVIDER_GZIP", "LingXing gzip report must not be empty"
        )
    ratio_limit = compressed_size * config.max_provider_compression_ratio
    effective_uncompressed_limit = min(
        config.max_provider_uncompressed_bytes,
        ratio_limit,
    )

    try:
        compressed_handle = path.open("rb")
        gzip_handle = gzip.GzipFile(fileobj=compressed_handle, mode="rb")
    except OSError as exc:
        raise RadarError(
            "INVALID_PROVIDER_GZIP", f"cannot open LingXing gzip report: {exc}"
        ) from exc

    with compressed_handle, gzip_handle:

        def read_more() -> str:
            nonlocal decompressed_bytes, eof
            if eof:
                return ""
            try:
                payload = gzip_handle.read(chunk_bytes)
            except (OSError, EOFError) as exc:
                raise RadarError(
                    "INVALID_PROVIDER_GZIP",
                    "LingXing report failed gzip integrity validation",
                ) from exc
            if payload:
                decompressed_bytes += len(payload)
                if decompressed_bytes > effective_uncompressed_limit:
                    if ratio_limit <= config.max_provider_uncompressed_bytes:
                        raise RadarError(
                            "SUSPICIOUS_COMPRESSION_RATIO",
                            "LingXing report exceeds the configured compression ratio",
                        )
                    raise RadarError(
                        "PROVIDER_EXPANSION_LIMIT",
                        "LingXing report exceeds the configured uncompressed limit",
                    )
                try:
                    return utf8_decoder.decode(payload)
                except UnicodeDecodeError as exc:
                    raise RadarError(
                        "INVALID_PROVIDER_JSON",
                        "LingXing report is not valid UTF-8 JSON",
                    ) from exc
            eof = True
            try:
                return utf8_decoder.decode(b"", final=True)
            except UnicodeDecodeError as exc:
                raise RadarError(
                    "INVALID_PROVIDER_JSON",
                    "LingXing report ends inside a UTF-8 sequence",
                ) from exc

        buffer = ""
        array_pattern = re.compile(
            rf'"{re.escape(_LINGXING_ARRAY_KEY)}"\s*:\s*\['
        )
        array_match: re.Match[str] | None = None
        while array_match is None:
            addition = read_more()
            if not addition:
                raise RadarError(
                    "INVALID_PROVIDER_JSON",
                    f"LingXing report has no {_LINGXING_ARRAY_KEY} array",
                )
            buffer += addition
            if len(buffer.encode("utf-8")) > config.max_provider_json_object_bytes:
                raise RadarError(
                    "INVALID_PROVIDER_JSON",
                    "LingXing report header exceeds the configured buffer limit",
                )
            array_match = array_pattern.search(buffer)

        if not buffer.lstrip().startswith("{"):
            raise RadarError(
                "INVALID_PROVIDER_JSON", "LingXing report root must be an object"
            )
        specification_match = re.search(r'"reportSpecification"\s*:\s*', buffer)
        if (
            specification_match is None
            or specification_match.start() > array_match.start()
        ):
            raise RadarError(
                "INVALID_PROVIDER_JSON",
                "LingXing reportSpecification must precede the data array",
            )
        try:
            specification, specification_end = decoder.raw_decode(
                buffer, specification_match.end()
            )
        except json.JSONDecodeError as exc:
            raise RadarError(
                "INVALID_PROVIDER_JSON",
                "LingXing reportSpecification is not valid JSON",
            ) from exc
        if (
            not isinstance(specification, Mapping)
            or specification_end > array_match.start()
        ):
            raise RadarError(
                "INVALID_PROVIDER_JSON",
                "LingXing reportSpecification must be a JSON object",
            )
        yield "specification", specification
        position = array_match.end()

        while True:
            while position < len(buffer) and buffer[position].isspace():
                position += 1
            if position < len(buffer) and buffer[position] == ",":
                position += 1
                while position < len(buffer) and buffer[position].isspace():
                    position += 1
            if position < len(buffer) and buffer[position] == "]":
                tail = buffer[position + 1 :]
                while not eof:
                    tail += read_more()
                    if len(tail.encode("utf-8")) > config.max_provider_json_object_bytes:
                        raise RadarError(
                            "INVALID_PROVIDER_JSON",
                            "LingXing report trailer exceeds the configured buffer limit",
                        )
                if tail.strip() != "}":
                    raise RadarError(
                        "INVALID_PROVIDER_JSON",
                        "LingXing report contains unexpected content after the data array",
                    )
                return
            if position >= len(buffer):
                buffer = ""
                position = 0
                addition = read_more()
                if not addition:
                    raise RadarError(
                        "INVALID_PROVIDER_JSON",
                        "LingXing report ends before the data array is closed",
                )
                buffer += addition
                continue
            if buffer[position] != "{":
                raise RadarError(
                    "INVALID_PROVIDER_JSON",
                    "LingXing data array items must be JSON objects",
                )
            try:
                item, end = decoder.raw_decode(buffer, position)
            except json.JSONDecodeError as exc:
                if eof:
                    raise RadarError(
                        "INVALID_PROVIDER_JSON",
                        "LingXing data array contains incomplete JSON",
                    ) from exc
                buffer = buffer[position:]
                position = 0
                if len(buffer.encode("utf-8")) > config.max_provider_json_object_bytes:
                    raise RadarError(
                        "INVALID_PROVIDER_JSON",
                        "LingXing data row exceeds the configured buffer limit",
                    ) from exc
                buffer += read_more()
                continue
            if not isinstance(item, Mapping):
                raise RadarError(
                    "INVALID_PROVIDER_JSON",
                    "LingXing data array items must be JSON objects",
                )
            yield "click_row", item
            position = end


def _validate_lingxing_report_specification(
    specification: Mapping[str, Any], *, expected_week: str
) -> tuple[date, date]:
    if specification.get("reportType") != _LINGXING_REPORT_TYPE:
        raise RadarError(
            "INVALID_PROVIDER_REPORT_TYPE",
            f"LingXing reportType must be {_LINGXING_REPORT_TYPE}",
        )
    report_options = specification.get("reportOptions")
    if (
        not isinstance(report_options, Mapping)
        or report_options.get("reportPeriod") != "WEEK"
    ):
        raise RadarError(
            "INVALID_PROVIDER_REPORT_PERIOD",
            "LingXing report period must be WEEK",
        )
    marketplace_ids = specification.get("marketplaceIds")
    if marketplace_ids != [_US_MARKETPLACE_ID]:
        raise RadarError(
            "MARKETPLACE_OUT_OF_SCOPE",
            "LingXing provider report must contain only the Amazon US marketplace",
        )
    try:
        period_start = date.fromisoformat(str(specification.get("dataStartTime") or ""))
        period_end = date.fromisoformat(str(specification.get("dataEndTime") or ""))
    except ValueError as exc:
        raise RadarError(
            "INVALID_PROVIDER_REPORT_PERIOD",
            "LingXing report dates must be ISO dates",
        ) from exc
    if period_start.isoweekday() != 7 or period_end.isoweekday() != 6:
        raise RadarError(
            "INVALID_PROVIDER_REPORT_PERIOD",
            "LingXing weekly report must run from Sunday through Saturday",
        )
    if period_end - period_start != timedelta(days=6):
        raise RadarError(
            "INVALID_PROVIDER_REPORT_PERIOD",
            "LingXing weekly report must cover exactly seven calendar days",
        )
    iso_year, iso_week, _ = period_end.isocalendar()
    derived_week = f"{iso_year}-W{iso_week:02d}"
    if derived_week != expected_week:
        raise RadarError(
            "REPORT_PERIOD_MISMATCH",
            f"LingXing report ending {period_end} maps to {derived_week}, not {expected_week}",
        )
    return period_start, period_end


def _validate_lingxing_native_period_binding(
    binding: Mapping[str, Any] | None,
    *,
    expected_week: str,
    period_start: date,
    period_end: date,
) -> str:
    if binding is None:
        raise RadarError(
            "REPORT_PERIOD_MISSING",
            "LingXing gzip ingestion requires verified provider metadata",
        )
    required = {
        "source",
        "week_key",
        "period_start",
        "period_end",
        "metadata_sha256",
    }
    allowed = required | {"calendar"}
    if (
        not required <= set(binding)
        or not set(binding) <= allowed
        or binding.get("source") != "LINGXING_METADATA"
    ):
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "LingXing provider period binding fields do not match the contract",
        )
    if binding.get("calendar") not in {None, "AMAZON_SUNDAY_SATURDAY"}:
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "LingXing provider period binding calendar is unsupported",
        )
    try:
        bound_week = normalize_week(str(binding.get("week_key") or ""))
        bound_start = date.fromisoformat(str(binding.get("period_start") or ""))
        bound_end = date.fromisoformat(str(binding.get("period_end") or ""))
    except (RadarError, ValueError) as exc:
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "LingXing provider period binding contains an invalid week or date",
        ) from exc
    if (
        bound_week != expected_week
        or bound_start != period_start
        or bound_end != period_end
    ):
        raise RadarError(
            "REPORT_PERIOD_MISMATCH",
            "LingXing provider metadata does not match the embedded report period",
        )
    metadata_sha256 = binding.get("metadata_sha256")
    if not isinstance(metadata_sha256, str) or not re.fullmatch(
        r"[a-f0-9]{64}", metadata_sha256
    ):
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "LingXing provider metadata_sha256 must be a lowercase SHA-256",
        )
    return metadata_sha256


def _normalize_lingxing_click_row(
    item: Mapping[str, Any], *, source_row: int
) -> tuple[tuple[str, int], dict[str, Any]]:
    keyword = item.get("searchTerm")
    rank = item.get("searchFrequencyRank")
    click_rank = item.get("clickShareRank")
    if not isinstance(keyword, str) or not keyword.strip():
        raise RadarError(
            "INVALID_PROVIDER_ROW",
            f"LingXing click row {source_row} has no searchTerm",
        )
    if type(rank) is not int or rank <= 0:
        raise RadarError(
            "INVALID_PROVIDER_ROW",
            f"LingXing click row {source_row} has an invalid searchFrequencyRank",
        )
    if type(click_rank) is not int or click_rank not in {1, 2, 3}:
        raise RadarError(
            "INVALID_PROVIDER_ROW",
            f"LingXing click row {source_row} has an invalid clickShareRank",
        )
    quality_flags: list[str] = []
    asin = item.get("clickedAsin")
    title = item.get("clickedItemName")
    if asin is not None and not isinstance(asin, str):
        raise RadarError(
            "INVALID_PROVIDER_ROW",
            f"LingXing click row {source_row} has a non-string clickedAsin",
        )
    if title is not None and not isinstance(title, str):
        raise RadarError(
            "INVALID_PROVIDER_ROW",
            f"LingXing click row {source_row} has a non-string clickedItemName",
        )
    normalized_keyword = " ".join(
        unicodedata.normalize("NFKC", keyword).casefold().split()
    )
    if not normalize_search_term(keyword):
        quality_flags.append("NON_LATIN_SEARCH_TERM")
    if not normalized_keyword:
        raise RadarError(
            "INVALID_PROVIDER_ROW",
            f"LingXing click row {source_row} has an empty searchTerm",
        )
    return (
        keyword,
        rank,
    ), {
        "source_row": source_row,
        "keyword_raw": keyword.strip(),
        "keyword_normalized": normalized_keyword,
        "search_frequency_rank": rank,
        "click_rank": click_rank,
        "product": {
            "position": click_rank,
            "asin": asin.strip() if isinstance(asin, str) and asin.strip() else None,
            "title": (
                title.strip() if isinstance(title, str) and title.strip() else None
            ),
            "click_share": _parse_share(
                item.get("clickShare"), quality_flags, "click_share"
            ),
            "conversion_share": _parse_share(
                item.get("conversionShare"), quality_flags, "conversion_share"
            ),
        },
        "quality_flags": quality_flags,
    }


def _stream_lingxing_records(
    path: Path,
    *,
    expected_week: str,
    provider_period_binding: Mapping[str, Any] | None,
    config: DiscoveryConfig,
    seeds: Sequence[Mapping[str, Any]],
    marketplace: str,
    provider_adapter: str,
) -> tuple[list[dict[str, Any]], dict[str, Any], date, date]:
    events = _iter_lingxing_json_events(path, config)
    try:
        event_type, specification = next(events)
    except StopIteration as exc:
        raise RadarError(
            "INVALID_PROVIDER_JSON", "LingXing report is empty"
        ) from exc
    if event_type != "specification":
        raise RadarError(
            "INVALID_PROVIDER_JSON", "LingXing reportSpecification is missing"
        )
    period_start, period_end = _validate_lingxing_report_specification(
        specification, expected_week=expected_week
    )
    metadata_sha256 = _validate_lingxing_native_period_binding(
        provider_period_binding,
        expected_week=expected_week,
        period_start=period_start,
        period_end=period_end,
    )

    retained_by_channel: dict[str, dict[str, dict[str, Any]]] = {
        DIRECT_CHANNEL: {},
        REVERSE_CHANNEL: {},
    }
    click_rows = 0
    search_terms = 0
    classified_terms = 0
    skipped_classification = 0
    current_key: tuple[str, int] | None = None
    current: dict[str, Any] | None = None
    last_finished_rank = 0

    def retention_key(record: Mapping[str, Any]) -> tuple[Any, ...]:
        entity = record["entities"][0]
        return (
            1 if entity.get("proposal_signal") == "EXACT_HERO_TITLE" else 0,
            _rank_value(record.get("search_frequency_rank")),
            str(entity.get("canonical_name") or "").lower(),
            str(record.get("observation_id") or ""),
        )

    def retain(record: dict[str, Any]) -> None:
        channel = str(record.get("discovery_channel") or "")
        entities = record.get("entities")
        if (
            channel not in retained_by_channel
            or not isinstance(entities, list)
            or len(entities) != 1
        ):
            return
        entity_id = str(entities[0].get("entity_id") or "")
        if not entity_id:
            return
        pool = retained_by_channel[channel]
        existing = pool.get(entity_id)
        if existing is not None:
            if retention_key(record) < retention_key(existing):
                pool[entity_id] = record
            return
        if len(pool) < config.candidate_pool_limit:
            pool[entity_id] = record
            return
        worst_id, worst = max(pool.items(), key=lambda item: retention_key(item[1]))
        if retention_key(record) < retention_key(worst):
            del pool[worst_id]
            pool[entity_id] = record

    def finish_current() -> None:
        nonlocal current, current_key, search_terms, classified_terms
        nonlocal skipped_classification, last_finished_rank
        if current is None or current_key is None:
            return
        rank = int(current["search_frequency_rank"])
        if rank < last_finished_rank:
            raise RadarError(
                "INVALID_PROVIDER_SORT_ORDER",
                "LingXing searchFrequencyRank values must not decrease",
            )
        last_finished_rank = rank
        search_terms += 1
        if search_terms > config.max_provider_search_terms:
            raise RadarError(
                "PROVIDER_ROW_LIMIT",
                "LingXing report exceeds the configured search-term limit",
            )
        products = current.pop("_products")
        current["top_products"] = [
            products[position] for position in sorted(products)
        ]
        current["quality_flags"] = sorted(set(current["quality_flags"]))
        pools_full = all(
            len(pool) >= config.candidate_pool_limit
            for pool in retained_by_channel.values()
        )
        worst_retained_rank = max(
            (
                _rank_value(record.get("search_frequency_rank"))
                for pool in retained_by_channel.values()
                for record in pool.values()
            ),
            default=10**18,
        )
        if pools_full and rank > worst_retained_rank:
            skipped_classification += 1
        else:
            classified_terms += 1
            retain(
                classify_record(
                    current,
                    seeds,
                    marketplace=marketplace,
                    week=expected_week,
                    provider_adapter=provider_adapter,
                    period_end=period_end.isoformat(),
                )
            )
        current = None
        current_key = None

    for event_type, item in events:
        if event_type != "click_row":
            raise RadarError(
                "INVALID_PROVIDER_JSON", "unexpected LingXing report event"
            )
        click_rows += 1
        if click_rows > config.max_provider_click_rows:
            raise RadarError(
                "PROVIDER_ROW_LIMIT",
                "LingXing report exceeds the configured click-row limit",
            )
        key, normalized = _normalize_lingxing_click_row(item, source_row=click_rows)
        if current_key != key:
            finish_current()
            current_key = key
            current = {
                "source_row": normalized["source_row"],
                "keyword_raw": normalized["keyword_raw"],
                "keyword_normalized": normalized["keyword_normalized"],
                "search_frequency_rank": normalized["search_frequency_rank"],
                "_products": {},
                "quality_flags": [],
            }
        assert current is not None
        position = int(normalized["click_rank"])
        if position in current["_products"]:
            raise RadarError(
                "INVALID_PROVIDER_ROW",
                f"LingXing search term rank {key[1]} repeats clickShareRank {position}",
            )
        current["_products"][position] = normalized["product"]
        current["quality_flags"].extend(normalized["quality_flags"])
    finish_current()
    if click_rows == 0 or search_terms == 0:
        raise RadarError(
            "INVALID_PROVIDER_REPORT", "LingXing report contains no search-term rows"
        )

    retained_records_by_id: dict[str, dict[str, Any]] = {}
    for pool in retained_by_channel.values():
        for record in pool.values():
            retained_records_by_id[str(record["observation_id"])] = record
    retained = sorted(
        retained_records_by_id.values(),
        key=lambda record: (
            _rank_value(record.get("search_frequency_rank")),
            str(record.get("keyword_normalized") or ""),
        ),
    )
    headers = list(_LINGXING_JSON_FIELDS)
    metadata = {
        "header_row": 1,
        "raw_headers": headers,
        "normalized_headers": headers,
        "mapped_columns": {
            value: index + 1 for index, value in enumerate(headers)
        },
        "header_fingerprint": hashlib.sha256(_json_bytes(headers)).hexdigest(),
        "blank_keyword_rows": 0,
        "period_binding_source": "EMBEDDED_AND_PROVIDER_METADATA",
        "period_binding_sha256": metadata_sha256,
        "raw_record_count": click_rows,
        "normalized_search_term_count": search_terms,
        "retained_record_count": len(retained),
        "retained_candidate_limit_per_channel": config.candidate_pool_limit,
        "retained_candidate_counts": {
            "direct": len(retained_by_channel[DIRECT_CHANNEL]),
            "reverse": len(retained_by_channel[REVERSE_CHANNEL]),
        },
        "observation_retention": "BOUNDED_TOP_CANDIDATE_EVIDENCE",
        "full_report_scanned": True,
        "classified_search_term_count": classified_terms,
        "classification_skipped_after_bounds_filled": skipped_classification,
    }
    return retained, metadata, period_start, period_end


def detect_header(
    matrix: Sequence[Sequence[Any]],
    aliases: Mapping[str, Sequence[str]],
    *,
    scan_rows: int,
) -> tuple[int, dict[int, str]]:
    index = _alias_index(aliases)
    best: tuple[int, int, dict[int, str]] | None = None
    for row_index, row in enumerate(matrix[:scan_rows]):
        mapping: dict[int, str] = {}
        canonical_seen: set[str] = set()
        duplicate = False
        for column, value in enumerate(row):
            canonical = index.get(_header_key(value))
            if canonical is None:
                continue
            if canonical in canonical_seen:
                duplicate = True
                break
            canonical_seen.add(canonical)
            mapping[column] = canonical
        if duplicate or not {
            "keyword",
            "search_frequency_rank",
        }.issubset(canonical_seen):
            continue
        score = len(canonical_seen)
        if best is None or score > best[0]:
            best = (score, row_index, mapping)
    if best is None:
        raise RadarError(
            "HEADER_NOT_FOUND",
            "could not identify an ABA header row containing both search term "
            "and search frequency rank columns",
        )
    return best[1], best[2]


def _parse_rank(value: Any, quality_flags: list[str]) -> int | None:
    text = str(value or "").strip().replace(",", "")
    if not text:
        quality_flags.append("MISSING_SEARCH_FREQUENCY_RANK")
        return None
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        quality_flags.append("INVALID_SEARCH_FREQUENCY_RANK")
        return None
    if parsed <= 0 or parsed != parsed.to_integral_value():
        quality_flags.append("INVALID_SEARCH_FREQUENCY_RANK")
        return None
    return int(parsed)


def _parse_share(value: Any, quality_flags: list[str], field: str) -> str | None:
    text = str(value or "").strip().replace(",", "")
    if not text:
        return None
    percent = text.endswith("%")
    if percent:
        text = text[:-1].strip()
    try:
        parsed = Decimal(text)
    except InvalidOperation:
        quality_flags.append(f"INVALID_{field.upper()}")
        return None
    if percent or parsed > 1:
        parsed /= Decimal("100")
    if parsed < 0 or parsed > 1:
        quality_flags.append(f"INVALID_{field.upper()}")
        return None
    return format(parsed.normalize(), "f")


def _parse_embedded_date(value: str, *, field: str, source_row: int) -> date:
    normalized = value.strip().replace("/", "-")
    try:
        return date.fromisoformat(normalized)
    except ValueError as exc:
        raise RadarError(
            "INVALID_REPORT_PERIOD",
            f"row {source_row} has invalid {field} value {value!r}",
        ) from exc


def _validate_embedded_report_period(
    values: Mapping[str, Any],
    *,
    expected_week: str,
    source_row: int,
) -> bool:
    present_fields = [
        field
        for field in ("report_period", "period_start", "period_end")
        if field in values
    ]
    if not present_fields:
        return False

    populated = {
        field: str(values.get(field) or "").strip()
        for field in present_fields
        if str(values.get(field) or "").strip()
    }
    if not populated:
        raise RadarError(
            "REPORT_PERIOD_MISSING",
            f"row {source_row} has report-period columns but no period value",
        )

    expected_start = _week_monday(expected_week)
    expected_end = expected_start + timedelta(days=6)
    bound_by_date = False

    period_value = populated.get("report_period")
    if period_value:
        cadence_only = normalize_text(period_value) in {
            "week",
            "weekly",
            "每周",
            "周",
        }
        week_match = re.fullmatch(
            r"\s*(\d{4})\s*[-/]?\s*w(\d{1,2})\s*",
            period_value,
            flags=re.IGNORECASE,
        )
        date_tokens = re.findall(
            r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b", period_value
        )
        if week_match:
            embedded_week = normalize_week(
                f"{week_match.group(1)}-W{week_match.group(2)}"
            )
            if embedded_week != expected_week:
                raise RadarError(
                    "REPORT_PERIOD_MISMATCH",
                    f"row {source_row} report period {period_value!r} "
                    f"does not match {expected_week}",
                )
            bound_by_date = True
        elif len(date_tokens) == 1:
            embedded_date = _parse_embedded_date(
                date_tokens[0], field="report_period", source_row=source_row
            )
            if normalize_week(embedded_date.isoformat()) != expected_week:
                raise RadarError(
                    "REPORT_PERIOD_MISMATCH",
                    f"row {source_row} report period {period_value!r} "
                    f"does not match {expected_week}",
                )
            bound_by_date = True
        elif len(date_tokens) == 2:
            embedded_start = _parse_embedded_date(
                date_tokens[0], field="report_period start", source_row=source_row
            )
            embedded_end = _parse_embedded_date(
                date_tokens[1], field="report_period end", source_row=source_row
            )
            if embedded_start != expected_start or embedded_end != expected_end:
                raise RadarError(
                    "REPORT_PERIOD_MISMATCH",
                    f"row {source_row} report period {period_value!r} "
                    f"does not match {expected_start} through {expected_end}",
                )
            bound_by_date = True
        elif not cadence_only:
            raise RadarError(
                "INVALID_REPORT_PERIOD",
                f"row {source_row} report period {period_value!r} is not an "
                "ISO week, ISO date, or ISO date range",
            )

    if populated.get("period_start"):
        embedded_start = _parse_embedded_date(
            populated["period_start"], field="period_start", source_row=source_row
        )
        if embedded_start != expected_start:
            raise RadarError(
                "REPORT_PERIOD_MISMATCH",
                f"row {source_row} period_start {embedded_start} "
                f"does not match {expected_start}",
            )
        bound_by_date = True

    if populated.get("period_end"):
        embedded_end = _parse_embedded_date(
            populated["period_end"], field="period_end", source_row=source_row
        )
        if embedded_end != expected_end:
            raise RadarError(
                "REPORT_PERIOD_MISMATCH",
                f"row {source_row} period_end {embedded_end} "
                f"does not match {expected_end}",
            )
        bound_by_date = True

    if not bound_by_date:
        raise RadarError(
            "REPORT_PERIOD_UNBOUND",
            f"row {source_row} only declares weekly cadence and does not bind "
            f"the report to {expected_week}",
        )
    return True


def _validate_preamble_report_period(
    matrix: Sequence[Sequence[Any]],
    *,
    header_row: int,
    aliases: Mapping[str, Sequence[str]],
    expected_week: str,
) -> bool:
    """Validate report-period metadata that appears before the tabular header."""

    alias_index = _alias_index(aliases)
    period_fields = {"report_period", "period_start", "period_end"}
    found = False
    for row_index, row in enumerate(matrix[:header_row], start=1):
        for column, label in enumerate(row):
            canonical = alias_index.get(_header_key(label))
            if canonical not in period_fields:
                continue
            value = next(
                (
                    str(item).strip()
                    for item in row[column + 1 :]
                    if str(item or "").strip()
                ),
                "",
            )
            if not value:
                raise RadarError(
                    "REPORT_PERIOD_MISSING",
                    f"preamble row {row_index} declares {canonical} without a value",
                )
            _validate_embedded_report_period(
                {canonical: value},
                expected_week=expected_week,
                source_row=row_index,
            )
            found = True
    return found


def _validate_provider_period_binding(
    binding: Mapping[str, Any] | None,
    *,
    expected_week: str,
) -> tuple[bool, str | None]:
    if binding is None:
        return False, None
    expected_start = _week_monday(expected_week)
    expected_end = expected_start + timedelta(days=6)
    required = {
        "source",
        "week_key",
        "period_start",
        "period_end",
        "metadata_sha256",
    }
    allowed = required | {"calendar"}
    if not required <= set(binding) or not set(binding) <= allowed:
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "provider period binding fields do not match the contract",
        )
    if binding.get("source") != "LINGXING_METADATA":
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "provider period binding source must be LINGXING_METADATA",
        )
    try:
        bound_week = normalize_week(str(binding.get("week_key") or ""))
        bound_start = date.fromisoformat(str(binding.get("period_start") or ""))
        bound_end = date.fromisoformat(str(binding.get("period_end") or ""))
    except (RadarError, ValueError) as exc:
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "provider period binding contains an invalid week or date",
        ) from exc
    calendar = binding.get("calendar")
    if calendar is None:
        dates_match = bound_start == expected_start and bound_end == expected_end
    elif calendar == "AMAZON_SUNDAY_SATURDAY":
        iso_year, iso_week, _ = bound_end.isocalendar()
        dates_match = bool(
            bound_start.isoweekday() == 7
            and bound_end.isoweekday() == 6
            and bound_end - bound_start == timedelta(days=6)
            and f"{iso_year}-W{iso_week:02d}" == expected_week
        )
    else:
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "provider period binding calendar is unsupported",
        )
    if bound_week != expected_week or not dates_match:
        raise RadarError(
            "REPORT_PERIOD_MISMATCH",
            "provider period binding does not match the requested report week",
        )
    metadata_sha256 = binding.get("metadata_sha256")
    if not isinstance(metadata_sha256, str) or not re.fullmatch(
        r"[a-f0-9]{64}", metadata_sha256
    ):
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "provider period binding metadata_sha256 must be a lowercase SHA-256",
        )
    return True, metadata_sha256


def normalize_records(
    matrix: Sequence[Sequence[Any]],
    *,
    aliases: Mapping[str, Sequence[str]],
    config: DiscoveryConfig,
    expected_week: str | None = None,
    provider_period_binding: Mapping[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    header_row, columns = detect_header(
        matrix, aliases, scan_rows=config.header_scan_rows
    )
    preamble_period_bound = False
    provider_period_bound = False
    provider_period_sha256: str | None = None
    if expected_week is not None:
        preamble_period_bound = _validate_preamble_report_period(
            matrix,
            header_row=header_row,
            aliases=aliases,
            expected_week=expected_week,
        )
        provider_period_bound, provider_period_sha256 = (
            _validate_provider_period_binding(
                provider_period_binding,
                expected_week=expected_week,
            )
        )
    records: list[dict[str, Any]] = []
    blank_rows = 0
    row_period_bound = False
    for source_row, row in enumerate(matrix[header_row + 1 :], start=header_row + 2):
        values = {
            canonical: row[column] if column < len(row) else ""
            for column, canonical in columns.items()
        }
        keyword_raw = str(values.get("keyword") or "").strip()
        if not keyword_raw:
            if any(str(item or "").strip() for item in row):
                blank_rows += 1
            continue
        if expected_week is not None:
            row_period_bound = (
                _validate_embedded_report_period(
                    values,
                    expected_week=expected_week,
                    source_row=source_row,
                )
                or row_period_bound
            )
        quality_flags: list[str] = []
        top_products: list[dict[str, Any]] = []
        for index in range(1, 4):
            product = {
                "position": index,
                "asin": str(values.get(f"clicked_asin_{index}") or "").strip() or None,
                "title": str(values.get(f"product_title_{index}") or "").strip() or None,
                "click_share": _parse_share(
                    values.get(f"click_share_{index}"),
                    quality_flags,
                    f"click_share_{index}",
                ),
                "conversion_share": _parse_share(
                    values.get(f"conversion_share_{index}"),
                    quality_flags,
                    f"conversion_share_{index}",
                ),
            }
            if any(value is not None for key, value in product.items() if key != "position"):
                top_products.append(product)
        records.append(
            {
                "source_row": source_row,
                "keyword_raw": keyword_raw,
                "keyword_normalized": normalize_search_term(keyword_raw),
                "search_frequency_rank": _parse_rank(
                    values.get("search_frequency_rank"), quality_flags
                ),
                "top_products": top_products,
                "quality_flags": sorted(set(quality_flags)),
            }
        )
        if len(records) > config.max_rows:
            raise RadarError(
                "ROW_LIMIT_EXCEEDED", f"input has more than {config.max_rows} records"
            )
    if expected_week is not None and not (
        preamble_period_bound or row_period_bound or provider_period_bound
    ):
        raise RadarError(
            "REPORT_PERIOD_MISSING",
            "ABA report must bind its week in a period column/preamble or in "
            "verified provider metadata; --week alone is not evidence",
        )
    raw_headers = [
        str(value or "").strip() for value in matrix[header_row]
    ]
    alias_index = _alias_index(aliases)
    normalized_headers = [
        alias_index.get(_header_key(value), _header_key(value))
        for value in raw_headers
    ]
    return records, {
        "header_row": header_row + 1,
        "raw_headers": raw_headers,
        "normalized_headers": normalized_headers,
        "mapped_columns": {
            canonical: column + 1 for column, canonical in sorted(columns.items())
        },
        "header_fingerprint": hashlib.sha256(
            _json_bytes(
                [
                    canonical
                    for _, canonical in sorted(columns.items(), key=lambda item: item[0])
                ]
            )
        ).hexdigest(),
        "blank_keyword_rows": blank_rows,
        "period_binding_source": (
            "EMBEDDED_AND_PROVIDER_METADATA"
            if provider_period_bound and (preamble_period_bound or row_period_bound)
            else "PROVIDER_METADATA"
            if provider_period_bound
            else "EMBEDDED_REPORT"
        ),
        "period_binding_sha256": provider_period_sha256,
    }


def deduplicate_observations(
    records: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
    """Count an identical canonical observation once and expose disagreements."""

    unique: dict[str, dict[str, Any]] = {}
    fingerprints: dict[str, str] = {}
    conflicts: list[dict[str, Any]] = []
    collapsed = 0
    for record in records:
        key = str(record.get("keyword_normalized") or "")
        payload = {
            "keyword_normalized": key,
            "search_frequency_rank": record.get("search_frequency_rank"),
            "top_products": record.get("top_products", []),
        }
        fingerprint = hashlib.sha256(_json_bytes(payload)).hexdigest()
        if key not in unique:
            unique[key] = copy.deepcopy(dict(record))
            fingerprints[key] = fingerprint
            continue
        if fingerprints[key] == fingerprint:
            collapsed += 1
            flags = set(unique[key].get("quality_flags", []))
            flags.add("DUPLICATE_OBSERVATION_COLLAPSED")
            unique[key]["quality_flags"] = sorted(flags)
            continue
        conflicts.append(
            {
                "normalized_search_term": key,
                "first_source_row": unique[key].get("source_row"),
                "conflicting_source_row": record.get("source_row"),
                "conflict_type": "SAME_OBSERVATION_DIFFERENT_VALUES",
            }
        )
    return list(unique.values()), conflicts, collapsed


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def archive_source(
    source: Path,
    archive_dir: Path,
    *,
    max_bytes: int,
) -> tuple[Path, str, bool, int]:
    """Copy source into a content-addressed archive without ever overwriting it."""

    source = source.expanduser().resolve()
    if max_bytes <= 0:
        raise RadarError("INVALID_SIZE_LIMIT", "archive size limit must be positive")
    if archive_dir.is_symlink():
        raise RadarError(
            "ARCHIVE_FAILED", "refusing to use a symlink archive directory"
        )
    archive_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.chmod(archive_dir, 0o700)
    except OSError as exc:
        raise RadarError(
            "ARCHIVE_FAILED", f"cannot secure archive directory: {exc}"
        ) from exc
    temporary = archive_dir / f".archive-{uuid.uuid4().hex}.tmp"
    digest = hashlib.sha256()
    byte_size = 0
    try:
        with source.open("rb") as reader, temporary.open("xb") as writer:
            os.chmod(temporary, 0o600)
            for chunk in iter(lambda: reader.read(1024 * 1024), b""):
                byte_size += len(chunk)
                if byte_size > max_bytes:
                    raise RadarError(
                        "INPUT_TOO_LARGE",
                        f"{source.name} exceeds the {max_bytes}-byte archive limit",
                    )
                digest.update(chunk)
                writer.write(chunk)
            writer.flush()
            os.fsync(writer.fileno())
    except RadarError:
        temporary.unlink(missing_ok=True)
        raise
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise RadarError("ARCHIVE_FAILED", f"cannot archive {source}: {exc}") from exc
    sha256 = digest.hexdigest()
    suffix = source.suffix.lower()
    target = archive_dir / f"{sha256}{suffix}"
    try:
        os.link(temporary, target, follow_symlinks=False)
    except FileExistsError:
        temporary.unlink(missing_ok=True)
        if (
            target.is_symlink()
            or not target.is_file()
            or _file_sha256(target) != sha256
        ):
            raise RadarError(
                "ARCHIVE_COLLISION", f"existing archive does not match {sha256}"
            )
        try:
            os.chmod(target, 0o600)
        except OSError as exc:
            raise RadarError(
                "ARCHIVE_FAILED", f"cannot secure existing archive: {exc}"
            ) from exc
        return target, sha256, True, byte_size
    except OSError as exc:
        temporary.unlink(missing_ok=True)
        raise RadarError("ARCHIVE_FAILED", f"cannot finalize archive: {exc}") from exc
    temporary.unlink(missing_ok=True)
    try:
        os.chmod(target, 0o600)
    except OSError as exc:
        raise RadarError(
            "ARCHIVE_FAILED", f"cannot secure finalized archive: {exc}"
        ) from exc
    return target, sha256, False, byte_size


def normalize_week(value: str) -> str:
    text = value.strip().upper()
    match = re.fullmatch(r"(\d{4})-?W(\d{1,2})", text)
    if match:
        year = int(match.group(1))
        week = int(match.group(2))
        try:
            date.fromisocalendar(year, week, 1)
        except ValueError as exc:
            raise RadarError("INVALID_WEEK", f"invalid ISO week {value!r}") from exc
        return f"{year:04d}-W{week:02d}"
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise RadarError(
            "INVALID_WEEK", "week must be YYYY-Www or an ISO date"
        ) from exc
    iso = parsed.isocalendar()
    return f"{iso[0]:04d}-W{iso[1]:02d}"


def _week_monday(week: str) -> date:
    normalized = normalize_week(week)
    year = int(normalized[:4])
    number = int(normalized[-2:])
    return date.fromisocalendar(year, number, 1)


def shift_week(week: str, offset: int) -> str:
    shifted = _week_monday(week) + timedelta(weeks=offset)
    iso = shifted.isocalendar()
    return f"{iso[0]:04d}-W{iso[1]:02d}"


def week_window(current_week: str, count: int) -> list[str]:
    return [shift_week(current_week, -offset) for offset in range(count)]


def _slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", normalize_text(value)).strip("-")
    return slug[:72] or "unknown"


def _stable_id(prefix: str, *parts: str, length: int = 16) -> str:
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
    return f"{prefix}-{digest[:length]}"


def _default_seeds() -> list[dict[str, Any]]:
    return [
        {
            "entity_id": "ray-ban-meta",
            "canonical_name": "Ray-Ban Meta",
            "entity_type": "smart_glasses",
            "aliases": [
                "ray-ban meta",
                "ray ban meta",
                "meta glasses",
                "meta smart glasses",
            ],
            "required_boundary_fields": ["generation", "frame_style", "region"],
        },
        {
            "entity_id": "stanley-quencher",
            "canonical_name": "Stanley Quencher",
            "entity_type": "drinkware",
            "aliases": ["stanley quencher", "stanley cup"],
            "required_boundary_fields": ["series", "capacity", "lid_generation"],
        },
        {
            "entity_id": "tesla-model-3",
            "canonical_name": "Tesla Model 3",
            "entity_type": "vehicle",
            "aliases": ["tesla model 3", "model 3 tesla"],
            "required_boundary_fields": ["model_year", "trim", "region"],
        },
        {
            "entity_id": "tesla-model-y",
            "canonical_name": "Tesla Model Y",
            "entity_type": "vehicle",
            "aliases": ["tesla model y", "model y tesla"],
            "required_boundary_fields": ["model_year", "trim", "region"],
        },
        {
            "entity_id": "ninja-af400",
            "canonical_name": "Ninja AF400",
            "entity_type": "appliance",
            "aliases": ["ninja af400", "ninja foodi af400"],
            "required_boundary_fields": ["model", "marketplace"],
        },
        {
            "entity_id": "playstation-5",
            "canonical_name": "PlayStation 5",
            "entity_type": "game_console",
            "aliases": ["playstation 5", "ps5"],
            "required_boundary_fields": ["generation", "form_factor", "region"],
        },
        {
            "entity_id": "xbox-series-x",
            "canonical_name": "Xbox Series X",
            "entity_type": "game_console",
            "aliases": ["xbox series x"],
            "required_boundary_fields": ["generation", "region"],
        },
        {
            "entity_id": "sony-alpha",
            "canonical_name": "Sony Alpha",
            "entity_type": "camera_family",
            "aliases": ["sony alpha"],
            "required_boundary_fields": ["model", "generation", "region"],
        },
        {
            "entity_id": "canon-eos-r",
            "canonical_name": "Canon EOS R",
            "entity_type": "camera_ambiguous",
            "aliases": ["canon eos r", "eos r"],
            "required_boundary_fields": ["system_or_model", "generation", "region"],
            "always_ambiguous": True,
        },
        {
            "entity_id": "iphone-15",
            "canonical_name": "Apple iPhone 15",
            "entity_type": "phone",
            "aliases": ["apple iphone 15", "iphone 15"],
            "required_boundary_fields": ["variant", "region"],
        },
        {
            "entity_id": "winnebago-solis-59px",
            "canonical_name": "Winnebago Solis 59PX",
            "entity_type": "rv",
            "aliases": ["winnebago solis 59px", "solis 59px"],
            "required_boundary_fields": [
                "model_year",
                "floorplan",
                "chassis",
                "region",
            ],
        },
    ]


def _extract_fixture_seeds(document: Any) -> list[dict[str, Any]]:
    if isinstance(document, list):
        candidates = document
    elif isinstance(document, Mapping):
        candidates = []
        for key in (
            "seeds",
            "anchor_seeds",
            "anchors",
            "entities",
            "cases",
            "fixtures",
        ):
            value = document.get(key)
            if isinstance(value, list):
                candidates.extend(value)
    else:
        return []

    result: list[dict[str, Any]] = []
    for item in candidates:
        if not isinstance(item, Mapping):
            continue
        anchor = item.get("anchor")
        anchor = anchor if isinstance(anchor, Mapping) else {}
        canonical = (
            item.get("canonical_name")
            or item.get("name")
            or anchor.get("name")
        )
        aliases = item.get("aliases")
        if not isinstance(canonical, str) or not canonical.strip():
            expected = item.get("expected_entities")
            if isinstance(expected, list) and len(expected) == 1:
                expected_item = expected[0]
                if isinstance(expected_item, str):
                    canonical = expected_item
                elif isinstance(expected_item, Mapping):
                    canonical = expected_item.get("canonical_name") or expected_item.get(
                        "name"
                    )
                    aliases = expected_item.get("aliases", aliases)
        if not isinstance(canonical, str) or not canonical.strip():
            continue
        alias_values: list[str] = [canonical]
        if isinstance(aliases, str):
            alias_values.append(aliases)
        elif isinstance(aliases, list):
            alias_values.extend(value for value in aliases if isinstance(value, str))
        brand = anchor.get("brand")
        series = anchor.get("series")
        model = anchor.get("model")
        platform = anchor.get("platform")
        # A brand or bare series is not an anchor.  A platform may be.
        for value in (platform,):
            if isinstance(value, str) and len(normalize_text(value)) >= 5:
                alias_values.append(value)
        combinations = (
            (brand, series),
            (brand, model),
            (series, model),
            (brand, series, model),
        )
        for parts in combinations:
            usable = [value for value in parts if isinstance(value, str) and value.strip()]
            if len(usable) >= 2:
                alias_values.append(" ".join(usable))
        input_text = item.get("input_text")
        if isinstance(input_text, str) and item.get("use_input_as_alias") is True:
            alias_values.append(input_text)
        entity_id = item.get("entity_id")
        if not isinstance(entity_id, str) or not entity_id:
            entity_id = _slug(canonical)
        required = item.get("required_boundary_fields", [])
        if not isinstance(required, list):
            required = []
        entity_type = item.get("entity_type")
        identity_text = normalize_text(
            " ".join(
                str(value or "")
                for value in (canonical, brand, series, model, platform)
            )
        )
        if not isinstance(entity_type, str) or not entity_type:
            entity_type = (
                "rv"
                if any(
                    marker in identity_text
                    for marker in ("winnebago", "recreational vehicle", " rv ")
                )
                else "fixture"
            )
        if not required and entity_type == "rv":
            required = ["model_year", "floorplan", "chassis", "region"]
        result.append(
            {
                "entity_id": entity_id,
                "canonical_name": canonical.strip(),
                "entity_type": entity_type,
                "aliases": sorted(set(alias_values), key=lambda value: (-len(value), value)),
                "anchor": copy.deepcopy(anchor),
                "required_boundary_fields": [
                    value for value in required if isinstance(value, str)
                ],
                "always_ambiguous": item.get("always_ambiguous") is True,
                "market_type": item.get("market_type", "AMAZON_NATIVE"),
                "model_tree": copy.deepcopy(item.get("model_tree")),
                "marketplace_constraints": copy.deepcopy(
                    item.get("marketplace_constraints", {})
                ),
                "source_kind": item.get("source_kind", "SEED_REFERENCE_FIXTURE"),
                "resolution_basis": item.get("resolution_basis"),
                "preserve_distinct_entity": (
                    item.get("preserve_distinct_entity") is True
                ),
            }
        )
    return result


def load_seeds(path: Path | None = None) -> list[dict[str, Any]]:
    fixture_path = DEFAULT_FIXTURE_PATH if path is None else path
    merged: dict[str, dict[str, Any]] = {
        item["entity_id"]: copy.deepcopy(item) for item in _default_seeds()
    }
    if fixture_path.is_file():
        for item in _extract_fixture_seeds(_load_json(fixture_path)):
            existing = merged.get(item["entity_id"])
            if existing is None and not item.get("preserve_distinct_entity"):
                incoming_aliases = {
                    normalize_text(value)
                    for value in item.get("aliases", [])
                    if isinstance(value, str)
                }
                incoming_name = normalize_text(item.get("canonical_name"))
                for candidate in merged.values():
                    candidate_aliases = {
                        normalize_text(value)
                        for value in candidate.get("aliases", [])
                        if isinstance(value, str)
                    }
                    candidate_name = normalize_text(candidate.get("canonical_name"))
                    names_overlap = (
                        incoming_name == candidate_name
                        or (
                            len(incoming_name) >= 8
                            and len(candidate_name) >= 8
                            and (
                                incoming_name in candidate_name
                                or candidate_name in incoming_name
                            )
                        )
                    )
                    if names_overlap or incoming_aliases & candidate_aliases:
                        existing = candidate
                        break
            if existing is None:
                merged[item["entity_id"]] = item
                continue
            existing["aliases"] = sorted(
                set(existing.get("aliases", [])) | set(item.get("aliases", [])),
                key=lambda value: (-len(value), value),
            )
            for key in (
                "canonical_name",
                "entity_type",
                "anchor",
                "required_boundary_fields",
                "always_ambiguous",
                "market_type",
                "model_tree",
                "marketplace_constraints",
                "source_kind",
                "resolution_basis",
                "preserve_distinct_entity",
            ):
                if key == "entity_type" and item.get(key) == "fixture":
                    continue
                if item.get(key):
                    existing[key] = item[key]
    return sorted(merged.values(), key=lambda item: item["entity_id"])


def _extract_boundaries(text: str) -> dict[str, Any]:
    normalized = normalize_text(text)
    years = sorted(set(re.findall(r"\b20(?:1\d|2\d|3\d)\b", normalized)))
    capacities = sorted(
        set(
            f"{number}{unit}"
            for number, unit in re.findall(
                r"\b(\d+(?:\.\d+)?)\s*(oz|ml|l|qt)\b", normalized
            )
        )
    )
    model_tokens = sorted(
        set(
            token
            for token in re.findall(r"\b[a-z]*\d+[a-z0-9-]*\b", normalized)
            if token not in years and token not in capacities
        )
    )
    floorplans = sorted(
        set(re.findall(r"\b\d{2,3}[a-z]{1,3}\b", normalized))
    )
    variant_tokens: list[str] = []
    for pattern, token in (
        (r"\biphone 15 pro max\b", "iphone_15_pro_max"),
        (r"\biphone 15 plus\b", "iphone_15_plus"),
        (r"\biphone 15 pro\b", "iphone_15_pro"),
        (r"\biphone 15\b", "iphone_15"),
        (r"\bps5 pro\b", "ps5_pro"),
        (r"\bps5 slim\b", "ps5_slim"),
        (r"\bps5 original\b", "ps5_original"),
        (r"\bplaystation 5 pro\b", "ps5_pro"),
        (r"\bplaystation 5 slim\b", "ps5_slim"),
        (r"\bplaystation 5 original\b", "ps5_original"),
    ):
        if re.search(pattern, normalized):
            variant_tokens.append(token)
            break
    drive_configurations = [
        token
        for token in ("disc", "digital")
        if re.search(rf"\b{token}\b", normalized)
    ]
    regions = [
        canonical
        for pattern, canonical in (
            (r"\b(?:us|usa|united states)\b", "US"),
            (r"\b(?:uk|united kingdom)\b", "UK"),
            (r"\b(?:eu|europe)\b", "EU"),
            (r"\b(?:jp|japan)\b", "JP"),
            (r"\b(?:ca|canada)\b", "CA"),
        )
        if re.search(pattern, normalized)
    ]
    refresh_generations = [
        token
        for token in ("highland", "juniper", "refresh", "facelift")
        if re.search(rf"\b{token}\b", normalized)
    ]
    trim_tokens = [
        token
        for pattern, token in (
            (r"\blong range\b", "long_range"),
            (r"\bstandard range\b", "standard_range"),
            (r"\bperformance\b", "performance"),
            (r"\bawd\b", "awd"),
            (r"\brwd\b", "rwd"),
        )
        if re.search(pattern, normalized)
    ]
    return {
        "model_years": years,
        "capacities": capacities,
        "model_tokens": model_tokens,
        "floorplans": floorplans,
        "variant_tokens": variant_tokens,
        "drive_configurations": drive_configurations,
        "regions": regions,
        "refresh_generations": refresh_generations,
        "trim_tokens": trim_tokens,
    }


def _fallback_model_tree(seed: Mapping[str, Any]) -> dict[str, Any]:
    entity_id = str(seed.get("entity_id") or "unresolved-anchor")
    return {
        "tree_version": "1.0.0",
        "root_node_ids": [entity_id],
        "nodes": [
            {
                "node_id": entity_id,
                "parent_node_id": None,
                "node_type": "MODEL",
                "canonical_name": str(
                    seed.get("canonical_name") or entity_id
                ),
                "aliases": list(seed.get("aliases", [])),
                "attributes": [],
                "compatibility_status": "BOUNDARY_ONLY",
                "evidence_refs": ["SEED_ONLY:identity-parser-fixture"],
            }
        ],
        "compatibility_dimensions": [
            str(value).upper()
            for value in seed.get("required_boundary_fields", [])
            if isinstance(value, str)
        ]
        or ["MODEL"],
        "resolution_notes": [
            "Parser fixture only; official model-tree verification is still required."
        ],
    }


def _model_tree_selection(
    seed: Mapping[str, Any], normalized_text: str
) -> tuple[dict[str, Any], list[str]]:
    raw_tree = seed.get("model_tree")
    tree = (
        copy.deepcopy(raw_tree)
        if isinstance(raw_tree, Mapping)
        else _fallback_model_tree(seed)
    )
    nodes = tree.get("nodes")
    nodes = nodes if isinstance(nodes, list) else []
    matches: list[tuple[int, str]] = []
    for node in nodes:
        if not isinstance(node, Mapping):
            continue
        node_id = node.get("node_id")
        if not isinstance(node_id, str) or not node_id:
            continue
        aliases = node.get("aliases")
        aliases = aliases if isinstance(aliases, list) else []
        best = 0
        for alias in aliases:
            if not isinstance(alias, str):
                continue
            normalized_alias = normalize_text(alias)
            if normalized_alias and any(
                True for _ in _alias_matches(normalized_text, normalized_alias)
            ):
                best = max(best, len(normalized_alias))
        if best:
            matches.append((best, node_id))
    if not matches:
        return tree, []
    best_length = max(length for length, _ in matches)
    selected = sorted(
        node_id for length, node_id in matches if length == best_length
    )
    return tree, selected


def _alias_matches(text: str, alias: str) -> Iterator[tuple[int, int]]:
    escaped = re.escape(normalize_text(alias))
    pattern = re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")
    for match in pattern.finditer(text):
        yield match.span()


GENERIC_TERMS = {
    "accessories",
    "accessory",
    "replacement parts",
    "replacement",
    "smart glasses",
    "phone case",
    "car accessories",
    "rv accessories",
    "camera accessories",
    "air fryer accessories",
    "game console accessories",
}

ACCESSORY_MARKERS = {
    "accessory",
    "accessories",
    "case",
    "cover",
    "protector",
    "screen protector",
    "tempered glass",
    "mount",
    "holder",
    "adapter",
    "charger",
    "charging station",
    "floor mat",
    "floor mats",
    "lens",
    "lenses",
    "strap",
    "boot",
    "lid",
    "gasket",
    "rack",
    "tray",
    "liner",
    "storage",
    "organizer",
    "shade",
    "dock",
    "docking station",
    "charging dock",
    "controller dock",
    "cage",
    "camera cage",
    "vertical stand",
    "horizontal stand",
    "display stand",
    "cooling stand",
    "charging stand",
    "console stand",
    "controller stand",
    "digital stand",
    "stand for",
}

REPLACEMENT_MARKERS = {
    "replacement",
    "replace",
    "spare",
    "repair",
    "compatible",
    "fits",
    "fit for",
}

MODEL_NUMBER_PREFIXES = {
    "iphone",
    "galaxy",
    "pixel",
    "model",
    "series",
    "switch",
    "generation",
    "gen",
    "version",
    "mark",
    "mk",
}

KNOWN_PLATFORM_LEADS = {
    "apple",
    "dyson",
    "galaxy",
    "gopro",
    "ipad",
    "iphone",
    "meta",
    "ninja",
    "nintendo",
    "pixel",
    "playstation",
    "ps5",
    "stanley",
    "tesla",
    "xbox",
}

GENERIC_ANCHOR_LEADS = {
    "2d",
    "3d",
    "4k",
    "8k",
    "aa",
    "aaa",
    "batteries",
    "battery",
    "body",
    "cr2032",
    "laundry",
    "magnesium",
    "paper",
    "protein",
    "toilet",
    "vitamin",
    "vitamins",
}

CANONICAL_PRODUCT_TOKENS = {
    "gopro": "GoPro",
    "ipad": "iPad",
    "iphone": "iPhone",
    "macbook": "MacBook",
    "playstation": "PlayStation",
    "ps5": "PS5",
    "xbox": "Xbox",
}


def _contains_phrase(text: str, phrases: Iterable[str]) -> bool:
    return any(
        re.search(rf"(?<![a-z0-9]){re.escape(normalize_text(item))}(?![a-z0-9])", text)
        for item in phrases
    )


def _heuristic_entity(
    text: str, *, title_support: bool = False
) -> dict[str, Any] | None:
    normalized = normalize_text(text)
    phrase = normalized
    explicit_compatibility_context = False
    compatible = re.search(r"\bcompatible with\s+(.+)$", phrase)
    if compatible:
        phrase = compatible.group(1)
        explicit_compatibility_context = True
    else:
        for_pattern = re.search(r"\bfor\s+(.+)$", phrase)
        if for_pattern and _contains_phrase(
            phrase[: for_pattern.start()], ACCESSORY_MARKERS | REPLACEMENT_MARKERS
        ):
            phrase = for_pattern.group(1)
            explicit_compatibility_context = True
    marker_pattern = "|".join(
        re.escape(item)
        for item in sorted(
            ACCESSORY_MARKERS | REPLACEMENT_MARKERS, key=len, reverse=True
        )
    )
    phrase = re.sub(rf"\b(?:{marker_pattern})\b.*$", "", phrase).strip(" -/")
    phrase = re.sub(r"^(?:best|new|latest)\s+", "", phrase).strip()
    if not phrase or phrase in GENERIC_TERMS:
        return None
    tokens = phrase.split()
    # A calendar year by itself is not a model.  Otherwise phrases such as
    # "professional cameras 2026" become fake anchors.
    has_compact_model_signal = bool(
        re.search(r"\b(?:[a-z]+\d+[a-z0-9-]*|\d+[a-z]+)\b", phrase)
    )
    has_non_year_generation = any(
        token.isdigit()
        and not (1900 <= int(token) <= 2100)
        and index > 0
        and tokens[index - 1] in MODEL_NUMBER_PREFIXES
        for index, token in enumerate(tokens)
    )
    first_token = tokens[0] if tokens else ""
    has_brand_shaped_lead = bool(
        re.fullmatch(r"[a-z][a-z-]{2,}", first_token)
        and first_token not in GENERIC_ANCHOR_LEADS
    )
    has_plausible_brand_lead = bool(
        first_token in KNOWN_PLATFORM_LEADS or has_brand_shaped_lead
    )
    has_strong_model_signal = bool(
        (
            has_compact_model_signal
            and has_plausible_brand_lead
        )
        or (
            has_non_year_generation
            and (
                first_token in KNOWN_PLATFORM_LEADS
                or (len(tokens) >= 3 and has_brand_shaped_lead)
            )
        )
    )
    has_supported_product_phrase = bool(
        (title_support or explicit_compatibility_context)
        and 2 <= len(tokens) <= 6
        and has_plausible_brand_lead
        and (
            title_support
            or first_token in KNOWN_PLATFORM_LEADS
        )
        and any(re.search(r"[a-z]", token) for token in tokens)
    )
    if len(tokens) < 2 or not (
        has_strong_model_signal
        or has_supported_product_phrase
    ):
        return None
    proposal_signal = (
        "MODEL_TOKEN"
        if has_strong_model_signal
        else "EXPLICIT_COMPATIBILITY"
        if explicit_compatibility_context
        else "EXACT_HERO_TITLE"
    )
    canonical = " ".join(
        CANONICAL_PRODUCT_TOKENS.get(
            token,
            token.upper() if any(char.isdigit() for char in token) else token.title(),
        )
        for token in tokens
    )
    return {
        "entity_id": _stable_id("proposed", phrase, length=12).lower(),
        "canonical_name": canonical,
        "entity_type": "proposed_model",
        "matched_alias": phrase,
        "resolution_status": "PROPOSED",
        "resolution_basis": "HEURISTIC",
        "proposal_signal": proposal_signal,
        "aliases": [phrase],
        "market_type": "AMAZON_NATIVE",
        "model_tree": {
            "tree_version": "1.0.0",
            "root_node_ids": [],
            "nodes": [],
            "compatibility_dimensions": ["MODEL"],
            "resolution_notes": [
                "Heuristic proposal only; official model-tree resolution is required."
            ],
        },
        "selected_model_node_ids": [],
        "required_boundary_fields": ["official_identity", "compatibility_scope"],
        "boundaries": _extract_boundaries(text),
        "always_ambiguous": False,
    }


def resolve_entities(
    text: str,
    seeds: Sequence[Mapping[str, Any]] | None = None,
    *,
    heuristic_title_support: bool = False,
) -> list[dict[str, Any]]:
    seeds = list(seeds) if seeds is not None else load_seeds()
    normalized = normalize_text(text)
    found: list[tuple[int, int, Mapping[str, Any], str]] = []
    for seed in seeds:
        aliases = seed.get("aliases", [])
        if not isinstance(aliases, list):
            continue
        for alias in aliases:
            if not isinstance(alias, str):
                continue
            for start, end in _alias_matches(normalized, alias):
                found.append((start, end, seed, alias))
    found.sort(key=lambda item: (item[0], -(item[1] - item[0]), item[2].get("entity_id", "")))

    selected: list[tuple[int, int, Mapping[str, Any], str]] = []
    occupied: list[tuple[int, int]] = []
    entity_ids: set[str] = set()
    for item in found:
        start, end, seed, _ = item
        entity_id = str(seed.get("entity_id") or "")
        if not entity_id or entity_id in entity_ids:
            continue
        if any(not (end <= left or start >= right) for left, right in occupied):
            continue
        selected.append(item)
        occupied.append((start, end))
        entity_ids.add(entity_id)

    # Compact compound forms such as "Tesla Model 3/Y" omit the repeated stem.
    if re.search(r"\btesla model 3\s*/\s*y\b", normalized):
        for seed in seeds:
            if seed.get("entity_id") == "tesla-model-y" and "tesla-model-y" not in entity_ids:
                selected.append((0, 0, seed, "tesla model y (expanded from 3/y)"))
                entity_ids.add("tesla-model-y")
    if re.search(
        r"\bxbox series x\s*(?:/|&|and)\s*s\b", normalized
    ):
        for seed in seeds:
            if (
                seed.get("entity_id") == "xbox-series-s"
                and "xbox-series-s" not in entity_ids
            ):
                selected.append(
                    (0, 0, seed, "xbox series s (expanded from x/s)")
                )
                entity_ids.add("xbox-series-s")
                break
    if (
        re.search(r"\bcanon eos r\d", normalized)
        and not any(value.startswith("canon-eos-r") for value in entity_ids)
    ):
        for seed in seeds:
            if seed.get("entity_id") == "canon-eos-r":
                selected.append((0, 0, seed, "canon eos r body"))
                entity_ids.add("canon-eos-r")
                break

    result: list[dict[str, Any]] = []
    boundaries = _extract_boundaries(text)
    for _, _, seed, alias in selected:
        ambiguous = seed.get("always_ambiguous") is True
        entity_id = seed.get("entity_id")
        if entity_id == "sony-alpha" and (
            re.search(r"\b(?:sony )?e[- ]mount\b", normalized)
            or re.search(r"\b(?:sony alpha )?(?:a|zv)[a-z]?\d", normalized)
        ):
            ambiguous = False
        if entity_id == "canon-eos-r" and (
            re.search(r"\bcanon rf (?:mount|system)\b", normalized)
            or re.search(r"\bcanon eos r\d", normalized)
        ):
            ambiguous = False
        model_tree, selected_nodes = _model_tree_selection(seed, normalized)
        canonical_name = str(seed.get("canonical_name") or entity_id)
        resolved_entity_id = str(entity_id)
        if selected_nodes:
            selected_id = selected_nodes[0]
            selected_node = next(
                (
                    item
                    for item in model_tree.get("nodes", [])
                    if isinstance(item, Mapping)
                    and item.get("node_id") == selected_id
                ),
                None,
            )
            if isinstance(selected_node, Mapping):
                resolved_entity_id = selected_id
                canonical_name = str(
                    selected_node.get("canonical_name") or canonical_name
                )
        if entity_id == "sony-alpha" and not ambiguous:
            body_match = re.search(
                r"\b(?:sony alpha )?((?:a|zv)[a-z]?\d(?:\s*(?:ii|iii|iv|v))?)\b",
                normalized,
            )
            if body_match:
                body = normalize_text(body_match.group(1)).replace(" ", "-")
                resolved_entity_id = f"sony-alpha-{_slug(body)}"
                canonical_name = f"Sony Alpha {body_match.group(1).upper()}"
        if entity_id == "canon-eos-r" and not ambiguous:
            body_match = re.search(r"\bcanon eos (r\d+[a-z]?)\b", normalized)
            if body_match:
                body = body_match.group(1).lower()
                resolved_entity_id = f"canon-eos-{body}"
                canonical_name = f"Canon EOS {body.upper()}"
        declared_basis = seed.get("resolution_basis")
        result.append(
            {
                "entity_id": resolved_entity_id,
                "canonical_name": canonical_name,
                "entity_type": seed.get("entity_type", "unknown"),
                "matched_alias": alias,
                "resolution_status": "AMBIGUOUS" if ambiguous else "RESOLVED",
                "resolution_basis": (
                    declared_basis
                    if declared_basis in {
                        "OFFICIAL_MODEL_TREE",
                        "HUMAN_VERIFIED",
                    }
                    else "FIXTURE_MODEL_TREE"
                    if selected_nodes
                    else "FIXTURE_ALIAS"
                ),
                "aliases": list(seed.get("aliases", [])),
                "market_type": seed.get("market_type", "AMAZON_NATIVE"),
                "model_tree": model_tree,
                "selected_model_node_ids": selected_nodes,
                "marketplace_constraints": copy.deepcopy(
                    seed.get("marketplace_constraints", {})
                ),
                "required_boundary_fields": list(
                    seed.get("required_boundary_fields", [])
                ),
                "boundaries": boundaries,
            }
        )
    if not result:
        proposed = _heuristic_entity(
            text, title_support=heuristic_title_support
        )
        if proposed is not None:
            result.append(proposed)
    return sorted(result, key=lambda item: str(item.get("entity_id")))


def _lexical_channel(text: str) -> str:
    normalized = normalize_text(text)
    if _contains_phrase(normalized, ACCESSORY_MARKERS | REPLACEMENT_MARKERS):
        return REVERSE_CHANNEL
    return DIRECT_CHANNEL


def _title_role(title: str, entity: Mapping[str, Any]) -> str:
    normalized = normalize_text(title)
    if not normalized:
        return "UNKNOWN"
    if _contains_phrase(normalized, REPLACEMENT_MARKERS):
        return "REPLACEMENT"
    if _contains_phrase(normalized, ACCESSORY_MARKERS):
        return "ACCESSORY"
    entity_name = normalize_text(entity.get("canonical_name"))
    aliases = [
        normalize_text(value)
        for value in entity.get("aliases", [])
        if isinstance(value, str)
    ]
    aliases.append(normalize_text(entity.get("matched_alias")))
    if (entity_name and entity_name in normalized) or any(
        alias and alias in normalized for alias in aliases
    ):
        return "HERO_PRODUCT"
    return "UNKNOWN"


def classify_record(
    record: Mapping[str, Any],
    seeds: Sequence[Mapping[str, Any]],
    *,
    marketplace: str,
    week: str,
    provider_adapter: str = MANUAL_EXPORT_ADAPTER,
    period_end: str | None = None,
) -> dict[str, Any]:
    if provider_adapter not in SUPPORTED_PROVIDER_ADAPTERS:
        raise RadarError(
            "UNSUPPORTED_PROVIDER_ADAPTER",
            f"provider_adapter must be one of {sorted(SUPPORTED_PROVIDER_ADAPTERS)}",
        )
    classified = copy.deepcopy(dict(record))
    keyword = str(record.get("keyword_raw") or "")
    normalized_keyword = normalize_text(keyword)
    heuristic_title_support = any(
        normalized_keyword
        and normalized_keyword == normalize_text(product.get("title"))
        and not _contains_phrase(
            normalize_text(product.get("title")),
            ACCESSORY_MARKERS | REPLACEMENT_MARKERS,
        )
        for product in classified.get("top_products", [])
        if isinstance(product, Mapping)
        and isinstance(product.get("title"), str)
    )
    entities = resolve_entities(
        keyword,
        seeds,
        heuristic_title_support=heuristic_title_support,
    )
    classified["entities"] = entities
    flags = set(classified.get("quality_flags", []))
    lexical_channel = _lexical_channel(keyword)
    classified["lexical_channel"] = lexical_channel

    roles: list[dict[str, Any]] = []
    if len(entities) == 1:
        entity = entities[0]
        for product in classified.get("top_products", []):
            title = product.get("title")
            if isinstance(title, str) and title.strip():
                roles.append(
                    {
                        "position": product.get("position"),
                        "role": _title_role(title, entity),
                    }
                )
    classified["top_product_roles"] = roles
    role_groups = {
        "DIRECT"
        if item["role"] == "HERO_PRODUCT"
        else "REVERSE"
        if item["role"] in {"ACCESSORY", "REPLACEMENT"}
        else "UNKNOWN"
        for item in roles
    }
    complete_top3 = (
        len(roles) == 3 and all(item["role"] != "UNKNOWN" for item in roles)
    )
    known_role_groups = set(role_groups)
    known_role_groups.discard("UNKNOWN")
    if roles and not complete_top3:
        flags.add("TOP3_ROLE_INCOMPLETE")

    if len(entities) == 0:
        channel = NO_CHANNEL
        stage = DISCOVERY_STAGE
        intent = "GENERIC_CATEGORY"
        flags.add("ENTITY_UNRESOLVED")
    elif len(entities) > 1:
        channel = NO_CHANNEL
        stage = DISCOVERY_STAGE
        intent = "AMBIGUOUS"
        flags.add("MULTI_ENTITY")
    elif entities[0].get("resolution_status") == "AMBIGUOUS":
        channel = NO_CHANNEL
        stage = DISCOVERY_STAGE
        intent = "AMBIGUOUS"
        flags.add("ENTITY_AMBIGUOUS")
    elif entities[0].get("proposal_signal") == "EXACT_HERO_TITLE":
        channel = NO_CHANNEL
        stage = DISCOVERY_STAGE
        intent = "WEAK_IDENTITY_SIGNAL"
        flags.add("EXACT_TITLE_WITHOUT_MODEL_BOUNDARY")
    elif (
        isinstance(entities[0].get("marketplace_constraints"), Mapping)
        and isinstance(
            entities[0]["marketplace_constraints"].get(marketplace.upper()),
            Mapping,
        )
        and entities[0]["marketplace_constraints"][marketplace.upper()].get(
            "action"
        )
        == "HOLD"
    ):
        constraint = entities[0]["marketplace_constraints"][marketplace.upper()]
        entities[0]["resolution_status"] = "MARKETPLACE_MISMATCH"
        channel = NO_CHANNEL
        stage = DISCOVERY_STAGE
        intent = "MARKETPLACE_MISMATCH"
        flags.add(
            str(constraint.get("reason") or "MARKETPLACE_MODEL_MISMATCH")
        )
    elif complete_top3 and len(known_role_groups) > 1:
        channel = NO_CHANNEL
        stage = DISCOVERY_STAGE
        intent = "AMBIGUOUS"
        flags.add("CHANNEL_CONFLICT")
    else:
        if complete_top3 and known_role_groups == {"DIRECT"}:
            channel = DIRECT_CHANNEL
        elif complete_top3 and known_role_groups == {"REVERSE"}:
            channel = REVERSE_CHANNEL
        else:
            channel = lexical_channel
        if channel == DIRECT_CHANNEL:
            stage = ANCHOR_STAGE
            intent = (
                "ANCHOR_EXACT"
                if entities[0].get("resolution_status") == "RESOLVED"
                else "ANCHOR_FAMILY"
            )
        else:
            stage = ECOSYSTEM_STAGE
            normalized = normalize_text(keyword)
            if _contains_phrase(normalized, REPLACEMENT_MARKERS):
                intent = "REPLACEMENT_PART"
            else:
                intent = "ACCESSORY_COMPATIBLE"

    classified["intent_primary"] = intent
    classified["discovery_channel"] = channel
    classified["stage_allocation"] = stage
    classified["quality_flags"] = sorted(flags)
    observation_period_end = (
        (_week_monday(week) + timedelta(days=6)).isoformat()
        if period_end is None
        else date.fromisoformat(period_end).isoformat()
    )
    classified["observation_id"] = (
        f"amazon_aba:{marketplace}:{observation_period_end}:"
        f"{record.get('keyword_normalized')}"
    )
    classified["independence_key"] = classified["observation_id"]
    classified["origin_system"] = "amazon_brand_analytics_search_terms"
    classified["provider_adapter"] = provider_adapter
    classified["market_evidence_eligible"] = False
    return classified


def _history_for_market(
    snapshots: Iterable[Mapping[str, Any]], marketplace: str
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for snapshot in snapshots:
        if str(snapshot.get("marketplace") or "").upper() != marketplace.upper():
            continue
        snapshot_id = str(snapshot.get("snapshot_id") or "")
        if snapshot_id and snapshot_id in seen:
            continue
        if snapshot_id:
            seen.add(snapshot_id)
        result.append(copy.deepcopy(dict(snapshot)))
    return result


def _conflicted_weeks(
    snapshots: Iterable[Mapping[str, Any]], marketplace: str
) -> set[str]:
    return {
        str(snapshot["week"])
        for snapshot in snapshots
        if str(snapshot.get("marketplace") or "").upper() == marketplace.upper()
        and isinstance(snapshot.get("week"), str)
        and snapshot.get("status") == CONFLICT_STATUS
    }


def evaluate_snapshot_status(
    snapshot: dict[str, Any],
    history: Sequence[Mapping[str, Any]],
    config: DiscoveryConfig,
) -> dict[str, Any]:
    same_market = _history_for_market(history, snapshot["marketplace"])
    if snapshot.get("observation_conflicts"):
        snapshot["status"] = CONFLICT_STATUS
        snapshot["ingest_status"] = CONFLICT_STATUS
        snapshot["conflict_type"] = "SAME_OBSERVATION_DIFFERENT_VALUES"
        snapshot["quality_flags"] = sorted(
            set(snapshot.get("quality_flags", []))
            | {"SAME_OBSERVATION_DIFFERENT_VALUES"}
        )
        return _finalize_snapshot_eligibility(snapshot)
    cross_period_reuse = [
        item
        for item in same_market
        if item.get("source_sha256") == snapshot.get("source_sha256")
        and item.get("week") != snapshot.get("week")
    ]
    if cross_period_reuse:
        snapshot["status"] = QUARANTINED_STATUS
        snapshot["ingest_status"] = QUARANTINED_STATUS
        snapshot["quality_flags"] = sorted(
            set(snapshot.get("quality_flags", []))
            | {"SOURCE_SHA_REUSED_ACROSS_PERIODS"}
        )
        snapshot["cross_period_reuse"] = sorted(
            {
                str(item.get("week"))
                for item in cross_period_reuse
                if item.get("week")
            }
        )
        return _finalize_snapshot_eligibility(snapshot)
    same_week = [
        item for item in same_market if item.get("week") == snapshot.get("week")
    ]
    exact = [
        item
        for item in same_week
        if item.get("source_sha256") == snapshot.get("source_sha256")
    ]
    different = [
        item
        for item in same_week
        if item.get("source_sha256")
        and item.get("source_sha256") != snapshot.get("source_sha256")
    ]
    if different:
        snapshot["status"] = CONFLICT_STATUS
        snapshot["ingest_status"] = CONFLICT_STATUS
        snapshot["conflicts_with"] = sorted(
            str(item.get("snapshot_id")) for item in different
        )
        snapshot["conflicting_sha256"] = sorted(
            {
                str(item.get("source_sha256"))
                for item in different
                if item.get("source_sha256")
            }
        )
        snapshot["quality_flags"] = sorted(
            set(snapshot.get("quality_flags", [])) | {"SAME_WEEK_SOURCE_CONFLICT"}
        )
        return _finalize_snapshot_eligibility(snapshot)
    if exact:
        prior_id = str(exact[0].get("snapshot_id"))
        snapshot["snapshot_id"] = prior_id
        snapshot["status"] = IDEMPOTENT_STATUS
        snapshot["ingest_status"] = IDEMPOTENT_STATUS
        snapshot["replay_of_snapshot_id"] = prior_id
        snapshot["replayed_record_count"] = snapshot.get("record_count", 0)
        snapshot["records"] = []
        return _finalize_snapshot_eligibility(snapshot)
    if int(snapshot.get("record_count") or 0) == 0:
        snapshot["status"] = QUARANTINED_STATUS
        snapshot["ingest_status"] = QUARANTINED_STATUS
        snapshot["quality_flags"] = sorted(
            set(snapshot.get("quality_flags", [])) | {"EMPTY_SNAPSHOT"}
        )
        return _finalize_snapshot_eligibility(snapshot)

    current_monday = _week_monday(str(snapshot["week"]))
    conflicted_weeks = _conflicted_weeks(same_market, snapshot["marketplace"])
    prior_accepted = sorted(
        (
            item
            for item in same_market
            if item.get("status") == ACCEPTED_STATUS
            and isinstance(item.get("week"), str)
            and item.get("week") not in conflicted_weeks
            and _week_monday(str(item["week"])) < current_monday
            and int(item.get("record_count") or 0) > 0
        ),
        key=lambda item: _week_monday(str(item["week"])),
        reverse=True,
    )
    baseline = [
        int(item.get("record_count") or 0)
        for item in prior_accepted[: config.completeness_history_weeks]
    ]
    if len(baseline) < config.completeness_history_weeks:
        snapshot["quality_flags"] = sorted(
            set(snapshot.get("quality_flags", []))
            | {"INSUFFICIENT_COMPLETENESS_HISTORY"}
        )
    else:
        median = Decimal(str(statistics.median(baseline)))
        threshold = median * config.quarantine_row_ratio
        snapshot["completeness_baseline"] = {
            "accepted_snapshot_counts": sorted(baseline),
            "median_row_count": format(median.normalize(), "f"),
            "ratio": format(config.quarantine_row_ratio, "f"),
            "minimum_row_count": format(threshold.normalize(), "f"),
        }
        if Decimal(int(snapshot["record_count"])) < threshold:
            snapshot["status"] = QUARANTINED_STATUS
            snapshot["ingest_status"] = QUARANTINED_STATUS
            snapshot["quality_flags"] = sorted(
                set(snapshot.get("quality_flags", []))
                | {"ROW_COUNT_BELOW_70_PERCENT_BASELINE"}
            )
            return _finalize_snapshot_eligibility(snapshot)
    snapshot["status"] = ACCEPTED_STATUS
    snapshot["ingest_status"] = "NEW"
    return _finalize_snapshot_eligibility(snapshot)


def _finalize_snapshot_eligibility(snapshot: dict[str, Any]) -> dict[str, Any]:
    accepted = snapshot.get("status") == ACCEPTED_STATUS
    snapshot["market_evidence_eligible"] = accepted
    for record in snapshot.get("records", []):
        record["market_evidence_eligible"] = bool(
            accepted
            and record.get("stage_allocation") in {ANCHOR_STAGE, ECOSYSTEM_STAGE}
        )
    return snapshot


def _accepted_replay_target(
    replay: Mapping[str, Any],
    history: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    if replay.get("status") != IDEMPOTENT_STATUS:
        return copy.deepcopy(dict(replay))
    matches = [
        item
        for item in history
        if item.get("status") == ACCEPTED_STATUS
        and item.get("snapshot_id") == replay.get("replay_of_snapshot_id")
        and item.get("source_sha256") == replay.get("source_sha256")
        and item.get("week") == replay.get("week")
        and str(item.get("marketplace") or "").upper()
        == str(replay.get("marketplace") or "").upper()
    ]
    if not matches:
        raise RadarError(
            "REPLAY_TARGET_MISSING",
            "idempotent replay cannot locate its previously accepted snapshot",
        )
    return copy.deepcopy(dict(matches[0]))


def ingest_snapshot(
    input_path: Path,
    *,
    week: str,
    marketplace: str,
    archive_dir: Path,
    history: Sequence[Mapping[str, Any]] = (),
    contract_path: Path | None = None,
    fixture_path: Path | None = None,
    sheet_name: str | None = None,
    exported_at: str | None = None,
    full_export_declared: bool = False,
    provider_adapter: str = MANUAL_EXPORT_ADAPTER,
    provider_period_binding: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    contract, config = load_contract(contract_path)
    normalized_week = normalize_week(week)
    normalized_marketplace = marketplace.strip().upper()
    if not normalized_marketplace:
        raise RadarError("INVALID_MARKETPLACE", "marketplace must not be empty")
    if provider_adapter not in SUPPORTED_PROVIDER_ADAPTERS:
        raise RadarError(
            "UNSUPPORTED_PROVIDER_ADAPTER",
            f"provider_adapter must be one of {sorted(SUPPORTED_PROVIDER_ADAPTERS)}",
        )
    if provider_period_binding is not None and provider_adapter != LINGXING_ERP_ADAPTER:
        raise RadarError(
            "INVALID_PERIOD_BINDING",
            "provider period metadata is only accepted from the LingXing adapter",
        )
    if provider_adapter == LINGXING_ERP_ADAPTER and provider_period_binding is None:
        raise RadarError(
            "REPORT_PERIOD_MISSING",
            "LingXing ingestion requires its verified metadata period binding",
        )
    contract_marketplace = contract.get("marketplace")
    if (
        isinstance(contract_marketplace, str)
        and contract_marketplace
        and normalized_marketplace != contract_marketplace.upper()
    ):
        raise RadarError(
            "MARKETPLACE_OUT_OF_SCOPE",
            f"contract is scoped to {contract_marketplace.upper()}, not {normalized_marketplace}",
        )
    try:
        source_stat = input_path.expanduser().resolve().stat()
    except OSError as exc:
        raise RadarError("INPUT_UNREADABLE", f"cannot stat {input_path}: {exc}") from exc
    provider_json_gzip = bool(
        provider_adapter == LINGXING_ERP_ADAPTER
        and _is_lingxing_json_gzip(input_path.expanduser().resolve())
    )
    if (
        provider_json_gzip
        and source_stat.st_size > config.max_provider_gzip_bytes
    ):
        raise RadarError(
            "INPUT_TOO_LARGE",
            f"{input_path.name} is {source_stat.st_size} bytes; provider gzip "
            f"maximum is {config.max_provider_gzip_bytes}",
        )
    if exported_at is None:
        normalized_exported_at = datetime.fromtimestamp(
            source_stat.st_mtime, timezone.utc
        ).isoformat()
        exported_at_inferred = True
    else:
        try:
            normalized_value = exported_at.replace("Z", "+00:00")
            parsed_exported_at = datetime.fromisoformat(normalized_value)
        except ValueError as exc:
            raise RadarError(
                "INVALID_EXPORTED_AT", "exported_at must be an ISO 8601 date-time"
            ) from exc
        if parsed_exported_at.tzinfo is None:
            raise RadarError(
                "INVALID_EXPORTED_AT", "exported_at must include a timezone"
            )
        normalized_exported_at = parsed_exported_at.isoformat()
        exported_at_inferred = False
    archive_limit = (
        config.max_provider_gzip_bytes
        if provider_json_gzip
        else config.max_file_bytes
    )
    archived, sha256, archive_reused, archived_byte_size = archive_source(
        input_path,
        archive_dir,
        max_bytes=archive_limit,
    )
    seeds = load_seeds(fixture_path)
    period_start: date | None = None
    period_end: date | None = None
    if provider_json_gzip:
        classified, ingest_metadata, period_start, period_end = (
            _stream_lingxing_records(
                archived,
                expected_week=normalized_week,
                provider_period_binding=provider_period_binding,
                config=config,
                seeds=seeds,
                marketplace=normalized_marketplace,
                provider_adapter=provider_adapter,
            )
        )
        observation_conflicts: list[dict[str, Any]] = []
        duplicate_count = 0
        record_count = int(ingest_metadata["normalized_search_term_count"])
    else:
        matrix = read_tabular(archived, config=config, sheet_name=sheet_name)
        records, ingest_metadata = normalize_records(
            matrix,
            aliases=_contract_header_aliases(contract),
            config=config,
            expected_week=normalized_week,
            provider_period_binding=provider_period_binding,
        )
        raw_record_count = len(records)
        records, observation_conflicts, duplicate_count = deduplicate_observations(
            records
        )
        ingest_metadata["raw_record_count"] = raw_record_count
        ingest_metadata["duplicate_observations_collapsed"] = duplicate_count
        bound_period_end = (
            str(provider_period_binding["period_end"])
            if provider_period_binding is not None
            else None
        )
        classified = [
            classify_record(
                record,
                seeds,
                marketplace=normalized_marketplace,
                week=normalized_week,
                provider_adapter=provider_adapter,
                period_end=bound_period_end,
            )
            for record in records
        ]
        record_count = len(classified)
        if provider_period_binding is not None:
            period_start = date.fromisoformat(
                str(provider_period_binding["period_start"])
            )
            period_end = date.fromisoformat(
                str(provider_period_binding["period_end"])
            )
    snapshot = {
        "snapshot_id": (
            f"aba-{normalized_marketplace.lower()}-weekly-"
            f"{normalized_week}-{sha256[:12]}"
        ),
        "source_kind": "AMAZON_ABA_EXPORT",
        "origin_system": "amazon_brand_analytics_search_terms",
        "provider_adapter": provider_adapter,
        "source_name": Path(input_path).name,
        "source_sha256": sha256,
        "source_byte_size": archived_byte_size,
        "archive_name": archived.name,
        "archive_reused": archive_reused,
        "marketplace": normalized_marketplace,
        "week": normalized_week,
        "contract_version": contract.get("contract_version", "UNKNOWN"),
        "record_count": record_count,
        "records": classified,
        "ingest_metadata": ingest_metadata,
        "observation_conflicts": observation_conflicts,
        "quality_flags": (
            ["DUPLICATE_OBSERVATION_COLLAPSED"] if duplicate_count else []
        )
        + (
            ["BOUNDED_CANDIDATE_EVIDENCE_RETENTION"]
            if provider_json_gzip
            else []
        ),
        "exported_at": normalized_exported_at,
        "full_export_declared": bool(full_export_declared),
    }
    if period_start is not None and period_end is not None:
        snapshot["period_start"] = period_start.isoformat()
        snapshot["period_end"] = period_end.isoformat()
    if exported_at_inferred:
        snapshot["quality_flags"].append("EXPORTED_AT_INFERRED_FROM_FILE_MTIME")
    return evaluate_snapshot_status(snapshot, history, config)


def load_history_snapshots(directory: Path | None) -> list[dict[str, Any]]:
    if directory is None or not directory.exists():
        return []
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    paths = [directory] if directory.is_file() else (
        sorted(directory.rglob("radar-state.json"), key=str)
        + sorted(directory.rglob("snapshot.json"), key=str)
    )
    for path in paths:
        try:
            document = _load_json(path)
        except RadarError:
            continue
        if isinstance(document, Mapping) and isinstance(document.get("snapshot"), Mapping):
            document = document["snapshot"]
        if not isinstance(document, Mapping):
            continue
        if document.get("schema_version") == "1.0.0" and document.get(
            "ingestion_state"
        ):
            document = _internalize_snapshot_artifact(document)
        snapshot_id = str(document.get("snapshot_id") or "")
        if not snapshot_id or snapshot_id in seen:
            continue
        seen.add(snapshot_id)
        result.append(copy.deepcopy(dict(document)))
    return result


def _internalize_snapshot_artifact(document: Mapping[str, Any]) -> dict[str, Any]:
    report_period = document.get("report_period")
    report_period = report_period if isinstance(report_period, Mapping) else {}
    week = str(report_period.get("week_key") or "")
    marketplace = str(document.get("marketplace") or "US")
    provider_adapter = str(
        document.get("provider_adapter") or MANUAL_EXPORT_ADAPTER
    )
    seeds = load_seeds()
    records: list[dict[str, Any]] = []
    for observation in document.get("observations", []):
        if not isinstance(observation, Mapping):
            continue
        raw = {
            "source_row": observation.get("raw_row_number"),
            "keyword_raw": observation.get("search_term"),
            "keyword_normalized": observation.get("normalized_search_term"),
            "search_frequency_rank": observation.get("search_frequency_rank"),
            "top_products": [
                {
                    "position": product.get("position"),
                    "asin": product.get("asin"),
                    "title": product.get("title"),
                    "click_share": (
                        str(product.get("click_share"))
                        if product.get("click_share") is not None
                        else None
                    ),
                    "conversion_share": (
                        str(product.get("conversion_share"))
                        if product.get("conversion_share") is not None
                        else None
                    ),
                }
                for product in observation.get("clicked_products", [])
                if isinstance(product, Mapping)
            ],
            "quality_flags": [],
        }
        classified = classify_record(
            raw,
            seeds,
            marketplace=marketplace,
            week=week,
            provider_adapter=str(
                observation.get("provider_adapter") or provider_adapter
            ),
        )
        classified["stage_allocation"] = observation.get(
            "stage_allocation", classified["stage_allocation"]
        )
        classified["market_evidence_eligible"] = bool(
            observation.get("market_evidence_eligible")
        )
        records.append(classified)
    raw_file = document.get("raw_file")
    raw_file = raw_file if isinstance(raw_file, Mapping) else {}
    quality = document.get("quality")
    quality = quality if isinstance(quality, Mapping) else {}
    return {
        "snapshot_id": document.get("snapshot_id"),
        "origin_system": document.get(
            "origin_system", "amazon_brand_analytics_search_terms"
        ),
        "provider_adapter": provider_adapter,
        "source_name": raw_file.get("file_name"),
        "source_sha256": raw_file.get("sha256"),
        "source_byte_size": raw_file.get("byte_size"),
        "archive_name": Path(str(raw_file.get("retained_path") or "")).name,
        "marketplace": marketplace,
        "week": week,
        "period_start": report_period.get("period_start"),
        "period_end": report_period.get("period_end"),
        "status": document.get("ingestion_state"),
        "ingest_status": document.get("ingestion_state"),
        "record_count": int(quality.get("parsed_rows") or len(records)),
        "records": records,
        "quality_flags": list(quality.get("quality_flags") or []),
        "market_evidence_eligible": bool(document.get("market_evidence_eligible")),
        "exported_at": quality.get("exported_at"),
        "full_export_declared": bool(quality.get("full_export_declared")),
        "ingest_metadata": {
            "raw_record_count": quality.get("raw_rows"),
            "header_fingerprint": quality.get("header_fingerprint"),
            "period_binding_source": report_period.get("binding_source"),
            "period_binding_sha256": report_period.get("binding_sha256"),
            "observation_retention": quality.get("observation_retention"),
            "retained_record_count": quality.get("retained_observation_count"),
            "retained_candidate_limit_per_channel": quality.get(
                "retained_candidate_limit_per_channel"
            ),
            "retained_candidate_counts": quality.get(
                "retained_candidate_counts"
            ),
            "full_report_scanned": quality.get("full_report_scanned"),
        },
    }


def mark_missing_weeks(
    snapshots: Sequence[Mapping[str, Any]],
    *,
    current_week: str,
    marketplace: str,
    window: int = 4,
) -> list[dict[str, Any]]:
    expected = week_window(current_week, window)
    market = marketplace.upper()
    by_week: dict[str, list[Mapping[str, Any]]] = {}
    for snapshot in snapshots:
        if str(snapshot.get("marketplace") or "").upper() != market:
            continue
        week = snapshot.get("week")
        if isinstance(week, str):
            by_week.setdefault(week, []).append(snapshot)
    missing: list[dict[str, Any]] = []
    for week in expected:
        observed = by_week.get(week, [])
        has_conflict = any(
            item.get("status") == CONFLICT_STATUS for item in observed
        )
        if not has_conflict and any(
            item.get("status") == ACCEPTED_STATUS for item in observed
        ):
            continue
        statuses = sorted(
            set(str(item.get("status")) for item in observed if item.get("status"))
        )
        missing.append(
            {
                "marketplace": market,
                "week": week,
                "status": MISSING_SNAPSHOT_STATUS,
                "reason": statuses[0] if len(statuses) == 1 else "NO_ACCEPTED_SNAPSHOT",
                "observed_statuses": statuses,
            }
        )
    return missing


def _accepted_window(
    snapshots: Sequence[Mapping[str, Any]],
    current_week: str,
    marketplace: str,
    count: int,
) -> list[Mapping[str, Any]]:
    allowed_weeks = set(week_window(current_week, count))
    conflicted_weeks = _conflicted_weeks(snapshots, marketplace)
    by_week: dict[str, Mapping[str, Any]] = {}
    for snapshot in snapshots:
        if str(snapshot.get("marketplace") or "").upper() != marketplace.upper():
            continue
        week = snapshot.get("week")
        if (
            week not in allowed_weeks
            or week in conflicted_weeks
            or snapshot.get("status") != ACCEPTED_STATUS
        ):
            continue
        existing = by_week.get(str(week))
        if existing is None or str(snapshot.get("snapshot_id")) < str(
            existing.get("snapshot_id")
        ):
            by_week[str(week)] = snapshot
    return [by_week[week] for week in sorted(by_week)]


def _rank_value(value: Any) -> int:
    return int(value) if isinstance(value, int) and value > 0 else 10**18


def _candidate_export(candidate: Mapping[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(dict(candidate))


def build_radar(
    current: Mapping[str, Any],
    history: Sequence[Mapping[str, Any]],
    *,
    run_id: str,
    contract_path: Path | None = None,
) -> dict[str, Any]:
    _, config = load_contract(contract_path)
    effective_run_id = str(run_id).strip()
    if not effective_run_id:
        raise RadarError("INVALID_RUN_ID", "run_id must be a non-empty string")
    combined = _history_for_market(history, str(current["marketplace"]))
    if not any(
        item.get("snapshot_id") == current.get("snapshot_id") for item in combined
    ):
        combined.append(copy.deepcopy(dict(current)))
    missing = mark_missing_weeks(
        combined,
        current_week=str(current["week"]),
        marketplace=str(current["marketplace"]),
        window=config.repeat_window_weeks,
    )
    radar: dict[str, Any] = {
        "radar_id": _stable_id(
            "RADAR",
            str(current["marketplace"]),
            str(current["week"]),
            str(current["snapshot_id"]),
        ),
        "run_id": effective_run_id,
        "marketplace": current["marketplace"],
        "week": current["week"],
        "snapshot_id": current["snapshot_id"],
        "snapshot_status": current["status"],
        "repeat_rule": {
            "minimum_weeks": config.repeat_min_weeks,
            "window_weeks": config.repeat_window_weeks,
        },
        "limits": {
            "candidate_pool": config.candidate_pool_limit,
            "direct": config.direct_shortlist_limit,
            "reverse": config.reverse_shortlist_limit,
        },
        "missing_weeks": missing,
        "source_snapshots": [],
        "candidate_pool": [],
        "shortlist": [],
        "review_queue": [],
    }
    if current.get("status") != ACCEPTED_STATUS:
        radar["status"] = "SNAPSHOT_NOT_ELIGIBLE"
        return radar

    accepted = _accepted_window(
        combined,
        str(current["week"]),
        str(current["marketplace"]),
        config.repeat_window_weeks,
    )
    radar["source_snapshots"] = [
        {
            "snapshot_id": item.get("snapshot_id"),
            "week_key": item.get("week"),
            "raw_sha256": item.get("source_sha256"),
            "ingestion_state": ACCEPTED_STATUS,
        }
        for item in accepted
    ]
    candidates: dict[str, dict[str, Any]] = {}
    for snapshot in accepted:
        week = str(snapshot["week"])
        for record in snapshot.get("records", []):
            if not isinstance(record, Mapping):
                continue
            channel = record.get("discovery_channel")
            stage = record.get("stage_allocation")
            if channel not in {DIRECT_CHANNEL, REVERSE_CHANNEL}:
                continue
            if (channel == DIRECT_CHANNEL and stage != ANCHOR_STAGE) or (
                channel == REVERSE_CHANNEL and stage != ECOSYSTEM_STAGE
            ):
                raise RadarError(
                    "STAGE_ALLOCATION_CONFLICT",
                    f"observation {record.get('observation_id')} has incompatible channel/stage",
                )
            entities = record.get("entities")
            if not isinstance(entities, list) or len(entities) != 1:
                continue
            entity = entities[0]
            entity_id = str(entity.get("entity_id") or "")
            if not entity_id:
                continue
            candidate = candidates.setdefault(
                entity_id,
                {
                    "candidate_id": f"anchor-{_slug(entity_id)}",
                    "entity_id": entity_id,
                    "canonical_name": entity.get("canonical_name"),
                    "entity_type": entity.get("entity_type"),
                    "resolution_status": entity.get("resolution_status"),
                    "resolution_basis": entity.get("resolution_basis"),
                    "proposal_signal": entity.get("proposal_signal"),
                    "aliases": entity.get("aliases", []),
                    "market_type": entity.get("market_type", "AMAZON_NATIVE"),
                    "model_tree": entity.get("model_tree", {}),
                    "selected_model_node_ids": entity.get(
                        "selected_model_node_ids", []
                    ),
                    "required_boundary_fields": entity.get(
                        "required_boundary_fields", []
                    ),
                    "boundaries": entity.get("boundaries", {}),
                    "channels": {
                        DIRECT_CHANNEL: {
                            "_weeks": set(),
                            "observation_count": 0,
                            "best_search_frequency_rank": None,
                            "current_observation_count": 0,
                            "current_best_search_frequency_rank": None,
                            "_observation_ids": [],
                            "_current_observation_ids": [],
                        },
                        REVERSE_CHANNEL: {
                            "_weeks": set(),
                            "observation_count": 0,
                            "best_search_frequency_rank": None,
                            "current_observation_count": 0,
                            "current_best_search_frequency_rank": None,
                            "_observation_ids": [],
                            "_current_observation_ids": [],
                        },
                    },
                    "evidence_observation_ids": [],
                },
            )
            if (
                candidate.get("proposal_signal") == "EXACT_HERO_TITLE"
                and entity.get("proposal_signal") != "EXACT_HERO_TITLE"
            ):
                candidate["proposal_signal"] = entity.get("proposal_signal")
            stats = candidate["channels"][channel]
            stats["_weeks"].add(week)
            stats["observation_count"] += 1
            rank = record.get("search_frequency_rank")
            if isinstance(rank, int) and rank > 0:
                previous = stats.get("best_search_frequency_rank")
                stats["best_search_frequency_rank"] = (
                    rank if previous is None else min(int(previous), rank)
                )
            if week == str(current["week"]):
                stats["current_observation_count"] += 1
                if isinstance(rank, int) and rank > 0:
                    previous_current = stats.get(
                        "current_best_search_frequency_rank"
                    )
                    stats["current_best_search_frequency_rank"] = (
                        rank
                        if previous_current is None
                        else min(int(previous_current), rank)
                    )
            observation_id = record.get("observation_id")
            if isinstance(observation_id, str):
                candidate["evidence_observation_ids"].append(observation_id)
                stats["_observation_ids"].append(observation_id)
                if week == str(current["week"]):
                    stats["_current_observation_ids"].append(observation_id)

    exported: list[dict[str, Any]] = []
    for candidate in candidates.values():
        for channel in (DIRECT_CHANNEL, REVERSE_CHANNEL):
            stats = candidate["channels"][channel]
            weeks = sorted(stats.pop("_weeks"))
            stats["observed_weeks"] = weeks
            stats["weeks_observed"] = len(weeks)
            stats["repeat_3_of_4"] = (
                len(weeks) >= config.repeat_min_weeks
            )
            stats["recurrence_status"] = (
                "PASS" if stats["repeat_3_of_4"] else "FAIL"
            )
            stats["observation_ids"] = sorted(set(stats.pop("_observation_ids")))
            stats["current_observation_ids"] = sorted(
                set(stats.pop("_current_observation_ids"))
            )
            if stats["current_observation_count"] > 0:
                prior = [value for value in weeks if value != str(current["week"])]
                if not prior:
                    stats["weekly_status"] = "NEW"
                elif shift_week(str(current["week"]), -1) in prior:
                    stats["weekly_status"] = "CONTINUING"
                else:
                    stats["weekly_status"] = "REENTERED"
            else:
                stats["weekly_status"] = "not_observed_in_report"
        candidate["evidence_observation_ids"] = sorted(
            set(candidate["evidence_observation_ids"])
        )
        repeat_observed = any(
            candidate["channels"][channel]["repeat_3_of_4"]
            for channel in (DIRECT_CHANNEL, REVERSE_CHANNEL)
        )
        validation_ready = bool(
            repeat_observed
            and candidate.get("resolution_status") == "RESOLVED"
            and candidate.get("resolution_basis")
            in {"OFFICIAL_MODEL_TREE", "HUMAN_VERIFIED"}
            and candidate.get("selected_model_node_ids")
            and not candidate.get("required_boundary_fields")
        )
        candidate["time_state"] = (
            "VALIDATION_READY"
            if validation_ready
            else "REPEAT_OBSERVED"
            if repeat_observed
            else "ENTITY_RESOLVED"
            if candidate.get("resolution_status") == "RESOLVED"
            else "ABA_OBSERVED"
        )
        candidate["market_evidence_eligible"] = True
        current_channels = [
            channel
            for channel in (DIRECT_CHANNEL, REVERSE_CHANNEL)
            if candidate["channels"][channel]["current_observation_count"] > 0
        ]
        candidate["weekly_status"] = (
            candidate["channels"][current_channels[0]]["weekly_status"]
            if current_channels
            else "not_observed_in_report"
        )
        candidate["evidence_level"] = "E2"
        exported.append(candidate)

    def pool_key(candidate: Mapping[str, Any]) -> tuple[Any, ...]:
        direct = candidate["channels"][DIRECT_CHANNEL]
        reverse = candidate["channels"][REVERSE_CHANNEL]
        best = min(
            _rank_value(direct.get("current_best_search_frequency_rank")),
            _rank_value(reverse.get("current_best_search_frequency_rank")),
        )
        return (
            1
            if candidate.get("proposal_signal") == "EXACT_HERO_TITLE"
            else 0,
            best,
            -(
                int(direct["current_observation_count"])
                + int(reverse["current_observation_count"])
            ),
            str(candidate["canonical_name"]).lower(),
        )

    current_candidates = [
        item
        for item in exported
        if any(
            int(item["channels"][channel]["current_observation_count"]) > 0
            for channel in (DIRECT_CHANNEL, REVERSE_CHANNEL)
        )
    ]
    direct = sorted(
        [
            item
            for item in current_candidates
            if item["channels"][DIRECT_CHANNEL]["current_observation_count"] > 0
        ],
        key=lambda item: (
            1
            if item.get("proposal_signal") == "EXACT_HERO_TITLE"
            else 0,
            _rank_value(
                item["channels"][DIRECT_CHANNEL].get(
                    "current_best_search_frequency_rank"
                )
            ),
            -int(item["channels"][DIRECT_CHANNEL]["current_observation_count"]),
            str(item["canonical_name"]).lower(),
        ),
    )
    selected_direct = direct[: config.direct_shortlist_limit]
    selected_ids = {item["entity_id"] for item in selected_direct}
    reverse = sorted(
        [
            item
            for item in current_candidates
            if item["entity_id"] not in selected_ids
            and item["channels"][REVERSE_CHANNEL]["current_observation_count"] > 0
        ],
        key=lambda item: (
            1
            if item.get("proposal_signal") == "EXACT_HERO_TITLE"
            else 0,
            _rank_value(
                item["channels"][REVERSE_CHANNEL].get(
                    "current_best_search_frequency_rank"
                )
            ),
            -int(item["channels"][REVERSE_CHANNEL]["current_observation_count"]),
            str(item["canonical_name"]).lower(),
        ),
    )
    selected_reverse = reverse[: config.reverse_shortlist_limit]
    required_pool_ids = {
        str(item["entity_id"])
        for item in (selected_direct + selected_reverse)
    }
    globally_ranked = sorted(current_candidates, key=pool_key)
    required_pool = [
        item for item in globally_ranked if item["entity_id"] in required_pool_ids
    ]
    remaining_pool = [
        item for item in globally_ranked if item["entity_id"] not in required_pool_ids
    ]
    remaining_slots = max(
        0, config.candidate_pool_limit - len(required_pool)
    )
    pool = sorted(
        required_pool + remaining_pool[:remaining_slots],
        key=pool_key,
    )[: config.candidate_pool_limit]

    shortlist: list[dict[str, Any]] = []
    for channel, items in (
        (DIRECT_CHANNEL, selected_direct),
        (REVERSE_CHANNEL, selected_reverse),
    ):
        for position, item in enumerate(items, start=1):
            entry = _candidate_export(item)
            entry["selected_channel"] = channel
            entry["channel_position"] = position
            entry["recurrence_status"] = item["channels"][channel][
                "recurrence_status"
            ]
            entry["weekly_status"] = item["channels"][channel]["weekly_status"]
            shortlist.append(entry)

    selected_ids = {item["entity_id"] for item in shortlist}
    review_queue: list[dict[str, Any]] = []
    for item in pool:
        if item["entity_id"] in selected_ids:
            continue
        reasons: list[str] = []
        if item.get("resolution_status") != "RESOLVED":
            reasons.append("IDENTITY_REQUIRES_REVIEW")
        if item.get("required_boundary_fields"):
            reasons.append("COMPATIBILITY_BOUNDARY_REQUIRES_VALIDATION")
        review_queue.append(
            {
                "candidate_id": item["candidate_id"],
                "entity_id": item["entity_id"],
                "canonical_name": item["canonical_name"],
                "reason_codes": sorted(set(reasons)) or ["OUTSIDE_CHANNEL_QUOTA"],
            }
        )

    radar["status"] = "READY"
    radar["candidate_pool"] = [_candidate_export(item) for item in pool]
    radar["shortlist"] = shortlist
    radar["review_queue"] = review_queue
    radar["shortlist_counts"] = {
        "direct": len(selected_direct),
        "reverse": len(selected_reverse),
        "total": len(shortlist),
    }
    return radar


def project_snapshot_artifact(
    snapshot: Mapping[str, Any],
    *,
    contract_path: Path | None = None,
) -> dict[str, Any]:
    """Project the internal radar state to aba-snapshot.schema.json."""

    _, config = load_contract(contract_path)
    week = str(snapshot["week"])
    try:
        period_start = date.fromisoformat(str(snapshot.get("period_start") or ""))
        period_end = date.fromisoformat(str(snapshot.get("period_end") or ""))
    except ValueError:
        period_start = _week_monday(week)
        period_end = period_start + timedelta(days=6)
    sha256 = str(snapshot.get("source_sha256") or "")
    report_period_key = (
        f"{snapshot['marketplace']}:WEEKLY:"
        f"{period_start.isoformat()}:{period_end.isoformat()}"
    )
    source_name = str(snapshot.get("source_name") or "aba-export.csv")
    archive_name = str(snapshot.get("archive_name") or f"{sha256}.csv")
    ingest_metadata = snapshot.get("ingest_metadata")
    ingest_metadata = (
        ingest_metadata if isinstance(ingest_metadata, Mapping) else {}
    )
    provider_json_gzip = bool(
        str(source_name).lower().endswith(".json.gz")
        or ingest_metadata.get("observation_retention")
        == "BOUNDED_TOP_CANDIDATE_EVIDENCE"
    )
    suffix = Path(source_name).suffix.lower()
    source_format = (
        "JSON_GZIP"
        if provider_json_gzip
        else "XLSX"
        if suffix == ".xlsx"
        else "CSV"
    )
    media_type = (
        "application/json"
        if source_format == "JSON_GZIP"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        if source_format == "XLSX"
        else "text/csv"
    )
    baseline = snapshot.get("completeness_baseline")
    baseline = baseline if isinstance(baseline, Mapping) else {}
    counts = baseline.get("accepted_snapshot_counts", [])
    counts = list(counts) if isinstance(counts, list) else []
    median_text = baseline.get("median_row_count")
    median_value = float(median_text) if median_text is not None else None
    completeness = (
        float(snapshot.get("record_count", 0)) / median_value
        if median_value not in (None, 0)
        else None
    )

    observations: list[dict[str, Any]] = []
    if snapshot.get("status") not in {CONFLICT_STATUS, IDEMPOTENT_STATUS}:
        for record in snapshot.get("records", []):
            clicked_products: list[dict[str, Any]] = []
            role_by_position = {
                int(item.get("position") or 0): str(
                    item.get("role") or "UNKNOWN"
                )
                for item in record.get("top_product_roles", [])
                if isinstance(item, Mapping)
            }
            for product in record.get("top_products", []):
                missing_fields = [
                    field
                    for field in (
                        "asin",
                        "title",
                        "click_share",
                        "conversion_share",
                    )
                    if product.get(field) is None
                ]
                clicked_products.append(
                    {
                        "position": int(product.get("position") or 1),
                        "asin": product.get("asin"),
                        "title": product.get("title"),
                        "role": role_by_position.get(
                            int(product.get("position") or 0), "UNKNOWN"
                        ),
                        "click_share": (
                            float(product["click_share"])
                            if product.get("click_share") is not None
                            else None
                        ),
                        "conversion_share": (
                            float(product["conversion_share"])
                            if product.get("conversion_share") is not None
                            else None
                        ),
                        "missing_fields": missing_fields,
                    }
                )
            missing_fields = []
            if record.get("search_frequency_rank") is None:
                missing_fields.append("search_frequency_rank")
            observations.append(
                {
                    "observation_id": record["observation_id"],
                    "origin_system": "amazon_brand_analytics_search_terms",
                    "provider_adapter": record.get(
                        "provider_adapter", MANUAL_EXPORT_ADAPTER
                    ),
                    "independence_key": record["observation_id"],
                    "raw_row_number": int(record.get("source_row") or 1),
                    "search_term": record["keyword_raw"],
                    "normalized_search_term": record["keyword_normalized"],
                    "search_frequency_rank": record.get("search_frequency_rank"),
                    "clicked_products": clicked_products,
                    "missing_fields": missing_fields,
                    "stage_allocation": record["stage_allocation"],
                    "market_evidence_eligible": bool(
                        record.get("market_evidence_eligible")
                    ),
                }
            )

    conflict: dict[str, Any] | None = None
    if snapshot.get("status") == CONFLICT_STATUS:
        conflict_type = str(
            snapshot.get("conflict_type") or "SAME_PERIOD_DIFFERENT_SHA256"
        )
        conflict_ids = list(snapshot.get("conflicts_with", []))
        if not conflict_ids:
            conflict_ids = [str(snapshot["snapshot_id"])]
        conflicting_sha = list(snapshot.get("conflicting_sha256", []))
        if sha256 and sha256 not in conflicting_sha:
            conflicting_sha.append(sha256)
        conflict = {
            "conflict_type": conflict_type,
            "conflicting_snapshot_ids": sorted(set(conflict_ids)),
            "conflicting_sha256": sorted(set(conflicting_sha)),
            "resolution_status": "UNRESOLVED",
        }

    raw_file: dict[str, Any] = {
        "file_name": source_name,
        "format": source_format,
        "media_type": media_type,
        "byte_size": int(snapshot.get("source_byte_size") or 1),
        "sha256": sha256,
        "report_period_key": report_period_key,
        "idempotency_key": (
            f"aba-us-weekly:{report_period_key}:sha256:{sha256}"
        ),
        "retained_path": f"raw/{archive_name}",
    }
    if source_format == "JSON_GZIP":
        raw_file["content_encoding"] = "gzip"

    quality: dict[str, Any] = {
        "raw_rows": int(
            ingest_metadata.get(
                "raw_record_count", snapshot.get("record_count", 0)
            )
        ),
        "parsed_rows": int(snapshot.get("record_count") or 0),
        "header_fingerprint": ingest_metadata.get(
            "header_fingerprint", hashlib.sha256(b"").hexdigest()
        ),
        "raw_headers": list(ingest_metadata.get("raw_headers", [])),
        "normalized_headers": list(
            ingest_metadata.get("normalized_headers", [])
        ),
        "exported_at": snapshot.get("exported_at")
        or f"{period_end.isoformat()}T23:59:59+00:00",
        "full_export_declared": bool(snapshot.get("full_export_declared")),
        "previous_four_accepted_row_counts": counts,
        "previous_four_median_row_count": median_value,
        "minimum_row_count_ratio": float(config.quarantine_row_ratio),
        "completeness_ratio_to_previous_four_median": completeness,
        "quality_flags": sorted(set(snapshot.get("quality_flags", []))),
    }
    if provider_json_gzip:
        quality.update(
            {
                "observation_retention": ingest_metadata.get(
                    "observation_retention"
                ),
                "retained_observation_count": int(
                    ingest_metadata.get("retained_record_count", len(observations))
                ),
                "source_click_rows": int(
                    ingest_metadata.get("raw_record_count", 0)
                ),
                "full_report_scanned": bool(
                    ingest_metadata.get("full_report_scanned")
                ),
                "retained_candidate_limit_per_channel": int(
                    ingest_metadata.get(
                        "retained_candidate_limit_per_channel",
                        config.candidate_pool_limit,
                    )
                ),
                "retained_candidate_counts": dict(
                    ingest_metadata.get("retained_candidate_counts", {})
                ),
            }
        )

    return {
        "schema_version": "1.0.0",
        "snapshot_id": snapshot["snapshot_id"],
        "origin_system": "amazon_brand_analytics_search_terms",
        "provider_adapter": snapshot.get(
            "provider_adapter", MANUAL_EXPORT_ADAPTER
        ),
        "report_name": "Search Terms",
        "marketplace": snapshot["marketplace"],
        "cadence": "WEEKLY",
        "report_period": {
            "week_key": week,
            "period_start": period_start.isoformat(),
            "period_end": period_end.isoformat(),
            "binding_source": snapshot.get("ingest_metadata", {}).get(
                "period_binding_source", "EMBEDDED_REPORT"
            ),
            "binding_sha256": snapshot.get("ingest_metadata", {}).get(
                "period_binding_sha256"
            ),
        },
        "ingestion_state": snapshot["status"],
        "market_evidence_eligible": bool(
            snapshot.get("market_evidence_eligible")
        ),
        "raw_file": raw_file,
        "quality": quality,
        "missing_reason": None,
        "quarantine_reason": (
            "; ".join(snapshot.get("quality_flags", []))
            if snapshot.get("status") == QUARANTINED_STATUS
            else None
        ),
        "conflict": conflict,
        "replay_of_snapshot_id": snapshot.get("replay_of_snapshot_id"),
        "observations": observations,
    }


def project_candidate_artifact(
    snapshot: Mapping[str, Any], radar: Mapping[str, Any]
) -> dict[str, Any]:
    """Project the radar to anchor-candidates.schema.json."""

    week = str(radar["week"])
    lookback = week_window(week, int(radar["repeat_rule"]["window_weeks"]))
    try:
        current_end = date.fromisoformat(str(snapshot.get("period_end") or ""))
    except ValueError:
        current_end = _week_monday(week) + timedelta(days=6)

    def channel_for(candidate: Mapping[str, Any]) -> str:
        for channel in (DIRECT_CHANNEL, REVERSE_CHANNEL):
            if (
                candidate["channels"][channel].get("current_observation_count", 0)
                > 0
            ):
                return channel
        return DIRECT_CHANNEL

    def anchor_identity(candidate: Mapping[str, Any]) -> dict[str, Any]:
        name = str(candidate.get("canonical_name") or candidate["entity_id"])
        tokens = name.split()
        brand_index = 1 if tokens and re.fullmatch(r"20\d{2}", tokens[0]) else 0
        brand = tokens[brand_index] if len(tokens) > brand_index else name
        entity_type = str(candidate.get("entity_type") or "")
        if entity_type in {"game_console"}:
            model = None
            series = None
            platform = name
            identity_level = "PLATFORM"
        elif entity_type in {"vehicle", "rv", "appliance", "phone", "proposed_model"}:
            model = name
            series = None
            platform = None
            identity_level = "MODEL"
        else:
            model = None
            series = name
            platform = None
            identity_level = "SERIES"
        required = candidate.get("required_boundary_fields", [])
        compatibility_scope = [
            f"Requires validation: {field}" for field in required
        ] or ["Compatibility boundary requires Stage 1 validation"]
        return {
            "name": name,
            "brand": brand,
            "series": series,
            "model": model,
            "platform": platform,
            "identity_level": identity_level,
            "compatibility_scope": compatibility_scope,
            "aliases": list(candidate.get("aliases", [])),
            "entity_type": entity_type or "unknown",
            "resolution_status": candidate.get(
                "resolution_status", "PROPOSED"
            ),
            "resolution_basis": candidate.get(
                "resolution_basis", "HEURISTIC"
            ),
            "market_type": candidate.get("market_type", "AMAZON_NATIVE"),
            "model_tree": copy.deepcopy(candidate.get("model_tree", {})),
            "selected_model_node_ids": list(
                candidate.get("selected_model_node_ids", [])
            ),
        }

    machine_candidates: list[dict[str, Any]] = []
    for machine_rank, candidate in enumerate(
        radar.get("candidate_pool", []), start=1
    ):
        channel = channel_for(candidate)
        stats = candidate["channels"][channel]
        matched = list(stats.get("observed_weeks", []))
        machine_candidates.append(
            {
                "candidate_id": candidate["candidate_id"],
                "machine_rank": machine_rank,
                "normalized_anchor_key": candidate["entity_id"],
                "anchor": anchor_identity(candidate),
                "observation_refs": stats.get("current_observation_ids", []),
                "recurrence": {
                    "lookback_week_keys": lookback,
                    "matched_week_keys": matched,
                    "distinct_matching_weeks": len(matched),
                    "required_distinct_weeks": radar["repeat_rule"][
                        "minimum_weeks"
                    ],
                    "status": stats.get("recurrence_status", "FAIL"),
                },
                "discovery_channel": channel,
                "stage_allocation": (
                    ANCHOR_STAGE if channel == DIRECT_CHANNEL else ECOSYSTEM_STAGE
                ),
                "time_state": candidate.get("time_state", "ABA_OBSERVED"),
                "weekly_status": stats.get("weekly_status", "NEW"),
                "market_evidence_eligible": True,
                "evidence_level": candidate.get("evidence_level", "E2"),
                "missing_fields": list(
                    candidate.get("required_boundary_fields", [])
                ),
                "exclusion_reasons": [],
            }
        )

    shortlist: list[dict[str, Any]] = []
    for review_rank, candidate in enumerate(radar.get("shortlist", []), start=1):
        shortlist.append(
            {
                "candidate_id": candidate["candidate_id"],
                "review_rank": review_rank,
                "discovery_channel": candidate["selected_channel"],
                "recurrence_status": candidate.get("recurrence_status", "FAIL"),
                "selection_reason": (
                    "Current accepted ABA observation; selected by deterministic "
                    "channel rank without quota backfill."
                ),
            }
        )

    generated_at = snapshot.get("exported_at")
    if not isinstance(generated_at, str) or not generated_at:
        generated_at = f"{current_end.isoformat()}T23:59:59+00:00"
    return {
        "schema_version": "1.0.0",
        "batch_id": f"aba-anchor-review-{week}-us",
        "run_id": radar["run_id"],
        "marketplace": radar["marketplace"],
        "generated_at": generated_at,
        "as_of": current_end.isoformat(),
        "source_snapshots": list(radar.get("source_snapshots", [])),
        "recurrence_policy": {
            "lookback_weeks": radar["repeat_rule"]["window_weeks"],
            "minimum_distinct_matching_weeks": radar["repeat_rule"][
                "minimum_weeks"
            ],
            "same_week_duplicates_count_once": True,
        },
        "machine_candidate_limit": radar["limits"]["candidate_pool"],
        "machine_candidates": machine_candidates,
        "review_batch": {
            "review_limit": (
                radar["limits"]["direct"] + radar["limits"]["reverse"]
            ),
            "target_direct_anchor": radar["limits"]["direct"],
            "target_reverse_compatibility": radar["limits"]["reverse"],
            "force_exact_total": False,
            "backfill_policy": "DO_NOT_BACKFILL",
            "shortlist": shortlist,
        },
    }


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def _csv_bytes(fieldnames: Sequence[str], rows: Iterable[Mapping[str, Any]]) -> bytes:
    buffer = io.StringIO(newline="")
    writer = csv.DictWriter(
        buffer, fieldnames=list(fieldnames), extrasaction="ignore", lineterminator="\n"
    )
    writer.writeheader()
    for row in rows:
        writer.writerow(
            {
                key: json.dumps(value, ensure_ascii=False, sort_keys=True)
                if isinstance(value, (list, dict))
                else value
                for key, value in row.items()
            }
        )
    return buffer.getvalue().encode("utf-8")


def _write_immutable(path: Path, payload: bytes) -> None:
    if path.parent.is_symlink():
        raise RadarError(
            "OUTPUT_CONFLICT", f"refusing to use symlink directory {path.parent}"
        )
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not path.parent.is_dir():
            raise RadarError(
                "OUTPUT_CONFLICT", f"output parent is not a directory: {path.parent}"
            )
        os.chmod(path.parent, 0o700)
    except RadarError:
        raise
    except OSError as exc:
        raise RadarError(
            "OUTPUT_WRITE_FAILED", f"cannot secure output directory {path.parent}: {exc}"
        ) from exc

    def verify_existing() -> None:
        if path.is_symlink() or not path.is_file():
            raise RadarError(
                "OUTPUT_CONFLICT", f"refusing to use non-regular artifact {path}"
            )
        try:
            existing = path.read_bytes()
        except OSError as exc:
            raise RadarError("OUTPUT_UNREADABLE", f"cannot read {path}: {exc}") from exc
        if existing != payload:
            raise RadarError(
                "OUTPUT_CONFLICT",
                f"refusing to overwrite non-identical artifact {path}",
            )
        try:
            os.chmod(path, 0o600)
        except OSError as exc:
            raise RadarError(
                "OUTPUT_WRITE_FAILED", f"cannot secure artifact {path}: {exc}"
            ) from exc

    if path.exists() or path.is_symlink():
        verify_existing()
        return
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with temporary.open("xb") as handle:
            os.chmod(temporary, 0o600)
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, path, follow_symlinks=False)
        except FileExistsError:
            verify_existing()
        else:
            os.chmod(path, 0o600)
    except OSError as exc:
        raise RadarError("OUTPUT_WRITE_FAILED", f"cannot write {path}: {exc}") from exc
    finally:
        temporary.unlink(missing_ok=True)


def write_snapshot_artifacts(snapshot: Mapping[str, Any], output_dir: Path) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    snapshot_path = output_dir / "snapshot.json"
    state_path = output_dir / "radar-state.json"
    observation_path = output_dir / "observations.csv"
    _write_immutable(snapshot_path, _json_bytes(project_snapshot_artifact(snapshot)))
    _write_immutable(state_path, _json_bytes(snapshot))
    rows: list[dict[str, Any]] = []
    for record in snapshot.get("records", []):
        rows.append(
            {
                "observation_id": record.get("observation_id"),
                "source_row": record.get("source_row"),
                "keyword_raw": record.get("keyword_raw"),
                "keyword_normalized": record.get("keyword_normalized"),
                "search_frequency_rank": record.get("search_frequency_rank"),
                "intent_primary": record.get("intent_primary"),
                "discovery_channel": record.get("discovery_channel"),
                "stage_allocation": record.get("stage_allocation"),
                "entities": record.get("entities"),
                "quality_flags": record.get("quality_flags"),
            }
        )
    _write_immutable(
        observation_path,
        _csv_bytes(
            [
                "observation_id",
                "source_row",
                "keyword_raw",
                "keyword_normalized",
                "search_frequency_rank",
                "intent_primary",
                "discovery_channel",
                "stage_allocation",
                "entities",
                "quality_flags",
            ],
            rows,
        ),
    )
    return [snapshot_path, state_path, observation_path]


def write_radar_artifacts(
    snapshot: Mapping[str, Any],
    radar: Mapping[str, Any],
    output_dir: Path,
) -> list[Path]:
    paths = write_snapshot_artifacts(snapshot, output_dir)
    radar_path = output_dir / "radar.json"
    candidate_json_path = output_dir / "anchor-candidates.json"
    pool_path = output_dir / "candidate-pool.csv"
    shortlist_path = output_dir / "shortlist.csv"
    review_path = output_dir / "review-queue.csv"
    missing_path = output_dir / "missing-weeks.csv"
    _write_immutable(radar_path, _json_bytes(radar))
    _write_immutable(
        candidate_json_path,
        _json_bytes(project_candidate_artifact(snapshot, radar)),
    )

    candidate_fields = [
        "candidate_id",
        "entity_id",
        "canonical_name",
        "entity_type",
        "resolution_status",
        "selected_channel",
        "channel_position",
        "required_boundary_fields",
        "channels",
        "evidence_observation_ids",
    ]
    _write_immutable(
        pool_path,
        _csv_bytes(candidate_fields, radar.get("candidate_pool", [])),
    )
    _write_immutable(
        shortlist_path,
        _csv_bytes(candidate_fields, radar.get("shortlist", [])),
    )
    _write_immutable(
        review_path,
        _csv_bytes(
            ["candidate_id", "entity_id", "canonical_name", "reason_codes"],
            radar.get("review_queue", []),
        ),
    )
    _write_immutable(
        missing_path,
        _csv_bytes(
            ["marketplace", "week", "status", "reason", "observed_statuses"],
            radar.get("missing_weeks", []),
        ),
    )
    paths.extend(
        [
            radar_path,
            candidate_json_path,
            pool_path,
            shortlist_path,
            review_path,
            missing_path,
        ]
    )
    manifest = {
        "snapshot_id": snapshot.get("snapshot_id"),
        "radar_id": radar.get("radar_id"),
        "source_sha256": snapshot.get("source_sha256"),
        "artifacts": [
            {"name": path.name, "sha256": _file_sha256(path)}
            for path in sorted(paths, key=lambda item: item.name)
        ],
    }
    manifest_path = output_dir / "artifact-manifest.json"
    _write_immutable(manifest_path, _json_bytes(manifest))
    paths.append(manifest_path)
    return paths


def run_weekly_radar(
    input_path: Path,
    *,
    week: str,
    marketplace: str,
    output_dir: Path,
    history_dir: Path | None = None,
    contract_path: Path | None = None,
    fixture_path: Path | None = None,
    sheet_name: str | None = None,
    exported_at: str | None = None,
    full_export_declared: bool = False,
    provider_adapter: str = MANUAL_EXPORT_ADAPTER,
    provider_period_binding: Mapping[str, Any] | None = None,
    run_id: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    history = load_history_snapshots(history_dir)
    snapshot = ingest_snapshot(
        input_path,
        week=week,
        marketplace=marketplace,
        archive_dir=output_dir / "raw",
        history=history,
        contract_path=contract_path,
        fixture_path=fixture_path,
        sheet_name=sheet_name,
        exported_at=exported_at,
        full_export_declared=full_export_declared,
        provider_adapter=provider_adapter,
        provider_period_binding=provider_period_binding,
    )
    artifact_snapshot = _accepted_replay_target(snapshot, history)
    radar = build_radar(
        artifact_snapshot,
        history,
        contract_path=contract_path,
        run_id=run_id,
    )
    write_radar_artifacts(artifact_snapshot, radar, output_dir)
    return snapshot, radar


def _common_input_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--week", required=True, help="ISO week YYYY-Www or ISO date")
    parser.add_argument("--marketplace", default="US")
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--history-dir", type=Path)
    parser.add_argument("--contract", type=Path)
    parser.add_argument("--fixture", type=Path)
    parser.add_argument("--sheet")
    parser.add_argument("--exported-at")
    parser.add_argument("--full-export-declared", action="store_true")
    parser.add_argument(
        "--provider-adapter",
        choices=sorted(SUPPORTED_PROVIDER_ADAPTERS),
        default=MANUAL_EXPORT_ADAPTER,
        help="transport used to obtain the Amazon ABA export",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    ingest_parser = subparsers.add_parser("ingest", help="archive and normalize one snapshot")
    _common_input_arguments(ingest_parser)

    radar_parser = subparsers.add_parser("radar", help="ingest and build the weekly radar")
    _common_input_arguments(radar_parser)
    radar_parser.add_argument(
        "--run-id",
        required=True,
        help="unique Stage 0 run identifier",
    )

    resolve_parser = subparsers.add_parser(
        "resolve", help="inspect entity and channel resolution for one query"
    )
    resolve_parser.add_argument("--text", required=True)
    resolve_parser.add_argument("--title", action="append", default=[])
    resolve_parser.add_argument("--marketplace", default="US")
    resolve_parser.add_argument("--week", default=date.today().isoformat())
    resolve_parser.add_argument("--fixture", type=Path)

    missing_parser = subparsers.add_parser(
        "mark-missing", help="report missing accepted snapshots in a four-week window"
    )
    missing_parser.add_argument("--history-dir", type=Path, required=True)
    missing_parser.add_argument("--week", required=True)
    missing_parser.add_argument("--marketplace", default="US")
    missing_parser.add_argument("--window", type=int, default=4)
    missing_parser.add_argument("--output", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "resolve":
            record = {
                "source_row": 1,
                "keyword_raw": args.text,
                "keyword_normalized": normalize_search_term(args.text),
                "search_frequency_rank": None,
                "top_products": [
                    {
                        "position": index,
                        "asin": None,
                        "title": title,
                        "click_share": None,
                        "conversion_share": None,
                    }
                    for index, title in enumerate(args.title, start=1)
                ],
                "quality_flags": [],
            }
            result = classify_record(
                record,
                load_seeds(args.fixture),
                marketplace=args.marketplace.upper(),
                week=normalize_week(args.week),
            )
            print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
            return 0
        if args.command == "mark-missing":
            result = mark_missing_weeks(
                load_history_snapshots(args.history_dir),
                current_week=normalize_week(args.week),
                marketplace=args.marketplace,
                window=args.window,
            )
            payload = _json_bytes(result)
            if args.output:
                if args.output.suffix.lower() == ".csv":
                    payload = _csv_bytes(
                        [
                            "marketplace",
                            "week",
                            "status",
                            "reason",
                            "observed_statuses",
                        ],
                        result,
                    )
                _write_immutable(args.output, payload)
            else:
                sys.stdout.buffer.write(payload)
            return 0

        history = load_history_snapshots(args.history_dir)
        if args.command == "ingest":
            snapshot = ingest_snapshot(
                args.input,
                week=args.week,
                marketplace=args.marketplace,
                archive_dir=args.output_dir / "raw",
                history=history,
                contract_path=args.contract,
                fixture_path=args.fixture,
                sheet_name=args.sheet,
                exported_at=args.exported_at,
                full_export_declared=args.full_export_declared,
                provider_adapter=args.provider_adapter,
            )
            artifact_snapshot = _accepted_replay_target(snapshot, history)
            write_snapshot_artifacts(artifact_snapshot, args.output_dir)
            print(
                json.dumps(
                    {
                        "snapshot_id": snapshot["snapshot_id"],
                        "status": snapshot["status"],
                        "record_count": snapshot["record_count"],
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                )
            )
            return 0
        snapshot, radar = run_weekly_radar(
            args.input,
            week=args.week,
            marketplace=args.marketplace,
            output_dir=args.output_dir,
            history_dir=args.history_dir,
            contract_path=args.contract,
            fixture_path=args.fixture,
            sheet_name=args.sheet,
            exported_at=args.exported_at,
            full_export_declared=args.full_export_declared,
            provider_adapter=args.provider_adapter,
            run_id=args.run_id,
        )
        print(
            json.dumps(
                {
                    "snapshot_id": snapshot["snapshot_id"],
                    "snapshot_status": snapshot["status"],
                    "radar_id": radar["radar_id"],
                    "radar_status": radar["status"],
                    "shortlist_counts": radar.get("shortlist_counts", {}),
                },
                ensure_ascii=False,
                sort_keys=True,
            )
        )
        return 0
    except RadarError as exc:
        print(
            json.dumps(
                {"ok": False, "error_code": exc.code, "message": exc.message},
                ensure_ascii=False,
                sort_keys=True,
            ),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
